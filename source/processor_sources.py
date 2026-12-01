"""Scan explicit sources while preserving each scanner's import and record metadata."""
import os
from pathlib import Path


def normalize_sources(sources):
    """Return distinct absolute folder/ZIP paths, without resolving input links."""
    if isinstance(sources, (str, os.PathLike)):
        sources = [sources]
    paths, seen = [], set()
    for source in sources:
        text = str(source).strip().strip('"')
        if not text:
            raise ValueError('请选择有效的数据文件夹或 ZIP 文件')
        path = Path(os.path.abspath(Path(text).expanduser()))
        if not (path.is_dir() or (path.is_file() and path.suffix.casefold() == '.zip')):
            raise ValueError(f'数据路径不存在或不是文件夹 / ZIP：{path}')
        key = os.path.normcase(str(path))
        if key not in seen:
            paths.append(str(path))
            seen.add(key)
    if not paths:
        raise ValueError('请至少选择一项数据')
    return paths


def source_caption(paths):
    return paths[0] if len(paths) == 1 else f'已选 {len(paths)} 项数据'


def scan_sources(sources, scanner, *, on_progress=None, should_stop=None):
    """Import in the worker, then deduplicate canonical record paths only.

    Independent copies remain separate: their processing results can differ.
    A parent directory and its child, or ZIPs sharing an import-cache path,
    contribute each physical record just once.
    """
    paths = normalize_sources(sources)
    records, seen = [], set()
    for index, source in enumerate(paths):
        if should_stop is not None and should_stop():
            raise InterruptedError()

        def progress(percent, message):
            if should_stop is not None and should_stop():
                raise InterruptedError()
            if on_progress is not None:
                value = -1 if percent < 0 else min(100, int((index * 100 + percent) / len(paths)))
                caption = message if len(paths) == 1 else f'[{index + 1}/{len(paths)}] {Path(source).name} · {message}'
                on_progress(value, caption)

        progress(-1, '正在读取数据')
        try:
            found = scanner(Path(source), on_progress=progress)
        except InterruptedError:
            raise
        except Exception as error:
            raise ValueError(f'无法读取数据：{source}\n{error}') from error
        for record in found:
            if should_stop is not None and should_stop():
                raise InterruptedError()
            key = os.path.normcase(str(Path(record['path']).resolve()))
            if key not in seen:
                seen.add(key)
                records.append(record)
    if on_progress is not None:
        on_progress(100, f'扫描完成，共 {len(records)} 条记录')
    return records
