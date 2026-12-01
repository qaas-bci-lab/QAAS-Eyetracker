"""Spatial, minute stability and threshold plots for experiment coordinates."""
from __future__ import annotations

import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from experiment_plot_style import cjk_plot_font
from experiment_plot_paths import experiment_plot_folder
from experiment_visuals import _geometry, _plot_lock, _samples, _time_colors


_INK = '#273447'
_MUTED = '#56677b'
_COLORS = ('#345a9c', '#c7653e')
_HUES = ('红', '橙', '黄', '绿', '青', '蓝', '紫')
_ENGLISH_HUES = ('Red', 'Orange', 'Yellow', 'Green', 'Cyan', 'Blue', 'Violet')
_THRESHOLDS = (2, 3, 4, 5)


def _bounds(geometry):
    sw, sh, ox, oy = (geometry[key] for key in ('sw', 'sh', 'ox', 'oy'))
    return -sw * ox, sw * (1 - ox), -sh * (1 - oy), sh * oy


def _elapsed(seconds):
    minutes, seconds = divmod(round(seconds), 60)
    return f'{minutes:02}:{seconds:02}'


def _figure(size):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=size, dpi=170, layout='constrained', facecolor='white')
    FigureCanvasAgg(figure)
    return figure


def _title(figure, zh, en, font):
    figure.suptitle(zh if font else en, fontproperties=font, fontsize=17, weight='bold', color=_INK)


def _axis_style(axis, *, grid='both'):
    axis.spines[['top', 'right']].set_visible(False)
    axis.spines[['left', 'bottom']].set_color('#c7d0dc')
    axis.grid(axis=grid, color='#e8edf1', linewidth=.65)
    axis.tick_params(length=3, width=.65, colors=_MUTED)
    axis.set_axisbelow(True)


def _show_empty(axis, font):
    axis.text(.5, .5, '无有效注视点' if font else 'No valid gaze samples', fontproperties=font,
              transform=axis.transAxes, ha='center', va='center', color=_MUTED)


def _series(folder, result, metadata):
    samples = _samples(folder, result)
    hz = float(result.get('sample_hz', 20))
    start = float(result.get('start_s', samples[0, 0]))
    end = float(result.get('end_s', samples[-1, 0] + 1 / hz))
    slots = np.rint(samples[:, 0] * hz).astype(np.int64)
    first = min(slots[0], math.ceil(start * hz - 1e-7))
    count = max(slots[-1] + 1, math.ceil(end * hz - 1e-7)) - first
    if count > 24 * 3600 * hz:
        raise ValueError('注视点时间范围超出上限')
    return samples, slots - first, int(count), _bounds(_geometry(metadata)), start, end


def _draw_spatial(path, series, *, labels=None, inside=False):
    from matplotlib.patches import Rectangle
    from matplotlib.ticker import MaxNLocator

    comparisons = len(series) > 1
    font = cjk_plot_font()
    figure = _figure((12 if comparisons else 8, 6))
    chart = figure.add_gridspec(3, len(series), height_ratios=(20, 1.1, 1))
    _title(figure, '框内注视点' if inside else '全部注视点',
           'On-screen gaze points' if inside else 'All gaze points', font)
    labels = labels or [''] * len(series)
    limits = []
    for samples, _, _, screen, _, _ in series:
        x0, x1, y0, y1 = screen
        points = samples[np.isfinite(samples[:, 1:3]).all(axis=1), 1:3]
        if inside or not len(points):
            limits.append((x0, x1, y0, y1))
        else:
            limits.append((min(x0, points[:, 0].min()), max(x1, points[:, 0].max()),
                           min(y0, points[:, 1].min()), max(y1, points[:, 1].max())))
    mins_maxes = np.asarray(limits)
    xlim = (mins_maxes[:, 0].min() - 1, mins_maxes[:, 1].max() + 1)
    ylim = (mins_maxes[:, 2].min() - 1, mins_maxes[:, 3].max() + 1)
    for index, (data, label) in enumerate(zip(series, labels)):
        samples, slots, count, screen, start, end = data
        x0, x1, y0, y1 = screen
        finite = np.isfinite(samples[:, 1:3]).all(axis=1)
        if inside:
            x, y = samples[:, 1:3].T
            finite &= (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
        colors = _time_colors(count)
        axis = figure.add_subplot(chart[0, index])
        _axis_style(axis)
        axis.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, facecolor='#f8fafc', edgecolor='#8393a5',
                                 linewidth=.9, linestyle=(0, (4, 3)), zorder=0,
                                 label='屏幕边界' if font else 'Screen boundary'))
        axis.axhline(0, color='#adb7c3', linewidth=.65)
        axis.axvline(0, color='#adb7c3', linewidth=.65)
        if finite.any():
            axis.scatter(samples[finite, 1], samples[finite, 2], s=5, c=colors[slots[finite]],
                         alpha=.5, edgecolors='none', zorder=2)
        else:
            _show_empty(axis, font)
        axis.scatter(0, 0, marker='+', s=74, c=_INK, linewidths=1.35, zorder=3,
                     label='靶心' if font else 'Fixation target')
        axis.set(xlabel='X (cm)', ylabel='Y (cm)', xlim=xlim, ylim=ylim)
        axis.set_aspect('equal', adjustable='box')
        axis.xaxis.set_major_locator(MaxNLocator(7))
        axis.yaxis.set_major_locator(MaxNLocator(7))
        if label:
            axis.set_title(label, fontproperties=font)
        legend = figure.add_subplot(chart[1, index])
        legend.set_axis_off()
        legend.legend(*axis.get_legend_handles_labels(), loc='center', ncol=2,
                      prop=font, frameon=False)
        colorbar = figure.add_subplot(chart[2, index])
        colorbar.imshow(colors[None, :, :], extent=(start, end, 0, 1), aspect='auto',
                        interpolation='nearest', alpha=.5)
        each, extra = divmod(count, len(_HUES))
        sizes = [each + (idx < extra) for idx in range(len(_HUES))]
        cutoffs = start + (end - start) * np.r_[0, np.cumsum(sizes)] / count
        for hue, left, right in zip(_HUES if font else _ENGLISH_HUES, cutoffs, cutoffs[1:]):
            if right > left:
                colorbar.text((left + right) / 2, 1.14, hue, ha='center', va='bottom',
                              fontproperties=font, fontsize=8, color=_MUTED)
                colorbar.axvline(left, color='white', linewidth=.8)
        edges = cutoffs if end - start >= 30 else [start, end]
        colorbar.set(yticks=[], xticks=edges, xticklabels=[_elapsed(value) for value in edges])
        colorbar.tick_params(axis='x', labelsize=8, length=3, colors=_MUTED)
        colorbar.spines[:].set_visible(False)
    figure.savefig(path)
    figure.clear()


