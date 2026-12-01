"""Atomically align a video-only OpenCV MP4 with its captured frame timeline."""
from __future__ import annotations

import csv
import math
import os
from pathlib import Path
import stat
import struct
import tempfile


_TIMESCALE = 1_000_000
_MAX_MOOV_BYTES = 64 * 1024 * 1024
_CONTAINERS = {b'moov', b'trak', b'mdia', b'minf', b'stbl', b'edts'}


def _box(kind, payload):
    size = len(payload) + 8
    if size >= 2**32:
        return struct.pack('>I4sQ', 1, kind, len(payload) + 16) + payload
    return struct.pack('>I4s', size, kind) + payload


def _boxes(data):
    offset = 0
    while offset < len(data):
        if len(data) - offset < 8:
            raise ValueError('MP4 atom header is truncated')
        size, kind = struct.unpack_from('>I4s', data, offset)
        header = 8
        if size == 1:
            if len(data) - offset < 16:
                raise ValueError('MP4 extended atom header is truncated')
            size = struct.unpack_from('>Q', data, offset + 8)[0]
            header = 16
        elif size == 0:
            size = len(data) - offset
        if size < header or offset + size > len(data):
            raise ValueError('MP4 atom size is invalid')
        yield kind, data[offset + header:offset + size]
        offset += size


def _top_atoms(stream, length):
    offset = 0
    atoms = []
    while offset < length:
        stream.seek(offset)
        header = stream.read(8)
        if len(header) != 8:
            raise ValueError('MP4 top-level header is truncated')
        size, kind = struct.unpack('>I4s', header)
        header_size = 8
        if size == 1:
            extra = stream.read(8)
            if len(extra) != 8:
                raise ValueError('MP4 extended header is truncated')
            size = struct.unpack('>Q', extra)[0]
            header_size = 16
        elif size == 0:
            size = length - offset
        if size < header_size or offset + size > length:
            raise ValueError('MP4 top-level size is invalid')
        atoms.append((kind, offset, size, header_size))
        offset += size
    return atoms


def _one(items, kind):
    values = [payload for key, payload in items if key == kind]
    if len(values) != 1:
        raise ValueError(f'MP4 requires exactly one {kind.decode("ascii")} atom')
    return values[0]


def _clock(payload, duration, *, track=False):
    if not payload or payload[0] not in (0, 1):
        raise ValueError('Unsupported MP4 clock version')
    version = payload[0]
    if track:
        position = 20 if version == 0 else 28
    else:
        position = 12 if version == 0 else 20
    width = 4 if version == 0 else 8
    if len(payload) < position + (width if track else width + 4):
        raise ValueError('MP4 clock atom is truncated')
    if not track:
        payload = payload[:position] + struct.pack('>I', _TIMESCALE) + payload[position + 4:]
        position += 4
    if version == 0 and duration >= 2**32:
        # Promote version zero creation/modification fields and durations together.
        created, modified = struct.unpack_from('>II', payload, 4)
        prefix = b'\x01' + payload[1:4] + struct.pack('>QQ', created, modified)
        original_fields = payload[12:position]
        return prefix + original_fields + struct.pack('>Q', duration) + payload[position + 4:]
    encoded = struct.pack('>I' if version == 0 else '>Q', duration)
    return payload[:position] + encoded + payload[position + width:]


def _edit_list(payload, duration):
    if len(payload) < 8 or payload[0] not in (0, 1):
        raise ValueError('Unsupported MP4 edit list')
    count = struct.unpack_from('>I', payload, 4)[0]
    version = payload[0]
    fmt = '>Iihh' if version == 0 else '>Qqhh'
    if count != 1 or len(payload) != 8 + struct.calcsize(fmt):
        raise ValueError('Only a single continuous MP4 edit is supported')
    _, start, rate, fraction = struct.unpack_from(fmt, payload, 8)
    if start != 0 or (rate, fraction) != (1, 0):
        raise ValueError('MP4 has a shifted or rate-modified edit')
    if version == 0 and duration >= 2**32:
        return b'\x01' + payload[1:4] + struct.pack('>IQqhh', 1, duration, 0, 1, 0)
    return payload[:8] + struct.pack(fmt, duration, 0, 1, 0)


def _sample_timing(durations):
    runs = []
    for delta in durations:
        if not 0 < delta < 2**32:
            raise ValueError('MP4 frame duration exceeds supported range')
        if runs and delta == runs[-1][1] and runs[-1][0] < 2**32 - 1:
            runs[-1] = (runs[-1][0] + 1, delta)
        else:
            runs.append((1, delta))
    return b'\x00\x00\x00\x00' + struct.pack('>I', len(runs)) + b''.join(
        struct.pack('>II', count, delta) for count, delta in runs
    )


def _walk(payload):
    for kind, child in _boxes(payload):
        yield kind, child
        if kind in _CONTAINERS:
            yield from _walk(child)


def _chunk_offsets(moov, data_bounds):
    result = []
    for kind, payload in _walk(moov):
        if kind not in (b'stco', b'co64'):
            continue
        if len(payload) < 8:
            raise ValueError('MP4 chunk table is truncated')
        count = struct.unpack_from('>I', payload, 4)[0]
        width, fmt = (4, '>I') if kind == b'stco' else (8, '>Q')
        if len(payload) != 8 + count * width:
            raise ValueError('MP4 chunk offsets are inconsistent')
        for index in range(count):
            offset = struct.unpack_from(fmt, payload, 8 + index * width)[0]
            if not any(start <= offset < end for start, end in data_bounds):
                raise ValueError('MP4 chunk points outside the original media data')
            result.append(offset)
    if not result:
        raise ValueError('MP4 video has no media chunks')
    return result


