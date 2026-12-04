"""Loopback-only gallery with persistent filters and revision controls."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from functools import lru_cache
from io import BytesIO
import errno
import json
import mimetypes
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import tempfile
import time
from urllib.parse import parse_qs, unquote, urlparse
import uuid
import webbrowser
import numpy as np
from filelock import FileLock
from PIL import Image, ImageOps
import requests
from . import ai, jobs
from .common import ROOT, digest, inside, read_json, source_path, write_json
from .geometry import GEOMETRY_DEFAULTS, apply_geometry, geometry_active
from .render import CAMERA_JPEG, render, resize_to_edge, sidecar_geometry
from .jobs import (filter_list, get_filter, get_item, load_job, render_version,
                   save_filter, select_version, render_live_preview)
from .xmp import schema, defaults, validate, write_xmp

API_VERSION = 11


@lru_cache(maxsize=64)
def thumbnail(path, fingerprint):
    with Image.open(path) as image:
        image.draft('RGB', (480, 480))
        image = ImageOps.exif_transpose(image).convert('RGB')
        image.thumbnail((480, 480), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        image.save(buffer, 'JPEG', quality=82, icc_profile=image.info.get('icc_profile'))
        return buffer.getvalue()


@lru_cache(maxsize=8)
def _neutral_jpeg(raw, source_hash, modified_ns, size, geometry, edge):
    if digest(raw) != source_hash:
        raise ValueError('原始 RAW 已变化，请更新照片任务。')
    settings = validate(dict(zip(GEOMETRY_DEFAULTS, geometry)))
    with tempfile.TemporaryDirectory(prefix='colorist-compare-') as temporary:
        sidecar = Path(temporary) / 'neutral.xmp'
        image = Path(temporary) / 'neutral.jpg'
        write_xmp(sidecar, settings, Path(raw).name, **sidecar_geometry({'raw': raw}))
        render(raw, sidecar, image, edge=edge, cached=True)
        return image.read_bytes()


@lru_cache(maxsize=8)
def _framed_camera_jpeg(path, modified_ns, geometry, edge, target_size):
    settings = validate(dict(zip(GEOMETRY_DEFAULTS, geometry)))
    with Image.open(path) as image:
        upright = ImageOps.exif_transpose(image).convert('RGB')
        pixels = np.asarray(upright, dtype=np.float32) / 255
        framed = resize_to_edge(apply_geometry(pixels, settings), edge)
        result = Image.fromarray(np.rint(np.clip(framed, 0, 1) * 255).astype(np.uint8))
        if target_size and result.size != target_size:
            result = result.resize(target_size, Image.Resampling.LANCZOS)
        buffer = BytesIO()
        result.save(buffer, 'JPEG', quality=94, icc_profile=image.info.get('icc_profile'))
        return buffer.getvalue()


def comparison_before(folder, photo_id, revision, live_geometry=None):
    """Use the candidate's framing with neutral RAW development for a registered wipe."""
    job = load_job(folder)
    photo = get_item(job, photo_id)
    version = None
    if revision != 'original':
        index = int(revision)
        if not 0 <= index < len(photo['versions']):
            raise ValueError('比较版本不存在。')
        version = photo['versions'][index]
    if live_geometry is None:
        settings = (version or {}).get('parameters', {})
        metrics = (version or {}).get('metrics', photo['metadata'])
        edge = max(metrics.get('width', 0), metrics.get('height', 0)) if job['edge'] else 0
    else:
        if not isinstance(live_geometry, dict) or set(live_geometry) != GEOMETRY_DEFAULTS.keys():
            raise ValueError('实时取景参数不完整。')
        settings = validate(live_geometry)
        edge = min(job['edge'] or 640, 640)
    if not geometry_active(settings):
        return inside(folder, photo['original']).read_bytes()
    geometry = tuple(settings.get(key, value) for key, value in GEOMETRY_DEFAULTS.items())
    if photo['metadata'].get('engine') == CAMERA_JPEG:
        original = inside(folder, photo['original'])
        target_size = (metrics['width'], metrics['height']) if live_geometry is None and version else None
        return _framed_camera_jpeg(str(original), original.stat().st_mtime_ns, geometry, edge, target_size)
    raw = source_path(folder, photo)
    stat = raw.stat()
    return _neutral_jpeg(str(raw), photo['raw_sha256'], stat.st_mtime_ns, stat.st_size, geometry, edge)