def _stability_plot(path, samples):
    font = cjk_plot_font()
    figure = _figure((9, 5.5))
    _title(figure, '逐分钟注视稳定性', 'Fixation stability by minute', font)
    axes = figure.subplots(2, 1, sharex=True)
    finite = np.isfinite(samples[:, 3])
    if finite.any():
        minute = np.floor(samples[:, 0] / 60.).astype(np.int64) + 1
        bins = np.arange(minute[0], minute[-1] + 1)
        values = [samples[finite & (minute == index), 3] for index in bins]
        quantiles = np.array([np.quantile(block, [.5, .9]) if len(block) else [np.nan, np.nan]
                              for block in values])
        share = [100 * np.mean(block > 3) if len(block) else np.nan for block in values]
        axes[0].plot(bins, quantiles[:, 0], color=_COLORS[0], marker='o',
                     label='中位数' if font else 'Median')
        axes[0].plot(bins, quantiles[:, 1], color=_COLORS[0], linestyle=':', marker='o', label='P90')
        axes[0].axhline(3, linestyle='--', color='#9a9ca3', linewidth=.8)
        axes[0].legend(prop=font, frameon=False)
        axes[1].plot(bins, share, color=_COLORS[1], marker='o')
        if len(bins) <= 15:
            axes[1].set_xticks(bins)
    else:
        for axis in axes:
            _show_empty(axis, font)
    axes[0].set_ylabel('距靶 (cm)' if font else 'Distance to target (cm)', fontproperties=font)
    axes[1].set_ylabel('超过 3 cm (%)' if font else 'Beyond 3 cm (%)', fontproperties=font)
    axes[1].set_xlabel('采集后的分钟' if font else 'Minute of recording', fontproperties=font)
    axes[1].set_ylim(0, 100)
    for axis in axes:
        _axis_style(axis, grid='y')
    figure.savefig(path)
    figure.clear()


def _target_plot(path, samples):
    font = cjk_plot_font()
    figure = _figure((8, 4.5))
    _title(figure, '离靶阈值敏感性', 'Off-target sensitivity by threshold', font)
    axis = figure.subplots()
    distance = samples[np.isfinite(samples[:, 3]), 3]
    if len(distance):
        axis.plot(_THRESHOLDS, [100 * np.mean(distance > t) for t in _THRESHOLDS],
                  color=_COLORS[0], marker='o')
    else:
        _show_empty(axis, font)
    axis.axvline(3, color='#777c87', linestyle=':', linewidth=.8)
    axis.set(xticks=_THRESHOLDS, ylim=(0, 100))
    axis.set_xlabel('距靶阈值 (cm)' if font else 'Distance threshold (cm)', fontproperties=font)
    axis.set_ylabel('超过阈值的样本占比 (%)' if font else 'Above threshold (%)', fontproperties=font)
    _axis_style(axis, grid='y')
    figure.savefig(path)
    figure.clear()


def ensure_spatial_views(folder, result, metadata=None, *, force=False):
    from record_layout import _json, _local

    folder = Path(folder).resolve()
    plots = experiment_plot_folder(folder)
    paths = dict(spatial_path=_local(plots, 'spatial_analysis.png'),
                 spatial_inside_path=_local(plots, 'spatial_inside.png'))
    if not force and all(path.is_file() for path in paths.values()):
        return paths
    if metadata is None:
        metadata = _json(_local(folder, 'session.json'))
    data = _series(folder, result, metadata)
    with TemporaryDirectory(prefix='.spatial-', dir=plots) as temporary:
        scratch = Path(temporary)
        with _plot_lock:
            _draw_spatial(scratch / paths['spatial_path'].name, [data])
            _draw_spatial(scratch / paths['spatial_inside_path'].name, [data], inside=True)
        for path in paths.values():
            os.replace(scratch / path.name, path)
    return paths


def write_spatial_analysis(folder, result, metadata):
    plots = experiment_plot_folder(folder)
    ensure_spatial_views(folder, result, metadata, force=True)
    samples = _samples(folder, result)
    with _plot_lock:
        _stability_plot(plots / 'stability.png', samples)
        _target_plot(plots / 'off_target.png', samples)


def write_spatial_comparison(path, records):
    """Render the two matching experiment segments on a common spatial scale."""
    series = [_series(folder, result, metadata) for folder, result, metadata in records]
    font = cjk_plot_font()
    labels = [f'第 {index} 段' if font else f'Segment {index}' for index in range(1, len(series) + 1)]
    with _plot_lock:
        _draw_spatial(path, series, labels=labels)
        _draw_spatial(path.with_name('spatial_inside.png'), series, labels=labels, inside=True)