def _validate_track(moov, count):
    tracks = [value for kind, value in _boxes(moov) if kind == b'trak']
    if len(tracks) != 1:
        raise ValueError('MP4 timing alignment requires one video-only track')
    media = _one(list(_boxes(tracks[0])), b'mdia')
    handler = _one(list(_boxes(media)), b'hdlr')
    if len(handler) < 12 or handler[8:12] != b'vide':
        raise ValueError('MP4 track is not video')
    samples = list(_walk(media))
    sizes = _one(samples, b'stsz')
    if len(sizes) < 12 or struct.unpack_from('>I', sizes, 8)[0] != count:
        raise ValueError('MP4 frame count differs from the capture timeline')
    if any(kind in (b'ctts', b'cslg') for kind, _ in samples):
        raise ValueError('MP4 composition offsets require a different timing adapter')
    timing = _one(samples, b'stts')
    entries = struct.unpack_from('>I', timing, 4)[0]
    if len(timing) != 8 + entries * 8:
        raise ValueError('MP4 decoding-time table is truncated')
    if sum(struct.unpack_from('>I', timing, 8 + index * 8)[0] for index in range(entries)) != count:
        raise ValueError('MP4 decoding-time count differs from its sample table')


def _retime(moov, durations, ticks):
    def rebuild(data):
        output = []
        for kind, payload in _boxes(data):
            if kind in (b'mvhd', b'mdhd'):
                payload = _clock(payload, ticks)
            elif kind == b'tkhd':
                payload = _clock(payload, ticks, track=True)
            elif kind == b'elst':
                payload = _edit_list(payload, ticks)
            elif kind == b'stts':
                payload = _sample_timing(durations)
            elif kind in _CONTAINERS:
                payload = rebuild(payload)
            output.append(_box(kind, payload))
        return b''.join(output)
    return rebuild(moov)


def _timeline(path, rows, end_elapsed_s):
    if rows is None:
        with path.with_name('capture.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
    else:
        rows = list(rows)
    if not rows:
        raise ValueError('Cannot align a video with an empty capture timeline')
    elapsed = []
    for index, row in enumerate(rows):
        if int(row['video_index']) != index:
            raise ValueError('Capture video indices must be contiguous from zero')
        value = float(row['elapsed_s'])
        if not math.isfinite(value) or value < 0 or (elapsed and value <= elapsed[-1]):
            raise ValueError('Capture elapsed times must be nonnegative and strictly increasing')
        elapsed.append(value)
    if not math.isfinite(end_elapsed_s) or end_elapsed_s <= elapsed[-1]:
        raise ValueError('Video end must occur after the last retained frame')
    ticks = round(end_elapsed_s * _TIMESCALE)
    # The first image covers the small trigger-to-first-frame delay as well.
    # Every later image starts at its actual experiment-relative arrival time.
    starts = [0] + [round(value * _TIMESCALE) for value in elapsed[1:]]
    durations = [right - left for left, right in zip(starts, starts[1:] + [ticks])]
    if min(durations) <= 0:
        raise ValueError('Capture frame times collide at one-microsecond precision')
    return durations, ticks, elapsed[0]


def align_video_timestamps(path, capture_rows=None, *, end_elapsed_s):
    """Retain all frames and set their playback timing from the raw capture rows.

    Only a single video track with a trailing OpenCV moov atom is accepted.
    The first image begins at time zero and the last image ends exactly at
    end_elapsed_s. Every raw timestamp remains in capture.csv unchanged.
    """
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError('The video must be a regular MP4 file')
    durations, ticks, first_elapsed = _timeline(path, capture_rows, float(end_elapsed_s))
    original_stat = path.stat()
    with path.open('rb') as source:
        atoms = _top_atoms(source, original_stat.st_size)
        movie = [atom for atom in atoms if atom[0] == b'moov']
        if len(movie) != 1 or movie[0][1] + movie[0][2] != original_stat.st_size:
            raise ValueError('MP4 requires one trailing moov atom')
        _, offset, size, header_size = movie[0]
        if size > _MAX_MOOV_BYTES or any(kind in (b'moof', b'sidx') for kind, *_ in atoms):
            raise ValueError('MP4 movie layout is unsupported')
        media_bounds = [(start + head, start + size) for kind, start, size, head in atoms if kind == b'mdat']
        source.seek(offset + header_size)
        moov = source.read(size - header_size)
        _validate_track(moov, len(durations))
        chunks = _chunk_offsets(moov, media_bounds)
        updated = _retime(moov, durations, ticks)
        _validate_track(updated, len(durations))
        if _chunk_offsets(updated, media_bounds) != chunks:
            raise ValueError('Timing update changed media chunk offsets')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile('wb', dir=path.parent, prefix='.video_timing_',
                                             suffix='.mp4', delete=False) as stream:
                temporary = Path(stream.name)
                source.seek(0)
                remaining = offset
                while remaining:
                    block = source.read(min(8 * 1024 * 1024, remaining))
                    if not block:
                        raise ValueError('Original MP4 media data became truncated')
                    stream.write(block)
                    remaining -= len(block)
                stream.write(_box(b'moov', updated))
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, stat.S_IMODE(original_stat.st_mode))
            # Replacement occurs after closing the original stream on Windows.
        except BaseException:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            raise
    try:
        if path.stat().st_size != original_stat.st_size or path.stat().st_mtime_ns != original_stat.st_mtime_ns:
            raise RuntimeError('Original MP4 changed while its timing was being aligned')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return dict(method='capture_elapsed_vfr_v1', video_frames=len(durations), video_duration_s=ticks / _TIMESCALE,
                track_timescale=_TIMESCALE, frame_pts_source='capture.csv:elapsed_s',
                first_frame_covers_trigger_delay_s=first_elapsed)
