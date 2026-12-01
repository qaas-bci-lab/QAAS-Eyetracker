"""Process repeatable direction-check recordings without modifying raw acquisitions."""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
from datetime import datetime
from itertools import combinations
import math
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from coordinates import CAMERA_TIMESTAMP_FIELDS, ANGULAR_METHOD, captured_timestamp_utc, enrich_row, number
from deferred_calibration import PROTOCOL, read_material
from offline import _prediction_rows
from model_runtime import DEFAULT_PROCESSING_MODEL_ID
from processing_hardware import plan_execution
from processing_profiles import recorded_config
from processor_service import SKIP_DIRECTORIES, _batch_threads, _claim_record
from record_layout import _atomic_json, _folder, _json, _linked, _local, canonical_sha256, read_capture_rows
from reporting import _error_metrics, mean_ci_block


TEST_PROTOCOL_VERSION = 1
CALIBRATION_CHOICES = (9, 5, 3, 1)
DRIFT_MINUTES = 5
DRIFT_METHOD = (
    '按答对试次的累计有效注视时间取最初 5 分钟，跳过试次间的空档。'
    '对 5 个一分钟区间各自的平均角度误差拟合线性趋势。'
    '斜率（度/分钟）除以首分钟平均角度误差后乘以 100，得到 %/min。'
)
TEST_TXT_FIELDS = (
    'elapsed_s', 'timestamp_utc', 'capture_id', 'video_index', *CAMERA_TIMESTAMP_FIELDS,
    'trial_id', 'point_id', 'target_x_px', 'target_y_px', 'gaze_x_px', 'gaze_y_px',
    'dx_cm', 'dy_cm', 'error_cm', 'angular_error_deg', 'valid', 'reason',
)


def _protocol(meta):
    value = meta.get('test_protocol')
    if (meta.get('mode') != 'test' or not isinstance(value, dict)
            or value.get('version') != TEST_PROTOCOL_VERSION or not isinstance(value.get('trials'), list)):
        raise ValueError('请选择带方向验证和逐帧目标信息的测试记录')
    return value


def _trial_windows(protocol):
    """Accept only explicitly approved, nonempty pre-arrow intervals."""
    rows = {}
    identifiers = set()
    for trial in protocol['trials']:
        if not isinstance(trial, dict):
            raise ValueError('测试点时间记录无效')
        trial_id = trial.get('target_id')
        if type(trial_id) is not int or trial_id < 0 or trial_id in identifiers:
            raise ValueError('测试点编号缺失或重复')
        identifiers.add(trial_id)
        if trial.get('correct') is not True:
            continue
        start = number(trial, 'accepted_start_s')
        end = number(trial, 'accepted_end_s')
        if not (math.isfinite(start) or math.isfinite(end)):
            continue
        first = number(trial, 'start_s')
        last = number(trial, 'end_s')
        if not 0 <= first <= start < end <= last + 1e-6:
            raise ValueError('答对片段超出该试次记录的有效注视时段')
        rows[trial_id] = (trial, start, end)
    return rows


def load_test_record(folder):
    """Read one recording summary without opening video or calibration images."""
    folder = _folder(folder)
    return _describe_record(folder, _json(_local(folder, 'session.json')))


def _numbered_test_index(folder):
    match = re.fullmatch(r'test([1-9][0-9]*)', folder.parent.name, flags=re.IGNORECASE)
    return int(match[1]) if folder.name.casefold() == 'record' and match is not None else None


