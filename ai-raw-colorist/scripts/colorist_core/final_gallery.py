"""Show final files on demand without creating a job, render cache or export."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import errno
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlparse
import webbrowser

import numpy as np
from filelock import SoftFileLock
from PIL import Image, ImageCms, ImageOps
import rawpy
import requests

from .common import RASTER_FORMATS, ROOT, digest
from .entries import entry_lock, read_entry, write_entry
from .geometry import apply_geometry, geometry_active
from .render import develop, resize_to_edge, save_rgb, sidecar_geometry, srgb_profile
from .xmp import defaults, read_xmp

RENDER_SLOTS = threading.BoundedSemaphore(2)


def current_settings(raw):
    return read_xmp(raw.with_suffix('.xmp'), fallback_geometry=lambda: sidecar_geometry({'raw': raw}))


@lru_cache(maxsize=200)
def catalog_preview(path, stamp, signature, side, side_stamp, side_signature, orientation, edge):
    # A verified preview already belonging to the requested Lightroom catalog is optional.
    if not any(p.name.endswith(' Previews.lrdata') for p in Path(path).parents):
        return None
    if digest(path) != signature or digest(side) != side_signature:
        return None
    with Image.open(path) as original:
        if original.format != 'JPEG':
            return None
        image = original
        if original.info.get('icc_profile'):
            image = ImageCms.profileToProfile(original, BytesIO(original.info['icc_profile']),
                                              ImageCms.createProfile('sRGB'), outputMode='RGB')
        if orientation == 'DA':
            image = image.transpose(Image.Transpose.ROTATE_90)
        elif orientation == 'BC':
            image = image.transpose(Image.Transpose.ROTATE_270)
        elif orientation == 'CD':
            image = image.transpose(Image.Transpose.ROTATE_180)
        elif orientation != 'AB':
            return None
        image.thumbnail((edge,edge), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        image.save(buffer, 'JPEG', quality=94, icc_profile=srgb_profile())
        return buffer.getvalue()


@lru_cache(maxsize=128)
def pixels(path, view, edge, source_stamp, sidecar_stamp):
    raw = Path(path)
    with RENDER_SLOTS:
        if raw.suffix.lower() in RASTER_FORMATS:
            if view == 'before':
                raise ValueError('普通图片已按原路径写回，仅可查看定稿。')
            if edge > 480:
                return raw.read_bytes(), 'image/png' if raw.suffix.lower() == '.png' else 'image/jpeg'
            with Image.open(raw) as original:
                image = ImageOps.exif_transpose(original)
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                output = BytesIO()
                image.save(output, 'PNG', icc_profile=original.info.get('icc_profile'))
                return output.getvalue(), 'image/png'
        settings = current_settings(raw)
        if view == 'before' and raw.suffix.lower() == '.nef':
            with rawpy.imread(str(raw)) as camera:
                try:
                    thumb = camera.extract_thumb()
                except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
                    thumb = None
            if thumb is not None and thumb.format == rawpy.ThumbFormat.JPEG:
                if not geometry_active(settings):
                    return thumb.data, 'image/jpeg'
                with Image.open(BytesIO(thumb.data)) as original:
                    im = ImageOps.exif_transpose(original).convert('RGB')
                    rgb = np.asarray(im, dtype=np.float32) / 255
                    rgb = resize_to_edge(apply_geometry(rgb, settings), edge)
                    buffer = BytesIO()
                    Image.fromarray(np.rint(np.clip(rgb, 0, 1)*255).astype('uint8')).save(
                        buffer, 'JPEG', quality=94, icc_profile=original.info.get('icc_profile') or srgb_profile())
                    return buffer.getvalue(), 'image/jpeg'
        if view == 'before':
            from .geometry import GEOMETRY_DEFAULTS
            settings = {**defaults(), **{key: settings[key] for key in GEOMETRY_DEFAULTS}}
        rgb, _, _ = develop(raw, settings, edge)
        buffer = BytesIO()
        save_rgb(buffer, rgb)
        return buffer.getvalue(), 'image/jpeg'


def ports(first):
    # Consecutive ports can all belong to the same excluded Windows port range.
    for offset in range(40):
        yield 1024 + (first - 1024 + offset * 15401) % (65536 - 1024)


def running(data, port):
    try:
        response = requests.get(f'http://127.0.0.1:{port}/api/identity', timeout=.65, allow_redirects=False)
        expected = hashlib.sha256(data['key'].encode()).hexdigest()
        return response.ok and response.json().get('batch') == expected
    except (requests.RequestException, ValueError):
        return False


def serve(entry):
    entry = Path(entry).resolve()
    data = read_entry(entry)
    edits = {}
    edit_lock = threading.Lock()
    csrf = secrets.token_hex(24)
    view = ROOT / 'assets/preview/final.html'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body, kind='application/json; charset=utf-8'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            for key, value in [('Content-Type', kind), ('Content-Length', str(len(body))),
                               ('Cache-Control', 'no-store'), ('X-Content-Type-Options', 'nosniff'),
                               ('Referrer-Policy', 'no-referrer'), ('X-Frame-Options', 'DENY')]:
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass

        def local(self):
            return self.headers.get('Host') in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}')

        def do_GET(self):
            if not self.local():
                return self.send(403, {})
            path = urlparse(self.path).path
            try:
                if path == '/':
                    return self.send(200, view.read_text(encoding='utf8').replace('__TOKEN__', csrf).encode(), 'text/html; charset=utf-8')
                if path == '/api/health':
                    token = self.headers.get('X-Colorist-Token', '')
                    if not secrets.compare_digest(token, data['key']):
                        return self.send(403, {})
                    return self.send(200, {'final_batch': data['created']})
                if path == '/api/identity':
                    return self.send(200, {'batch': hashlib.sha256(data['key'].encode()).hexdigest()})
                rows = read_entry(entry)['files']
                if path == '/api/library':
                    if not secrets.compare_digest(self.headers.get('X-Colorist-Token', ''), csrf):
                        return self.send(403, {})
                    return self.send(200, [{'name': Path(r['path']).name, 'score': r['score'],
                                            'raw': Path(r['path']).suffix.lower() not in RASTER_FORMATS} for r in rows])
                parts = path.strip('/').split('/')
                if len(parts) == 4 and parts[0] == 'photo' and parts[1].isdecimal() and parts[2] in ('before','after') and parts[3] in ('thumb','large'):
                    row = rows[int(parts[1])]
                    raw = Path(row['path'])
                    side = raw if raw.suffix.lower() in RASTER_FORMATS else raw.with_suffix('.xmp')
                    edge = 420 if parts[3] == 'thumb' else 1800
                    hint = row.get('preview')
                    if parts[2] == 'after' and hint:
                        try:
                            jp = Path(hint['path'])
                            body = catalog_preview(str(jp), jp.stat().st_mtime_ns, hint['sha256'], str(side),
                                                   side.stat().st_mtime_ns, hint['sidecar'], hint['orientation'], edge)
                            if body:
                                return self.send(200, body, 'image/jpeg')
                        except (OSError, ValueError, ImageCms.PyCMSError):
                            pass
                    body, kind = pixels(str(raw), parts[2], edge,
                                        raw.stat().st_mtime_ns, side.stat().st_mtime_ns)
                    return self.send(200, body, kind)
                return self.send(404, {})
            except (ValueError, OSError, IndexError, RuntimeError) as error:
                return self.send(400, {'error': str(error)})

        def do_POST(self):
            token = self.headers.get('X-Colorist-Token','')
            owner_stop = self.path == '/api/stop' and secrets.compare_digest(token, data['key'])
            if not self.local() or not (owner_stop or secrets.compare_digest(token, csrf)):
                return self.send(403, {})
            try:
                if self.path == '/api/stop':
                    self.send(200, {'stopped': True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if self.path != '/api/edit' or not 0 < int(self.headers.get('Content-Length', '0')) < 120:
                    return self.send(404, {})
                index = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['index']
                rows = read_entry(entry)['files']
                if type(index) is not int or not 0 <= index < len(rows):
                    return self.send(400, {})
                from . import jobs, preview
                with edit_lock:
                    folder = edits.get(index)
                    if not folder or not (folder/'job.json').is_file():
                        raw = Path(rows[index]['path'])
                        folder, job = jobs.prepare([raw])
                        job['final_entries'] = [str(entry)]
                        jobs.save_job(folder, job)
                        settings = defaults() if raw.suffix.lower() in RASTER_FORMATS else current_settings(raw)
                        jobs.render_version(folder, job['items'][0]['id'], settings, reason='从磁盘定稿继续调整')
                        edits[index] = folder
                    url = preview.launch(folder, False)
                return self.send(200, {'url': url})
            except Exception as error:
                return self.send(400, {'error': str(error)})

    for port in (*ports(data['port']),0):
        try:
            server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
        except OSError as error:
            if error.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
                raise
            if running(data, port):
                return
            continue
        with server:
            if server.server_port != data['port']:
                try:
                    with entry_lock(data['created']):
                        current = read_entry(entry)
                        current['port'] = server.server_port
                        for root in current['roots']:
                            write_entry(Path(root), current)
                except OSError:
                    if not port:
                        raise
            server.serve_forever()
        return
    raise RuntimeError('可用的本地工作台端口均被占用。')


def find_running(data):
    import socket
    def match(port):
        with socket.socket() as probe:
            probe.settimeout(.12)
            if probe.connect_ex(('127.0.0.1', port)):
                return None
        if running(data, port):
            return f'http://127.0.0.1:{port}'

    preferred = match(data['port'])
    if preferred:
        return preferred
    with ThreadPoolExecutor(max_workers=16) as pool:
        return next((url for url in pool.map(match, list(ports(data['port']))[1:]) if url), None)


def stop(entry):
    data = read_entry(entry)
    url = find_running(data)
    if url:
        requests.post(url+'/api/stop',headers={'X-Colorist-Token':data['key']},json={},timeout=4).raise_for_status()


def launch(entry, open_browser=True):
    entry = Path(entry).resolve()
    data = read_entry(entry)
    lock = Path(tempfile.gettempdir()) / ('colorist-launch-' + data['key'] + '.lock')
    with SoftFileLock(str(lock),timeout=45):
        url = find_running(data)
        if not url:
            cmd = [sys.executable, str(ROOT/'scripts/open_workbench.py'), '--serve-final', str(entry)]
            kwargs = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
            process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
            for _ in range(60):
                url = find_running(read_entry(entry))
                if url:
                    break
                if process.poll() not in (None, 0):
                    raise RuntimeError('定稿工作台启动失败。')
                time.sleep(.1)
            if not url:
                raise RuntimeError('定稿工作台启动超时。')
    if open_browser:
        webbrowser.open(url + '/#view=library')
    return url
