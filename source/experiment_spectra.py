"""Render experiment time series, Welch spectra, and STFT from verified gaze coordinates."""

from __future__ import annotations

import calendar
import csv
from dataclasses import dataclass
from datetime import datetime
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np


FILES = {
    'welch_path': 'welch.png',
    'stft_path': 'stft.png',
    'time_series_path': 'time_series.png',
}
DEFAULT_STFT_WINDOW_S = 32.
MIN_STFT_WINDOW_S = 1.
MAX_STFT_WINDOW_S = 192.
_WELCH_WINDOW_S = 64.
_MAX_BRACKET_S = .15
_COLORS = ('#345a9c', '#c7653e')
_AXES = ('X', 'Y')
_WELCH_FREQUENCIES = (.05, .1, .2, .5, 1., 2., 4.)
_STFT_FREQUENCIES = (.0625, .125, .25, .5, 1., 2., 4.)


def validate_stft_window(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError('STFT 窗长应为 1 至 192 秒') from error
    if isinstance(value, bool) or not MIN_STFT_WINDOW_S <= seconds <= MAX_STFT_WINDOW_S:
        raise ValueError('STFT 窗长应为 1 至 192 秒')
    return seconds


@dataclass(frozen=True)
class ExperimentSpectra:
    hz: float
    limits: tuple[float, float]
    series_times: np.ndarray
    series_quantiles: np.ndarray
    welch: tuple
    welch_window_s: float | None
    stft: tuple
    stft_window_s: float | None
    stft_hop_s: float | None


def _unix_ns(value):
    seconds, nanos = value.removesuffix('Z').split('.')
    return calendar.timegm(datetime.fromisoformat(seconds).timetuple()) * 10**9 + int(nanos)


def _source_times(folder, result, samples, fields):
    """Read real frame times when the export records trustworthy clock provenance."""
    from coordinates import EXPERIMENT_TXT_FIELDS
    from experiment_visuals import _local_file

    nominal = samples[:, 0]
    provenance = (result.get('coordinate_export') or {}).get('selected_frame_timestamps')
    if (isinstance(provenance, list) and len(provenance) == len(samples)
            and all(isinstance(row, dict) for row in provenance)):
        synthetic = np.array([row.get('interpolated') is True for row in provenance])
        from coordinates import number

        return np.array([number(row, 'source_elapsed_s') if not fill else np.nan
                         for row, fill in zip(provenance, synthetic)]), synthetic
    if fields == EXPERIMENT_TXT_FIELDS:
        path = _local_file(folder, result.get('txt_path'))
        with path.open(encoding='utf-8-sig', newline='') as stream:
            timestamps = [_unix_ns(row['timestamp_utc']) for row in csv.DictReader(stream, delimiter='\t')]
        if len(timestamps) == len(samples):
            from record_layout import read_capture_rows

            # The portable result normally has the original capture timeline. The UTC
            # match restores absolute experiment-relative times used by the reference.
            try:
                lookup = {int(row['timestamp_unix_ns']): float(row['elapsed_s'])
                          for row in read_capture_rows(folder)}
                elapsed = np.array([lookup[instant] for instant in timestamps])
                if np.isfinite(elapsed).all() and np.all(np.diff(elapsed) > 0):
                    return elapsed, np.zeros(len(samples), dtype=bool)
            except (OSError, KeyError, ValueError, TypeError):
                pass
            elapsed = np.fromiter(((instant - timestamps[0]) / 1e9 for instant in timestamps), dtype=float)
            elapsed += np.median(nominal - elapsed)
            # Host-clock adjustments must not be mistaken for sample spacing.
            if np.max(np.abs(nominal - elapsed)) <= .15:
                return elapsed, np.zeros(len(samples), dtype=bool)
    return np.full(len(samples), np.nan), np.zeros(len(samples), dtype=bool)


def _regrid(target, source, values, limit):
    """Interpolate using real frames inside short two-sided brackets only."""
    finite = np.isfinite(source) & np.isfinite(values)
    source, values = source[finite], values[finite]
    if len(source) < 2:
        return None
    right = np.searchsorted(source, target).clip(0, len(source) - 1)
    left = np.maximum(right - 1, 0)
    exact = np.isclose(target, source[right], atol=1e-9, rtol=0)
    inside = (target >= source[0]) & (target <= source[-1])
    usable = exact | (inside & (source[right] - source[left] <= limit + 1e-9))
    return np.where(usable, np.interp(target, source, values), np.nan)


def _grids(folder, result, samples, fields, hz):
    nominal, xy = samples[:, 0], samples[:, 1:3]
    slots = np.rint(nominal * hz).astype(int)
    indices = slots - slots[0]
    target = np.arange(slots[0], slots[-1] + 1) / hz
    nominal_xy = np.full((len(target), 2), np.nan)
    source, synthetic = _source_times(folder, result, samples, fields)
    limit = max(_MAX_BRACKET_S, 2. / hz)
    # Native interpolation may be used in the nominal fallback where it is
    # bracketed by close observations. Boundary holds and long gaps stay empty.
    fallback = xy.copy()
    if np.any(synthetic):
        observed = nominal[~synthetic]
        available = _regrid(nominal, observed, observed, limit)
        if available is None:
            fallback[synthetic] = np.nan
        else:
            fallback[synthetic & ~np.isfinite(available)] = np.nan
    nominal_xy[indices] = fallback
    real = np.isfinite(source)
    valid = real & np.isfinite(xy).all(axis=1)
    if valid.sum() >= 2 and real.sum() == (~synthetic).sum() and np.all(np.diff(source[real]) > 0):
        source = source[valid]
        inside = (target >= source[0]) & (target <= source[-1])
        if inside.any():
            actual = np.column_stack([_regrid(target[inside], source, values, limit)
                                      for values in xy[valid].T])
            return target, nominal_xy, target[inside], actual
    return target, nominal_xy, target, nominal_xy


def _valid_runs(values):
    boundaries = np.flatnonzero(np.diff(np.r_[False, np.isfinite(values), False]))
    return zip(boundaries[::2], boundaries[1::2])


def _window_size(requested_s, sample_count, hz, longest_run):
    requested = round(requested_s * hz)
    samples = requested if requested <= sample_count else min(sample_count, longest_run)
    return samples if samples >= max(4, math.ceil(hz)) else None


def _window_psd(time, values, hz, size, hop):
    """Return one-sided Hann spectra at the reference window centres."""
    from scipy.signal import periodogram

    if size is None:
        return None
    tail = len(time) - size
    starts = np.arange(0, tail + 1, hop)
    if tail - starts[-1] >= hop / 2:
        starts = np.r_[starts, tail]
    windows = np.lib.stride_tricks.sliding_window_view(values, size)[starts]
    usable = np.isfinite(windows).all(axis=-1)
    if not usable.any():
        # A short partial recording or a clipped first window can leave only an
        # unaligned intact run. Keep it at its actual center when it fits.
        alternative = next((start for start, end in _valid_runs(values) if end - start >= size), None)
        if alternative is not None:
            starts = np.sort(np.r_[starts, alternative])
            windows = np.lib.stride_tricks.sliding_window_view(values, size)[starts]
            usable = np.isfinite(windows).all(axis=-1)
    density = np.full((size // 2 + 1, len(starts)), np.nan)
    frequency = np.fft.rfftfreq(size, 1 / hz)
    if usable.any():
        frequency, psd = periodogram(windows[usable], fs=hz, window='hann',
                                     detrend='constant', scaling='density', axis=-1)
        density[:, usable] = psd.T
    return frequency, time[0] + (starts + size / 2) / hz, density


def _mean_spectrum(spectrum):
    if spectrum is None:
        return None
    frequency, _, density = spectrum
    valid = np.isfinite(density).all(axis=0)
    return (frequency, density[:, valid].mean(axis=1)) if valid.any() else None


def _time_quantiles(time, xy, limits):
    edges = np.r_[np.arange(limits[0], limits[1], 5.), limits[1]]
    starts = np.searchsorted(time, edges)
    quantiles = np.full((2, 3, len(edges) - 1), np.nan)
    for i, (start, end) in enumerate(zip(starts, starts[1:])):
        for axis, values in enumerate(xy[start:end].T):
            finite = values[np.isfinite(values)]
            if finite.size:
                quantiles[axis, :, i] = np.quantile(finite, [.1, .5, .9])
    return (edges[:-1] + edges[1:]) / 2, quantiles


def prepare_experiment_spectra(folder, result, *, stft_window_s=DEFAULT_STFT_WINDOW_S, on_progress=None):
    """Compute plot inputs for one selected span, optionally for paired rendering."""
    from experiment_visuals import _samples

    stft_window_s = validate_stft_window(stft_window_s)
    folder = Path(folder).resolve()
    emit = on_progress or (lambda percent, message: None)
    samples, fields = _samples(folder, result, with_fields=True)
    hz = float(result.get('sample_hz', 20.))
    time, nominal, actual_time, actual = _grids(folder, result, samples, fields, hz)
    start, end = result.get('start_s'), result.get('end_s')
    limits = (min(float(start), time[0]) if start is not None else float(time[0]),
              max(float(end), time[-1]) if end is not None else float(time[-1] + 1. / hz))
    if not all(map(math.isfinite, limits)) or limits[1] <= limits[0]:
        limits = (float(time[0]), float(time[-1] + 1. / hz))

    longest_run = max((end - start for values in actual.T for start, end in _valid_runs(values)), default=0)
    emit(15, '计算 X/Y Welch 功率谱')
    welch_size = _window_size(_WELCH_WINDOW_S, len(actual_time), hz, longest_run)
    welch_hop = max(1, round(welch_size / 2)) if welch_size else None
    welch = tuple(_mean_spectrum(_window_psd(actual_time, values, hz, welch_size, welch_hop))
                  for values in actual.T)
    emit(55, '计算 X/Y 短时时频图')
    stft_size = _window_size(stft_window_s, len(actual_time), hz, longest_run)
    stft_hop = max(1, round(stft_size / 4)) if stft_size else None
    stft = tuple(_window_psd(actual_time, values, hz, stft_size, stft_hop) for values in actual.T)
    series_times, series_quantiles = _time_quantiles(time, nominal, limits)
    return ExperimentSpectra(hz, limits, series_times, series_quantiles, welch,
                             welch_size / hz if welch_size else None, stft,
                             stft_size / hz if stft_size else None, stft_hop / hz if stft_hop else None)


def _new_figure(size):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    fig = Figure(figsize=size, dpi=180, layout='constrained', facecolor='white')
    FigureCanvasAgg(fig)
    return fig


def _labels():
    from experiment_plot_style import cjk_plot_font

    font = cjk_plot_font()

    def language(chinese, english):
        return chinese if font is not None else english

    return language, {'fontproperties': font} if font is not None else {}


def _style(ax):
    ax.spines[['top', 'right']].set_visible(False)
    ax.tick_params(labelsize=9)


def _no_data(ax, labels, chinese, english):
    language, font = labels
    ax.text(.5, .5, language(chinese, english), transform=ax.transAxes, ha='center',
            va='center', color='#455467', fontsize=10, **font)


def _limits(analyses):
    return min(item.limits[0] for item in analyses) / 60, max(item.limits[1] for item in analyses) / 60


def _time_series(path, analyses, names, labels):
    language, font = labels
    fig = _new_figure((11.5, 4.6))
    axes = fig.subplots(1, 2, sharex=True)
    for i, (axis, ax) in enumerate(zip(_AXES, axes)):
        extent = 1
        for item, name, color in zip(analyses, names, _COLORS):
            low, median, high = item.series_quantiles[i]
            finite = item.series_quantiles[i][np.isfinite(item.series_quantiles[i])]
            if finite.size:
                extent = max(extent, math.ceil(float(np.abs(finite).max())))
            ax.fill_between(item.series_times / 60, low, high, color=color, alpha=.13, linewidth=0)
            ax.plot(item.series_times / 60, median, color=color, linewidth=1.3, label=name,
                    marker='o' if np.isfinite(median).sum() == 1 else None, markersize=3)
        _style(ax)
        ax.axhline(0, color='#777c87', lw=.75, linestyle=':')
        ax.set(xlim=_limits(analyses), ylim=(-extent, extent))
        ax.set_title(language(f'{axis} 轴', f'{axis} axis'), **font)
        ax.set_ylabel(language('有符号偏移 (cm)', 'Signed displacement (cm)'), **font)
        ax.set_xlabel(language('距采集开始 (分钟)', 'Elapsed recording time (min)'), **font)
        ax.grid(axis='y', color='#e4e8ef')
    if len(analyses) > 1:
        axes[0].legend(frameon=False, loc='upper left', prop=font.get('fontproperties'))
    fig.suptitle(language('X/Y 有符号偏移（每 5 秒中位数和 P10–P90）',
                          'X/Y signed displacement (5 s median and P10–P90)'), fontsize=15, **font)
    fig.savefig(path)
    fig.clear()


def _welch_plot(path, analyses, names, labels):
    language, font = labels
    fig = _new_figure((11.5, 4.6))
    axes = fig.subplots(1, 2, sharex=True, sharey=True)
    for i, (axis, ax) in enumerate(zip(_AXES, axes)):
        positive = False
        for item, name, color in zip(analyses, names, _COLORS):
            if item.welch[i] is None:
                continue
            frequency, density = item.welch[i]
            keep = (frequency >= .05) & (frequency <= 4.) & (density > 0)
            if np.any(keep):
                positive = True
                if len(analyses) > 1:
                    legend = f'{name} ({item.welch_window_s:g} s)'
                else:
                    legend = language(f'{item.welch_window_s:g} 秒窗', f'{item.welch_window_s:g} s window')
                plot = np.where(keep, density, np.nan)
                ax.plot(frequency[1:], plot[1:], color=color, linewidth=1.4, label=legend,
                        marker='o' if keep.sum() == 1 else None, markersize=3)
        if not positive:
            _no_data(ax, labels, '有效窗不足或信号无波动', 'Insufficient valid windows or no variation')
        else:
            ax.legend(frameon=False, prop=font.get('fontproperties'))
        _style(ax)
        ax.set(xscale='log', yscale='log', xlim=(.05, 4.))
        ax.set_xticks(_WELCH_FREQUENCIES, labels=[f'{tick:g}' for tick in _WELCH_FREQUENCIES])
        for boundary in (.2, 1.):
            ax.axvline(boundary, color='#aab1bf', linewidth=.7, linestyle=':')
        ax.grid(axis='y', color='#e6ebf2', linewidth=.7)
        ax.set_title(language(f'{axis} 轴', f'{axis} axis'), **font)
        ax.set_xlabel(language('频率 (Hz)', 'Frequency (Hz)'), **font)
    axes[0].set_ylabel(language('功率谱密度 (cm²/Hz)', 'Power spectral density (cm²/Hz)'), **font)
    fig.suptitle(language('X/Y 轴 Welch 功率谱', 'X/Y Welch power spectral density'), fontsize=15, **font)
    fig.savefig(path)
    fig.clear()


def _stft_render_values(analysis, index):
    spectrum = analysis.stft[index]
    if spectrum is None:
        return None
    frequency, centers, density = spectrum
    keep = (frequency >= _STFT_FREQUENCIES[0]) & (frequency <= _STFT_FREQUENCIES[-1])
    return frequency[keep], centers, density[keep]


def _color_scale(spectrograms):
    selection = []
    for data in spectrograms:
        if data is not None:
            density = data[2]
            selection.append(10 * np.log10(density[np.isfinite(density) & (density > 0)]))
    if not any(segment.size for segment in selection):
        return -150., -145.
    low, high = np.quantile(np.concatenate(selection), [.04, .99])
    lower, upper = math.floor(low / 5) * 5., math.ceil(high / 5) * 5.
    return lower, max(lower + 5., upper)


def _mesh_edges(centers, single_step):
    if len(centers) == 1:
        return np.array([centers[0] - single_step / 2, centers[0] + single_step / 2])
    edges = (centers[1:] + centers[:-1]) / 2
    return np.r_[2 * centers[0] - edges[0], edges, 2 * centers[-1] - edges[-1]]


def _stft_plot(path, analyses, names, labels):
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import Normalize

    language, font = labels
    fig = _new_figure((11.5, 7.2 if len(analyses) > 1 else 4.6))
    axes = fig.subplots(len(analyses), 2, sharex=True, sharey=True, squeeze=False)
    panels = [_stft_render_values(item, i) for item in analyses for i in range(2)]
    low, high = _color_scale(panels)
    norm = Normalize(vmin=low, vmax=high)
    has_data = False
    for row, (item, name) in enumerate(zip(analyses, names)):
        for i, axis in enumerate(_AXES):
            ax = axes[row, i]
            data = panels[2 * row + i]
            if data is None or not np.isfinite(data[2]).any():
                _no_data(ax, labels, '连续有效样本不足', 'Insufficient contiguous samples')
            else:
                frequency, centers, density = data
                frequency_edges = np.maximum(_STFT_FREQUENCIES[0],
                                             _mesh_edges(frequency, 1 / item.stft_window_s))
                centers_edges = _mesh_edges(centers, item.stft_hop_s)
                levels = 10 * np.log10(np.maximum(density, 1e-15))
                ax.pcolormesh(centers_edges / 60, frequency_edges, levels,
                              cmap='viridis', norm=norm, shading='flat', rasterized=True)
                has_data = True
            _style(ax)
            ax.set_yscale('log', base=2)
            ax.set(xlim=_limits(analyses), ylim=(_STFT_FREQUENCIES[0], _STFT_FREQUENCIES[-1]))
            ax.set_yticks(_STFT_FREQUENCIES, labels=[f'{tick:g}' for tick in _STFT_FREQUENCIES])
            settings = (f' ({item.stft_window_s:g} s / {item.stft_hop_s:g} s)'
                        if item.stft_window_s is not None else '')
            prefix = f'{name}  ' if len(analyses) > 1 else ''
            ax.set_title(language(f'{prefix}{axis} 轴{settings}', f'{prefix}{axis} axis{settings}'), **font)
        axes[row, 0].set_ylabel(language('频率 (Hz)', 'Frequency (Hz)'), **font)
    for ax in axes[-1]:
        ax.set_xlabel(language('距采集开始 (分钟)', 'Elapsed recording time (min)'), **font)
    if has_data:
        scale = fig.colorbar(ScalarMappable(norm=norm, cmap='viridis'), ax=axes.ravel().tolist(),
                             shrink=.82, extend='both')
        scale.set_label(language('功率谱密度 (dB re 1 cm²/Hz)', 'Power spectral density (dB re 1 cm²/Hz)'), **font)
    fig.suptitle(language('X/Y 轴 STFT 时频图（窗长 / 步长）',
                          'X/Y STFT spectrogram (window / step)'), fontsize=15, **font)
    fig.savefig(path)
    fig.clear()


def render_experiment_spectra(folder, analyses, *, labels=None):
    """Save three charts, with common axes and an STFT color scale across records."""
    from experiment_visuals import _plot_lock

    folder = Path(folder).resolve()
    analyses = tuple(analyses)
    if not 1 <= len(analyses) <= 2:
        raise ValueError('频域图支持一次或两次实验')
    names = tuple(labels) if labels is not None else tuple(f'#{i + 1}' for i in range(len(analyses)))
    if len(names) != len(analyses):
        raise ValueError('频域图实验标签数不正确')
    products = {key: folder / name for key, name in FILES.items()}
    for path in products.values():
        if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
            raise ValueError('频域输出文件路径不能包含链接')
    with TemporaryDirectory(prefix='.experiment_spectra_', dir=folder) as temporary:
        pending = Path(temporary)
        with _plot_lock:
            ui_labels = _labels()
            _time_series(pending / FILES['time_series_path'], analyses, names, ui_labels)
            _welch_plot(pending / FILES['welch_path'], analyses, names, ui_labels)
            _stft_plot(pending / FILES['stft_path'], analyses, names, ui_labels)
        for path in products.values():
            os.replace(pending / path.name, path)
    return {key: str(path) for key, path in products.items()}


def build_experiment_spectra(folder, result, *, on_progress=None, stft_window_s=DEFAULT_STFT_WINDOW_S):
    """Write time series, Welch PSD and STFT without changing coordinates."""
    emit = on_progress or (lambda percent, message: None)
    analysis = prepare_experiment_spectra(folder, result, stft_window_s=stft_window_s, on_progress=emit)
    emit(72, '保存时域、功率谱和时频图')
    products = render_experiment_spectra(folder, (analysis,))
    emit(100, '功率谱、时频图和时域图已保存')
    return products

