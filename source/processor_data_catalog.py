"""Persistent processor sources and a seven-day, recoverable removal journal.

Explicit add is cheap: it registers a directory/ZIP, without importing, scanning
or validating that source. The processing pipeline remains the format authority.
sync_uploads recovers committed legacy imports only, without unpacking archives.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import uuid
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
        return len(self.participants) if self.participants else None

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


@dataclass(frozen=True)
class RemovalPlan:
    entry: Entry
    paths: tuple[str, ...]
    shared_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class RemovedEntry:
    id: str
    entry: Entry
    removed_at: str
    expires_at: str
    delete_files: bool
    paths: tuple[str, ...]

    @property
    def remaining_days(self) -> float:
        return max(0.0, (datetime.fromisoformat(self.expires_at) - datetime.now(timezone.utc)).total_seconds() / 86400)

    @property
    def can_restore(self) -> bool:
        return self.remaining_days > 0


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
        with self._write_lock():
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

    def plan_remove(self, entry_id: str) -> RemovalPlan:
        with self._write_lock():
            data = self._read()
            found = next((row for row in data['entries'] if row['id'] == entry_id), None)
            if found is None:
                raise CatalogError('条目已被移除，请刷新列表。')
            return self._plan_remove(found, data)

    def _plan_remove(self, found, data):
        entry = self._entry(found)
        primary = Path(entry.path)
        # A committed ZIP import is one unit: leave no import.json pointing at a missing p.
        marker = primary.parent / 'import.json'
        if primary.name == 'p' and primary.parent.parent.name == 'imports' and marker.is_file():
            self._check_path(marker)
            try:
                info = json.loads(marker.read_text(encoding='utf8')) if marker.stat().st_size <= 16384 else {}
                digest = info.get('archive_sha256', '')
                if (info.get('format') == 1 and info.get('complete') is True and info.get('payload') == 'p'
                        and isinstance(digest, str) and len(digest) == 64
                        and all(c in '0123456789abcdef' for c in digest) and primary.parent.name == digest[:24]):
                    primary = primary.parent
            except (ValueError, OSError, TypeError, AttributeError):
                pass
        paths = [primary] if os.path.lexists(primary) else []
        shared = []
        others = [row for row in data['entries'] if row['id'] != entry.id]
        if entry.archive:
            archive = Path(entry.archive)
            if os.path.lexists(archive) and not any(archive == p or archive.is_relative_to(p) for p in paths):
                if any(self._overlap(archive, Path(row['path'])) or
                       (row.get('archive') and self._overlap(archive, Path(row['archive']))) for row in others):
                    shared.append(str(archive))
                else:
                    paths.append(archive)
        for path in paths:
            self._check_removable(path, others)
        return RemovalPlan(entry, tuple(map(str, paths)), tuple(shared))

    @staticmethod
    def _overlap(a, b):
        return a == b or a.is_relative_to(b) or b.is_relative_to(a)

    @staticmethod
    def _check_path(path):
        if not path.is_absolute() or path != Path(os.path.abspath(path)):
            raise CatalogError('数据路径必须是规范绝对路径。')
        for item in (path, *path.parents):
            if os.path.lexists(item) and _linked(item):
                raise CatalogError('路径包含链接或连接点，只能移除条目：' + str(item))

    def _check_removable(self, path, others):
        self._check_path(path)
        protected = [self.path, self.path.parent, Path(__file__).resolve().parent,
                     Path(sys.executable).resolve().parent, Path.home()]
        if path == Path(path.anchor) or any(target == path or target.is_relative_to(path) for target in protected):
            raise CatalogError('该路径包含程序或目录索引，不能移除文件，请选择仅移除条目。')
        if '.qaas-recycle' in (part.casefold() for part in path.parts):
            raise CatalogError('不能移除恢复区中的文件。')
        for other in others:
            if self._overlap(path, Path(other['path'])) or (other.get('archive') and self._overlap(path, Path(other['archive']))):
                raise CatalogError('该路径与其他数据条目共用文件，请先整理条目或仅移除条目。')
        if path.is_dir():
            for current, directories, files in os.walk(path, followlinks=False):
                for name in directories + files:
                    item = Path(current) / name
                    if _linked(item) or name.casefold() == '.qaas-recycle':
                        raise CatalogError('目录包含链接或恢复区，只能移除条目：' + str(item))
        elif not path.is_file():
            raise CatalogError('只支持移除普通数据文件或文件夹。')

    def _trash_path(self, original, removal_id, index):
        owner = hashlib.sha256(str(self.path).encode('utf8')).hexdigest()[:16]
        return Path(original).parent / '.qaas-recycle' / owner / removal_id / str(index)

    def _validate_moves(self, row):
        identifier = row['id']
        if len(identifier) != 32 or any(c not in '0123456789abcdef' for c in identifier):
            raise CatalogError('恢复记录标识无效。')
        for index, move in enumerate(row['moves']):
            original, stored = Path(move['original']), Path(move['stored'])
            self._check_path(original); self._check_path(stored)
            if stored != self._trash_path(original, identifier, index):
                raise CatalogError('恢复文件位置不匹配，未修改文件。')
            owner = stored.parent / 'owner.json'
            self._check_path(owner)
            if not owner.is_file() or json.loads(owner.read_text(encoding='utf8')) != dict(catalog=str(self.path), removal_id=identifier):
                raise CatalogError('恢复区标识不匹配，未修改文件。')

    def _create_storage(self, row):
        for move in row['moves']:
            stored = Path(move['stored'])
            self._check_path(stored)
            stored.parent.mkdir(parents=True, exist_ok=True)
            owner = stored.parent / 'owner.json'
            self._check_path(owner)
            content = dict(catalog=str(self.path), removal_id=row['id'])
            if owner.exists():
                if json.loads(owner.read_text(encoding='utf8')) != content:
                    raise CatalogError('恢复区被其他任务占用。')
            else:
                with owner.open('x', encoding='utf8') as stream:
                    json.dump(content, stream); stream.flush(); os.fsync(stream.fileno())
            if os.path.lexists(stored):
                raise CatalogError('恢复区目标已存在。')

    def _rollback_moves(self, row, *, restore):
        self._validate_moves(row)
        for move in reversed(row['moves']):
            source = Path(move['original'] if restore else move['stored'])
            target = Path(move['stored'] if restore else move['original'])
            if os.path.lexists(source):
                if os.path.lexists(target):
                    raise CatalogError('恢复操作遇到同名文件，原文件及恢复区均保留：' + str(target))
                source.rename(target)

    def remove(self, entry_id: str, delete_files: bool = False) -> bool:
        """Keep the snapshot and optionally its exact files recoverable for seven days."""
        with self._write_lock():
            data = self._read()
            found = next((row for row in data['entries'] if row['id'] == entry_id), None)
            if found is None:
                return False
            paths = self._plan_remove(found, data).paths if delete_files else ()
            removed_at = datetime.now(timezone.utc)
            identifier = uuid.uuid4().hex
            row = dict(id=identifier, entry=found, removed_at=removed_at.isoformat(),
                expires_at=(removed_at + timedelta(days=7)).isoformat(), delete_files=bool(delete_files), status='removing',
                moves=[dict(original=path, stored=str(self._trash_path(path, identifier, index))) for index, path in enumerate(paths)])
            self._create_storage(row)
            data['removed'].append(row)
            self._save(data)  # Journal before any rename; crashes roll back on next access.
            try:
                for move in row['moves']:
                    Path(move['original']).rename(move['stored'])
                data['entries'] = [item for item in data['entries'] if item['id'] != entry_id]
                data['tombstones'][_normal(found['path'])[1]] = _now()
                row['status'] = 'removed'
                self._save(data)
            except Exception:
                self._rollback_moves(row, restore=False)
                data = self._read()
                data['removed'] = [item for item in data['removed'] if item['id'] != identifier]
                self._save(data)
                raise
            return True

    def list_removed(self) -> list[RemovedEntry]:
        with self._write_lock():
            data = self._read()
        return [RemovedEntry(row['id'], self._entry(row['entry']), row['removed_at'], row['expires_at'],
            row['delete_files'], tuple(move['original'] for move in row['moves']))
            for row in sorted(data['removed'], key=lambda value: value['removed_at'], reverse=True)]

    def restore(self, removal_id: str) -> Entry:
        with self._write_lock():
            data = self._read()
            row = next((item for item in data['removed'] if item['id'] == removal_id), None)
            if row is None or datetime.fromisoformat(row['expires_at']) <= datetime.now(timezone.utc):
                raise CatalogError('已超过7天恢复期限或该条目已经恢复。')
            entry = self._entry(row['entry'])
            if any(_normal(item['path'])[1] == _normal(entry.path)[1] for item in data['entries']):
                raise CatalogError('原路径已有数据条目，请先移除重复条目后再恢复。')
            self._validate_moves(row)
            for move in row['moves']:
                original, stored = Path(move['original']), Path(move['stored'])
                if os.path.lexists(original):
                    raise CatalogError('原路径已有文件，未覆盖，请先移动同名文件后重试：' + str(original))
                if not os.path.lexists(stored):
                    raise CatalogError('恢复文件已丢失，未修改原路径：' + str(stored))
                if not original.parent.is_dir():
                    raise CatalogError('原父目录已不存在，请恢复父目录后重试：' + str(original.parent))
            row['status'] = 'restoring'; self._save(data)
            try:
                for move in row['moves']:
                    Path(move['stored']).rename(move['original'])
                data['entries'].append(asdict(entry))
                data['tombstones'].pop(_normal(entry.path)[1], None)
                data['removed'] = [item for item in data['removed'] if item['id'] != removal_id]
                self._save(data)
            except Exception:
                self._rollback_moves(row, restore=True)
                data = self._read()
                pending = next(item for item in data['removed'] if item['id'] == removal_id)
                pending['status'] = 'removed'; self._save(data)
                raise
            return entry

    def _purge_files(self, row):
        self._validate_moves(row)
        # Paths are recomputed from originals/catalog/id and owner-checked above.
        for move in row['moves']:
            stored = Path(move['stored'])
            if stored.is_dir():
                shutil.rmtree(stored)
            elif os.path.lexists(stored):
                stored.unlink()

    def purge_expired(self) -> int:
        with self._write_lock():
            data = self._read()
            expired = [row for row in data['removed'] if datetime.fromisoformat(row['expires_at']) <= datetime.now(timezone.utc)]
            return self._purge_rows(data, expired, status='purging')

    def purge_removed(self, removal_ids: list[str] | None = None) -> int:
        """Permanently clear confirmed removals, including unexpired ones.

        None clears all current removals; an explicit list clears only those IDs.
        Entry-only removals have no moved files, so originals stay untouched.
        """
        if removal_ids is not None and (not isinstance(removal_ids, list)
                                       or any(not isinstance(value, str) for value in removal_ids)):
            raise ValueError('永久删除需指定恢复记录标识列表。')
        selected = set(removal_ids) if removal_ids is not None else None
        with self._write_lock():
            data = self._read()
            rows = [row for row in data['removed'] if selected is None or row['id'] in selected]
            return self._purge_rows(data, rows, status='purging_manual')

    def _purge_rows(self, data, rows, *, status):
        for row in rows:
            row['status'] = status; self._save(data)
            self._purge_files(row)
            data['removed'] = [item for item in data['removed'] if item['id'] != row['id']]
            self._save(data)
        return len(rows)

    def recover_pending(self):
        with self._write_lock():
            pass

    def _recover_pending_locked(self):
        data = self._read()
        changed = False
        for row in list(data['removed']):
            status = row.get('status', 'removed')
            if status == 'removed':
                continue
            if status in ('purging', 'purging_manual'):
                if status == 'purging' and datetime.fromisoformat(row['expires_at']) > datetime.now(timezone.utc):
                    raise CatalogError('恢复区清理状态无效，未删除文件。')
                self._purge_files(row)
                data['removed'].remove(row)
            elif status in ('removing', 'restoring'):
                self._rollback_moves(row, restore=status == 'restoring')
                if status == 'removing':
                    data['removed'].remove(row)
                else:
                    row['status'] = 'removed'
            else:
                raise CatalogError('恢复区操作状态无效。')
            changed = True
        if changed:
            self._save(data)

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
            return {'version': 1, 'entries': [], 'tombstones': {}, 'removed': []}
        try:
            if self.path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError('索引文件过大')
            data = json.loads(self.path.read_text(encoding='utf-8-sig'))
            if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('entries'), list) or not isinstance(data.get('tombstones'), dict):
                raise ValueError('索引格式无效')
            data.setdefault('removed', [])
            if not isinstance(data['removed'], list):
                raise ValueError('恢复记录格式无效')
            for removed in data['removed']:
                self._entry(removed['entry'])
                for field in ('removed_at', 'expires_at'):
                    if datetime.fromisoformat(removed[field]).tzinfo is None:
                        raise ValueError('恢复时间必须带时区')
                if not isinstance(removed['moves'], list):
                    raise ValueError('恢复路径无效')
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
                    self._recover_pending_locked()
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
