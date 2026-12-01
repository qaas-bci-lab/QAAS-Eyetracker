"""Analyze decoded face video frames without an acquisition record."""
from __future__ import annotations

import csv
import math
import os
from pathlib import Path
import tempfile

import cv2

from coordinates import enrich_row
from model_runtime import DEFAULT_PROCESSING_MODEL_ID, get_tracker
from processing_hardware import plan_execution
from processing_profiles import DEFAULT_VIDEO_RESOLUTION, default_profile, recorded_config, validate_profile
from processor_service import _batch_threads, _claim_record


VIDEO_TXT_FIELDS = ('time_s', 'frame', 'x_cm', 'y_cm', 'distance_cm', 'time_source')


def _runtime_config(profile, device):
    profile = validate_profile(default_profile() if profile is None else profile)
    profile['use_recorded_geometry'] = False
    cfg = recorded_config({}, profile)
    geometry = profile['geometry']
    width = geometry.get('screen_resolution_width', DEFAULT_VIDEO_RESOLUTION[0])
    height = geometry.get('screen_resolution_height', DEFAULT_VIDEO_RESOLUTION[1])
    cfg.update(physical_width=width, physical_height=height, inference_device=device)
    return cfg


def _format_value(value):
    return f'{value:.9f}' if math.isfinite(value) else 'NaN'


def _video_frames(reader, fps):
    """Yield one-based source frame indexes and decoder media times."""
    pts_offset = None
    previous_pts = None
    previous_time = -math.inf
    index = 0
    while True:
        ok, frame = reader.read()
        if not ok:
            return
        index += 1
        pts = reader.get(cv2.CAP_PROP_POS_MSEC) / 1000
        nominal = (index - 1) / fps if fps > 0 else math.nan
        if math.isfinite(pts) and pts >= 0 and (previous_pts is None or pts > previous_pts):
            if pts_offset is None:
                pts_offset = pts - (nominal if math.isfinite(nominal) else 0.)
            previous_pts = pts
            elapsed = pts - pts_offset
            if elapsed > previous_time:
                previous_time = elapsed
                yield index, elapsed, 'video_pts', frame
                continue
        if nominal > previous_time:
            previous_time = nominal
            yield index, nominal, 'fps_estimated', frame
            continue
        yield index, math.nan, 'unavailable', frame


def _coordinates(prediction, cfg):
    if isinstance(prediction, ValueError):
        return (math.nan, math.nan, math.nan)
    width, height = cfg['physical_width'], cfg['physical_height']
    row = enrich_row(dict(valid=1, x_physical=prediction['x'], y_physical=prediction['y'],
                          origin_x_physical=width / 2,
                          origin_y_physical=height / 2),
                     cfg, calculate_angle=False)
    return [row[field] for field in VIDEO_TXT_FIELDS[2:5]]


def process_video(source, destination, *, model_id=DEFAULT_PROCESSING_MODEL_ID, profile=None, device='cpu', on_progress=None,
                  should_stop=None, cpu_threads=None):
    """Export a TSV-format TXT with one row per decoded source video frame.

    Coordinates use centimetres from the screen centre, positive to the right
    and up. No personal calibration or resampling is performed. The media
    timestamp can be unavailable or FPS-estimated, as indicated in time_source.
    The progress callback takes completed and expected frame counts. The
    expected count is zero when the decoder cannot determine a total.
    """
    source = Path(source).expanduser().absolute()
    destination = Path(destination).expanduser().absolute()
    if not source.is_file():
        raise ValueError('请选择可用的视频文件')
    if destination.suffix.lower() != '.txt':
        raise ValueError('输出文件需要使用 .txt 扩展名')
    if destination.is_symlink() or (destination.exists() and not destination.is_file()):
        raise ValueError('请选择可用的 TXT 输出文件')
    if not destination.parent.is_dir():
        raise ValueError('TXT 保存文件夹不存在')
    if source == destination or (destination.exists() and source.samefile(destination)):
        raise ValueError('TXT 输出文件不能覆盖原始视频')

    plan = plan_execution(device, jobs=1, cpu_threads=cpu_threads)
    cfg = _runtime_config(profile, plan['device'])
    # Adapt the same thread budget and destination locking used by experiment processing.
    with _batch_threads(1, plan['cpu_threads_budget']), _claim_record(destination):
        return _process_video(source, destination, model_id, cfg, on_progress, should_stop)


def _process_video(source, destination, model_id, cfg, on_progress, should_stop):
    def check_stop():
        if should_stop is not None and should_stop():
            raise InterruptedError('已取消视频处理')

    check_stop()
    reader = cv2.VideoCapture(str(source))
    tracker = None
    temporary = None
    try:
        if not reader.isOpened():
            raise ValueError('无法打开视频，请检查文件格式和完整性')
        reported_fps = reader.get(cv2.CAP_PROP_FPS)
        fps = reported_fps if math.isfinite(reported_fps) and reported_fps > 0 else 0.
        reported_total = reader.get(cv2.CAP_PROP_FRAME_COUNT)
        total = int(reported_total) if math.isfinite(reported_total) and reported_total > 0 else 0
        frames = _video_frames(reader, fps)
        first = next(frames, None)
        if first is None:
            raise ValueError('视频中没有可读取的帧')
        if on_progress is not None:
            on_progress(0, total)
        check_stop()
        tracker = get_tracker(model_id, cfg)
        batch_size = 16 if cfg['inference_device'].startswith('cuda:') else 1
        valid_count = 0
        last_time = 0.
        frame_index = 0
        next_frame = first
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='', dir=destination.parent,
                                         prefix='.video-gaze-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            writer = csv.writer(stream, delimiter='\t', lineterminator='\n')
            writer.writerow(VIDEO_TXT_FIELDS)
            while next_frame is not None:
                check_stop()
                batch = [next_frame]
                for _ in range(batch_size - 1):
                    item = next(frames, None)
                    if item is None:
                        break
                    batch.append(item)
                predictions = tracker.infer_batch([item[3] for item in batch])
                if len(predictions) != len(batch):
                    raise RuntimeError('推理结果数量与视频帧数不一致')
                for (frame_index, time_s, time_source, _), prediction in zip(batch, predictions):
                    values = _coordinates(prediction, cfg)
                    if math.isfinite(values[2]):
                        valid_count += 1
                    if math.isfinite(time_s):
                        last_time = max(last_time, time_s)
                    writer.writerow([_format_value(time_s), frame_index,
                                     *map(_format_value, values), time_source])
                next_frame = next(frames, None)
                if on_progress is not None and (frame_index % 16 == 0 or next_frame is None):
                    expected = max(total, frame_index) if total else 0
                    on_progress(frame_index, frame_index if next_frame is None else expected)
            stream.flush()
            os.fsync(stream.fileno())
        check_stop()
        temporary.replace(destination)
        temporary = None
        return dict(path=destination, model_id=model_id, frames=frame_index, valid_frames=valid_count,
                    duration_s=last_time + (1 / fps if fps else 0.), fps=fps)
    finally:
        reader.release()
        try:
            if tracker is not None:
                tracker.close()
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
