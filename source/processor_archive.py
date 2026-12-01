"""Import a read-only capture ZIP into a persistent, reusable processing folder.

``workspace_root`` overrides app_paths.DATA_ROOT, not a temporary directory.
Processing may change metadata, append results or remove retained raw media. A
committed import therefore never gets re-extracted or compared with its original
members on reuse. A damaged/linked cache is reported and left intact.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time
from typing import Callable
import unicodedata
import uuid
import zipfile
import zlib


class ArchiveImportError(ValueError):
    """The selected archive or existing imported workspace is unsafe/invalid."""


Progress = Callable[[int, str], None]
MAX_MEMBERS = 100_000
MAX_MEMBER_BYTES = 32 * 1024**3
MAX_TOTAL_BYTES = 64 * 1024**3
MAX_EXPANSION_RATIO = 1000
DISK_RESERVE_BYTES = 256 * 1024**2
MAX_DEPTH = 32
MAX_RELATIVE_CHARS = 2048
LOCK_TIMEOUT_SECONDS = 300
CHUNK_BYTES = 1024 * 1024
_FORMAT = 1
_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)


def _absolute(path) -> Path:
    # Do not resolve a selected link: callers' existing link checks must still
    # see it when a directory is passed through.
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def _linked(path: Path) -> bool:
    metadata = path.lstat()
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _check_directory(path: Path, *, create=False) -> None:
    # Checking every existing ancestor also rejects a junction above imports.
    for item in reversed((path, *path.parents)):
        if not os.path.lexists(item):
            if create:
                try:
                    item.mkdir(mode=0o700)
                except FileExistsError:
                    pass
            else:
                raise ArchiveImportError(f"导入目录缺失：{item}")
        if _linked(item) or not item.is_dir():
            raise ArchiveImportError(f"导入目录包含链接或不是文件夹：{item}")


def _notify(callback: Progress | None, percent: int, message: str) -> None:
    if callback is not None:
        # In particular, InterruptedError from a QThread cancellation must
        # propagate unchanged. No exception from a callback is swallowed.
        callback(percent, message)


@contextmanager
def _import_lock(imports: Path, key: str, callback: Progress | None):
    folder = imports / ".locks"
    _check_directory(folder, create=True)
    path = folder / f"{key}.lock"
    if os.path.lexists(path) and (_linked(path) or not path.is_file()):
        raise ArchiveImportError("导入锁文件不安全，请检查 imports/.locks。")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "r+b") as stream:
        if _linked(path):
            raise ArchiveImportError("导入锁文件被替换为链接。")
        if os.fstat(stream.fileno()).st_size == 0:
            stream.write(b"\0")
            stream.flush()
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        locked = False
        waiting = False
        try:
            while not locked:
                stream.seek(0)
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                except (BlockingIOError, PermissionError):
                    if time.monotonic() >= deadline:
                        raise ArchiveImportError("另一个任务正在导入相同 ZIP，请稍后重试。")
                    if not waiting:
                        _notify(callback, 15, "正在等待相同 ZIP 的导入任务")
                        waiting = True
                    # Short waits keep cancellation responsive; emit only in
                    # this rare contention path rather than during every read.
                    _notify(callback, 15, "正在等待相同 ZIP 的导入任务")
                    time.sleep(0.1)
            yield
        finally:
            if locked:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _member_path(info: zipfile.ZipInfo) -> tuple[str, ...]:
    raw = info.orig_filename
    if not isinstance(raw, str) or "\0" in raw or "\\" in raw or raw.startswith("/"):
        raise ArchiveImportError(f"ZIP 包含不安全路径：{raw!r}")
    name = raw[:-1] if info.is_dir() else raw
    parts = name.split("/")
    if (not name or len(name) > MAX_RELATIVE_CHARS or len(parts) > MAX_DEPTH
            or any(not part or part in (".", "..") for part in parts)):
        raise ArchiveImportError(f"ZIP 路径无效或过深：{raw!r}")
    for part in parts:
        if (part[-1] in (" ", ".") or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
                or len(part.encode("utf-16-le", errors="surrogatepass")) > 510
                or _RESERVED.match(unicodedata.normalize("NFKC", part))):
            raise ArchiveImportError(f"ZIP 文件名不兼容 Windows：{raw!r}")
    return tuple(parts)


def _members(archive: zipfile.ZipFile):
    entries = archive.infolist()
    if not entries or len(entries) > MAX_MEMBERS:
        raise ArchiveImportError("ZIP 为空或文件数量超过安全限制。")
    explicit = set()
    nodes = {}
    members = []
    total = compressed = 0
    for info in entries:
        parts = _member_path(info)
        key = tuple(unicodedata.normalize("NFC", part).casefold() for part in parts)
        if key in explicit:
            raise ArchiveImportError(f"ZIP 包含重复或大小写冲突路径：{info.orig_filename}")
        explicit.add(key)
        is_directory = info.is_dir()
        mode = info.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if (kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                or (kind == stat.S_IFDIR and not is_directory)
                or (kind == stat.S_IFREG and is_directory)
                or info.external_attr & 0x400
                or (info.external_attr & 0x10 and not is_directory)):
            raise ArchiveImportError(f"ZIP 包含链接或特殊文件：{info.orig_filename}")
        if info.flag_bits & (1 | 0x40) or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ArchiveImportError("ZIP 包含加密文件或不支持的压缩方式。")
        for depth in range(1, len(parts) + 1):
            prefix = key[:depth]
            spelling = parts[:depth]
            directory = depth != len(parts) or is_directory
            prior = nodes.get(prefix)
            if prior is not None and prior != (spelling, directory):
                raise ArchiveImportError(f"ZIP 包含目录/文件或 Windows 路径冲突：{info.orig_filename}")
            nodes[prefix] = (spelling, directory)
        if info.file_size < 0 or info.compress_size < 0 or info.file_size > MAX_MEMBER_BYTES:
            raise ArchiveImportError("ZIP 单个文件大小超过安全限制。")
        if is_directory and info.file_size:
            raise ArchiveImportError("ZIP 目录条目包含文件内容。")
        if info.file_size > max(1, info.compress_size) * MAX_EXPANSION_RATIO:
            raise ArchiveImportError("ZIP 压缩展开比例超过安全限制。")
        total += info.file_size
        compressed += info.compress_size
        if total > MAX_TOTAL_BYTES:
            raise ArchiveImportError("ZIP 总展开大小超过安全限制。")
        members.append((info, parts))
    if total > max(1, compressed) * MAX_EXPANSION_RATIO:
        raise ArchiveImportError("ZIP 总展开比例超过安全限制。")
    return members, total


def _fingerprint(stream, callback: Progress | None, *, start=0, end=15,
                 message="正在校验 ZIP 内容") -> str:
    total = os.fstat(stream.fileno()).st_size
    digest = hashlib.sha256()
    count = 0
    previous = -1
    while block := stream.read(CHUNK_BYTES):
        digest.update(block)
        count += len(block)
        progress = min(end - 1, start + count * (end - start) // max(1, total))
        if progress != previous:
            _notify(callback, progress, message)
            previous = progress
    return digest.hexdigest()


def _source_stat(stream):
    value = os.fstat(stream.fileno())
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def _reuse(destination: Path, digest: str) -> Path:
    try:
        _check_directory(destination)
        marker = destination / "import.json"
        if _linked(marker) or not marker.is_file() or marker.stat().st_size > 16384:
            raise ArchiveImportError("导入提交标记无效。")
        content = json.loads(marker.read_text(encoding="utf-8"))
        if (content.get("format") != _FORMAT or content.get("archive_sha256") != digest
                or content.get("payload") != "p" or content.get("complete") is not True):
            raise ArchiveImportError("导入提交标记不匹配。")
        payload = destination / "p"
        _check_directory(payload)
        count = 0
        for current, directories, files in os.walk(payload, followlinks=False, onerror=lambda error: (_ for _ in ()).throw(error)):
            for name in directories + files:
                member = Path(current) / name
                if _linked(member) or not (member.is_dir() or member.is_file()):
                    raise ArchiveImportError(f"已导入工作区包含链接或特殊文件：{member}")
                count += 1
                if count > MAX_MEMBERS * 10:
                    raise ArchiveImportError("已导入工作区文件数量异常。")
        return payload
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError) as exc:
        raise ArchiveImportError(f"已有 ZIP 工作区损坏，已保留处理结果，请手动检查：{destination}") from exc


def _extract(archive, members, total: int, payload: Path, callback: Progress | None):
    payload.mkdir(mode=0o700)
    written = 0
    previous = -1
    for info, parts in members:
        target = payload.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if info.is_dir():
            target.mkdir(exist_ok=True, mode=0o700)
            continue
        try:
            source = archive.open(info, "r")
        except (zipfile.BadZipFile, NotImplementedError) as exc:
            raise ArchiveImportError("ZIP 文件头损坏或压缩格式不受支持。") from exc
        with source, target.open("xb") as output:
            member_written = 0
            while True:
                try:
                    block = source.read(CHUNK_BYTES)
                except (zipfile.BadZipFile, EOFError, zlib.error) as exc:
                    raise ArchiveImportError("ZIP 文件内容损坏或不完整。") from exc
                if not block:
                    break
                member_written += len(block)
                written += len(block)
                if member_written > info.file_size or written > total or written > MAX_TOTAL_BYTES:
                    raise ArchiveImportError("ZIP 实际展开大小超过声明或安全限制。")
                output.write(block)
                progress = 15 + written * 80 // max(1, total)
                if progress != previous:
                    _notify(callback, progress, "正在导入 ZIP 到持久数据目录")
                    previous = progress
            if member_written != info.file_size:
                raise ArchiveImportError(f"ZIP 文件长度不完整：{info.orig_filename}")
    if written != total:
        raise ArchiveImportError("ZIP 实际展开总大小与声明不一致。")


def resolve_source(path, workspace_root=None, on_progress: Progress | None = None) -> Path:
    """Return a directory or import a ZIP without modifying the original.

    Validation errors raise ArchiveImportError. OS errors and progress-callback
    exceptions propagate; cancellation never leaves a partially committed cache.
    Same-content ZIPs reuse the same directory, including processing changes.
    """
    selected = _absolute(path)
    if selected.is_dir():
        return selected
    if not selected.is_file() or selected.suffix.casefold() != ".zip":
        raise ArchiveImportError("请选择采集数据文件夹或 ZIP 文件。")
    if _linked(selected):
        raise ArchiveImportError("不能从链接或重解析点导入 ZIP。")
    if workspace_root is None:
        from app_paths import DATA_ROOT
        workspace_root = DATA_ROOT
    imports = _absolute(workspace_root) / "imports"
    _check_directory(imports, create=True)
    _notify(on_progress, 0, "正在读取 ZIP")
    # Unbuffered reads are intentional: seeking within BufferedReader's cache
    # could otherwise re-hash old bytes after an in-place source rewrite.
    with selected.open("rb", buffering=0) as source:
        initial = _source_stat(source)
        digest = _fingerprint(source, on_progress)
        if _source_stat(source) != initial:
            raise ArchiveImportError("ZIP 在校验时发生变化，请关闭写入任务后重试。")
        key = digest[:24]
        destination = imports / key
        with _import_lock(imports, key, on_progress):
            if os.path.lexists(destination):
                payload = _reuse(destination, digest)
                _notify(on_progress, 100, "已复用 ZIP 的处理工作区")
                return payload
            # Keep staging shorter than the final 24-character directory. A
            # legal final Windows path must not fail only because of our
            # temporary prefix. mkdir remains exclusive; no existing path is
            # reused or swept.
            staging = imports / f".s-{uuid.uuid4().hex[:16]}"
            staging.mkdir(mode=0o700)
            committed = False
            try:
                source.seek(0)
                try:
                    archive = zipfile.ZipFile(source)
                except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
                    raise ArchiveImportError("ZIP 损坏、不完整或压缩格式不受支持。") from exc
                with archive:
                    members, total = _members(archive)
                    required = total + max(DISK_RESERVE_BYTES, total // 20)
                    if shutil.disk_usage(imports).free < required:
                        raise ArchiveImportError("持久数据目录磁盘空间不足，无法完整导入 ZIP。")
                    _extract(archive, members, total, staging / "p", on_progress)
                # File metadata alone cannot prove identity: in-place writes
                # can preserve both size and timestamps (especially Windows
                # creation time). Re-read the same open file before committing
                # its SHA-addressed payload. Cache hits do not need this pass.
                source.seek(0)
                if _fingerprint(source, on_progress, start=95, end=98,
                                message="正在复核 ZIP 完整性") != digest:
                    raise ArchiveImportError("ZIP 内容在导入时发生变化，请关闭写入任务后重试。")
                if _source_stat(source) != initial:
                    raise ArchiveImportError("ZIP 在导入时发生变化，请关闭写入任务后重试。")
                _notify(on_progress, 98, "正在提交导入工作区")
                marker = {"format": _FORMAT, "archive_sha256": digest, "payload": "p",
                          "complete": True, "member_count": len(members), "expanded_bytes": total}
                with (staging / "import.json").open("x", encoding="utf-8", newline="\n") as output:
                    json.dump(marker, output, ensure_ascii=False, sort_keys=True)
                    output.write("\n")
                    output.flush()
                    os.fsync(output.fileno())
                if os.path.lexists(destination):
                    raise ArchiveImportError("导入目标在提交前出现，请重试；已有工作区已保留。")
                staging.rename(destination)
                committed = True
                _notify(on_progress, 100, "ZIP 已导入，可开始处理")
                return destination / "p"
            finally:
                if not committed and staging.parent == imports and os.path.lexists(staging):
                    # Never sweep other jobs' staging folders or touch a link
                    # substituted at this exact path. Cleanup cannot mask the
                    # original error/cancellation.
                    try:
                        if not _linked(staging):
                            shutil.rmtree(staging)
                    except OSError:
                        pass
