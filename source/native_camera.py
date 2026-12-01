"""Qt camera frames with the original stream timestamps and host arrival clocks."""
from __future__ import annotations

import logging
import queue
import threading
import time

import cv2
import numpy as np
from PyQt6.QtCore import QEventLoop, QMetaObject, QThread, QTimer, Qt
from PyQt6.QtGui import QImage
from PyQt6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QVideoSink


_LOGGER = logging.getLogger(__name__)
_STARTUP_SECONDS = 12.
_FIRST_FRAME_MS = 2200
_MAX_FORMAT_TRIES = 5
_FRAME_QUEUE_SIZE = 8
_RETIRING_THREADS = set()
_RETIRING_LOCK = threading.Lock()


def _pixel_format_name(fmt):
    return fmt.pixelFormat().name.removeprefix('Format_')


def _format_info(fmt):
    size = fmt.resolution()
    return dict(width=size.width(), height=size.height(), pixel_format=_pixel_format_name(fmt),
                min_fps=float(fmt.minFrameRate()), max_fps=float(fmt.maxFrameRate()))


def _format_label(info):
    if not info:
        return '驱动默认格式'
    return f"{info['width']}×{info['height']} {info['pixel_format']} @{info['max_fps']:g} Hz"


def _compatible_formats(formats, requested, width, height):
    """Rank formats whose advertised maximum is the requested nominal rate."""
    # Qt asks for a format's maximum rate, not an arbitrary value in its range.
    # A relative tolerance keeps 29.97/59.94 Hz with their nominal 30/60 Hz.
    tolerance = max(.05, requested * .002)
    color_formats = ('NV12', 'YUYV', 'YUV420P', 'UYVY', 'NV21', 'Jpeg',
                     'ARGB8888', 'BGRA8888', 'XRGB8888', 'BGRX8888')
    common = {name: number for number, name in enumerate(color_formats)}
    options = []
    seen = set()
    for fmt in formats:
        info = _format_info(fmt)
        if abs(info['max_fps'] - requested) > tolerance:
            continue
        profile = tuple(info.values())
        if profile in seen:
            continue
        seen.add(profile)
        size = (info['width'], info['height'])
        distance = abs(size[0] - width) + abs(size[1] - height)
        rank = (distance, common.get(info['pixel_format'], len(common)),
                abs(info['max_fps'] - requested))
        options.append((rank, size, fmt))
    ordered = sorted(options, key=lambda item: item[0])
    preferred = ordered[:2]
    sizes = {item[1] for item in preferred}
    variants = []
    for item in ordered[2:]:
        if item[1] in sizes:
            variants.append(item)
        else:
            preferred.append(item)
            sizes.add(item[1])
    return [item[2] for item in (*preferred, *variants)[:_MAX_FORMAT_TRIES]]


def camera_devices():
    return [dict(index=index, id=bytes(device.id()).hex(), name=device.description(),
                 formats=[_format_info(fmt) for fmt in device.videoFormats()])
            for index, device in enumerate(QMediaDevices.videoInputs())]