def _describe_record(folder, meta):
    protocol = _protocol(meta)
    calibration = meta.get('calibration') or {}
    participant = meta.get('participant') or {}
    trials = protocol['trials']
    windows = _trial_windows(protocol)
    duration = sum(end - start for _, start, end in windows.values())
    calibration_count = calibration.get('target_count', 0)
    if (calibration.get('protocol') != PROTOCOL or type(calibration_count) is not int
            or calibration_count not in (5, 9) or calibration.get('status') not in ('pending', 'complete')
            or not _local(folder, 'calibration_raw/frames.zip').is_file()
            or ('raw_manifest' not in calibration and not _local(folder, 'calibration_raw/manifest.json').is_file())):
        calibration_count = 0
    error = ''
    if not _local(folder, 'camera.mp4').is_file() or (
            'capture_timeline' not in meta and not _local(folder, 'capture.csv').is_file()):
        error = '缺少原始视频或逐帧记录'
    elif not windows:
        error = '没有答对且可用于分析的注视片段'
    elif not calibration_count:
        error = '缺少完整的原始校准素材'
    created = str(meta.get('created_local') or folder.name)
    plan = protocol.get('plan') or {}
    settings = protocol.get('settings') or {}
    positions = protocol.get('positions')
    point_count = protocol.get('point_count')
    if type(point_count) is not int or point_count <= 0:
        point_count = len(positions) if isinstance(positions, list) and positions else None
    requested = number(protocol, 'requested_valid_s', number(settings, 'duration_s'))
    test_index = meta.get('test_index')
    if type(test_index) is not int or test_index <= 0:
        test_index = None
    return dict(path=str(folder), name=str(participant.get('name') or ''),
                participant_id=str(participant.get('participant_id') or ''),
                person_key=str(participant.get('person_key') or participant.get('key') or ''),
                created=created, created_local=created,
                plan_name=str(plan.get('name') or settings.get('name') or '测试'),
                test_index=_numbered_test_index(folder) or test_index,
                point_count=point_count,
                requested_valid_s=requested if math.isfinite(requested) and requested > 0 else None,
                calibration_count=calibration_count, valid_duration_s=duration, duration_s=duration,
                correct_trials=sum(trial.get('correct') is True for trial in trials), total_trials=len(trials),
                processable=not error, status='不可处理' if error else '待处理', error=error)


def scan_test_records(root, *, should_stop=None, workspace_root=None, on_progress=None):
    """Discover directory or imported ZIP records; returned paths are persistent folders."""
    from processor_archive import resolve_source

    def checkpoint(percent, message):
        if should_stop is not None and should_stop():
            raise InterruptedError('已停止扫描测试记录')
        if on_progress is not None:
            on_progress(percent, message)

    checkpoint(0, '正在读取测试数据…')
    root = _folder(resolve_source(root, workspace_root=workspace_root, on_progress=checkpoint))
    checkpoint(-1, '正在扫描测试记录…')
    records = []
    for current, directories, files in os.walk(root, followlinks=False):
        if should_stop is not None and should_stop():
            raise InterruptedError('已停止扫描测试记录')
        current = Path(current)
        directories[:] = [name for name in directories if name.casefold() not in SKIP_DIRECTORIES
                          and name.casefold() not in ('test_processed', 'test_batch_results') and not name.startswith('.')
                          and not _linked(current / name)]
        if 'session.json' not in files:
            continue
        directories[:] = []
        try:
            records.append(load_test_record(current))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    checkpoint(100, f'已扫描 {len(records)} 条测试记录')
    return sorted(records, key=lambda row: (row['created_local'], row['test_index'] or 0, row['path']), reverse=True)


def participant_test_key(record):
    person_key = str(record.get('person_key') or '').strip()
    if person_key.startswith('id:') and person_key[3:]:
        return 'id', person_key[3:]
    if person_key:
        return 'person', person_key
    participant_id = str(record.get('participant_id') or '').strip()
    if participant_id:
        return 'id', participant_id
    return 'record', str(record['path'])


def _config(meta, profile, device):
    cfg = recorded_config(meta.get('config'), profile)
    for key in ('physical_width', 'physical_height', 'screen_width_mm', 'screen_height_mm'):
        config_value = number(cfg, key)
        if not math.isfinite(config_value) or config_value <= 0:
            raise ValueError('记录缺少有效的屏幕分辨率和物理尺寸')
        cfg[key] = config_value
    cfg['inference_device'] = device
    return cfg


