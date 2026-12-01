"""Camera acquisition and calibration for the PyQt6 UI.

Formal recordings contain frames, native camera timestamps and host clocks. The
inference thread is gated by ``phase == 'calibration'`` in both its producer and
consumer paths.  Zero-point plans never instantiate the FAZE/MediaPipe tracker.
"""
from __future__ import annotations

from bisect import bisect_right
import copy
import math
import hashlib
import json
import queue
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

import cv2
from PyQt6.QtCore import QThread, pyqtSignal
from app_paths import APP_EDITION, RESOURCE_ROOT
from capture_recording import RecordingWriter

ROOT = RESOURCE_ROOT
# Lazy dependency and injectable seam for synthetic camera tests.  Importing this
# acquisition module does not import torch or initialize MediaPipe.
Tracker = None


def open_working_camera(cfg, *, cancelled=None):
    """Select a backend only after it returns an actual image."""
    if cfg.get('camera_backend') == 'qt':
        from native_camera import NativeCamera
        camera = NativeCamera(cfg)
        try:
            return camera, camera.wait_for_first_frame(cancelled=cancelled)
        except Exception:
            camera.release()
            raise
    index = int(cfg.get('camera_index', 0))
    backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF] if sys.platform == 'win32' else [cv2.CAP_ANY]
    failures = []
    for backend in backends:
        if cancelled is not None and cancelled():
            raise RuntimeError('已取消打开摄像头')
        camera = cv2.VideoCapture(index, backend)
        working = False
        try:
            if not camera.isOpened():
                failures.append('无法打开')
                continue
            camera.set(cv2.CAP_PROP_FRAME_WIDTH, int(cfg.get('camera_width', 1280)))
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT, int(cfg.get('camera_height', 720)))
            camera.set(cv2.CAP_PROP_FPS, float(cfg.get('camera_fps', 30)))
            for _ in range(10):
                if cancelled is not None and cancelled():
                    break
                ok, frame = camera.read()
                if ok and frame is not None and getattr(frame, 'size', 0) and len(frame.shape) == 3:
                    working = True
                    return camera, frame
                time.sleep(.05)
            failures.append('已打开但无法读取画面')
        except Exception as error:
            failures.append(str(error))
        finally:
            if not working:
                camera.release()
    raise RuntimeError('摄像头无法读取画面（' + '；'.join(failures) + '）。请检查相机编号、Windows桌面应用相机权限及其他程序占用。')

GAZE_FIELDS = [
    'capture_id', 'timestamp_unix_ns', 'timestamp_utc', 'monotonic_ns', 'elapsed_s',
    'valid', 'reason', 'target_id', 'label_valid', 'x_physical', 'y_physical',
    'x_logical', 'y_logical', 'origin_x_physical', 'origin_y_physical',
    'origin_x_logical', 'origin_y_logical', 'dx_physical', 'dy_physical',
    'abs_dx_physical', 'abs_dy_physical', 'dx_logical', 'dy_logical',
    'distance_mm_est', 'pose_reprojection_px', 'dpr', 'latency_ms',
]
CAPTURE_FIELDS = [
    'capture_id', 'timestamp_unix_ns', 'monotonic_ns', 'elapsed_s', 'video_index',
    'target_id', 'origin_x_physical', 'origin_y_physical', 'label_valid',
    'camera_timestamp', 'camera_timestamp_source', 'camera_timestamp_end', 'camera_timestamp_unit',
]

# Unversioned snapshots and recording metadata retain their historical gates.
CALIBRATION_DWELL_S=3.0
CALIBRATION_WINDOW_START_S=1.0
CALIBRATION_WINDOW_END_S=2.5
TRANSITION_EXCLUSION_S=.5
DEFAULT_CALIBRATION_DWELL_S=2.0
DEFAULT_CALIBRATION_EXCLUDE_START_MS=500.0
DEFAULT_CALIBRATION_EXCLUDE_END_MS=0.0
CALIBRATION_FRAME_INTERVAL_NS=50_000_000
CALIBRATION_MINIMUM_FRAMES = 5  # Raw material minimum in deferred_calibration.save_material.
CALIBRATION_CAMERA_STALL_S = 3.
CALIBRATION_CAMERA_REOPEN_S = 15.
CALIBRATION_RECOVERY_PHASES = ('calibration_retry', 'calibration_recovering', 'calibration_ready')
CALIBRATION_ACTIVE_PHASES = ('calibration_waiting', 'calibration', 'fitting', *CALIBRATION_RECOVERY_PHASES)


def calibration_timing(cfg):
    """Resolve one point's dwell and half-open capture window in seconds."""
    values=[]
    for key, default in [('calibration_dwell_s',DEFAULT_CALIBRATION_DWELL_S),
                         ('calibration_exclude_start_ms',DEFAULT_CALIBRATION_EXCLUDE_START_MS),
                         ('calibration_exclude_end_ms',DEFAULT_CALIBRATION_EXCLUDE_END_MS)]:
        value=cfg.get(key,default)
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
            raise ValueError('校准计时参数必须为有限数值')
        values.append(float(value))
    dwell,start_ms,end_ms=values
    start,end=start_ms/1000.,dwell-end_ms/1000.
    if dwell<=0 or start_ms<0 or end_ms<0 or start>=end:
        raise ValueError('校准点时长必须大于前后不计入时间之和')
    return dwell,start,end


