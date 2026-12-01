"""Private-network/USB ZIP receiving for the processor; no inference or Qt dependency."""
from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import urllib.parse
import uuid

DISCOVERY_PORT = 45871
HTTP_PORT = 45872
_NETWORKS = tuple(ipaddress.ip_network(value) for value in
                  ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8', '169.254.0.0/16'))


def private_peer(address):
    try:
        value = ipaddress.ip_address(address)
        return any(value in network for network in _NETWORKS)
    except ValueError:
        return False


def _sha(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def upload_root(data_root=None):
    """Prefer program/data, then the installation's existing writable data root."""
    if data_root is not None:
        candidates = [Path(data_root) / 'uploads']
    else:
        from app_paths import DATA_ROOT, SOURCE_ROOT
        program = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else SOURCE_ROOT
        candidates = [program / 'data' / 'uploads', DATA_ROOT / 'uploads']
    error = None
    for candidate in dict.fromkeys(path.resolve() for path in candidates):
        probe = candidate / ('.write-' + uuid.uuid4().hex)
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            with probe.open('xb') as output:
                output.write(b'qaas')
            probe.unlink()
            return candidate
        except OSError as cause:
            error = cause
    raise OSError('接收目录不可写，请检查处理端数据目录权限') from error


def find_adb(explicit=None):
    from app_paths import RESOURCE_ROOT, SOURCE_ROOT
    program = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else SOURCE_ROOT
    names = [explicit, os.environ.get('QAAS_ADB_PATH')]
    names += [root / 'tools' / 'adb' / 'adb.exe' for root in (program, RESOURCE_ROOT)]
    names += [root / 'platform-tools' / 'adb.exe' for root in (program, RESOURCE_ROOT)]
    names += [SOURCE_ROOT / 'android/python_client/.packaging/toolchains/windows/sdk/platform-tools/adb.exe',
              shutil.which('adb')]
    return next((Path(name).resolve() for name in names if name and Path(name).is_file()), None)


def _sessions(root):
    """Count primary records; stop at session roots so post-calibration is not a new session."""
    modes = set()
    count = 0
    for current, directories, files in os.walk(root, followlinks=False):
        directories[:] = [name for name in directories if not name.startswith('.')
                          and name.casefold() not in ('processed', 'processing_results', 'test_processed', 'test_batch_results', 'backups')
                          and not (Path(current) / name).is_symlink()]
        if 'session.json' not in files:
            continue
        directories[:] = []
        meta = json.loads((Path(current) / 'session.json').read_text(encoding='utf-8-sig'))
        if not isinstance(meta, dict):
            raise ValueError('会话元数据格式无效')
        modes.add('test' if meta.get('mode') == 'test' else 'experiment')
        count += 1
    if not count:
        raise ValueError('ZIP 中未找到采集记录 session.json')
    return count, sorted(modes)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class ProcessorTransfer:
    """One app-owned server. Drain ``events`` from the UI thread; never invoke widgets here."""
    def __init__(self, *, data_root=None, adb_path=None, http_port=HTTP_PORT,
                 discovery_port=DISCOVERY_PORT, host='0.0.0.0', usb=True):
        self.events = queue.Queue()
        self._data_root = data_root
        self._adb_path = adb_path
        self.http_port = http_port
        self.discovery_port = discovery_port
        self.host = host
        self.usb = usb
        self.token = secrets.token_urlsafe(32)
        self.instance_id = str(uuid.uuid4())
        self.name = socket.gethostname()
        self.root = None
        self._stopped = threading.Event()
        self._upload = threading.Lock()
        self._server = None
        self._udp = None
        self._usb_thread = None
        self._cleanup_thread = None
        self._connections = set()
        self._connections_lock = threading.Lock()
        self._owned_reverses = set()
        self._last_status = None
        self._discovery_error = ''

    def _event(self, kind, **values):
        self.events.put(dict(kind=kind, **values))

    def _status(self, message):
        if self._discovery_error:
            message += '；局域网搜索不可用，请检查45871端口占用'
        if message != self._last_status:
            self._last_status = message
            self._event('status', message=message)

    def health(self):
        return dict(service='qaas-processor', version=1, name=self.name,
                    port=self.http_port, token=self.token, instance_id=self.instance_id)

    def start(self):
        if self._server is not None:
            return
        self.root = upload_root(self._data_root)
        (self.root / 'archives').mkdir(exist_ok=True)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass  # Authorization tokens and filenames never go to HTTP logs.

            def _reply(self, status, payload):
                body = json.dumps(payload, ensure_ascii=False).encode('utf8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass  # A disconnected tablet can retry the same content hash.

            def _private(self):
                if private_peer(self.client_address[0]):
                    return True
                self._reply(403, dict(ok=False, error='仅允许本机和局域网连接'))
                return False

            def do_GET(self):
                if not self._private():
                    return
                if self.path == '/api/health':
                    self._reply(200, owner.health())
                else:
                    self._reply(404, dict(ok=False, error='接口不存在'))

            def do_POST(self):
                if not self._private():
                    return
                if self.path != '/api/upload':
                    self._reply(404, dict(ok=False, error='接口不存在'))
                    return
                if not hmac.compare_digest(self.headers.get('Authorization', '').encode('utf8'),
                                           ('Bearer ' + owner.token).encode('ascii')):
                    self._reply(401, dict(ok=False, error='接收凭据已失效，请重新搜索电脑'))
                    return
                if not owner._upload.acquire(blocking=False):
                    self._reply(409, dict(ok=False, error='另一份数据正在接收，请稍后重试'))
                    return
                temporary = None
                try:
                    if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/zip':
                        raise ValueError('请使用 application/zip 和明确的 Content-Length')
                    length_text = self.headers.get('Content-Length', '')
                    if not re.fullmatch(r'[0-9]+', length_text) or not 0 < int(length_text) <= 64 * 1024**3:
                        raise ValueError('ZIP 长度无效或超过64GiB')
                    length = int(length_text)
                    expected = self.headers.get('X-QAAS-SHA256', '').lower()
                    if not re.fullmatch(r'[0-9a-f]{64}', expected):
                        raise ValueError('ZIP SHA256 缺失或无效')
                    filename = urllib.parse.unquote_plus(self.headers.get('X-QAAS-Filename', ''), encoding='utf8', errors='strict')
                    if (not filename.lower().endswith('.zip') or len(filename) > 240
                            or any(character in filename for character in '/\\:\x00\r\n')):
                        raise ValueError('ZIP 文件名无效')
                    if shutil.disk_usage(owner.root).free < length + 128 * 1024**2:
                        raise OSError('接收目录磁盘空间不足')
                    temporary = owner.root / 'archives' / ('.upload-' + uuid.uuid4().hex + '.part')
                    digest = hashlib.sha256()
                    remaining = length
                    self.connection.settimeout(30)
                    with owner._connections_lock:
                        owner._connections.add(self.connection)
                    owner._event('receiving', filename=filename, bytes=length)
                    with temporary.open('xb') as output:
                        while remaining:
                            if owner._stopped.is_set():
                                raise InterruptedError('接收已停止')
                            block = self.rfile.read(min(1024 * 1024, remaining))
                            if not block:
                                raise ValueError('ZIP 传输未完成，请重试')
                            output.write(block)
                            digest.update(block)
                            remaining -= len(block)
                        output.flush()
                        os.fsync(output.fileno())
                    if not hmac.compare_digest(digest.hexdigest(), expected):
                        raise ValueError('ZIP SHA256 不一致，请重新发送')
                    archive = owner.root / 'archives' / (expected + '.zip')
                    reused = archive.exists()
                    if reused:
                        if not archive.is_file() or _sha(archive) != expected:
                            raise ValueError('已接收档案校验失败，未覆盖原文件')
                        temporary.unlink()
                    else:
                        temporary.replace(archive)
                    temporary = None
                    from processor_archive import resolve_source
                    def progress(percent, message):
                        if owner._stopped.is_set():
                            raise InterruptedError('导入已停止，ZIP 已保留')
                        owner._event('importing', percent=percent, message=message)
                    imported = resolve_source(archive, workspace_root=owner.root, on_progress=progress)
                    count, modes = _sessions(imported)
                    result = dict(ok=True, archive=str(archive), import_root=str(imported), session_count=count)
                    owner._event('received', **result, filename=filename, modes=modes, reused=reused)
                    self._reply(200, result)
                except (OSError, ValueError, UnicodeError) as cause:
                    owner._event('error', message=str(cause))
                    self._reply(400, dict(ok=False, error=str(cause)))
                except Exception:
                    owner._event('error', message='导入失败，原 ZIP 已保留，可重新发送')
                    self._reply(500, dict(ok=False, error='导入失败，原 ZIP 已保留，可重新发送'))
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
                    with owner._connections_lock:
                        owner._connections.discard(self.connection)
                    owner._upload.release()

        self._server = _Server((self.host, self.http_port), Handler)
        self.http_port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, kwargs={'poll_interval': .2}, daemon=True,
                         name='qaas-transfer-http').start()
        try:
            self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._udp.bind((self.host, self.discovery_port))
            self.discovery_port = self._udp.getsockname()[1]
            self._udp.settimeout(.5)
            threading.Thread(target=self._discover, daemon=True, name='qaas-transfer-discovery').start()
        except OSError as cause:
            if self._udp is not None:
                self._udp.close()
                self._udp = None
            self._event('error', message='局域网搜索不可用：' + str(cause))
            self._discovery_error = str(cause)
        self._status('平板接收已开启，保存到 ' + str(self.root))
        if self.usb:
            self._adb_path = find_adb(self._adb_path)
            if self._adb_path is None:
                self._status('局域网接收已开启；未找到ADB，USB接收不可用')
            else:
                self._usb_thread = threading.Thread(target=self._usb_loop, daemon=True, name='qaas-transfer-usb')
                self._usb_thread.start()

    def _discover(self):
        while not self._stopped.is_set():
            try:
                payload, address = self._udp.recvfrom(2048)
                if not private_peer(address[0]):
                    continue
                request = json.loads(payload)
                if request.get('service') == 'qaas-capture' and request.get('version') == 1:
                    self._udp.sendto(json.dumps(self.health()).encode('utf8'), address)
            except socket.timeout:
                continue
            except (OSError, ValueError, AttributeError):
                if self._stopped.is_set():
                    return

    def _adb(self, *arguments):
        result = subprocess.run([str(self._adb_path), *arguments], capture_output=True, text=True,
                                encoding='utf8', errors='replace', timeout=5,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        if result.returncode:
            raise OSError('ADB连接失败，请检查USB调试授权')
        return result.stdout

    def _mappings(self, serial):
        return {tuple(parts[-2:]) for line in self._adb('-s', serial, 'reverse', '--list').splitlines()
                if len(parts := line.split()) >= 2}

    def _usb_loop(self):
        endpoint = f'tcp:{HTTP_PORT}'
        while not self._stopped.is_set():
            try:
                rows = [line.split() for line in self._adb('devices').splitlines()[1:] if line.strip()]
                connected = 0
                unauthorized = False
                for fields in rows:
                    if self._stopped.is_set():
                        break
                    if len(fields) < 2 or fields[0].startswith('emulator-'):
                        continue
                    serial, state = fields[:2]
                    if state == 'unauthorized':
                        unauthorized = True
                        continue
                    if state != 'device':
                        continue
                    mappings = self._mappings(serial)
                    pair = (endpoint, f'tcp:{self.http_port}')
                    if pair not in mappings:
                        if any(item[0] == endpoint for item in mappings):
                            self._event('error', message='USB接收端口已被其他程序占用，未更改已有映射')
                            continue
                        self._adb('-s', serial, 'reverse', '--no-rebind', *pair)
                        self._owned_reverses.add((serial, *pair))
                    connected += 1
                self._status('USB已连接，可在平板发送到电脑' if connected else
                             '请在平板确认“允许USB调试”授权' if unauthorized else
                             '局域网接收已开启；USB等待已授权平板')
            except (OSError, subprocess.SubprocessError):
                self._status('局域网接收已开启；USB连接失败，请检查调试授权')
            self._stopped.wait(5)

    def stop(self):
        """Return immediately; the owned cleanup thread finishes exact reverse removals."""
        if self._cleanup_thread is not None:
            return
        self._stopped.set()
        with self._connections_lock:
            for connection in tuple(self._connections):
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def cleanup():
            if self._udp is not None:
                self._udp.close()
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
            if self._usb_thread is not None:
                self._usb_thread.join()
            for serial, source, destination in tuple(self._owned_reverses):
                try:
                    if (source, destination) in self._mappings(serial):
                        self._adb('-s', serial, 'reverse', '--remove', source)
                except (OSError, subprocess.SubprocessError):
                    pass
        self._cleanup_thread = threading.Thread(target=cleanup, name='qaas-transfer-close')
        self._cleanup_thread.start()

    def wait_closed(self, timeout=10):
        if self._cleanup_thread is not None:
            self._cleanup_thread.join(timeout)