class ReviewQueue:
    """Review only committed versions; coalesce queued edits per photo."""
    def __init__(self, folder):
        self.folder = folder
        self.condition = threading.Condition()
        self.pending = {}
        self.items = {}
        self.revision = 0
        self.closed = False
        self.cancel = threading.Event()
        self.worker = None

    def snapshot(self):
        with self.condition:
            return {'revision': self.revision, 'items': dict(self.items)}

    def submit(self, identifier, version):
        signature = (version['index'], version['image_sha256'])
        with self.condition:
            job = load_job(self.folder)
            photo = get_item(job, identifier)
            identifier = photo['id']
            if photo['status'] == 'accepted' or photo['current'] != signature[0]:
                return
            current = photo['versions'][photo['current']]
            if current['image_sha256'] != signature[1] or jobs.independent_review(current, job):
                return
            old = self.items.get(identifier, {})
            if (old.get('version'), old.get('image_sha256')) == signature and old['status'] in ('queued', 'running'):
                return
            self.pending[identifier] = signature
            self.items[identifier] = {'version': signature[0], 'image_sha256': signature[1], 'status': 'queued'}
            self.revision += 1
            if self.worker is None:
                self.worker = threading.Thread(target=self._work, daemon=True, name='photo-review')
                self.worker.start()
            self.condition.notify()

    def close(self):
        with self.condition:
            self.closed = True
            self.cancel.set()
            self.pending.clear()
            self.condition.notify()
        if self.worker is not None:
            self.worker.join(timeout=5)

    def _work(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.pending)
                if self.closed:
                    return
                identifier = next(iter(self.pending))
                signature = self.pending.pop(identifier)
                running = dict(self.items[identifier], status='running')
                self.items[identifier] = running
                self.revision += 1
            try:
                job = load_job(self.folder)
                model, effort = job.get('review_model'), job.get('review_effort')

                def critique(photo):
                    return ai.local_critique(photo, model, effort, cancel=self.cancel)

                jobs.assess(self.folder, identifier, critique, reviewer='web-codex-' + uuid.uuid4().hex, model=model, effort=effort,
                            expected_version=signature[0], expected_hash=signature[1])
                finished = dict(running, status='done')
            except Exception as error:
                finished = dict(running, status='failed', error=str(error))
            with self.condition:
                if self.items.get(identifier) is running:
                    self.items[identifier] = finished
                    self.revision += 1