def recording_target_state(meta, cfg, elapsed):
    """Resolve the reference and settling gate from the capture clock.

    Protocol-3 test dwell times include the settling interval. The first point
    settles too. Missing mode means the old external-target recording interface,
    whose unchanged behaviour is retained for historical integrations.
    """
    mode=meta.get('mode',meta.get('scheme',{}).get('mode'))
    if mode not in ('experiment','test'):
        return None
    elapsed=float(elapsed)
    points=meta.get('points',meta.get('scheme',{}).get('points',[]))
    if mode=='experiment':
        point=meta.get('origin',meta.get('scheme',{}).get('origin',dict(x=.5,y=.5)))
        duration=float(meta.get('planned_duration_s',float(meta.get('scheme',{}).get('duration_minutes',8))*60))
        return dict(target_id=0,target=[float(point['x'])*float(cfg['physical_width']),float(point['y'])*float(cfg['physical_height'])],
                    target_since_s=0.,point_elapsed_s=elapsed,eligible=0<=elapsed<duration,
                    exclusion_reason='' if 0<=elapsed<duration else 'outside_protocol')
    if not points:
        raise ValueError('测试模式至少需要一个测试点')
    start=0.
    settling=float(meta.get('transition_exclusion_s',meta.get('scheme',{}).get('transition_exclusion_s',TRANSITION_EXCLUSION_S)))
    if not math.isfinite(settling) or settling<0:
        raise ValueError('注视稳定等待时间必须为非负有限数值')
    for index,point in enumerate(points):
        duration=float(point['seconds'])
        if not math.isfinite(duration) or duration<=settling:
            raise ValueError('每个测试点的时间必须大于切点稳定时间')
        end=start+duration
        if 0<=elapsed<end:
            age=elapsed-start
            eligible=age+1e-12>=settling
            return dict(target_id=index,target=[float(point['x'])*float(cfg['physical_width']),float(point['y'])*float(cfg['physical_height'])],
                        target_since_s=start,point_elapsed_s=age,eligible=eligible,
                        exclusion_reason='' if eligible else 'transition')
        start=end
    return dict(target_id=-1,target=None,target_since_s=start,point_elapsed_s=elapsed-start,
                eligible=False,exclusion_reason='outside_protocol')


def direction_recording_target_state(meta, cfg, snapshot, now):
    """Use UI-set targets while a direction task waits for input or counts down."""
    points=meta.get('points',meta.get('scheme',{}).get('points',[]))
    settling=float(meta.get('transition_exclusion_s',meta.get('scheme',{}).get('transition_exclusion_s',TRANSITION_EXCLUSION_S)))
    if not math.isfinite(settling) or settling<0:
        raise ValueError('注视稳定等待时间必须为非负有限数值')
    index=snapshot.get('target_id',-1)
    target=snapshot.get('target')
    target_since=float(snapshot.get('target_since',now))
    age=max(0.,float(now)-target_since)
    if not isinstance(index,int) or isinstance(index,bool) or not 0<=index<len(points) or target is None:
        return dict(target_id=-1,target=None,target_since_s=target_since-snapshot['record']['start'],
                    point_elapsed_s=age,eligible=False,exclusion_reason='outside_protocol')
    duration=float(points[index]['seconds'])
    if not math.isfinite(duration) or duration<=settling:
        raise ValueError('每个测试点的时间必须大于切点稳定时间')
    eligible=age+1e-12>=settling and age<duration
    reason='transition' if age+1e-12<settling else ('outside_protocol' if age>=duration else '')
    return dict(target_id=index,target=target,target_since_s=target_since-snapshot['record']['start'],
                point_elapsed_s=age,eligible=eligible,exclusion_reason=reason)


def calibration_sample_eligible(capture_ns,snapshot,current_target_id):
    """Eligibility follows acquisition time and the same target, never inference finish time."""
    age=capture_ns/1e9-snapshot['target_since']-snapshot.get('target_pause_s', 0.)
    if snapshot['target_id']!=current_target_id:
        return False
    if 'calibration_window_s' in snapshot:
        start,end=snapshot['calibration_window_s']
        return start<=age<end
    # Existing integrations can still pass the old, unversioned snapshot shape.
    return CALIBRATION_WINDOW_START_S<=age<=CALIBRATION_WINDOW_END_S


def _save_json(path, value):
    path = Path(path)
    temp = path.with_name(path.name + '.partial')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')
    temp.replace(path)


def _raw_model_identity(model_id):
    path = ROOT / 'capture_model_identity.json'
    identity = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(identity, dict) or identity.get('model_id') != model_id:
        raise ValueError('采集程序的模型标识与实验方案不一致')
    for key in ('model_sha256', 'runtime_sha256'):
        digest = identity.get(key)
        if not isinstance(digest, str) or len(digest) != 64 or any(ch not in '0123456789abcdef' for ch in digest):
            raise ValueError('采集程序的模型校验信息无效')
    return identity


def _model_digest(model_id):
    if APP_EDITION == 'capture_raw':
        return _raw_model_identity(model_id)['model_sha256']
    model_root = ROOT / 'models'
    model_path = (model_root / str(model_id) / 'backbone.pt').resolve()
    if not model_path.is_relative_to(model_root.resolve()):
        raise ValueError('无效的模型位置')
    digest = hashlib.sha256()
    with model_path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _runtime_digest(model_id):
    if APP_EDITION == 'capture_raw':
        return _raw_model_identity(model_id)['runtime_sha256']
    from deferred_calibration import digest_file
    root = (ROOT / 'models').resolve()
    path = (root / str(model_id) / 'model_cpu.ts').resolve()
    if not path.is_relative_to(root):
        raise ValueError('无效的模型位置')
    return digest_file(path) if path.is_file() else None


class CameraReadError(RuntimeError):
    pass


