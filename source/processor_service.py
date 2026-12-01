"""Offline experiment-only discovery, processing and participant/file mapping."""
from __future__ import annotations

import csv
import copy
import shutil
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

from coordinates import session_mode, TXT_FIELDS, EXPERIMENT_TXT_FIELDS, validate_utc_text
from record_layout import read_result, finalize_experiment, experiment_segment, participant_identity
from processing_hardware import resolve_device, plan_execution


_ACTIVE_LOCK = threading.RLock()
_ACTIVE_RECORDS = set()
_ACTIVE_BATCHES = 0
PROCESSING_PENDING_MARKER = '.processing_pending'


def _record_key(folder):
    return Path(os.path.normcase(os.path.abspath(folder)))


@contextmanager
def _claim_record(folder):
    """Fail without waiting on a simultaneous duplicate or nested record."""
    key = _record_key(folder)
    with _ACTIVE_LOCK:
        if any(key == other or key in other.parents or other in key.parents for other in _ACTIVE_RECORDS):
            raise ValueError('本次记录或其关联目录正在处理，请等待完成后再试')
        _ACTIVE_RECORDS.add(key)
    try:
        yield
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_RECORDS.discard(key)


@contextmanager
def _batch_threads(jobs, cpu_threads=None):
    """Configure only while idle, including the interval before workers claim paths."""
    global _ACTIVE_BATCHES
    plan = plan_execution('cpu', jobs=jobs, cpu_threads=cpu_threads)
    with _ACTIVE_LOCK:
        if cpu_threads is not None and (_ACTIVE_BATCHES or _ACTIVE_RECORDS):
            raise ValueError('已有处理任务正在运行，请完成后再应用新的 CPU 推理线程预算')
        if not _ACTIVE_BATCHES and not _ACTIVE_RECORDS:
            from affnet_tracker import configure_torch_threads
            configure_torch_threads(plan['threads_per_job'])
        _ACTIVE_BATCHES += 1
    try:
        yield
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_BATCHES -= 1


SKIP_DIRECTORIES = {'.git', '.venv', 'venv', '__pycache__', '.cache', '.packager',
                    '.packager_tool', 'models', 'vendor', 'assets', 'backups',
                    'release_installer', 'release_single', 'node_modules', 'processed', 'processing_results'}


def _linked(path):
    try:
        return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0)
                                        & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))
    except OSError:
        return True


def _json(path):
    result = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(result, dict):
        raise ValueError('记录信息格式不正确')
    return result


def _record_folder(folder):
    folder = Path(folder).expanduser()
    if _linked(folder) or not folder.is_dir():
        raise ValueError('记录目录不可用或包含链接')
    folder = folder.resolve()
    # Inference, calibration and report writers all work inside this directory.
    # Reject linked members before any of them can follow a pre-existing target.
    for member in folder.iterdir():
        if _linked(member):
            raise ValueError('记录包含链接，无法安全处理')
    for calibration_name in ('calibration_raw', 'pre_calibration', 'post_calibration'):
        calibration = folder / calibration_name
        if calibration.is_dir():
            for current, directories, files in os.walk(calibration, followlinks=False):
                for name in directories + files:
                    if _linked(Path(current) / name):
                        raise ValueError('校准素材包含链接，无法安全处理')
    return folder


def _sha(path, checkpoint=None):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            if checkpoint is not None:
                checkpoint()
            digest.update(block)
    return digest.hexdigest()


def _local_output(folder, value):
    """A moved recording can use its original output basenames, never other folders."""
    if not isinstance(value, str) or not value:
        raise ValueError('结果文件路径缺失')
    # Handle recorded Windows names even when a directory was moved to another host.
    name = value.replace('\\', '/').rsplit('/', 1)[-1]
    target = folder / name
    if not name or name in ('.', '..') or _linked(target) or not target.is_file():
        raise ValueError('结果文件不存在')
    return target


