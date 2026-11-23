"""Loopback-only gallery with persistent filters and revision controls."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from functools import lru_cache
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
import requests
from . import ai, jobs
from .common import ROOT, digest, inside, read_json, write_json
from .geometry import GEOMETRY_DEFAULTS, geometry_active
from .render import render, sidecar_geometry
from .jobs import (filter_list, get_filter, get_item, load_job, render_version,
                   save_filter, select_version, render_live_preview)
from .xmp import schema, defaults, validate, write_xmp

API_VERSION = 9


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
    raw = Path(photo['raw'])
    stat = raw.stat()
    geometry = tuple(settings.get(key, value) for key, value in GEOMETRY_DEFAULTS.items())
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
            self.pending.clear()
            self.condition.notify()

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
                    return ai.local_critique(photo, model, effort)

                jobs.assess(self.folder, identifier, critique, reviewer='web-codex-' + uuid.uuid4().hex, model=model, effort=effort,
                            expected_version=signature[0], expected_hash=signature[1])
                finished = dict(running, status='done')
            except Exception as error:
                finished = dict(running, status='failed', error=str(error))
            with self.condition:
                if self.items.get(identifier) is running:
                    self.items[identifier] = finished
                    self.revision += 1


def serve(folder, port=0, *, read_only=False, state_path=None):
    folder = Path(folder).resolve()
    token = secrets.token_urlsafe(32)
    reviews = ReviewQueue(folder)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, format, *args):
            pass

        def send(self, status, body, kind='application/json; charset=utf-8'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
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
                if path == '/api/job':
                    if not self.authorized():
                        return self.send(403, {'error': '访问令牌无效。'})
                    return self.send(200, {'api_version': API_VERSION, 'read_only': read_only, 'job': load_job(folder), 'filters': filter_list(),
                                           'schema': schema(), 'defaults': defaults(), 'reviews': reviews.snapshot()})
                if path.startswith('/comparison/'):
                    parts = path.split('/')
                    if len(parts) != 4 or not parts[3].endswith('.jpg'):
                        return self.send(404, {'error': '比较图不存在。'})
                    geometry = parse_qs(urlparse(self.path).query).get('geometry', [None])[0]
                    image = comparison_before(folder, parts[2], parts[3][:-4], json.loads(geometry) if geometry else None)
                    return self.send(200, image, 'image/jpeg')
                if path.startswith('/file/'):
                    relative = path[6:]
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
                    if relative not in allowed:
                        return self.send(404, {'error': '文件不存在。'})
                    target = inside(folder, relative)
                    kind = 'text/plain; charset=utf-8' if target.suffix == '.md' else mimetypes.guess_type(target.name)[0]
                    return self.send(200, target.read_bytes(), kind or 'application/octet-stream')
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
                    result = jobs.finalize(folder)
                elif self.path == '/api/filter/apply':
                    preset = get_filter(data['filter'])
                    items = load_job(folder)['items'] if data.get('all') else [get_item(load_job(folder), data['id'])]
                    result = []
                    for item in items:
                        if data.get('all') and item['status'] == 'accepted':
                            continue
                        version = jobs.apply_filter(folder, item['id'], preset,
                                                    explicit_edit=not data.get('all') and data.get('manual') is True,
                                                    expected_parent=None if data.get('all') else data.get('expected_version'),
                                                    expected_hash=None if data.get('all') else data.get('expected_hash'))
                        reviews.submit(item['id'], version)
                        result.append(version)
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

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    if state_path is not None or not read_only:
        write_json(Path(state_path) if state_path else folder / 'server.json',
                   {'pid': os.getpid(), 'url': f'http://127.0.0.1:{server.server_port}', 'token': token})
    try:
        server.serve_forever()
    finally:
        reviews.close()
        server.server_close()


def launch(folder, open_browser=True):
    folder = Path(folder).resolve()
    state_file = folder / 'server.json'
    state = None
    port = 0
    if state_file.exists():
        candidate = read_json(state_file)
        try:
            headers = {'X-Colorist-Token': candidate['token']}
            response = requests.get(candidate['url'] + '/api/job', headers=headers, timeout=2)
            if response.ok:
                description = response.json()
                if description.get('api_version') == API_VERSION and not description.get('read_only'):
                    state = candidate
                elif description.get('job', {}).get('created_at') == load_job(folder)['created_at']:
                    stopped = requests.post(candidate['url'] + '/api/stop', headers=headers, json={}, timeout=2)
                    previous_port = urlparse(candidate['url']).port
                    if stopped.ok and previous_port:
                        for _ in range(40):
                            with socket.socket() as probe:
                                probe.settimeout(.1)
                                if probe.connect_ex(('127.0.0.1', previous_port)):
                                    port = previous_port
                                    break
                            time.sleep(.05)
        except requests.RequestException:
            pass
    if state is None:
        state_file.unlink(missing_ok=True)
        command = [sys.executable, str(ROOT / 'scripts/colorist.py'), 'serve', '--job', str(folder), '--port', str(port)]
        kwargs = {'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
        with (folder / 'server.log').open('ab') as log:
            process = subprocess.Popen(command, stdout=log, stderr=log, stdin=subprocess.DEVNULL, **kwargs)
        for _ in range(100):
            if state_file.exists():
                state = read_json(state_file)
                break
            if process.poll() is not None:
                raise RuntimeError('预览服务未启动，请查看任务目录的 server.log。')
            time.sleep(0.1)
        if state is None:
            raise RuntimeError('预览服务启动超时。')
    if open_browser:
        webbrowser.open(state['url'])
    return state['url']
