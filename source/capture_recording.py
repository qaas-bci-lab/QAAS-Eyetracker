"""Bounded asynchronous raw-video writer used by acquisition."""
from __future__ import annotations

import csv
import queue
import threading
import time
from pathlib import Path

import cv2


WRITER_MAX_BYTES = 384 * 1024 * 1024


class RecordingWriter:
    """Open files and encode frames on one thread, preserving submission order."""
    def __init__(self, folder, shape, fps, capture_fields, gaze_fields):
        self.folder = Path(folder)
        self.shape = tuple(shape)
        self.fps = float(fps)
        self.capture_fields = capture_fields
        self.gaze_fields = gaze_fields
        self.ready = threading.Event()
        self.finished = threading.Event()
        self.error = None
        self.frames_written = 0
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._bytes = 0
        self._closed = False
        self.thread = threading.Thread(target=self._write, name='eye-video-writer', daemon=True)
        self.thread.start()

    def wait_ready(self, timeout=15.):
        if not self.ready.wait(timeout):
            raise RuntimeError('准备录制文件超时，请检查存储设备')
        if self.error is not None:
            raise RuntimeError('无法准备录制文件：' + str(self.error)) from self.error

    def submit(self, frame, row):
        with self._lock:
            if self.error is not None:
                raise RuntimeError('视频写入失败：' + str(self.error)) from self.error
            if self._closed:
                raise RuntimeError('录制文件已经关闭')
            if frame.shape[:2] != self.shape:
                raise RuntimeError('采集期间相机分辨率发生变化')
            if self._bytes + frame.nbytes > WRITER_MAX_BYTES:
                raise RuntimeError('存储设备写入持续过慢，已保存前面数据并停止采集')
            self._bytes += frame.nbytes
            self._queue.put_nowait((frame, row))

    def finish(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._queue.put_nowait(None)
        self.thread.join()
        if self.error is not None:
            raise RuntimeError('保存视频失败：' + str(self.error)) from self.error
        return self.frames_written

    def _write(self):
        video = None
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            h, w = self.shape
            video = cv2.VideoWriter(str(self.folder / 'camera.mp4'), cv2.VideoWriter_fourcc(*'mp4v'),
                                    self.fps, (w, h))
            if not video.isOpened():
                raise RuntimeError('无法创建摄像头视频，请检查存储空间和写入权限')
            with (self.folder / 'gaze.csv').open('w', newline='', encoding='utf-8-sig') as gaze, \
                    (self.folder / 'capture.csv').open('w', newline='', encoding='utf-8-sig') as capture:
                csv.writer(gaze).writerow(self.gaze_fields)
                rows = csv.writer(capture)
                rows.writerow(self.capture_fields)
                gaze.flush()
                capture.flush()
                self.ready.set()
                last_flush = time.monotonic()
                while True:
                    pending = self._queue.get()
                    if pending is None:
                        break
                    pixels, row = pending
                    try:
                        video.write(pixels)
                        rows.writerow(row)
                        self.frames_written += 1
                        if time.monotonic() - last_flush >= 1.:
                            capture.flush()
                            last_flush = time.monotonic()
                    finally:
                        with self._lock:
                            self._bytes -= pixels.nbytes
        except Exception as error:
            self.error = error
        finally:
            self.ready.set()
            if video is not None:
                video.release()
            self.finished.set()