def completed_result(folder):
    """Validate saved coordinates using the schema and rate in their manifest."""
    try:
        from record_layout import _verify_coordinates
        folder = _record_folder(folder)
        meta = _json(folder / 'session.json')
        if meta.get('processing_output'):
            output = processed_folder(folder, meta)
            if output != folder:
                return completed_result(output)
        result = read_result(folder)
        if not isinstance(result, dict) or result.get('mode') != 'experiment':
            return None
        data = _verify_coordinates(folder, result)
        return result | {'txt_path': str(data), 'participant_txt_path': '',
                         'participant_json_path': str(folder / 'session.json'),
                         'output_dir': str(folder)}
    except (OSError, ValueError, TypeError, KeyError, csv.Error):
        return None


def _processing_root(folder):
    return folder.parent / 'processed' if folder.name == 'record' else folder / 'processing_results'


def processed_folder(folder, meta=None):
    from record_layout import _local

    folder = _record_folder(folder)
    meta = _json(folder / 'session.json') if meta is None else meta
    relative = meta.get('processing_output')
    if not relative:
        return folder
    base = _processing_root(folder)
    if not isinstance(relative, str) or _linked(base):
        raise ValueError('处理结果路径无效')
    target = Path(os.path.normpath(folder / relative.replace('\\', '/')))
    if not target.is_relative_to(base):
        raise ValueError('处理结果路径无效')
    target = _local(base, target.relative_to(base).as_posix())
    if _linked(target):
        raise ValueError('处理结果路径无效')
    return target if (target / 'session.json').is_file() else folder


def load_record(folder):
    folder = _record_folder(folder)
    meta = _json(folder / 'session.json')
    if session_mode(meta) != 'experiment':
        raise ValueError('数据处理版仅处理实验记录')
    person = meta.get('participant') if isinstance(meta.get('participant'), dict) else {}
    identity = participant_identity(person)
    segment = experiment_segment(meta)
    identifier = person.get('participant_id')
    scheme = meta.get('scheme') if isinstance(meta.get('scheme'), dict) else {}
    recorded_model = str(meta.get('acquisition_model_id') or meta.get('model_id') or scheme.get('model_id') or '')
    analysis_folder = processed_folder(folder, meta)
    result = completed_result(analysis_folder)
    from experiment_visuals import visual_products
    visuals = visual_products(analysis_folder, verify_hashes=True) if result else None
    raw = (folder / 'camera.mp4').is_file()
    status = '已完成' if result else '待处理'
    error = ''
    unfinished = meta.get('acquisition_state') == 'calibration_only' or meta.get('actual_duration_s') == 0
    if unfinished:
        status = '未完成采集'
    if result and (result.get('valid_predictions', 0) < 1 or result.get('export_rows', 0) <= result.get('missing_samples', 0)):
        status = '无有效坐标'
        error = '；'.join(str(reason) for reason in (result.get('invalid_reasons') or {})) or '本次预测没有有效坐标'
    if not result or not visuals:
        try:
            prior = meta.get('processing_status') or _json(folder / 'processor_status.json')
            if prior.get('status') == 'failed':
                status, error = '处理失败', str(prior.get('error') or '')
        except (OSError, ValueError):
            pass
    return dict(path=str(folder), name=str(person.get('name') or ''),
                participant_id='' if identifier is None else str(identifier), sex=str(person.get('sex') or ''),
                person_key=identity[1] if identity and identity[0] == 'key' else '',
                person_identity_conflict=identity is None and any(
                    str(person.get(key) or '').strip() for key in ('person_key', 'personKey', 'key')),
                age=person.get('age') if person.get('age') is not None else '',
                created=str(meta.get('created_local') or folder.name),
                scheme_name=str(scheme.get('name') or '实验'),
                model_id=str((result or {}).get('model_id') or recorded_model),
                model_name=str((result or {}).get('model_name') or ''),
                acquisition_model_id=recorded_model,
                status=status, complete=result is not None,
                processable=not unfinished and (raw or result is None or visuals is None),
                duration_s=float(meta.get('actual_duration_s') or meta.get('planned_duration_s') or 0),
                analysis_path=str(analysis_folder),
                has_raw=raw, error=error,
                txt_path=result['txt_path'] if result else '',
                participant_txt_path=result['participant_txt_path'] if result else '',
                participant_json_path=str(analysis_folder / 'session.json'),
                export_rows=result.get('export_rows', 0) if result else 0,
                visuals_complete=visuals is not None,
                distribution_path=visuals['distribution_path'] if visuals else '',
                video_path=visuals['video_path'] if visuals else '',
                poster_path=visuals['poster_path'] if visuals else '', **segment)