def serve(folder, port=0, *, read_only=False, state_path=None, fallback_port=False):
    folder = Path(folder).resolve()
    token = secrets.token_urlsafe(32)
    reviews = ReviewQueue(folder)
    job_file = folder / 'job.json'

    def fingerprint(path):
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)

    @lru_cache(maxsize=1)
    def snapshot(stamp):
        job = load_job(folder)
        allowed = set(job['references'])
        for item in job['items']:
            allowed.add(item['original'])
            for version in item['versions']:
                allowed.update([version['image'], version['xmp']])
                if version.get('framing_image'):
                    allowed.add(version['framing_image'])
                report_path = (version.get('review') or {}).get('markdown')
                if report_path:
                    allowed.add(report_path)
        return job, allowed

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, format, *args):
            pass

        def send(self, status, body, kind='application/json; charset=utf-8', etag=None):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'private, no-cache' if etag else 'no-store')
            if etag:
                self.send_header('ETag', etag)
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Frame-Options', 'DENY')
            if status >= 400:
                self.send_header('Connection', 'close')
                self.close_connection = True
            try:
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:
                self.close_connection = True

        def valid_host(self):
            return self.headers.get('Host') in {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}

        def authorized(self):
            return self.valid_host() and secrets.compare_digest(self.headers.get('X-Colorist-Token', ''), token)

        def do_GET(self):
            try:
                if not self.valid_host():
                    return self.send(403, {'error': '仅允许本地访问。'})
                path = unquote(urlparse(self.path).path)
                if path == '/':
                    body = (ROOT / 'assets/preview/index.html').read_text(encoding='utf-8').replace('__TOKEN__', token)
                    return self.send(200, body.encode(), 'text/html; charset=utf-8')
                asset_types = {'/app.js': 'text/javascript; charset=utf-8', '/style.css': 'text/css; charset=utf-8',
                               '/raw-studio.svg': 'image/svg+xml'}
                if path in asset_types:
                    target = ROOT / 'assets/preview' / path[1:]
                    return self.send(200, target.read_bytes(), asset_types[path])
                if path == '/api/health':
                    if not self.authorized():
                        return self.send(403, {'error': '访问令牌无效。'})
                    return self.send(200, {'api_version': API_VERSION, 'folder': str(folder), 'read_only': read_only})
                if path == '/api/job':
                    if not self.authorized():
                        return self.send(403, {'error': '访问令牌无效。'})
                    stamp = fingerprint(job_file)
                    review_state = reviews.snapshot()
                    revision = ':'.join(map(str, (*stamp, review_state['revision'])))
                    query = parse_qs(urlparse(self.path).query)
                    if query.get('since') == [revision]:
                        return self.send(204, b'')
                    return self.send(200, {'api_version': API_VERSION, 'read_only': read_only, 'job': snapshot(stamp)[0],
                                           'filters': filter_list(), 'schema': schema(), 'defaults': defaults(),
                                           'reviews': review_state, 'revision': revision})
                if path.startswith('/comparison/'):
                    parts = path.split('/')
                    if len(parts) != 4 or not parts[3].endswith('.jpg'):
                        return self.send(404, {'error': '比较图不存在。'})
                    geometry = parse_qs(urlparse(self.path).query).get('geometry', [None])[0]
                    image = comparison_before(folder, parts[2], parts[3][:-4], json.loads(geometry) if geometry else None)
                    return self.send(200, image, 'image/jpeg')
                if path.startswith('/file/'):
                    relative = path[6:]
                    _, allowed = snapshot(fingerprint(job_file))
                    if relative not in allowed:
                        return self.send(404, {'error': '文件不存在。'})
                    target = inside(folder, relative)
                    kind = 'text/plain; charset=utf-8' if target.suffix == '.md' else mimetypes.guess_type(target.name)[0]
                    thumb = kind == 'image/jpeg' and parse_qs(urlparse(self.path).query).get('thumb') == ['1']
                    stamp = fingerprint(target)
                    etag = '"' + '-'.join(map(str, (*stamp, int(thumb)))) + '"'
                    if self.headers.get('If-None-Match') == etag:
                        return self.send(304, b'', etag=etag)
                    body = thumbnail(str(target), stamp) if thumb else target.read_bytes()
                    return self.send(200, body, kind or 'application/octet-stream', etag)
                self.send(404, {'error': '路径不存在。'})
            except Exception as error:
                self.send(400, {'error': str(error)})

        def do_POST(self):
            try:
                if not self.authorized():
                    return self.send(403, {'error': '访问令牌无效。'})
                if read_only and self.path != '/api/stop':
                    return self.send(403, {'error': '此预览仅供查看。'})
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 100000:
                    return self.send(413, {'error': '请求大小错误。'})
                data = json.loads(self.rfile.read(length))
                if self.path == '/api/preview':
                    return self.send(200, render_live_preview(folder, data['id'], data['parameters']), 'image/jpeg')
                if self.path == '/api/render':
                    result = render_version(folder, data['id'], data['parameters'], patch=True, reason='预览页实时调整', cached=True,
                                            explicit_edit=data.get('manual') is True, expected_parent=data.get('expected_version'),
                                            expected_hash=data.get('expected_hash'))
                    reviews.submit(data['id'], result)
                elif self.path == '/api/review':
                    photo = get_item(load_job(folder), data['id'])
                    if photo['current'] is None or data['version'] != photo['current']:
                        return self.send(409, {'error': '当前版本已改变，请刷新后送审。'})
                    version = photo['versions'][photo['current']]
                    if data['image_sha256'] != version['image_sha256']:
                        return self.send(409, {'error': '成片已更新，请查看新版本再送审。'})
                    reviews.submit(photo['id'], version)
                    return self.send(202, reviews.snapshot())
                elif self.path == '/api/filter/save':
                    result = save_filter(folder, data['id'], data['name'], data.get('description', ''))
                elif self.path == '/api/finalize':
                    from .retention import finish
                    result = finish(folder)
                    if result['workbench'].get('mode') == 'final':
                        destination = launch(result['workbench']['shortcuts'][0], False)
                        self.send(200, {**result, 'redirect': destination + '/#view=library'})
                        threading.Thread(target=self.server.shutdown, daemon=True).start()
                        return
                    result = result['deliveries']
                elif self.path == '/api/filter/apply':
                    preset = get_filter(data['filter'])
                    items = load_job(folder)['items'] if data.get('all') else [get_item(load_job(folder), data['id'])]
                    result = {'applied': 0, 'skipped': []}
                    for item in items:
                        if data.get('all') and item['status'] == 'accepted':
                            continue
                        try:
                            version = jobs.apply_filter(folder, item['id'], preset,
                                                        explicit_edit=not data.get('all') and data.get('manual') is True,
                                                        expected_parent=None if data.get('all') else data.get('expected_version'),
                                                        expected_hash=None if data.get('all') else data.get('expected_hash'))
                        except jobs.IterationBlocked as error:
                            if not data.get('all'):
                                raise
                            result['skipped'].append({'name': item['name'], 'reason': str(error)})
                            continue
                        reviews.submit(item['id'], version)
                        result['applied'] += 1
                elif self.path == '/api/select':
                    result = select_version(folder, data['id'], int(data['version']))
                elif self.path == '/api/stop':
                    self.send(200, {'stopped': True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                else:
                    return self.send(404, {'error': '操作不存在。'})
                self.send(200, result)
            except Exception as error:
                self.send(400, {'error': str(error)})

    try:
        server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    except OSError as error:
        if not fallback_port or not port or error.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
            raise
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    if state_path is not None or not read_only:
        write_json(Path(state_path) if state_path else folder / 'server.json',
                   {'pid': os.getpid(), 'url': f'http://127.0.0.1:{server.server_port}', 'token': token})
    try:
        server.serve_forever()
    finally:
        reviews.close()
        server.server_close()


def _start_or_reuse(folder):
    state_file = folder / 'server.json'
    port = 0
    if state_file.exists():
        try:
            candidate = read_json(state_file)
            url = urlparse(candidate['url'])
            if url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port or url.netloc != f'127.0.0.1:{url.port}' or url.path not in ('', '/'):
                raise ValueError('工作台地址无效')
            address = f'http://127.0.0.1:{url.port}'
            headers = {'X-Colorist-Token': candidate['token']}
            try:
                response = requests.get(address + '/api/health', headers=headers, timeout=2, allow_redirects=False)
            except requests.ConnectionError:
                port = url.port
            else:
                same_job = False
                if response.status_code == 200:
                    details = response.json()
                    same_job = details.get('folder') == str(folder) and not details.get('read_only')
                    if same_job and details.get('api_version') == API_VERSION:
                        return address
                elif response.status_code == 404:
                    legacy = requests.get(address + '/api/job', headers=headers, timeout=4, allow_redirects=False)
                    if legacy.status_code == 200:
                        details = legacy.json()
                        same_job = (not details.get('read_only') and
                                    details.get('job', {}).get('created_at') == load_job(folder)['created_at'])
                if same_job and requests.post(address + '/api/stop', headers=headers, json={}, timeout=3, allow_redirects=False).ok:
                    for _ in range(60):
                        with socket.socket() as probe:
                            probe.settimeout(.1)
                            if probe.connect_ex(('127.0.0.1', url.port)):
                                port = url.port
                                break
                        time.sleep(.05)
        except (requests.RequestException, KeyError, TypeError, ValueError):
            pass
    previous_state = state_file.read_bytes() if state_file.exists() else None
    command = [sys.executable, str(ROOT / 'scripts/open_workbench.py'), '--serve-work', str(folder), str(port)]
    kwargs = {'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, **kwargs)
    for _ in range(150):
        if state_file.exists() and state_file.read_bytes() != previous_state:
            return read_json(state_file)['url']
        if process.poll() is not None:
            raise RuntimeError('预览服务未启动。')
        time.sleep(.1)
    raise RuntimeError('预览服务启动超时。')


def launch(folder, open_browser=True):
    folder = Path(folder).resolve()
    if folder.is_file():
        from .final_gallery import launch as launch_final
        return launch_final(folder, open_browser)
    if not (folder / 'job.json').is_file():
        raise ValueError(f'找不到本批次的 job.json：{folder}')
    with FileLock(str(folder / '.preview.lock'), timeout=30):
        url = _start_or_reuse(folder)
    if open_browser:
        webbrowser.open(url)
    return url