def _target_subset(targets, size, points):
    # The standard five-point subset uses the four corners and center.
    normalized = {item['target_id']: np.asarray(item['target']) / size for item in targets}
    ids = sorted(normalized)
    if points == len(ids):
        return ids

    def closest(anchor, pool):
        return min(pool, key=lambda key: (np.linalg.norm(normalized[key] - anchor), key))

    if points == 1:
        return [closest((.5, .5), ids)]
    pool = set(ids)
    five = []
    for anchor in ((0, 0), (1, 0), (0, 1), (1, 1), (.5, .5)):
        key = closest(anchor, pool)
        five.append(key)
        pool.remove(key)
    if points == 5:
        return sorted(five)

    def area(group):
        return abs(np.linalg.det([list(normalized[key]) + [1.] for key in group]))

    return list(max(combinations(sorted(five), 3), key=area))


def _fit_calibration(folder, meta, tracker, cfg, points, discard_s, device, progress, check_stop):
    manifest, clips = read_material(folder, meta, checkpoint=check_stop)
    if points > manifest['target_count']:
        raise ValueError(f'记录只有 {manifest["target_count"]} 个校准点')
    capture_start, capture_end = manifest['capture_window_s']
    if discard_s >= capture_end:
        raise ValueError('校准起始舍弃时间已达到单点采集时长，请调小舍弃时间')
    size = np.array([cfg['physical_width'], cfg['physical_height']])
    selected = _target_subset(manifest['targets'], size, points)
    chosen = [(raw, entry) for raw, entry in clips
              if entry['target_id'] in selected and entry['captured_offset_s'] >= max(discard_s, capture_start)]
    targets = {item['target_id']: np.asarray(item['target'], dtype=float) for item in manifest['targets']}
    groups = defaultdict(list)
    kernel_fit = (points == 9 and getattr(tracker, 'supports_embedding_kernel_calibration', False) is True
                  and callable(getattr(tracker, 'calibrate', None)))
    kernel_samples = []
    batch = 16 if device.startswith('cuda:') and callable(getattr(tracker, 'infer_batch', None)) else 1
    for part in range(0, len(chosen), batch):
        check_stop()
        selected_frames = chosen[part:part + batch]
        frames = [cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) for raw, _ in selected_frames]
        if any(frame is None for frame in frames):
            raise ValueError('校准图片无法解码')
        if batch > 1:
            predictions = tracker.infer_batch(frames)
        else:
            try:
                predictions = [tracker.infer(frames[0])]
            except ValueError:
                predictions = [None]
        if len(predictions) != len(frames):
            raise RuntimeError('校准推理结果数量与输入图片数量不一致')
        for prediction, (_, entry) in zip(predictions, selected_frames):
            if not isinstance(prediction, dict):
                continue
            x, y = number(prediction, 'x'), number(prediction, 'y')
            if math.isfinite(x) and math.isfinite(y):
                if kernel_fit:
                    try:
                        origin = np.asarray(prediction['origin'], dtype=float)
                        slope = np.asarray(prediction['camera_slope'], dtype=float)
                        embedding = np.asarray(prediction['embedding'], dtype=float)
                    except (KeyError, TypeError, ValueError):
                        continue
                    if (origin.shape != (3,) or slope.shape != (2,) or embedding.ndim != 1
                            or not embedding.size or not all(np.isfinite(value).all()
                                                           for value in (origin, slope, embedding))):
                        continue
                    # Only retained calibration images supply labels. Formal
                    # test-frame targets are never passed to this model fit.
                    kernel_samples.append(prediction | dict(target_id=entry['target_id'],
                        target=targets[entry['target_id']].tolist(), captured_offset_s=entry['captured_offset_s']))
                groups[entry['target_id']].append([x, y])
        done = part + len(frames)
        if done % 5 == 0 or done == len(chosen):
            progress(5 + 25 * done / len(chosen), f'处理校准图片 {done} / {len(chosen)}')
    missing = [str(key + 1) for key in selected if len(groups[key]) < 5]
    if missing:
        raise ValueError('以下校准点的有效人脸预测不足 5 帧，请检查画面或调小校准起始舍弃时间：' + '、'.join(missing))
    if kernel_fit:
        def fit_progress(percent, message):
            check_stop()
            progress(30 + max(0., min(100., float(percent))) * .02, message)

        check_stop()
        fitted = tracker.calibrate(kernel_samples, use_maml=False, on_progress=fit_progress)
        check_stop()
        # infer() has already applied the learned kernel. This external mapping
        # must only undo the exporter's normalization, not fit another affine.
        mapping = np.array([[size[0], 0.], [0., size[1]], [0., 0.]])
        if (not isinstance(fitted, dict) or fitted.get('calibration_method') != 'personal_kernel_ridge_9'
                or fitted.get('head_adapted') is not True or fitted.get('target_count') != 9
                or np.asarray(fitted.get('affine')).shape != (3, 2)
                or not np.allclose(fitted['affine'], mapping, rtol=0, atol=1e-8)):
            raise ValueError('模型未返回有效的九点 kernel 校准结果')
        head = getattr(tracker, 'head', None)
        parameters = {}
        try:
            for key in ('support_slope', 'support_embedding', 'support_ideal', 'ridge'):
                value = head[key]
                if callable(getattr(value, 'detach', None)):
                    value = value.detach().cpu()
                value = np.asarray(value, dtype=float)
                if not np.isfinite(value).all():
                    raise ValueError('校准参数不是有限值')
                parameters[key] = value.tolist()
            if (np.asarray(parameters['support_slope']).shape != (9, 2)
                    or np.asarray(parameters['support_ideal']).shape != (9, 2)
                    or np.asarray(parameters['support_embedding']).ndim != 2
                    or np.asarray(parameters['support_embedding']).shape[0] != 9
                    or np.asarray(parameters['support_embedding']).shape[1] < 1
                    or np.asarray(parameters['ridge']).shape != () or parameters['ridge'] <= 0):
                raise ValueError('校准参数形状无效')
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError('模型九点 kernel 校准参数无效') from error
        fit = dict(fitted, method='personal_kernel_ridge_9', selected_point_ids=selected,
                   valid_frames=[len(groups[key]) for key in selected],
                   requested_discard_s=discard_s, recorded_window_s=[capture_start, capture_end],
                   applied_start_discard_s=max(discard_s, capture_start), affine=mapping.tolist(),
                   kernel_parameters=parameters, kernel_parameters_sha256=canonical_sha256(parameters),
                   material_binding_sha256=manifest.get('binding_sha256'),
                   material_manifest_canonical_sha256=canonical_sha256(manifest))
        return size, mapping, fit
    pred = np.array([np.median(groups[key], axis=0) for key in selected])
    true = np.array([targets[key] for key in selected])
    design = np.column_stack([pred / size, np.ones(points)])
    if points >= 3 and np.linalg.matrix_rank(design, tol=1e-4) == 3:
        mapping = np.linalg.solve(design.T @ design + np.diag([1e-5, 1e-5, 0.]), design.T @ true)
        method = 'screen_affine'
    else:
        offset = np.median(true - pred, axis=0)
        mapping = np.array([[size[0], 0.], [0., size[1]], offset.tolist()])
        method = 'screen_translation'
    if not np.isfinite(mapping).all():
        raise ValueError('无法拟合屏幕校准，请检查原始校准素材')
    fit = dict(method=method, selected_point_ids=selected, valid_frames=[len(groups[key]) for key in selected],
               requested_discard_s=discard_s, recorded_window_s=[capture_start, capture_end],
               applied_start_discard_s=max(discard_s, capture_start), affine=mapping.tolist(),
               fit_mean_px=float(np.linalg.norm(design @ mapping - true, axis=1).mean()))
    return size, mapping, fit