def segment_label(record):
    segment = experiment_segment(record)
    return str(segment.get('segment_index', 1))


def scan_sessions(root, *, workspace_root=None, on_progress=None):
    """Discover directory records or records in a reusable ZIP work directory."""
    root = Path(root).expanduser()
    if _linked(root):
        raise ValueError('请选择有效的原始数据文件夹或 ZIP 压缩包')
    from processor_archive import resolve_source
    root = resolve_source(root, workspace_root=workspace_root, on_progress=on_progress)
    if _linked(root) or not root.is_dir():
        raise ValueError('请选择有效的原始数据文件夹或 ZIP 压缩包')
    root = root.resolve()
    if on_progress is not None:
        on_progress(-1, '正在扫描实验记录')
    records = []
    for current, directories, files in os.walk(root, followlinks=False):
        current = Path(current)
        directories[:] = [name for name in directories
                          if name.casefold() not in SKIP_DIRECTORIES and not name.startswith('.')
                          and not _linked(current / name)]
        if 'session.json' not in files or _linked(current / 'session.json'):
            continue
        directories[:] = []
        try:
            records.append(load_record(current))
        except (OSError, ValueError, TypeError):
            continue
    groups = {}
    for row in sorted(records, key=lambda row: (row['created'], row['path']), reverse=True):
        # Keep the latest experiment first and its segments together in acquisition order.
        person = participant_identity(row)
        key = (('experiment', row['experiment_session_id'], person)
               if 'experiment_session_id' in row and person else ('path', row['path']))
        groups.setdefault(key, []).append(row)
    return [row for group in groups.values() for row in sorted(group, key=lambda row: row.get('segment_index', 0))]


def _save_status(folder, status, error=''):
    payload = dict(status=status, error=error, updated=datetime.now().astimezone().isoformat())
    from record_layout import save_processing_status
    try:
        save_processing_status(folder, payload)
    except OSError:
        pass


def process_record(folder, retain_raw_rgb=True, on_progress=None, *, device='cpu', batch_size=None, cpu_threads=None,
                   profile=None, start_s=None, end_s=None, model_id=None, checkpoint=None):
    """Process with the acquisition model or an explicitly selected model."""
    options = dict(profile=profile, start_s=start_s, end_s=end_s, model_id=model_id)
    if checkpoint is not None:
        checkpoint()
        options['checkpoint'] = checkpoint
    folder = _record_folder(folder)
    if cpu_threads is not None:
        plan = plan_execution(device, jobs=1, cpu_threads=cpu_threads)
        with _batch_threads(1, plan['cpu_threads_budget']):
            with _claim_record(folder):
                return _process_record(folder, retain_raw_rgb, on_progress, device=device, batch_size=batch_size,
                                       **options)
    with _claim_record(folder):
        return _process_record(folder, retain_raw_rgb, on_progress, device=device, batch_size=batch_size,
                               **options)


