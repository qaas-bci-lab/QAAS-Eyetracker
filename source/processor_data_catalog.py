"""Persistent processor source list. Removing an entry never removes its data.

Explicit add is cheap: it registers a directory/ZIP, without importing, scanning
or validating that source. The processing pipeline remains the format authority.
sync_uploads recovers committed legacy imports only, without unpacking archives.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Iterable


class CatalogError(RuntimeError):
    pass


def _normal(path) -> tuple[str, str]:
    value = os.fspath(path)
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ValueError('数据路径不能为空。')
    absolute = os.path.realpath(os.path.abspath(os.path.expanduser(value)))
    return absolute, os.path.normcase(absolute)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def _linked(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


@dataclass(frozen=True)
class Entry:
    id: str
    path: str
    name: str
    source: str
    added_at: str
    updated_at: str
    archive: str | None = None
    mode: str = 'unknown'
    participants: tuple[str, ...] = ()
    record_count: int | None = None
    kind: str = 'directory'

    @property
    def available(self) -> bool:
        """Filesystem availability only; this is not a ZIP/session validation."""
        try:
            path = Path(self.path)
            return path.is_file() if self.kind == 'zip' else path.is_dir()
        except OSError:
            return False

    @property
    def participant_count(self) -> int | None:
        return len(self.participants) if self.participants or self.record_count is not None else None

    @property
    def summary(self) -> str:
        if self.mode == 'unknown' and self.record_count is None and not self.participants:
            return '待扫描'
        label = {'experiment': '实验', 'test': '测试', 'mixed': '实验和测试', 'unknown': '类型待确认'}[self.mode]
        if self.participant_count is not None:
            label += f' · {self.participant_count} 人'
        if self.record_count is not None:
            label += f' · {self.record_count} 条记录'
        return label


CatalogEntry = Entry
_locks_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}
_MODES = {'experiment', 'test', 'mixed', 'unknown'}
_SKIP = {'processed', 'processing_results', 'test_processed', 'test_batch_results', 'backups', 'post_calibration'}


class ProcessorDataCatalog:
    def __init__(self, catalog_path=None):
        if catalog_path is None:
            from app_paths import DATA_ROOT
            catalog_path = Path(DATA_ROOT) / 'data_catalog.json'
        absolute, key = _normal(catalog_path)
        self.path = Path(absolute)
        with _locks_guard:
            self._lock = _locks.setdefault(key, threading.RLock())

    def list_entries(self) -> list[Entry]:
        with self._lock:
            data = self._read()
        return sorted((self._entry(row) for row in data['entries']), key=lambda item: item.updated_at, reverse=True)

    def query(self, text: str = '', *, mode: str | None = None, source: str | None = None,
              available: bool | None = None, include_unknown: bool = True) -> list[Entry]:
        """experiment/test include mixed sources and, by default, unscanned ones."""
        if mode is not None and mode not in _MODES:
            raise ValueError('未知的数据类型。')
        words = str(text).casefold().split()
        result = []
        for entry in self.list_entries():
            if mode and entry.mode != mode and not (mode in ('experiment', 'test') and entry.mode == 'mixed'):
                if not (include_unknown and entry.mode == 'unknown'):
                    continue
            if source is not None and entry.source != source:
                continue
            if available is not None and entry.available != available:
                continue
            haystack = ' '.join((entry.name, entry.path, entry.source, entry.added_at, entry.updated_at,
                                 entry.archive or '', entry.summary, *entry.participants)).casefold()
            if all(word in haystack for word in words):
                result.append(entry)
        return result

    def add(self, path, *, name: str | None = None, source: str = 'manual', archive=None,
            mode: str | None = None, participants: Iterable[str] | None = None,
            record_count: int | None = None) -> Entry:
        """Register/update an explicit choice, including re-adding a removed path.

        No resolve_source, JSON session scan, model or video read occurs here.
        Passing an existing import_root after upload is the same operation.
        """
        absolute, key = _normal(path)
        if mode is not None and mode not in _MODES:
            raise ValueError('数据类型必须是 experiment/test/mixed/unknown。')
        if record_count is not None and (isinstance(record_count, bool) or not isinstance(record_count, int) or record_count < 0):
            raise ValueError('记录数必须是非负整数。')
        if not isinstance(source, str) or not source.strip():
            raise ValueError('数据来源不能为空。')
        if isinstance(participants, str):
            participants = (participants,)
        people = tuple(dict.fromkeys(str(item) for item in participants if str(item).strip())) if participants is not None else None
        archive_path = _normal(archive)[0] if archive is not None else None
        with self._write_lock():
            data = self._read()
            old = next((row for row in data['entries'] if _normal(row['path'])[1] == key), None)
            default_name = name
            if name is None and old is None and source == 'upload' and Path(absolute).name == 'p':
                identifier = Path(archive_path).stem if archive_path else Path(absolute).parent.name
                default_name = '已接收数据 ' + identifier[:12]
            entry = self._make(absolute, key, old, name=default_name, source=source.strip(), archive=archive_path,
                               mode=mode, participants=people, record_count=record_count)
            data['entries'] = [row for row in data['entries'] if _normal(row['path'])[1] != key] + [asdict(entry)]
            data['tombstones'].pop(key, None)
            self._save(data)
            return entry

    def remove(self, entry_id: str) -> bool:
        """Remove from the list only. Preserve a tombstone for automatic sync."""
        with self._write_lock():
            data = self._read()
            found = next((row for row in data['entries'] if row['id'] == entry_id), None)
            if found is None:
                return False
            data['entries'] = [row for row in data['entries'] if row['id'] != entry_id]
            data['tombstones'][_normal(found['path'])[1]] = _now()
            self._save(data)
            return True

    def sync_uploads(self, uploads_root) -> list[Entry]:
        """Idempotently discover root/imports/<hash>/import.json + p, or an
        imports directory passed directly. Never scan the whole disk or unzip.
        Existing entries/tombstones are left alone. Explicit add re-enables one.
        """
        root = Path(_normal(uploads_root)[0])
        imports = root if root.name.casefold() == 'imports' else root / 'imports'
        if not imports.is_dir() or _linked(imports):
            return []
        with self._lock:
            data = self._read()
            known = {_normal(row['path'])[1] for row in data['entries']} | set(data['tombstones'])
        candidates = []
        for folder in sorted(imports.iterdir()):
            if not folder.is_dir() or _linked(folder) or folder.name.startswith('.'):
                continue
            marker = folder / 'import.json'
            try:
                if _linked(marker) or marker.stat().st_size > 1024 * 1024:
                    continue
                info = json.loads(marker.read_text(encoding='utf-8-sig'))
                if not isinstance(info, dict) or info.get('complete') is not True or info.get('payload') != 'p':
                    continue
                digest = info.get('archive_sha256', '')
                if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                    continue
                payload, key = _normal(folder / 'p')
                if _linked(folder / 'p') or Path(payload).parent != folder.resolve():
                    continue
                if key in known:
                    continue
                archive = imports.parent / 'archives' / (digest + '.zip')
                archive_path = str(archive) if archive.is_file() else None
                mode, people, count = self._overview(Path(payload))
                label = (people[0] + ' · ' if people else '') + '已导入数据 ' + digest[:8]
                candidates.append((payload, key, archive_path, mode, people, count, label))
                known.add(key)
            except (OSError, UnicodeError, ValueError):
                continue  # In-progress/broken legacy markers never erase the list.
        added = []
        if candidates:
            with self._write_lock():
                data = self._read()
                keys = {_normal(row['path'])[1] for row in data['entries']}
                for payload, key, archive, mode, people, count, label in candidates:
                    if key in keys or key in data['tombstones']:
                        continue  # A UI removal while overview was read wins.
                    entry = self._make(payload, key, None, name=label, source='upload', archive=archive,
                                       mode=mode, participants=people, record_count=count)
                    data['entries'].append(asdict(entry)); added.append(entry); keys.add(key)
                if added:
                    self._save(data)
        return added

    @staticmethod
    def _make(path, key, old, *, name, source, archive, mode, participants, record_count):
        old = old or {}
        current = _now()
        return Entry(id=old.get('id') or hashlib.sha256(key.encode('utf-8')).hexdigest()[:24], path=path,
            name=str(name).strip() if name is not None and str(name).strip() else old.get('name') or Path(path).name or path,
            source=source, added_at=old.get('added_at', current), updated_at=current,
            archive=archive if archive is not None else old.get('archive'),
            mode=mode if mode is not None else old.get('mode', 'unknown'),
            participants=tuple(participants) if participants is not None else tuple(old.get('participants', ())),
            record_count=record_count if record_count is not None else old.get('record_count'),
            kind=old.get('kind') or ('zip' if Path(path).suffix.casefold() == '.zip' and not Path(path).is_dir() else 'directory'))

    @staticmethod
    def _overview(payload: Path):
        modes, people, count = set(), set(), 0
        if not payload.is_dir():
            return 'unknown', (), None
        for current, directories, files in os.walk(payload, followlinks=False):
            directories[:] = [name for name in directories if not name.startswith('.') and name.casefold() not in _SKIP
                              and not _linked(Path(current) / name)]
            if 'session.json' not in files:
                continue
            directories[:] = []  # No post-calibration/frames/processed recursion.
            count += 1
            try:
                path = Path(current) / 'session.json'
                if _linked(path) or path.stat().st_size > 16 * 1024 * 1024:
                    continue
                metadata = json.loads(path.read_text(encoding='utf-8-sig'))
                if metadata.get('mode') in ('experiment', 'test'):
                    modes.add(metadata['mode'])
                person = metadata.get('participant') or {}
                identifier = str(person.get('participant_id') or person.get('id') or '').strip()
                name = str(person.get('name') or '').strip()
                if identifier or name:
                    people.add(' '.join(value for value in (identifier, name) if value))
            except (OSError, UnicodeError, ValueError, TypeError, AttributeError):
                continue
        mode = 'mixed' if len(modes) > 1 else next(iter(modes), 'unknown')
        return mode, tuple(sorted(people)), count or None

    @staticmethod
    def _entry(row) -> Entry:
        fields = {name: row[name] for name in Entry.__dataclass_fields__ if name in row}
        fields['participants'] = tuple(row.get('participants', ()))
        return Entry(**fields)

    def _read(self):
        if not self.path.exists():
            return {'version': 1, 'entries': [], 'tombstones': {}}
        try:
            if self.path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError('索引文件过大')
            data = json.loads(self.path.read_text(encoding='utf-8-sig'))
            if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('entries'), list) or not isinstance(data.get('tombstones'), dict):
                raise ValueError('索引格式无效')
            ids, paths = set(), set()
            for row in data['entries']:
                entry = self._entry(row)
                if entry.mode not in _MODES or entry.kind not in ('directory', 'zip') or entry.id in ids:
                    raise ValueError('索引条目无效')
                if any(not isinstance(value, str) or not value for value in
                       (entry.id, entry.path, entry.name, entry.source, entry.added_at, entry.updated_at)):
                    raise ValueError('索引条目缺少文字信息')
                if any(not isinstance(value, str) for value in entry.participants):
                    raise ValueError('索引人员信息无效')
                if entry.record_count is not None and (type(entry.record_count) is not int or entry.record_count < 0):
                    raise ValueError('索引记录数无效')
                key = _normal(entry.path)[1]
                if key in paths:
                    raise ValueError('索引路径重复')
                ids.add(entry.id); paths.add(key)
            return data
        except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
            raise CatalogError(f'无法读取数据目录列表，原文件未修改：{self.path}') from error

    @contextmanager
    def _write_lock(self):
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.with_name(self.path.name + '.lock').open('a+b') as lock:
                lock.seek(0, os.SEEK_END)
                if lock.tell() == 0:
                    lock.write(b'\0'); lock.flush()
                deadline = time.monotonic() + 5
                while True:
                    try:
                        if os.name == 'nt':
                            import msvcrt
                            lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise CatalogError('数据目录列表正由另一个窗口更新，请稍后重试。')
                        time.sleep(.05)
                try:
                    yield
                finally:
                    if os.name == 'nt':
                        import msvcrt
                        lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _save(self, data):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='\n', prefix='.catalog-', suffix='.tmp',
                                             dir=self.path.parent, delete=False) as output:
                temporary = Path(output.name)
                json.dump(data, output, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
                output.write('\n'); output.flush(); os.fsync(output.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