class _CameraThread(QThread):
    def __init__(self, config, frames):
        super().__init__()
        self.config = config
        self.frames = frames
        self.error = ''
        self.startup_error = ''
        self.actual_fps = 0.
        self.dropped_frames = 0
        self.negotiated_format = None
        self._format = None
        self._has_frame = False
        self._trying = None
        self._failures = []
        self._attempt_loop = None
        self._last_stream_timestamp = None
        self.duplicate_frames = 0

    def receive_frame(self, frame):
        try:
            self._receive_frame(frame)
        except Exception as error:
            self.error = f'摄像头画面转换失败：{error}'
            self._quit_attempt()

    def _receive_frame(self, frame):
        unix_ns, monotonic_ns = time.time_ns(), time.perf_counter_ns()
        if self.error or self.isInterruptionRequested() or not frame.isValid():
            return
        start, end = frame.startTime(), frame.endTime()
        if start >= 0 and self._last_stream_timestamp is not None and start <= self._last_stream_timestamp:
            self.duplicate_frames += 1
            return
        image = frame.toImage().convertToFormat(QImage.Format.Format_RGB888)
        if image.isNull():
            return
        pointer = image.constBits()
        pointer.setsize(image.sizeInBytes())
        rgb = np.frombuffer(pointer, dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
        bgr = cv2.cvtColor(rgb[:, :image.width() * 3].reshape(image.height(), image.width(), 3), cv2.COLOR_RGB2BGR)
        metadata = dict(camera_timestamp=str(start) if start >= 0 else '',
                        camera_timestamp_end=str(end) if end >= 0 else '',
                        camera_timestamp_unit='us', camera_timestamp_source='qt_video_frame_start_us',
                        timestamp_unix_ns=unix_ns, monotonic_ns=monotonic_ns)
        if self.error or self.isInterruptionRequested():
            return
        if start >= 0:
            self._last_stream_timestamp = start
        if not self._has_frame:
            self.negotiated_format = dict(width=image.width(), height=image.height(),
                                          pixel_format=_pixel_format_name(frame),
                                          max_fps=self._format['max_fps'] if self._format else None)
            self._has_frame = True
        try:
            self.frames.put_nowait((bgr, metadata))
        except queue.Full:
            # A delayed encoder must not make the preview and start trigger
            # consume several seconds of older camera frames.
            try:
                self.frames.get_nowait()
                self.dropped_frames += 1
            except queue.Empty:
                pass
            try:
                self.frames.put_nowait((bgr, metadata))
            except queue.Full:
                self.dropped_frames += 1

    def run(self):
        try:
            devices = QMediaDevices.videoInputs()
            selected_id = self.config.get('camera_device_id')
            if selected_id:
                device = next((item for item in devices if bytes(item.id()).hex() == selected_id), None)
            else:
                index = int(self.config.get('camera_index', 0))
                device = devices[index] if 0 <= index < len(devices) else None
            if device is None:
                raise RuntimeError('所选摄像头已断开，请在设置中重新选择')
            formats = device.videoFormats()
            requested = float(self.config.get('camera_fps', 30))
            width, height = int(self.config.get('camera_width', 1280)), int(self.config.get('camera_height', 720))
            choices = _compatible_formats(formats, requested, width, height) if formats else [None]
            if not choices:
                rates = '、'.join(f'{rate:g}' for rate in sorted({round(float(fmt.maxFrameRate()), 3) for fmt in formats}))
                raise RuntimeError(f'所选相机没有 {requested:g} Hz 模式，设备报告的最高帧率档位：{rates} Hz')
            for chosen in choices:
                if self.isInterruptionRequested():
                    return
                self._format = _format_info(chosen) if chosen is not None else None
                self._last_stream_timestamp = None
                self._trying = _format_label(self._format)
                self.actual_fps = self._format['max_fps'] if self._format else 0.
                self.error = ''
                try:
                    self._capture_format(device, chosen)
                except Exception as error:
                    self.error = str(error)
                if self._has_frame or self.isInterruptionRequested():
                    return
                failure = f'{self._trying}：{self.error or "没有收到有效画面"}'
                self._failures.append(failure)
                _LOGGER.warning('Camera %s failed to start: %s', device.description(), failure)
                self._trying = None
        except Exception as error:
            self.startup_error = str(error)

    def _capture_format(self, device, chosen):
        camera = session = sink = None
        camera_connected = sink_connected = False
        loop = QEventLoop()
        self._attempt_loop = loop
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(self._first_frame_timeout, Qt.ConnectionType.DirectConnection)
        try:
            camera = QCamera(device)
            if chosen is not None:
                camera.setCameraFormat(chosen)
            session = QMediaCaptureSession()
            sink = QVideoSink()
            session.setCamera(camera)
            session.setVideoSink(sink)
            sink.videoFrameChanged.connect(self.receive_frame, Qt.ConnectionType.DirectConnection)
            sink_connected = True
            camera.errorOccurred.connect(self._error, Qt.ConnectionType.DirectConnection)
            camera_connected = True
            if not self.isInterruptionRequested() and not self.error:
                timer.start(_FIRST_FRAME_MS)
                # Call the C++ backend via Qt's queue, while exec() releases the GIL.
                QMetaObject.invokeMethod(camera, 'start', Qt.ConnectionType.QueuedConnection)
                loop.exec()
        finally:
            self._attempt_loop = None
            timer.stop()
            if sink_connected:
                sink.videoFrameChanged.disconnect(self.receive_frame)
            if camera_connected:
                camera.errorOccurred.disconnect(self._error)
            if camera is not None:
                stopping = QEventLoop()
                QMetaObject.invokeMethod(camera, 'stop', Qt.ConnectionType.QueuedConnection)
                QMetaObject.invokeMethod(stopping, 'quit', Qt.ConnectionType.QueuedConnection)
                stopping.exec()
            if session is not None:
                session.setCamera(None)
                session.setVideoSink(None)
            del sink, session, camera

    def _first_frame_timeout(self):
        if not self._has_frame:
            self.error = self.error or '等待首帧超时'
            self._quit_attempt()

    def _error(self, error, message):
        self.error = message or getattr(error, 'name', '摄像头驱动报错')
        self._quit_attempt()

    def _quit_attempt(self):
        loop = self._attempt_loop
        if loop is not None:
            QMetaObject.invokeMethod(loop, 'quit', Qt.ConnectionType.QueuedConnection)

    def request_stop(self):
        self.requestInterruption()
        self._quit_attempt()

    def startup_diagnostics(self):
        attempts = list(self._failures)
        if self._trying:
            attempts.append(f'{self._trying}：{self.error or "等待首帧超时"}')
        return '；'.join(attempts)


def _camera_key(config):
    return config.get('camera_device_id') or int(config.get('camera_index', 0))


class NativeCamera:
    """Small VideoCapture-compatible adapter consumed by acquisition and preview."""
    def __init__(self, config):
        with _RETIRING_LOCK:
            finished = [thread for thread in _RETIRING_THREADS if thread.wait(0)]
            _RETIRING_THREADS.difference_update(finished)
            if any(_camera_key(thread.config) == _camera_key(config) for thread in _RETIRING_THREADS):
                raise RuntimeError('上一次相机连接仍在退出，请稍后重试')
        self.frames = queue.Queue(maxsize=_FRAME_QUEUE_SIZE)
        self.thread = _CameraThread(dict(config), self.frames)
        self.last_frame_metadata = {}
        self._closed = False
        self.thread.start()

    @property
    def negotiated_format(self):
        return self.thread.negotiated_format

    def wait_for_first_frame(self, *, cancelled=None):
        """Wait on the Python queue with a deadline independent of the Qt event loop."""
        deadline = time.monotonic() + _STARTUP_SECONDS
        while not self._closed:
            if cancelled is not None and cancelled():
                raise RuntimeError('已取消打开摄像头')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                frame, self.last_frame_metadata = self.frames.get(timeout=min(.1, remaining))
                return frame
            except queue.Empty:
                if self.thread.isFinished():
                    break
        requested = float(self.thread.config.get('camera_fps', 30))
        details = self.thread.startup_error or self.thread.startup_diagnostics()
        message = f'无法打开所选相机的 {requested:g} Hz 模式'
        if details:
            message += f'。{details}'
        _LOGGER.warning('%s', message)
        raise RuntimeError(message)

    def read(self):
        try:
            frame, self.last_frame_metadata = self.frames.get(timeout=2.)
            return True, frame
        except queue.Empty:
            if self.thread.error:
                raise RuntimeError(self.thread.error)
            return False, None

    def isOpened(self):
        return not self._closed and self.thread.isRunning()

    def getBackendName(self):
        return 'QtMultimedia'

    def get(self, property_id):
        if property_id == cv2.CAP_PROP_FPS:
            return self.thread.actual_fps
        return 0.

    def release(self):
        if self._closed:
            return
        self._closed = True
        self.thread.request_stop()
        # A camera driver can delay stop(). Do not stall the preview or its
        # owner's close event, and keep the QThread alive until it really exits.
        if not self.thread.wait(350):
            _LOGGER.warning('Camera driver did not stop within 350 ms; retaining worker until it exits')
            with _RETIRING_LOCK:
                _RETIRING_THREADS.add(self.thread)