def _copy_processing_inputs(source, target, *, checkpoint=None):
    """Copy immutable raw inputs so inference can never replace acquisition metadata."""
    def copy_input(path, destination):
        if checkpoint is None:
            return shutil.copy2(path, destination)
        with open(path, 'rb') as source_file, open(destination, 'wb') as target_file:
            for block in iter(lambda: source_file.read(1024 * 1024), b''):
                checkpoint()
                target_file.write(block)
        shutil.copystat(path, destination)
        return destination

    names = ['camera.mp4', 'capture.csv', 'annotation.json',
             'calibration_raw', 'pre_calibration', 'post_calibration']
    names.extend(path.name for path in source.glob('stimulus.*') if path.is_file())
    for name in names:
        if checkpoint is not None:
            checkpoint()
        path = source / name
        if not path.exists():
            continue
        if path.is_dir():
            shutil.copytree(path, target / name)
        else:
            copy_input(path, target / name)


def _rollback_processing_attempt(target, base, created_parents):
    """Only remove the result directory allocated for this uncommitted attempt."""
    if (_linked(base) or _linked(target) or target.resolve() != target
            or not target.is_relative_to(base.resolve()) or target == base.resolve()):
        raise ValueError('临时结果路径无效，无法安全清理')
    shutil.rmtree(target)
    for parent in created_parents:
        if parent.resolve() == parent and not _linked(parent) and not any(parent.iterdir()):
            parent.rmdir()


def _remove_staged_inputs(target):
    target = target.resolve()
    for name in ('camera.mp4', 'capture.csv', 'annotation.json',
                 'calibration_raw', 'pre_calibration', 'post_calibration'):
        candidate = target / name
        if not candidate.exists():
            continue
        if _linked(candidate) or not candidate.resolve().is_relative_to(target):
            raise ValueError('处理临时素材路径无效')
        if candidate.is_dir():
            shutil.rmtree(candidate)
        else:
            candidate.unlink()


def _select_processing_model(folder, metadata, original, model_id):
    from deferred_calibration import PROTOCOL
    from record_layout import _local

    recorded_calibration = original.get('calibration') or {}
    count = recorded_calibration.get('target_count')
    if count is None:
        count = original['config'].get('calibration_points',
                                      5 if recorded_calibration.get('affine') is not None else 0)
    if count:
        material = original.get('pre_calibration_material') or recorded_calibration
        if (material.get('protocol') != PROTOCOL or not _local(folder, 'calibration_raw/frames.zip').is_file()
                or count not in (5, 9)):
            raise ValueError('切换模型需要本段起始校准的原始帧，请选择保留了校准素材的记录')
        metadata['pre_calibration_material'] = copy.deepcopy(material)
        metadata['calibration'] = dict(protocol=PROTOCOL, status='pending', target_count=count,
                                       affine=None, head_adapted=False)
    else:
        metadata['calibration'] = dict(target_count=0)
    metadata['acquisition_model_id'] = original['model_id']
    recorded_hash = recorded_calibration.get('model_sha256') or original.get('model_sha256')
    if recorded_hash:
        metadata['acquisition_model_sha256'] = recorded_hash
    metadata['model_id'] = model_id
    metadata.pop('model_sha256', None)