def _labeled_rows(source, windows, fixation_discard_s):
    labeled = []
    discarded = 0
    for row in source:
        if str(row.get('label_valid')) != '1':
            continue
        try:
            trial_id = int(row['target_id'])
        except (TypeError, ValueError, KeyError):
            raise ValueError('逐帧记录的测试点编号无效') from None
        window = windows.get(trial_id)
        if window is None:
            continue
        trial, start, end = window
        elapsed = number(row, 'elapsed_s')
        if not start <= elapsed < end:
            continue
        if elapsed < number(trial, 'start_s') + fixation_discard_s:
            discarded += 1
            continue
        if not all(math.isfinite(number(row, key)) for key in ('origin_x_physical', 'origin_y_physical')):
            raise ValueError('逐帧测试目标位置缺失或无效')
        labeled.append(row)
    return labeled, discarded


def _format(value):
    if isinstance(value, (float, np.floating)):
        return f'{value:.9f}' if math.isfinite(value) else 'NaN'
    return value


def _predict_and_export(path, camera, labeled, windows, tracker, cfg, size, mapping, device, emit, check_stop):
    cap = cv2.VideoCapture(str(camera))
    if not cap.isOpened():
        cap.release()
        raise ValueError('无法打开测试录像，请检查文件格式与完整性')
    batch = 16 if device.startswith('cuda:') and callable(getattr(tracker, 'infer_batch', None)) else 1
    successful = []
    invalid = Counter()
    actual_trials = Counter()
    try:
        with path.open('w', newline='', encoding='utf-8') as stream:
            writer = csv.writer(stream, delimiter='\t', lineterminator='\n')
            writer.writerow(TEST_TXT_FIELDS)
            for index, row, prediction, reason, _ in _prediction_rows(cap, labeled, tracker, batch,
                                                                      checkpoint=check_stop):
                check_stop()
                trial_id = int(row['target_id'])
                actual_trials[trial_id] += 1
                ref_x = number(row, 'origin_x_physical')
                ref_y = number(row, 'origin_y_physical')
                x = y = math.nan
                if prediction is not None:
                    x, y = np.r_[np.array([prediction['x'], prediction['y']]) / size, 1.] @ mapping
                valid = math.isfinite(x) and math.isfinite(y)
                output = enrich_row(dict(valid=int(valid), elapsed_s=number(row, 'elapsed_s'),
                                         x_physical=x, y_physical=y, origin_x_physical=ref_x,
                                         origin_y_physical=ref_y, dx_physical=x-ref_x, dy_physical=y-ref_y,
                                         trial_id=trial_id), cfg, prediction.get('origin') if prediction else None)
                if valid:
                    successful.append(output)
                else:
                    reason = reason or '预测坐标不是有限值'
                    invalid[reason] += 1
                writer.writerow([_format(value) for value in (
                    output['elapsed_s'], captured_timestamp_utc(row), row.get('capture_id', ''), row['video_index'],
                    *(row.get(key, '') for key in CAMERA_TIMESTAMP_FIELDS), trial_id, windows[trial_id][0].get('point_id', ''),
                    ref_x, ref_y, x, y, output['x_cm'], output['y_cm'], output['distance_cm'],
                    output['angular_error_deg'], int(valid), reason)])
                done = index + 1
                if done % 30 == 0 or done == len(labeled):
                    emit(35 + 60 * done / len(labeled), f'处理答对片段 {done:,} / {len(labeled):,} 帧')
    finally:
        cap.release()
    return successful, invalid, actual_trials


