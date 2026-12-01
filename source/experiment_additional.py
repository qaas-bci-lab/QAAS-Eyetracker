"""Publish analysis of a verified experiment coordinate export."""

from pathlib import Path

from experiment_plot_paths import PLOT_FOLDER, experiment_plot_folder
from record_layout import _json, _local, _merge, canonical_sha256, experiment_segment, participant_identity


ANALYSIS_VERSION = 5
PRODUCTS = {
    'spatial_path': 'spatial_analysis.png',
    'spatial_inside_path': 'spatial_inside.png',
    'stability_path': 'stability.png',
    'off_target_path': 'off_target.png',
    'welch_path': 'welch.png',
    'stft_path': 'stft.png',
    'time_series_path': 'time_series.png',
    'calibration_drift_plot_path': 'calibration_drift.png',
    'calibration_drift_table_path': 'calibration_drift.tsv',
}


def _configured_window(metadata, override):
    from experiment_spectra import DEFAULT_STFT_WINDOW_S

    if override is not None:
        return override
    previous = metadata.get('additional_analysis') or {}
    profile = metadata.get('processing_profile') or {}
    return previous.get('stft_window_s', profile.get('stft_window_s', DEFAULT_STFT_WINDOW_S))


def ensure_experiment_analysis(folder, result, *, stft_window_s=None, on_progress=None, checkpoint=None):
    """Generate portable plots beside the verified coordinate export."""
    from experiment_calibration_drift import write_calibration_drift
    from experiment_spatial import write_spatial_analysis
    from experiment_spectra import prepare_experiment_spectra, render_experiment_spectra

    folder = Path(folder).resolve()
    metadata = _json(_local(folder, 'session.json'))
    digest = result['coordinate_export']['sha256']
    emit = on_progress or (lambda percent, text: None)
    prior_calibration = metadata.get('calibration_drift') or {}
    if prior_calibration.get('status') != 'complete' and not prior_calibration.get('recovery_reason'):
        from experiment_calibration_backfill import recover_calibration_drift

        emit(5, '正在检查前后九点校准素材')
        recovered = recover_calibration_drift(folder, metadata, result, checkpoint=checkpoint)
        if recovered is not None and recovered.get('paired_targets', 0) >= prior_calibration.get('paired_targets', 0):
            _merge(folder, {'calibration_drift': recovered})
            metadata['calibration_drift'] = recovered
    calibration_digest = canonical_sha256(metadata.get('calibration_drift'))
    previous = metadata.get('additional_analysis') or {}
    stft_window_s = _configured_window(metadata, stft_window_s)
    plots = experiment_plot_folder(folder)
    destinations = {key: _local(plots, name) for key, name in PRODUCTS.items()}
    if (previous.get('version') == ANALYSIS_VERSION and previous.get('txt_sha256') == digest
            and previous.get('calibration_sha256') == calibration_digest
            and previous.get('stft_window_s') == stft_window_s
            and previous.get('files') == PRODUCTS and all(path.is_file() for path in destinations.values())):
        return destinations

    emit(28, '正在生成空间分布和稳定性图')
    write_spatial_analysis(folder, result, metadata)
    analysis = prepare_experiment_spectra(folder, result, stft_window_s=stft_window_s,
                                         on_progress=lambda percent, text: emit(38 + round(percent * .44), text))
    render_experiment_spectra(plots, (analysis,))
    emit(88, '正在绘制前后校准偏差')
    write_calibration_drift(plots, metadata)
    if not all(path.is_file() for path in destinations.values()):
        raise ValueError('实验分析文件未完整生成')
    _merge(folder, {'additional_analysis': dict(version=ANALYSIS_VERSION, txt_sha256=digest,
                                                calibration_sha256=calibration_digest,
                                                stft_window_s=stft_window_s, directory=PLOT_FOLDER, files=PRODUCTS)})
    emit(100, '实验分析已保存')
    return destinations


def write_experiment_comparison(folders, destination, *, stft_window_s=None, on_progress=None):
    """Regenerate the two related segments on common plot axes in a separate directory."""
    from experiment_spatial import write_spatial_comparison
    from experiment_spectra import prepare_experiment_spectra, render_experiment_spectra
    from processor_service import completed_result, processed_folder

    emit = on_progress or (lambda percent, text: None)
    destination = Path(destination).resolve()
    records, segments, participants, models = [], [], [], []
    for folder in folders:
        folder = processed_folder(folder)
        result = completed_result(folder)
        if result is None or folder == destination:
            raise ValueError('请先处理两段实验，再查看对比图')
        metadata = _json(_local(folder, 'session.json'))
        segments.append(experiment_segment(metadata))
        participants.append(participant_identity(metadata.get('participant')))
        models.append(result.get('model_id') or metadata.get('model_id'))
        records.append((folder, result, metadata))
    if (len(segments) != 2 or any(segment.get('segment_count') != 2 for segment in segments)
            or segments[0]['experiment_session_id'] != segments[1]['experiment_session_id']
            or {segment['segment_index'] for segment in segments} != {1, 2}
            or not participants[0] or participants[0] != participants[1]):
        raise ValueError('请选择同一被试、同一次实验的两个不同段')
    if models[0] != models[1]:
        raise ValueError('请用同一模型处理两段实验后，再查看并排对比')
    records = [record for _, record in sorted(zip(segments, records), key=lambda pair: pair[0]['segment_index'])]
    plots = experiment_plot_folder(destination)
    emit(10, '正在绘制两段实验的空间对比')
    write_spatial_comparison(plots / PRODUCTS['spatial_path'], records)
    emit(40, '正在计算两段实验的时间及频率')
    analyses = [prepare_experiment_spectra(folder, result,
                stft_window_s=_configured_window(metadata, stft_window_s)) for folder, result, metadata in records]
    emit(65, '正在绘制共用坐标轴与色标的对比图')
    render_experiment_spectra(plots, analyses, labels=('第 1 段', '第 2 段'))
    emit(100, '两段对比图已生成')
    return {key: plots / PRODUCTS[key] for key in ('spatial_path', 'spatial_inside_path', 'time_series_path',
                                                    'welch_path', 'stft_path')}