def _process_record(folder, retain_raw_rgb, on_progress, *, device, batch_size,
                    profile=None, start_s=None, end_s=None, model_id=None, checkpoint=None):
    from model_runtime import experiment_models, is_supported_model, model_family, model_identity
    from processing_profiles import calibration_geometry_changed, default_profile, validate_profile, recorded_config
    from record_layout import _atomic_json, _local
    row = load_record(folder)
    notify = on_progress or (lambda percent, message: None)

    def emit(percent, message):
        if checkpoint is not None:
            checkpoint()
        notify(percent, message)

    if model_id is not None and not is_supported_model(model_id):
        raise ValueError('所选实验模型尚未安装')
    if (row['complete'] and (model_id is None or row['model_id'] == model_id)
            and profile is None and start_s is None and end_s is None):
        analysis = Path(row['analysis_path'])
        from experiment_additional import ensure_experiment_analysis
        from experiment_visuals import ensure_session_visuals
        products = ensure_session_visuals(analysis, on_progress=lambda percent, text: notify(round(percent * .8), text))
        result = completed_result(analysis)
        finalize_experiment(analysis, result | products)
        ensure_experiment_analysis(analysis, result,
                                   on_progress=lambda percent, text: notify(80 + round(percent * .2), text))
        return load_record(folder)
    if not row['has_raw']:
        raise ValueError('原始 RGB 已移除，当前记录只能查看已保存结果')
    if not row['processable']:
        raise ValueError('本次记录未完成正式采集')
    original = _json(folder / 'session.json')
    model_changed = model_id is not None and model_id != original.get('model_id')
    duration = row['duration_s']
    start = 0. if start_s is None else float(start_s)
    end = duration if end_s is None else min(float(end_s), duration)
    if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end:
        raise ValueError('分析时段超出本次记录，请调整起止时间')
    profile = validate_profile(profile or default_profile())
    meta = copy.deepcopy(original)
    if model_changed:
        _select_processing_model(folder, meta, original, model_id)
    actual_model = meta.get('model_id')
    if not is_supported_model(actual_model):
        raise ValueError('采集记录使用的模型尚未安装，请选择处理模型')
    meta['model_name'] = dict(experiment_models())[actual_model]
    meta['model_family'] = model_family(actual_model)
    identity = model_identity(actual_model)
    meta.pop('model_identity', None)
    if identity is not None:
        meta['model_identity'] = identity
    base = _processing_root(folder)
    if os.path.lexists(base) and _linked(base):
        raise ValueError('处理目录不能为链接')
    model_dir = _local(base, actual_model)
    if model_dir.exists() and not model_dir.is_dir():
        raise ValueError('模型结果路径不是目录')
    reuse_empty = checkpoint is None and model_dir.is_dir() and not any(model_dir.iterdir())
    target = model_dir if not model_dir.exists() or reuse_empty else _local(
        model_dir, 'analysis_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    created_parents = [path for path in (model_dir, base) if path != target and not path.exists()]
    if not target.exists():
        target.mkdir(parents=True, exist_ok=False)
    committed = False
    try:
        if checkpoint is not None:
            (target / PROCESSING_PENDING_MARKER).touch(exist_ok=False)
        emit(0, '正在准备处理数据')
        source_video_digest = _sha(folder / 'camera.mp4', checkpoint)
        _copy_processing_inputs(folder, target, checkpoint=checkpoint)
        if _sha(target / 'camera.mp4', checkpoint) != source_video_digest:
            raise ValueError('原始视频复制校验未通过')
        for key in ('result', 'visualization', 'inference', 'processing_status', 'processing_output', 'files',
                    'additional_analysis', 'calibration_drift'):
            meta.pop(key, None)
        meta['acquisition_config'] = copy.deepcopy(original.get('acquisition_config') or original['config'])
        meta['processing_profile'] = profile
        meta['processing_range'] = dict(start_s=start, end_s=end)
        meta['source_record'] = os.path.relpath(folder, target)
        meta['processing_output_layout'] = 'plots_v1'
        configured = recorded_config(meta['config'], profile)
        geometry_changed = calibration_geometry_changed(meta['config'], configured)
        calibration = meta.get('calibration') or {}
        if geometry_changed and not model_changed and calibration.get('target_count', meta['config'].get('calibration_points', 0)):
            if calibration.get('protocol') != 'deferred_rgb_v1' or not (target / 'calibration_raw/frames.zip').is_file():
                raise ValueError('修改屏幕或相机参数需要原始校准帧，请保留校准素材后再处理')
            calibration['status'] = 'pending'
            meta['calibration'] = calibration
        meta['config'] = configured
        meta['sampling_schema_version'] = 2
        _atomic_json(target / 'session.json', meta)
        from offline import infer_session
        from reporting import report
        from experiment_additional import ensure_experiment_analysis
        inference_options = {}
        if model_changed:
            inference_options['material_metadata'] = original
        selected_device = resolve_device(device)
        if selected_device != 'cpu':
            inference_options['device'] = selected_device
        if batch_size is not None:
            inference_options['batch_size'] = batch_size
        control_options = {'checkpoint': checkpoint} if checkpoint is not None else {}
        infer_session(target, progress=None, **inference_options,
                      on_progress=lambda percent, message: emit(round(percent * .77), message), **control_options)
        report(target, start_s=start, end_s=end, output_dir=target, make_video=True,
               retain_raw_rgb=False, compact_experiment=True,
               on_progress=lambda percent, message: emit(77 + round(percent * .17), message), **control_options)
        result = completed_result(target)
        if not result:
            raise ValueError('数据 TXT 与人员信息校验未通过')
        ensure_experiment_analysis(target, result,
                                   on_progress=lambda percent, text: emit(94 + round(percent * .05), text),
                                   **control_options)
        if checkpoint is not None:
            checkpoint()
        _remove_staged_inputs(target)
        updated = _json(folder / 'session.json')
        updated['processing_output'] = os.path.relpath(target, folder)
        if checkpoint is not None:
            checkpoint()
        _atomic_json(folder / 'session.json', updated)
        committed = True
        if checkpoint is not None:
            try:
                (target / PROCESSING_PENDING_MARKER).unlink(missing_ok=True)
            except OSError:
                # The acquisition pointer already publishes a complete result.
                pass
        # Publish the result mapping before honoring explicit full-session RGB removal.
        if not retain_raw_rgb and result.get('valid_predictions', 0) > 0 and result.get('is_full_session') is True:
            source_video = folder / 'camera.mp4'
            if source_video.is_file():
                if _sha(source_video) != source_video_digest:
                    raise ValueError('原始视频发生变更，已保留')
                source_video.unlink()
        _save_status(folder, 'complete')
        notify(100, '处理完成')
        return load_record(folder)
    except InterruptedError as error:
        if checkpoint is not None and not committed:
            _rollback_processing_attempt(target, base, created_parents)
        else:
            _save_status(folder, 'failed', str(error))
        raise
    except Exception as error:
        _save_status(folder, 'failed', str(error))
        raise


def process_batch(folders, retain_raw_rgb=True, *, on_progress=None, on_record=None, should_stop=None,
                  device='cpu', jobs=1, batch_size=None, cpu_threads=None,
                  profile=None, start_s=None, end_s=None, model_id=None, checkpoint=None):
    """Process independent records, with an optional pause/cancel checkpoint."""
    if isinstance(jobs, bool) or not isinstance(jobs, int) or not 1 <= jobs <= 8:
        raise ValueError('同时处理数量必须为 1 至 8 的整数')
    selected_device = resolve_device(device)
    # Normalize lexical aliases but keep original paths until the linked-folder
    # checks inside process_record. Never resolve away a selected symbolic link.
    unique = {}
    for folder in folders:
        unique.setdefault(_record_key(folder), str(Path(folder).absolute()))
    folders = list(unique.values())
    keys = list(unique)
    if any(first in second.parents or second in first.parents
           for index, first in enumerate(keys) for second in keys[index + 1:]):
        raise ValueError('请勿同时选择一条记录及其内部子目录')
    if not folders:
        return []
    jobs = 1 if selected_device.startswith('cuda:') else min(jobs, len(folders))
    if selected_device.startswith('cuda:'):
        if cpu_threads is not None and (isinstance(cpu_threads, bool) or not isinstance(cpu_threads, int) or cpu_threads < 1):
            raise ValueError('CPU 推理线程预算必须为正整数')
        cpu_threads = min(4, os.cpu_count() or 1)
    plan = plan_execution('cpu', jobs=jobs, cpu_threads=cpu_threads)
    jobs = plan['jobs']
    with _batch_threads(jobs, cpu_threads):
        return _run_batch(folders, retain_raw_rgb, on_progress=on_progress, on_record=on_record,
                          should_stop=should_stop, checkpoint=checkpoint, selected_device=selected_device, jobs=jobs,
                          batch_size=batch_size, profile=profile, start_s=start_s, end_s=end_s, model_id=model_id)


def _run_batch(folders, retain_raw_rgb, *, on_progress, on_record, should_stop,
               selected_device, jobs, batch_size, profile=None, start_s=None, end_s=None, model_id=None,
               checkpoint=None):
    completed = {}
    percentages = [0.] * len(folders)
    progress_lock = threading.RLock()
    interrupted = threading.Event()
    last_percent = 0

    def progress(index, percent, message):
        nonlocal last_percent
        with progress_lock:
            percentages[index] = max(percentages[index], min(100., max(0., float(percent))))
            overall = max(last_percent, round(sum(percentages) / len(folders)))
            last_percent = overall
            if on_progress:
                on_progress(overall, f'{index + 1} / {len(folders)}  {message}')

    options = {}
    for key, value in (('profile', profile), ('start_s', start_s), ('end_s', end_s), ('model_id', model_id)):
        if value is not None:
            options[key] = value
    if selected_device != 'cpu':
        options['device'] = selected_device
    if batch_size is not None:
        options['batch_size'] = batch_size
    if checkpoint is not None:
        options['checkpoint'] = checkpoint

    def failure(folder, error):
        try:
            row = load_record(folder)
        except Exception:
            row = dict(path=folder, complete=False, txt_path='', participant_txt_path='')
        row.update(status='处理失败', error=str(error))
        return row

    def run(index):
        folder = folders[index]
        try:
            row = process_record(folder, retain_raw_rgb=retain_raw_rgb,
                                 on_progress=lambda percent, message: progress(index, percent, message), **options)
        except InterruptedError as error:
            if checkpoint is not None:
                interrupted.set()
                return None
            row = failure(folder, error)
        except Exception as error:
            row = failure(folder, error)
        progress(index, 100, row.get('status', '处理结束'))
        return row

    def finished(index, row):
        if row is None:
            return
        completed[index] = row
        if on_record:
            on_record(row)

    def stopping():
        return interrupted.is_set() or (should_stop is not None and should_stop())

    if jobs == 1:
        for index in range(len(folders)):
            if stopping():
                break
            finished(index, run(index))
    else:
        with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix='eye-record') as executor:
            running = {}
            next_index = 0
            while running or next_index < len(folders):
                while len(running) < jobs and next_index < len(folders):
                    if stopping():
                        break
                    future = executor.submit(run, next_index)
                    running[future] = next_index
                    next_index += 1
                if not running:
                    break
                done, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in sorted(done, key=lambda item: running[item]):
                    index = running.pop(future)
                    finished(index, future.result())
    return [completed[index] for index in sorted(completed)]


MAPPING_COLUMNS = [('name', '姓名'), ('participant_id', '编号'), ('sex', '性别'), ('age', '年龄'),
                   ('created', '实验时间'), ('scheme_name', '实验方案'), ('model_id', '模型'),
                   ('status', '处理状态'), ('txt_path', '数据TXT'), ('participant_json_path', '人员信息JSON'),
                   ('path', '记录文件夹'), ('experiment_session_id', '实验编号'),
                   ('segment_index', '段号'), ('segment_count', '总段数')]


def export_mapping(records, destination):
    destination = Path(destination).resolve()
    descriptor, temporary = tempfile.mkstemp(prefix='.participant_mapping_', suffix='.csv', dir=destination.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8-sig', newline='') as file:
            writer = csv.writer(file)
            writer.writerow([title for _, title in MAPPING_COLUMNS])
            for record in records:
                writer.writerow([record.get(key, '') for key, _ in MAPPING_COLUMNS])
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return destination