def _drift_by_minute(angles, windows):
    offsets = {}
    duration = 0.
    for trial_id, (_, start, end) in sorted(windows.items(), key=lambda item: item[1][1]):
        offsets[trial_id] = duration, start
        duration += end - start

    bins = [[] for _ in range(DRIFT_MINUTES)]
    for row in angles:
        offset, start = offsets[row['trial_id']]
        time_s = offset + (row['elapsed_s'] - start)
        if 0 <= time_s < DRIFT_MINUTES * 60:
            bins[int(time_s // 60)].append(row['angular_error_deg'])
    per_minute = [
        dict(minute=index, valid_frames=len(values),
             mean_angular_error_deg=float(np.mean(values)) if values else None)
        for index, values in enumerate(bins, start=1)
    ]
    means = [item['mean_angular_error_deg'] for item in per_minute]
    drift = None
    if duration + 1e-6 < DRIFT_MINUTES * 60:
        status = 'insufficient_duration'
    elif any(value is None for value in means):
        status = 'missing_angular_samples'
    elif means[0] <= 1e-9:
        status = 'zero_baseline'
    else:
        status = 'ok'
        slope = np.polyfit(np.arange(DRIFT_MINUTES, dtype=float), means, deg=1)[0]
        drift = float(slope / means[0] * 100)
    return dict(drift_5min_pct_per_min=drift, drift_5min_status=status,
                drift_5min_per_minute=per_minute)


def _summarize(labeled, successful, invalid, actual_trials, excluded, cfg, windows):
    values = _error_metrics(successful, cfg)
    values['rmse_error_cm'] = values.pop('rmse_cm')
    values['p95_error_cm'] = values.pop('p95_cm')
    by_trial = defaultdict(list)
    for row in successful:
        by_trial[row['trial_id']].append(row['distance_cm'])
    trial_values = {key: float(np.mean(group)) for key, group in by_trial.items()}
    angles = [row for row in successful if math.isfinite(row['angular_error_deg'])]
    angle_values = np.asarray([row['angular_error_deg'] for row in angles], dtype=float)
    values.update(
        labeled_frames=len(labeled), valid_frames=len(successful), excluded_start_frames=excluded,
        valid_rate=len(successful) / len(labeled), evaluated_trials=len(by_trial),
        labeled_trials=len(actual_trials), angular_valid_frames=len(angles),
        rmse_angular_error_deg=float(np.sqrt(np.mean(angle_values ** 2))) if len(angle_values) else None,
        mean_trial_error_cm=float(np.mean(list(trial_values.values()))) if trial_values else None,
        mean_error_cm_ci95=mean_ci_block([row['distance_cm'] for row in successful],
                                         [row['elapsed_s'] for row in successful]),
        mean_angular_error_deg_ci95=mean_ci_block([row['angular_error_deg'] for row in angles],
                                                  [row['elapsed_s'] for row in angles]),
        per_trial=[dict(trial_id=key, labeled_frames=count, valid_frames=len(by_trial.get(key, ())),
                        mean_error_cm=trial_values.get(key)) for key, count in actual_trials.items()],
        invalid_reasons=dict(invalid))
    values.update(_drift_by_minute(angles, windows))
    return values


def process_test_record(folder, destination=None, *, model_id=DEFAULT_PROCESSING_MODEL_ID, calibration_points=9,
                        calibration_discard_s=.5, fixation_discard_s=0., profile=None,
                        device='auto', cpu_threads=None, on_progress=None, should_stop=None):
    """Keep raw acquisitions intact and publish one independent TXT/report per run."""
    import model_runtime
    if model_id not in dict(model_runtime.test_models()):
        raise ValueError('请选择可用的测试模型')
    if type(calibration_points) is not int or calibration_points not in CALIBRATION_CHOICES:
        raise ValueError('请选择 1、3、5 或 9 个校准点')
    calibration_discard_s = float(calibration_discard_s)
    fixation_discard_s = float(fixation_discard_s)
    if not all(math.isfinite(value) and value >= 0 for value in (calibration_discard_s, fixation_discard_s)):
        raise ValueError('舍弃时间必须是非负数')
    folder = _folder(folder)

    def check_stop():
        if should_stop is not None and should_stop():
            raise InterruptedError('已停止处理测试记录')

    def progress(percent, message):
        if on_progress is not None:
            on_progress(round(percent), message)

    check_stop()
    progress(0, '读取测试记录')
    meta = _json(_local(folder, 'session.json'))
    record = _describe_record(folder, meta)
    if not record['processable']:
        raise ValueError(record['error'])
    if calibration_points > record['calibration_count']:
        raise ValueError(f'记录只有 {record["calibration_count"]} 个校准点')
    protocol = _protocol(meta)
    windows = _trial_windows(protocol)
    source_rows = read_capture_rows(folder, meta)
    labeled, excluded = _labeled_rows(source_rows, windows, fixation_discard_s)
    if not labeled:
        raise ValueError('选定的舍弃时间之后没有可用于分析的答对帧')
    plan = plan_execution(device, jobs=1, cpu_threads=cpu_threads)
    cfg = _config(meta, profile, plan['device'])
    if destination is not None:
        output_root = Path(destination).expanduser().absolute()
    elif _numbered_test_index(folder) is not None:
        output_root = _local(folder.parent, 'processed')
    else:
        output_root = folder.parent / 'test_processed' / folder.name
    if (output_root.resolve().is_relative_to(folder) or _linked(output_root)
            or (destination is None and _linked(output_root.parent))):
        raise ValueError('请选择原始测试记录以外的结果目录')
    slug = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    analysis_path = output_root / f'{model_id}_k{calibration_points}_{slug}'
    with _batch_threads(1, plan['cpu_threads_budget']), _claim_record(folder):
        check_stop()
        progress(3, '加载模型')
        tracker = model_runtime.get_test_tracker(model_id, cfg)
        try:
            identity = model_runtime.model_identity(model_id)
            size, mapping, calibration = _fit_calibration(
                folder, meta, tracker, cfg, calibration_points, calibration_discard_s, plan['device'],
                progress, check_stop)
            check_stop()
            output_root.mkdir(parents=True, exist_ok=True)
            progress(33, '逐帧推理答对片段')
            with TemporaryDirectory(prefix='.test-analysis-', dir=output_root) as work:
                staging = Path(work) / 'result'
                staging.mkdir()
                successful, invalid, trials = _predict_and_export(
                    staging / 'gaze_test.txt', _local(folder, 'camera.mp4'), labeled, windows, tracker, cfg,
                    size, mapping, plan['device'], progress, check_stop)
                check_stop()
                summary = _summarize(labeled, successful, invalid, trials, excluded, cfg, windows)
                label_period = ('保留答对试次正式注视时段内的已接受片段，位置在箭头闪现前后保持一致。'
                                if protocol.get('arrow_timing') == 'during_fixation' else
                                '保留目标出现至箭头出现前的已接受片段。')
                result = dict(report_version=2, protocol_version=TEST_PROTOCOL_VERSION,
                              path=str(folder), analysis_path=str(analysis_path),
                              txt_path=str(analysis_path / 'gaze_test.txt'),
                              report_path=str(analysis_path / 'test_report.json'),
                              model_id=model_id, model_sha256=getattr(tracker, 'model_hash', None),
                              runtime_sha256=getattr(tracker, 'runtime_hash', None), device=plan['device'],
                              model_identity=identity,
                              name=record['name'], participant_id=record['participant_id'], person_key=record['person_key'],
                              created_local=record['created_local'], test_index=record['test_index'],
                              test_protocol=protocol,
                              seed=protocol.get('seed'), correct_trials=record['correct_trials'], total_trials=record['total_trials'],
                              duration_s=record['valid_duration_s'], fixation_discard_s=fixation_discard_s,
                              calibration_points=calibration_points, calibration=calibration, summary=summary,
                              geometry=cfg, fields=list(TEST_TXT_FIELDS),
                              reference='答对试次的逐帧显示点作为近似注视标签。' + label_period,
                              screen_coordinates='物理像素从左上角计数。带符号误差 X 向右，Y 向上，单位为厘米。',
                              angular_method=ANGULAR_METHOD,
                              drift_5min_method=DRIFT_METHOD,
                              mean_ci95_method='按一秒时间块在本记录内部重复抽样；至少五块。')
                _atomic_json(staging / 'test_report.json', result)
                check_stop()
                staging.rename(analysis_path)
        finally:
            tracker.close()
    progress(100, '测试处理已完成')
    return result


def _pooled_test_metrics(summaries):
    """Pool sessions by their metric-specific frame counts and recover squared errors."""
    totals = {key: sum(row.get(key, 0) for row in summaries)
              for key in ('valid_frames', 'labeled_frames', 'angular_valid_frames', 'evaluated_trials')}
    for key, weight in (('mean_angular_error_deg', 'angular_valid_frames'),
                        ('rmse_angular_error_deg', 'angular_valid_frames'),
                        ('mean_error_cm', 'valid_frames'), ('rmse_error_cm', 'valid_frames')):
        values = [(row[key], row[weight]) for row in summaries
                  if row.get(key) is not None and math.isfinite(row[key]) and row.get(weight, 0) > 0]
        squared = key.startswith('rmse_')
        numerator = math.fsum(count * (value ** 2 if squared else value) for value, count in values)
        denominator = sum(count for _, count in values)
        totals[key] = ((math.sqrt(numerator / denominator) if squared else numerator / denominator)
                       if denominator else None)
    return totals


def _summarize_test_batch(records):
    people = defaultdict(list)
    for row in records:
        people[participant_test_key(row)].append(row)

    participants = []
    for group in people.values():
        summaries = [row['summary'] for row in group if row['status'] == 'complete']
        participants.append(dict(
            name=next((row['name'] for row in group if row['name']), ''),
            participant_id=group[0]['participant_id'],
            records=len(group), completed_records=len(summaries), **_pooled_test_metrics(summaries),
        ))

    overall = _pooled_test_metrics([row['summary'] for row in records if row['status'] == 'complete'])
    equal_person = {}
    for key in ('mean_angular_error_deg', 'rmse_angular_error_deg', 'mean_error_cm', 'rmse_error_cm'):
        values = [row[key] for row in participants if row[key] is not None]
        squared = key.startswith('rmse_')
        average = math.fsum(value ** 2 if squared else value for value in values) / len(values) if values else None
        equal_person[key] = math.sqrt(average) if squared and average is not None else average
    return participants, dict(
        selected_participants=len(participants),
        participants_with_angle=sum(row['angular_valid_frames'] > 0 for row in participants),
        participants_with_distance=sum(row['valid_frames'] > 0 for row in participants),
        records=len(records), completed_records=sum(row['status'] == 'complete' for row in records),
        failed_records=sum(row['status'] == 'failed' for row in records),
        participant_weighted=equal_person, frame_weighted=overall,
    )


def process_test_batch(records, output_root, *, model_name=None, on_progress=None, should_stop=None, **options):
    """Process the selected records using a common configuration and save group metrics."""
    options.setdefault('model_id', DEFAULT_PROCESSING_MODEL_ID)
    records = list(records)
    if not records:
        raise ValueError('请至少选择一条测试记录')
    record_fields = ('name', 'participant_id', 'person_key', 'created_local', 'path')
    outcomes = [dict({key: str(record.get(key) or '') for key in record_fields}, status='not_processed',
                     test_index=record.get('test_index'))
                for record in records]
    cancelled = False
    total = len(records)
    for index, row in enumerate(outcomes):
        if should_stop is not None and should_stop():
            cancelled = True
            break

        def progress(percent, message):
            if on_progress is not None:
                on_progress(round((index * 100 + percent) / total), f'{index + 1}/{total}  {message}')

        try:
            result = process_test_record(row['path'], on_progress=progress, should_stop=should_stop, **options)
        except InterruptedError:
            cancelled = True
            break
        except Exception as error:
            row.update(status='failed', error=str(error) or type(error).__name__)
        else:
            row.update(status='complete', test_index=result.get('test_index', row['test_index']),
                       **{key: result.get(key) for key in (
                'summary', 'txt_path', 'report_path', 'analysis_path', 'model_sha256', 'runtime_sha256',
                'model_identity', 'device',
            )})
    if cancelled and not any(row['status'] != 'not_processed' for row in outcomes):
        raise InterruptedError('已停止处理测试记录')

    participants, summary = _summarize_test_batch(outcomes)
    slug = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    report_path = output_root / f'test_batch_{slug}.json'
    report = dict(
        report_version=1, kind='test_batch', analysis_path=str(output_root), report_path=str(report_path),
        cancelled=cancelled, model_name=model_name or options.get('model_id'), analysis_options=options,
        model_identity=next((row['model_identity'] for row in outcomes if row.get('model_identity')), None),
        summary=summary, participants=participants, records=outcomes,
        averaging_method=(
            '同一人员的多条记录按对应指标的有效帧数合并。'
            '人员等权平均对有该指标的每个人赋同一权重；RMSE 先合并均方误差再开方。'
            '逐帧汇总按指标对应的有效帧计权。缺失指标的记录或人员不进入该指标的分母。'
        ),
    )
    _atomic_json(report_path, report)
    return report