class Worker(QThread):
    preview = pyqtSignal(object)
    status = pyqtSignal(str)
    calibrated = pyqtSignal(object)
    failed = pyqtSignal(str)
    sample = pyqtSignal(object)  # Retained for existing integrations.
    ready = pyqtSignal()
    calibration_progress = pyqtSignal(int, str)
    calibration_retry_required = pyqtSignal(object)
    calibration_recovery_finished = pyqtSignal(object)
    record_prepared = pyqtSignal(object)

    def __init__(self, model_id, cfg):
        super().__init__()
        self.model_id = model_id
        self.cfg = dict(cfg)
        self.calibration_points = int(cfg.get('calibration_points', 9))
        if self.calibration_points not in (0, 5, 9):
            raise ValueError('校准点数只能为0、5或9')
        self.calibration_dwell_s,self.calibration_window_start_s,self.calibration_window_end_s=calibration_timing(cfg)
        self.running = True
        self.phase = 'preview'
        self.tracker = None
        self.model_hash = None
        self.runtime_hash = None
        self.defer_calibration = APP_EDITION == 'capture_raw' or cfg.get('defer_calibration', False) is True
        self.calibration_folder = None
        self.calibration_metadata = None
        self.post_calibration_folder = None
        self.pre_calibration_material = None
        self.post_calibration_material = None
        self.calibration_targets = {}
        self.calibration_saved = False
        self.calibration_stop_reason = 'worker_stopped'
        self.deferred_summary = None
        self.calibration_frame_bytes = 0
        self.camera_environment = {}
        self.camera = None
        self.capture_thread = None
        self.is_camera_ready = False
        self._camera_error = None
        self._camera_frame_progress = 0
        self._last_camera_frame_ns = -1
        self._camera_reopen_requested = threading.Event()
        self.total_capture = 0
        self.target = None
        self.target_id = -1
        self.target_since = 0.0
        self.target_label_eligible = True
        self.cal_samples = []
        self.calibration_frames=[]
        self._last_calibration_capture={}
        self.record = None
        self.last_record_folder = None
        self._formal_record_started = False
        self.q = queue.Queue(maxsize=2)
        self.lock = threading.RLock()
        self.inference_lock = threading.Lock()
        self._fit_event = threading.Event()
        self._calibration_recovery_requested = threading.Event()
        self._calibration_generation = 0
        self._paused_at_ns = None
        self._accept_from_ns = 0
        self._target_paused_ns = 0
        self._prepared_record = None
        self._prepare_thread = None
        self._last_native_camera_timestamp = None
        self._duplicate_camera_frames = 0

    @property
    def fit_requested(self):
        return self._fit_event.is_set()

    @fit_requested.setter
    def fit_requested(self, value):
        if value:
            self.request_calibration_fit()
        else:
            self._fit_event.clear()

    def set_target(self, target_id, xy, *, timestamp=None, label_eligible=True):
        with self.lock:
            self.target_id = int(target_id)
            self.target = list(xy) if xy is not None else None
            self.target_since = time.perf_counter() if timestamp is None else timestamp
            self._target_paused_ns = 0
            self.target_label_eligible = label_eligible
            if self.record is not None and self.record['meta'].get('test_protocol'):
                self.record['test_targets'].append(
                    (self.target_since, self.target_id, self.target, self.target_label_eligible))
            if self.calibration_folder is not None and self.phase == 'calibration' and xy is not None:
                self.calibration_targets[self.target_id] = dict(target_id=self.target_id,
                    target=list(xy), started_monotonic_s=self.target_since)

    def prepare_calibration_storage(self, folder, metadata):
        from record_layout import _folder

        folder = Path(folder) if self.defer_calibration else _folder(folder)
        with self.lock:
            if (self.phase in ('calibration', 'fitting', 'recording', *CALIBRATION_RECOVERY_PHASES)
                    or self.post_calibration_folder is not None):
                raise RuntimeError('当前采集已开始，不能更换校准存储位置')
            self.calibration_folder = folder
            self.calibration_metadata = copy.deepcopy(metadata)
            self.pre_calibration_material = None
            self.calibration_saved = False
            self._formal_record_started = False
            self.last_record_folder = folder

    def _prepare_raw_calibration(self, folder, metadata, role):
        from record_layout import _local

        self.calibration_folder = _local(folder, f'{role}_calibration')
        self.calibration_metadata = copy.deepcopy({
            key: metadata.get(key) for key in ('model_id', 'config', 'participant',
                                              'experiment_session_id', 'segment_index', 'segment_count')
        })
        self.calibration_metadata.update(mode='calibration', calibration_id=uuid.uuid4().hex,
                                         calibration_role=role, segment_folder=folder.name)

    def prepare_post_calibration_storage(self, folder):
        """Keep a segment's final calibration separate from its fitted input."""
        from record_layout import _folder, _json, _local

        folder = _folder(folder)
        with self.lock:
            if (self.phase not in ('preview', 'calibration_waiting') or self.record is not None
                    or self.post_calibration_folder is not None):
                raise RuntimeError('请在本段录制保存后开始末次校准')
            metadata = _json(_local(folder, 'session.json'))
            if metadata.get('acquisition_state') != 'recorded':
                raise ValueError('本段正式录制尚未保存')
            self._prepare_raw_calibration(folder, metadata, 'post')
            # A stop during countdown precedes the reset in begin_calibration().
            self.calibration_targets = {}
            self.calibration_frames = []
            self.calibration_frame_bytes = 0
            self.calibration_saved = False
            self.post_calibration_material = None
            self.post_calibration_folder = folder

    def _commit_post_calibration(self, result, stop_reason=None):
        from record_layout import _merge

        summary = (self.post_calibration_material or {}) | result
        if stop_reason:
            summary['stop_reason'] = stop_reason
        _merge(self.post_calibration_folder, {'post_calibration': summary})
        self.post_calibration_folder = None
        self.post_calibration_material = None
        self.calibration_folder = None
        self.calibration_metadata = None

    def _persist_calibration(self, completed, stop_reason=None):
        from deferred_calibration import save_material
        from record_layout import _merge
        if self.calibration_folder is None or self.calibration_metadata is None:
            raise RuntimeError('尚未设置原始校准素材的保存位置')
        with self.lock:
            clips = [(encoded, mono, snapshot | {
                'target_since': snapshot['target_since'] + snapshot.get('target_pause_s', 0.),
            }) for encoded, mono, snapshot in self.calibration_frames]
            targets = [self.calibration_targets[index] for index in sorted(self.calibration_targets)]
            self.calibration_metadata.setdefault('acquisition_environment', {}).setdefault('camera', {}).update(self.camera_environment)
        immediate_pre = not self.defer_calibration and self.post_calibration_folder is None
        result = save_material(self.calibration_folder, self.calibration_metadata, clips, targets,
                               model_hash=self.model_hash, runtime_hash=self.runtime_hash,
                               completed=completed, stop_reason=stop_reason,
                               summary_key='pre_calibration_material' if immediate_pre else 'calibration',
                               update_session_state=not immediate_pre)
        if self.post_calibration_folder is not None:
            self.post_calibration_material = result | {'material_folder': self.calibration_folder.name}
            if self.defer_calibration:
                self._commit_post_calibration(result, stop_reason)
            else:
                _merge(self.post_calibration_folder, {'post_calibration': self.post_calibration_material})
        elif self.defer_calibration:
            self.deferred_summary = result
        else:
            self.pre_calibration_material = result
        self.calibration_saved = True
        self.calibration_frames = []
        self.calibration_frame_bytes = 0
        return result

    def expect_calibration(self):
        with self.lock:
            if self.running and self.calibration_points and self.phase == 'preview':
                self.phase = 'calibration_waiting'

    def begin_calibration(self):
        with self.inference_lock, self.lock:
            if not self.calibration_points or (self.tracker is None and not self.defer_calibration):
                raise ValueError('0点方案不运行个人校准，请直接开始采集')
            if self.defer_calibration and self.calibration_folder is None:
                raise RuntimeError('原始校准素材保存位置尚未准备好')
            if self.record is not None:
                raise RuntimeError('录制期间不能开始校准')
            if self.phase in ('calibration_retry', 'calibration_recovering'):
                raise RuntimeError('请先完成摄像头自检')
            self._fit_event.clear()
            self._calibration_generation += 1
            self.cal_samples = []
            self.calibration_frames=[]
            self._last_calibration_capture={}
            self.calibration_frame_bytes = 0
            self.calibration_targets = {}
            self.calibration_saved = False
            self.deferred_summary = None
            if self.tracker is not None:
                self.tracker.head = None
                self.tracker.affine = None
            self.phase = 'calibration'
            self._accept_from_ns = time.perf_counter_ns()
            self._drain_queue()
            return self._calibration_generation

    def pause_acquisition(self):
        """Latch the camera gate before showing modal UI."""
        with self.lock:
            if self._paused_at_ns is None:
                self._paused_at_ns = time.perf_counter_ns()
            return self._paused_at_ns / 1e9

    def resume_acquisition(self):
        with self.lock:
            resumed_ns = time.perf_counter_ns()
            if self._paused_at_ns is not None:
                paused_ns = resumed_ns - self._paused_at_ns
                self._target_paused_ns += paused_ns
                if self.record is not None:
                    self.record['paused_ns'] += paused_ns
                self._accept_from_ns = resumed_ns
                self._paused_at_ns = None
            return resumed_ns / 1e9

    def _can_collect(self, capture_ns):
        return self._paused_at_ns is None and capture_ns >= self._accept_from_ns

    def request_calibration_fit(self):
        with self.lock:
            if self.phase == 'calibration_retry':
                return  # A camera failure can end the attempt before the UI closes its last target.
            if (self.tracker is None and not self.defer_calibration) or self.phase != 'calibration':
                raise RuntimeError('当前没有可拟合的校准流程')
            self._fit_event.set()

    def request_calibration_recovery(self):
        with self.lock:
            if not self.running or self.phase != 'calibration_retry':
                raise RuntimeError('当前没有待自检的校准流程')
            self.phase = 'calibration_recovering'
            self._calibration_recovery_requested.set()

    def _calibration_counts(self):
        counts = dict.fromkeys(range(self.calibration_points), 0)
        for _, _, snapshot in self.calibration_frames:
            if snapshot['target_id'] in counts:
                counts[snapshot['target_id']] += 1
        return counts

    def _reject_calibration(self, message):
        with self.lock:
            if not self.running:
                return
            self.phase = 'calibration_retry'
            self._fit_event.clear()
            counts = self._calibration_counts()
            detail = dict(message=message, counts=counts, minimum_frames=CALIBRATION_MINIMUM_FRAMES,
                          camera_ready=self.is_camera_ready, frames_received=sum(counts.values()),
                          camera_error=self._camera_error, generation=self._calibration_generation)
        self.calibration_retry_required.emit(detail)

    def _wait_for_camera_frames(self, after, timeout):
        deadline = time.monotonic() + timeout
        while self.running and time.monotonic() < deadline:
            with self.lock:
                if self.is_camera_ready and self._camera_frame_progress - after >= 3:
                    return True
            self.msleep(25)
        return False

    def _check_calibration_camera(self):
        with self.lock:
            after = self._camera_frame_progress
            connected = self.is_camera_ready
        ready = connected and self._wait_for_camera_frames(after, CALIBRATION_CAMERA_STALL_S)
        if self.running and not ready:
            with self.lock:
                after = self._camera_frame_progress
                self._camera_reopen_requested.set()
            ready = self._wait_for_camera_frames(after, CALIBRATION_CAMERA_REOPEN_S)
        with self.lock:
            if not self.running:
                return
            self.phase = 'calibration_ready' if ready else 'calibration_retry'
            message = ('摄像头自检通过，已收到连续新画面' if ready else self._camera_error
                       or '摄像头自检未收到连续新画面，请检查相机后重试')
            result = dict(camera_ready=ready, message=message, generation=self._calibration_generation)
        self.calibration_recovery_finished.emit(result)

    def prepare_record(self, folder, meta):
        """Prepare the video encoder away from the trigger and camera threads."""
        folder = Path(folder).resolve()
        with self.lock:
            if self.record is not None:
                raise RuntimeError('已有录制正在进行')
            prepared = self._prepared_record
            if prepared is not None:
                if prepared['folder'] != folder:
                    raise RuntimeError('已有其他录制文件正在准备')
                return
            if not self.running or not self.is_camera_ready:
                raise RuntimeError('摄像头尚未就绪')
            shape = (self.camera_environment.get('actual_height'), self.camera_environment.get('actual_width'))
            if not all(isinstance(value, int) and value > 0 for value in shape):
                raise RuntimeError('摄像头尚未收到有效画面')
            prepared = dict(folder=folder, writer=None, ready=False, error='', cancelled=False)
            self._prepared_record = prepared

        def prepare():
            writer = None
            try:
                writer = RecordingWriter(folder, shape, self.cfg.get('camera_fps', 30), CAPTURE_FIELDS, GAZE_FIELDS)
                writer.wait_ready()
                _save_json(folder / 'session.json', copy.deepcopy(meta))
                with self.lock:
                    prepared['writer'] = writer
                    if not self.running or prepared['cancelled']:
                        prepared['cancelled'] = True
                    else:
                        prepared['ready'] = True
                if prepared['cancelled']:
                    writer.finish()
                    return
                self.record_prepared.emit(dict(folder=str(folder), ready=True, error=''))
            except Exception as error:
                if writer is not None:
                    try:
                        writer.finish()
                    except Exception:
                        pass
                with self.lock:
                    prepared['error'] = str(error)
                self.record_prepared.emit(dict(folder=str(folder), ready=False, error=str(error)))

        self._prepare_thread = threading.Thread(target=prepare, name='eye-record-prepare', daemon=True)
        self._prepare_thread.start()

    def record_is_prepared(self, folder):
        with self.lock:
            prepared = self._prepared_record
            return bool(prepared and prepared['folder'] == Path(folder).resolve()
                        and prepared['ready'] and not prepared['cancelled'] and not prepared['error'])

    def _close_prepared_record(self):
        with self.lock:
            pending, self._prepared_record = self._prepared_record, None
            if pending is not None:
                pending['cancelled'] = True
        if self._prepare_thread is not None:
            self._prepare_thread.join()
            self._prepare_thread = None
        if pending is not None and pending['writer'] is not None:
            pending['writer'].finish()

    def begin_record(self, folder, meta, *, start_ns=None):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        if start_ns is None:
            start_ns = time.perf_counter_ns()
        if isinstance(start_ns, bool) or not isinstance(start_ns, int) or start_ns <= 0:
            raise ValueError('正式采集触发时间无效')
        with self.lock:
            prepared = self._prepared_record
        if prepared is None:
            self.prepare_record(folder, meta)
            self._prepare_thread.join(timeout=20.)
        if not self.record_is_prepared(folder):
            with self.lock:
                prepared = self._prepared_record
                error = prepared.get('error') if prepared else ''
            raise RuntimeError(error or '录制文件仍在准备，请稍后开始')
        with self.inference_lock, self.lock:
            if not self.is_camera_ready or not self.running:
                raise RuntimeError('摄像头尚未就绪')
            if self.record is not None:
                raise RuntimeError('已有录制正在进行')
            if (self._fit_event.is_set() or self.phase in CALIBRATION_ACTIVE_PHASES
                    or self.post_calibration_folder is not None):
                raise RuntimeError('请等待校准完成后再开始采集')
            if not self.cfg.get('record_video', True):
                raise ValueError('离线推理必须保存摄像头视频')
            if self.defer_calibration and self.calibration_points:
                from deferred_calibration import binding
                if not self.deferred_summary or self.deferred_summary['status'] != 'pending':
                    raise ValueError('请先完成原始校准素材采集')
                if folder.resolve() != self.calibration_folder.resolve() or binding(meta) != binding(self.calibration_metadata):
                    raise ValueError('校准素材与正式记录的人员或配置不一致')
                meta['calibration'] = copy.deepcopy(self.deferred_summary)
            if self.pre_calibration_material is not None:
                meta['pre_calibration_material'] = copy.deepcopy(self.pre_calibration_material)
            # Reject an invalid new protocol before opening the recording files.
            if not meta.get('test_protocol'):
                recording_target_state(meta,self.cfg,0.)
            sink = self._prepared_record['writer']
            try:
                self.record = dict(
                    folder=folder, meta=meta, start=start_ns / 1e9, start_ns=start_ns, paused_ns=0,
                    sink=sink,
                    video=None, video_index=0, closing=False,
                    test_targets=[],
                    transition_skipped_frames=0,outside_protocol_skipped_frames=0,
                    source_count=0, source_first_ns=None, source_last_ns=None,
                    video_first_ns=None, video_last_ns=None,
                    formal_frame_count=0,
                    last_submitted_ns=-1,
                )
                meta['acquisition_state'] = 'recording'
                meta['formal_trigger_monotonic_ns'] = start_ns
                meta['formal_trigger_unix_ns'] = time.time_ns() - (time.perf_counter_ns() - start_ns)
                if meta.get('mode') == 'experiment':
                    meta['formal_timing_version'] = 1
                    meta.pop('recording_padding', None)
                h, w = sink.shape
                meta['camera_recording'] = dict(width=w, height=h, container_fps=sink.fps,
                    timing='capture.csv host-arrival timestamps are authoritative')
                self.camera_environment.update(container_fps=sink.fps, container_fps_is_measured=False)
                self._formal_record_started = True
                self.phase = 'recording'
                self._accept_from_ns = start_ns
                self._prepared_record = None
                self._drain_queue()
            except Exception:
                self.record = None
                self.phase = 'preview'
                raise
            return self.record['start']

    def end_record(self, reason):
        with self.lock:
            r = self.record
            if r is None:
                return None
            self.phase = 'preview'
            r['closing'] = True
            end_ns = self._paused_at_ns if self._paused_at_ns is not None else time.perf_counter_ns()
            self.record = None
        write_error = None
        try:
            r['sink'].finish()
        except Exception as error:
            write_error = error
        if r['meta'].get('test_protocol'):
            from arrow_protocol import finalize_capture_labels
            finalize_capture_labels(r['folder'] / 'capture.csv', r['meta']['test_protocol'])
        active_duration = max(0.0, (end_ns - r['start_ns'] - r['paused_ns']) / 1e9)
        r['meta'].update(
                actual_duration_s=active_duration if r['meta'].get('test_protocol') else
                    min(active_duration, float(r['meta'].get('planned_duration_s', float('inf')))),
                paused_duration_s=(r['paused_ns'] + (max(0, time.perf_counter_ns() - end_ns)
                                   if self._paused_at_ns is not None else 0)) / 1e9,
                stop_reason=reason,
                recorded_frames=r['sink'].frames_written,
                transition_skipped_frames=r['transition_skipped_frames'],
                outside_protocol_skipped_frames=r['outside_protocol_skipped_frames'],
                acquisition_state='recorded' if write_error is None else 'recording_failed',
            )
        if r['meta'].get('formal_timing_version') == 1:
            r['meta']['recording_coverage'] = dict(
                formal_frames=r['formal_frame_count'], written_frames=r['sink'].frames_written,
                first_elapsed_s=(r['video_first_ns']-r['start_ns'])/1e9 if r['video_first_ns'] is not None else None,
                last_elapsed_s=(r['video_last_ns']-r['start_ns']-r['paused_ns'])/1e9 if r['video_last_ns'] is not None else None,
            )
            if write_error is None and r['sink'].frames_written:
                try:
                    from video_timing import align_video_timestamps
                    r['meta']['camera_recording'].update(align_video_timestamps(
                        r['folder'] / 'camera.mp4', end_elapsed_s=r['meta']['actual_duration_s']))
                    r['meta']['camera_video_timing'] = (
                        'Variable frame timestamps from capture.csv; playback ends at actual_duration_s')
                except Exception as error:
                    write_error = error
                    r['meta']['acquisition_state'] = 'recording_failed'
        if write_error is not None:
            r['meta']['video_write_error'] = str(write_error)
        def measured(count, first, last):
            return (count-1)*1e9/(last-first) if count>1 and last and first is not None and last>first else None
        camera = r['meta'].setdefault('acquisition_environment', {}).setdefault('camera', {})
        camera.update(self.camera_environment)
        camera['timing'] = dict(source_frame_count=r['source_count'], retained_frame_count=r['sink'].frames_written,
                source_first_monotonic_ns=r['source_first_ns'], source_last_monotonic_ns=r['source_last_ns'],
                retained_first_monotonic_ns=r['video_first_ns'], retained_last_monotonic_ns=r['video_last_ns'],
                source_arrival_fps=measured(r['source_count'],r['source_first_ns'],r['source_last_ns']),
                retained_arrival_fps=measured(r['video_index'],r['video_first_ns'],r['video_last_ns']),
                timestamp_domain='native camera stream microseconds; separate host Unix UTC and monotonic nanoseconds',
                native_timestamp_source='qt_video_frame_start_us' if self.cfg.get('camera_backend') == 'qt' else 'unavailable',
                queue_dropped_frames=getattr(getattr(self.camera, 'thread', None), 'dropped_frames', 0),
                duplicate_frames_ignored=self._duplicate_camera_frames,
                authoritative_timestamps='capture.csv')
        _save_json(r['folder'] / 'session.json', r['meta'])
        self.last_record_folder = r['folder']
        if r['meta'].get('storage_layout') == 'compact_v1':
            from record_layout import compact_pending
            compact_pending(r['folder'])
        if write_error is not None:
            raise write_error
        return r['folder']

    def _write_record_frame(self, rec, frame, native, capture_id):
        """Queue a raw frame quickly while holding only the acquisition state lock."""
        mono = int(native['monotonic_ns'])
        if mono <= rec['last_submitted_ns']:
            return
        st = self.snapshot(mono)
        elapsed = st['elapsed']
        is_arrow_test = bool(rec['meta'].get('test_protocol'))
        if is_arrow_test:
            protocol = None
            states = rec['test_targets']
            change = bisect_right(states, mono / 1e9, key=lambda item: item[0]) - 1
            target_state = states[change] if change >= 0 else (0, -1, None, False)
            st['target_since'], st['target_id'], st['target'], st['target_label_eligible'] = target_state
        elif rec['meta'].get('direction_task_enabled') is True:
            active = st | {'target_since': st['target_since'] + st['target_pause_s']}
            protocol = direction_recording_target_state(rec['meta'], self.cfg, active, mono / 1e9)
        else:
            protocol = recording_target_state(rec['meta'], self.cfg, elapsed)
        if protocol is not None:
            if not protocol['eligible']:
                counter = 'transition_skipped_frames' if protocol['exclusion_reason'] == 'transition' else 'outside_protocol_skipped_frames'
                rec[counter] += 1
                return
            st['target_id'], st['target'] = protocol['target_id'], protocol['target']
            st['target_since'] = rec['start'] + protocol['target_since_s']
        label = int(rec['meta'].get('assume_fixation', False) and st['target'] is not None and (
            st['target_label_eligible'] and mono / 1e9 >= st['target_since'] if is_arrow_test else
            protocol['eligible'] if protocol is not None else mono / 1e9 - st['target_since'] >= TRANSITION_EXCLUSION_S))
        target = st['target'] if st['target'] is not None else [float('nan')] * 2
        rec['sink'].submit(frame, [
            capture_id, int(native['timestamp_unix_ns']), mono, elapsed, rec['video_index'],
            st['target_id'], *target, label, *[native.get(key, '') for key in CAPTURE_FIELDS[-4:]],
        ])
        rec['video_index'] += 1
        rec['last_submitted_ns'] = mono
        rec['source_count'] += 1
        rec['source_first_ns'] = rec['source_first_ns'] if rec['source_first_ns'] is not None else mono
        rec['source_last_ns'] = mono
        rec['video_first_ns'] = rec['video_first_ns'] if rec['video_first_ns'] is not None else mono
        rec['video_last_ns'] = mono
        if rec['meta'].get('formal_timing_version') == 1:
            rec['formal_frame_count'] += 1

    def snapshot(self, capture_ns=None):
        with self.lock:
            now_ns = capture_ns if capture_ns is not None else time.perf_counter_ns()
            return dict(
                phase=self.phase if self._can_collect(now_ns) else 'paused', target_id=self.target_id,
                target=list(self.target) if self.target is not None else None,
                target_since=self.target_since, target_pause_s=self._target_paused_ns / 1e9, record=self.record,
                target_label_eligible=self.target_label_eligible,
                generation=self._calibration_generation,
                calibration_window_s=[self.calibration_window_start_s,self.calibration_window_end_s],
                elapsed=(now_ns - self.record['start_ns'] - self.record['paused_ns']) / 1e9 if self.record else 0.0,
            )

    def stop(self):
        self.running = False
        self.requestInterruption()

    def _drain_queue(self):
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break

    def _open_camera(self):
        camera, initial = open_working_camera(self.cfg, cancelled=lambda: not self.running)
        self._initial_camera_shape = initial.shape[:2]
        return camera

    def capture(self):
        initial = True
        while self.running and not self.isInterruptionRequested():
            try:
                self._capture_frames(initial)
            except Exception as error:
                with self.lock:
                    if not self.running or self.isInterruptionRequested():
                        return
                    self._camera_error = str(error)
                    recoverable = (isinstance(error, CameraReadError) and self.record is None
                                   and self.phase in CALIBRATION_ACTIVE_PHASES)
                    if not recoverable:
                        self.running = False
                if not recoverable:
                    self.failed.emit(str(error))
                    return
            while self.running and not self._camera_reopen_requested.wait(.1):
                pass
            self._camera_reopen_requested.clear()
            initial = False

    def _capture_frames(self, initial):
        cid = self.total_capture
        last_preview = 0.0
        next_selected = 0.0
        try:
            try:
                self.camera = self._open_camera()
            except Exception as error:
                raise CameraReadError(str(error)) from error
            try:
                backend = self.camera.getBackendName()
            except (AttributeError, cv2.error):
                backend = 'unknown'
            self.camera_environment = dict(index=int(self.cfg.get('camera_index',0)),
                name=self.cfg.get('camera_name') or None, backend=backend)
            shape = getattr(self, '_initial_camera_shape', None)
            if shape:
                self.camera_environment.update(actual_height=int(shape[0]), actual_width=int(shape[1]))
            negotiated = getattr(self.camera, 'negotiated_format', None)
            if negotiated:
                self.camera_environment['negotiated_format'] = dict(negotiated)
            with self.lock:
                self.is_camera_ready = True
                self._camera_error = None
                self._last_camera_frame_ns = -1
                self._last_native_camera_timestamp = None
            if initial:
                self.status.emit('摄像头已就绪')
                self.ready.emit()
            misses = 0
            last_frame_arrival = time.monotonic()
            while (self.running and not self.isInterruptionRequested()
                   and not self._camera_reopen_requested.is_set()):
                try:
                    ok, frame = self.camera.read()
                except Exception as error:
                    raise CameraReadError(str(error)) from error
                unix = time.time_ns()
                mono = time.perf_counter_ns()
                native = getattr(self.camera, 'last_frame_metadata', {})
                unix = native.get('timestamp_unix_ns', unix)
                mono = native.get('monotonic_ns', mono)
                now = mono / 1e9
                if not ok or frame is None or not getattr(frame, 'size', 0):
                    misses += 1
                    with self.lock:
                        checking = self.phase in CALIBRATION_ACTIVE_PHASES
                    if misses > 30 or (checking and time.monotonic() - last_frame_arrival >= CALIBRATION_CAMERA_STALL_S):
                        raise CameraReadError('摄像头持续读取不到画面')
                    time.sleep(.02)
                    continue
                misses = 0
                self.camera_environment.update(actual_width=int(frame.shape[1]), actual_height=int(frame.shape[0]))
                with self.lock:
                    clock = native.get('camera_timestamp')
                    camera_tick = int(clock) if str(clock).isdigit() else None
                    if (mono <= self._last_camera_frame_ns or (camera_tick is not None
                            and self._last_native_camera_timestamp is not None
                            and camera_tick <= self._last_native_camera_timestamp)):
                        self._duplicate_camera_frames += 1
                        continue
                    self._last_camera_frame_ns = mono
                    self._last_native_camera_timestamp = camera_tick
                    self._camera_frame_progress += 1
                    last_frame_arrival = time.monotonic()
                native = dict(native, monotonic_ns=mono, timestamp_unix_ns=unix)
                if not self.cfg.get('max_fps', True):
                    if now < next_selected:
                        continue
                    interval = 1. / float(self.cfg.get('camera_fps', 30))
                    next_selected = max(next_selected + interval, now - interval)
                cid += 1
                self.total_capture = cid
                with self.lock:
                    st = self.snapshot(mono)
                    rec = st['record']
                    if st['phase'] == 'paused':
                        continue
                    if rec is not None and not rec['closing']:
                        self._write_record_frame(rec, frame, native, cid)
                if st['phase'] == 'recording':
                    # No model, landmark detector, normalized crop, or preview
                    # conversion belongs on the formal acquisition path.
                    continue
                if st['phase'] == 'calibration':
                    if st['target'] is not None and calibration_sample_eligible(mono,st,st['target_id']):
                        key=(st['generation'],st['target_id'])
                        # Bounded compressed clips preserve capture-time selection
                        # even when FAZE is slower than the camera.
                        if mono > self._last_calibration_capture.get(key, -1):
                            ok,encoded=cv2.imencode('.jpg',frame,[cv2.IMWRITE_JPEG_QUALITY,95])
                            if ok:
                                with self.lock:
                                    if (self.phase=='calibration' and st['generation']==self._calibration_generation
                                            and self._can_collect(mono)):
                                        if self.calibration_folder is not None:
                                            from deferred_calibration import MAX_TOTAL_BYTES, MAX_FRAMES
                                            if self.calibration_frame_bytes + len(encoded) > MAX_TOTAL_BYTES or len(self.calibration_frames) >= MAX_FRAMES:
                                                raise RuntimeError('校准素材达到容量限制，请缩短每点时长')
                                        st['timestamp_unix_ns'] = unix
                                        st.update({key: native.get(key, '') for key in CAPTURE_FIELDS[-4:]})
                                        self.calibration_frames.append((encoded.tobytes(),mono,st))
                                        self.calibration_frame_bytes += len(encoded)
                                        self._last_calibration_capture[key]=mono
                if now - last_preview > .15:
                    self.preview.emit(frame.copy())
                    last_preview = now
        finally:
            with self.lock:
                self.is_camera_ready = False
                camera, self.camera = self.camera, None
            if camera is not None:
                camera.release()

    def _complete_calibration(self):
        with self.lock:
            self.phase = 'fitting'
            clips = list(self.calibration_frames)
            counts = self._calibration_counts()
            camera_ready = self.is_camera_ready
        if not camera_ready:
            self._reject_calibration('校准期间摄像头未能持续提供画面')
            return
        if self.defer_calibration:
            if min(counts.values()) < CALIBRATION_MINIMUM_FRAMES:
                self._reject_calibration(f'校准素材不足，每点至少需要{CALIBRATION_MINIMUM_FRAMES}帧原始图片')
                return
            self.calibration_progress.emit(0, '正在保存校准素材')
            result = self._persist_calibration(True)
            self.calibration_progress.emit(100, '校准素材已保存')
        else:
            self.status.emit('正在完成个人校准…')
            samples = []
            import numpy as np
            for i, (encoded, mono, snapshot) in enumerate(clips):
                if not self.running:
                    return
                frame = cv2.imdecode(np.frombuffer(encoded, np.uint8), cv2.IMREAD_COLOR)
                if frame is not None:
                    try:
                        sample = self.tracker.infer(frame)
                        samples.append(sample | {'target_id': snapshot['target_id'], 'target': snapshot['target'],
                            'captured_offset_s': mono / 1e9 - snapshot['target_since'] - snapshot.get('target_pause_s', 0.)})
                    except ValueError:
                        pass
                if i % 5 == 0 or i + 1 == len(clips):
                    self.calibration_progress.emit(round(65 * (i + 1) / max(1, len(clips))),
                        f'处理校准画面 {i + 1}/{len(clips)}')
            if not self.running:
                return
            self.cal_samples = samples
            try:
                result = self.tracker.calibrate(
                    samples, self.cfg.get('use_maml', True),
                    on_progress=lambda p,m: self.calibration_progress.emit(65 + round(p * .35), m.replace(chr(183), ' ')),
                )
            except ValueError as error:
                self._reject_calibration(str(error))
                return
            if not self.running:
                return
            result['capture_window_s'] = [self.calibration_window_start_s, self.calibration_window_end_s]
            result['target_dwell_s'] = self.calibration_dwell_s
            result['exclude_start_ms'] = self.calibration_window_start_s * 1000.
            result['exclude_end_ms'] = (self.calibration_dwell_s - self.calibration_window_end_s) * 1000.
            if self.calibration_folder is not None:
                self._persist_calibration(True)
            self.calibration_frames = []
            self.calibration_frame_bytes = 0
            if self.post_calibration_folder is not None:
                self._commit_post_calibration({'status': 'complete', **result})
        with self.lock:
            self.phase = 'preview'
            if not self.running:
                return
        self.calibrated.emit(result)

    def run(self):
        try:
            if self.calibration_points and not self.defer_calibration:
                tracker_class = Tracker
                if tracker_class is None:
                    from model_runtime import get_tracker as tracker_class
                self.status.emit('正在准备个人校准模型…')
                self.tracker = tracker_class(self.model_id, self.cfg)
                self.model_hash = self.tracker.model_hash
                self.runtime_hash = getattr(self.tracker, 'runtime_hash', None)
            else:
                self.status.emit('正在准备摄像头')
                self.model_hash = _model_digest(self.model_id)
                self.runtime_hash = _runtime_digest(self.model_id)
            if not self.running:
                return
            self.capture_thread = threading.Thread(target=self.capture, daemon=True)
            self.capture_thread.start()
            while self.running and not self.isInterruptionRequested():
                if self._calibration_recovery_requested.is_set():
                    self._calibration_recovery_requested.clear()
                    self._check_calibration_camera()
                elif self._fit_event.is_set():
                    with self.inference_lock:
                        self._fit_event.clear()
                        if self.running:
                            self._complete_calibration()
                elif self.phase == 'calibration' and self._camera_error:
                    self._reject_calibration('校准期间摄像头未能持续提供画面')
                self.msleep(20)
        except Exception:
            if self.running:
                self.failed.emit(traceback.format_exc())
        finally:
            self.running = False
            self._fit_event.clear()
            try:
                self.end_record('worker_stopped')
            except Exception as error:
                self.failed.emit('保存采集数据时出现错误：' + str(error))
            try:
                self._close_prepared_record()
            except Exception as error:
                self.failed.emit('关闭待采集文件时出现错误：' + str(error))
            if self.capture_thread is not None:
                self.capture_thread.join(timeout=5)
                if self.capture_thread.is_alive():
                    self.status.emit('正在等待摄像头驱动释放，请稍候…')
                    # Keep the QThread/QObject alive while the capture thread
                    # still owns it; the UI can remain responsive while waiting.
                    while self.capture_thread.is_alive():
                        self.capture_thread.join(timeout=.2)
            if self.post_calibration_folder is not None:
                try:
                    if not self.calibration_saved:
                        self._persist_calibration(False, self.calibration_stop_reason)
                    if self.post_calibration_folder is not None:
                        self._commit_post_calibration({'status': 'incomplete', 'target_count': self.calibration_points},
                                                      self.calibration_stop_reason)
                except Exception as error:
                    self.failed.emit('保存末次校准失败：' + str(error))
            elif self.calibration_folder is not None and not self.calibration_saved:
                try:
                    self._persist_calibration(False, self.calibration_stop_reason)
                except Exception as error:
                    self.failed.emit('保存原始校准素材失败：' + str(error))
            elif self.defer_calibration and self.calibration_saved and not self._formal_record_started:
                try:
                    self.calibration_metadata.update(acquisition_state='calibration_only',
                        actual_duration_s=0.,stop_reason=self.calibration_stop_reason)
                    _save_json(self.calibration_folder/'session.json',self.calibration_metadata)
                except Exception as error:
                    self.failed.emit('保存中止状态失败：' + str(error))
            if (self.defer_calibration and self.calibration_folder is not None
                    and self.calibration_metadata.get('storage_layout') == 'compact_v1'):
                try:
                    from record_layout import compact_pending
                    compact_pending(self.calibration_folder)
                except Exception as error:
                    self.failed.emit('整理校准素材时出现错误：' + str(error))
            self.calibration_frames=[]
            if self.tracker is not None:
                try:
                    self.tracker.close()
                except Exception as error:
                    self.failed.emit('释放校准模型时出现错误：' + str(error))
