"""Recover historical calibration comparisons from verified acquisition JPEGs."""
from __future__ import annotations

import math
import os
from pathlib import Path


def _original_record(folder, metadata):
    from record_layout import _folder, _json, _local

    hint = metadata.get('source_record')
    if not hint:
        return _folder(folder), metadata
    if not isinstance(hint, str) or Path(hint).is_absolute():
        raise ValueError('原始校准记录的相对路径无效')
    # Only the documented record/processed or processing_results layout is
    # accepted. A record cannot use metadata to open an unrelated directory.
    base = folder.parent if folder.name.startswith('analysis_') else folder
    layouts = ('processed', 'processing_results')
    if base.name not in layouts and base.parent.name in layouts:
        from model_runtime import is_model_result_id

        if not is_model_result_id(base.name) or base.name != metadata.get('model_id'):
            raise ValueError('模型结果目录与处理模型不符')
        base = base.parent
    _local(base.parent, folder.relative_to(base.parent).as_posix())
    if base.name == 'processed':
        source = _local(base.parent, 'record')
    elif base.name == 'processing_results':
        source = base.parent
    else:
        raise ValueError('找不到本段对应的采集记录目录')
    if source != Path(os.path.normpath(folder / hint.replace('\\', '/'))):
        raise ValueError('处理结果与相邻采集记录路径不匹配')
    source = _folder(source)
    recorded = _json(_local(source, 'session.json'))
    for key in ('participant', 'created_local', 'experiment_session_id', 'segment_index',
                'segment_count', 'calibration_id'):
        if key in metadata and metadata[key] != recorded.get(key):
            raise ValueError('处理结果的人员、实验段或校准编号与原始记录不符')
    acquisition_model = metadata.get('acquisition_model_id') or metadata.get('model_id')
    if acquisition_model != recorded.get('model_id'):
        raise ValueError('处理结果保存的采集模型与原始记录不符')
    strong_id = metadata.get('calibration_id') or metadata.get('created_local')
    if not strong_id:
        raise ValueError('旧记录缺少可确认的采集时间或校准编号')
    return source, recorded


def _video_bounds(folder, recorded):
    """Read recording phase boundaries without opening the formal RGB video."""
    from record_layout import read_capture_rows

    try:
        rows = read_capture_rows(folder, recorded)
        if rows:
            start, end = (int(rows[index]['monotonic_ns']) for index in (0, -1))
            if 0 < start <= end:
                return start, end
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _unavailable(count, reason, *, status='not_evaluated'):
    from experiment_calibration_drift import compare_calibration_points

    phase = dict(status=status, reason=reason)
    return compare_calibration_points(phase, phase, count) | {'recovery_reason': reason}


def recover_calibration_drift(processed_folder, metadata, result, *, checkpoint=None):
    """Evaluate saved calibration images with the result's original affine and model."""
    from deferred_calibration import PROTOCOL, validate_post_material, validate_pre_material
    from experiment_calibration_drift import compare_calibration_points
    from record_layout import _local

    calibration = metadata.get('calibration')
    if not isinstance(calibration, dict):
        return None
    count = calibration.get('target_count')
    if count not in (5, 9):
        return None
    existing = metadata.get('calibration_drift')
    if isinstance(existing, dict) and existing.get('status') == 'complete':
        return None
    try:
        folder = Path(processed_folder).absolute()
        source, recorded = _original_record(folder, metadata)
        front = recorded.get('pre_calibration_material') or recorded.get('calibration') or {}
        if front.get('protocol') != PROTOCOL or not _local(source, 'calibration_raw/frames.zip').is_file():
            return _unavailable(count, '缺少本段起始校准的原始图片', status='not_recorded')
        if front.get('target_count') != count:
            return _unavailable(count, '处理结果的校准点数与采集记录不符', status='invalid_material')
        if calibration.get('head_adapted'):
            return _unavailable(count, '旧记录使用了独立适配参数，当前版本无法还原其预测',
                                status='unsupported_model')

        import numpy as np

        affine = np.asarray(calibration.get('affine'), dtype=float)
        if affine.shape != (3, 2) or not np.isfinite(affine).all():
            return _unavailable(count, '处理结果缺少可验证的原始屏幕校准参数')
        config = metadata.get('config') or {}
        geometry = [config.get(key) for key in ('physical_width', 'physical_height',
                                                 'screen_width_mm', 'screen_height_mm')]
        if not all(type(value) in (int, float) and math.isfinite(value) and value > 0 for value in geometry):
            return _unavailable(count, '处理结果缺少原始屏幕几何参数')
        model = result.get('model_id') or metadata.get('model_id')
        if not isinstance(model, str) or model != metadata.get('model_id'):
            return _unavailable(count, '处理结果的模型身份不一致')
        hashes = {value for value in (result.get('model_sha256'), calibration.get('model_sha256'),
                                       metadata.get('model_sha256')) if value}
        if len(hashes) != 1:
            return _unavailable(count, '处理结果缺少一致的模型校验值')
        runtime_hash = calibration.get('runtime_sha256') or result.get('runtime_sha256')
        from model_runtime import get_tracker

        tracker = get_tracker(model, config | {'inference_device': 'cpu'})
        try:
            if tracker.model_hash not in hashes:
                return _unavailable(count, '当前模型权重与处理结果不符')
            if runtime_hash and runtime_hash != getattr(tracker, 'runtime_hash', None):
                return _unavailable(count, '当前模型推理文件与处理结果不符')
            tracker.head = None
            tracker.affine = affine
            bounds = _video_bounds(source, recorded)
            def progress(*_):
                checkpoint()

            options = dict(on_progress=progress, checkpoint=checkpoint) if checkpoint is not None else {}
            pre = validate_pre_material(source, metadata, tracker, material_metadata=recorded,
                                        capture_boundary_ns=bounds[0] if bounds else None, **options)
            post = validate_post_material(source, metadata, tracker, material_metadata=recorded,
                                          capture_boundary_ns=bounds[1] if bounds else None, **options)
        finally:
            tracker.close()
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError, KeyError, ImportError, RuntimeError) as error:
        return _unavailable(count, str(error) or '无法读取本段保留的校准素材', status='invalid_material')
    report = compare_calibration_points(pre, post, count)
    if report['status'] != 'complete':
        reason = '；'.join(dict.fromkeys(phase['reason'] for phase in (pre, post) if phase.get('reason')))
        if not reason and post.get('status') == 'not_recorded':
            reason = '缺少本段末次校准的原始图片'
        if reason:
            report['recovery_reason'] = reason
    return report

