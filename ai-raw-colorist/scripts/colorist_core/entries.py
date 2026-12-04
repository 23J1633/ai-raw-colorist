"""Self-contained batch shortcuts. The payload contains paths and final scores only."""
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import tempfile
from urllib.parse import urlparse

from filelock import SoftFileLock

from .common import RAW_EXTENSIONS, RASTER_FORMATS, ROOT, atomic_write, read_json

MARK = 'COLORIST_FINAL_V1 '


def read_entry(path):
    path = Path(path).resolve()
    line = path.read_bytes().splitlines()[-1].decode('ascii')
    if not line.startswith(('# ' + MARK, ':: ' + MARK)):
        raise ValueError('请选择本批的定稿工作台入口。')
    data = json.loads(base64.b64decode(line.split(MARK, 1)[1], validate=True))
    if (not data['files'] or not 1024 <= data['port'] <= 65535 or len(data['key']) != 48 or
            any(c not in '0123456789abcdef' for c in data['key'])):
        raise ValueError('定稿入口不完整。')
    data['roots'] = [str((path.parent/r).resolve()) for r in data.get('roots', ['.'])]
    for row in data['files']:
        source = (path.parent / row['path']).resolve()
        if source.suffix.lower() not in RAW_EXTENSIONS | RASTER_FORMATS.keys():
            raise ValueError('入口中有不支持的照片格式。')
        row['path'] = str(source)
        if row.get('preview'):
            row['preview']['path'] = str((path.parent / row['preview']['path']).resolve())
    return data


def batch_title(created):
    key = hashlib.sha256(created.encode()).hexdigest()[:8]
    try:
        stamp = datetime.fromisoformat(created.replace('Z', '+00:00')).astimezone().strftime('%Y%m%d-%H%M%S-')
    except ValueError:
        stamp = ''
    return f'打开调色工作台 · {stamp}{key}'


def entry_lock(created):
    key = hashlib.sha256(created.encode()).hexdigest()
    return SoftFileLock(str(Path(tempfile.gettempdir()) / ('colorist-entry-'+key+'.lock')),timeout=30)


def shortcut_bytes(data, parent):
    def relative(path):
        try:
            return os.path.relpath(path, parent)
        except ValueError:  # Different Windows volumes.
            return str(path)

    rows = []
    for row in data['files']:
        saved = {**row, 'path': relative(row['path'])}
        if row.get('preview'):
            saved['preview'] = {**row['preview'], 'path': relative(row['preview']['path'])}
        rows.append(saved)
    payload = base64.b64encode(json.dumps({**data, 'roots':[relative(r) for r in data['roots']], 'files': rows}, ensure_ascii=False,
                                          separators=(',', ':')).encode()).decode('ascii')
    script = ROOT / 'scripts' / 'open_workbench.py'
    if os.name == 'nt':
        python = Path(sys.executable).with_name('pythonw.exe')
        def quoted(value):
            return '"' + str(value).replace('%', '%%') + '"'
        command = 'start "" ' + quoted(python if python.exists() else sys.executable) + ' ' + quoted(script) + ' "%~f0"'
        return ('@echo off\r\nsetlocal DisableDelayedExpansion\r\n@chcp 65001 >nul\r\n' + command +
                '\r\nexit /b\r\n:: ' + MARK + payload + '\r\n').encode('utf-8')
    command = shlex.join([sys.executable, str(script)])
    return (f'#!/bin/sh\nexec {command} "$0"\n# ' + MARK + payload + '\n').encode()


def write_entry(root, data):
    extension = '.cmd' if os.name == 'nt' else '.command' if sys.platform == 'darwin' else '.sh'
    title = batch_title(data['created'])
    for n in range(1, 100):
        path = Path(root) / ((title if n == 1 else f'{title} ({n})') + extension)
        if path.is_symlink():
            continue
        if path.exists():
            try:
                if read_entry(path)['created'] != data['created']:
                    continue
            except (ValueError, KeyError, IndexError, OSError):
                continue
        body = shortcut_bytes(data, path.parent)
        if not path.is_file() or path.read_bytes() != body:
            atomic_write(path, body)
        if os.name != 'nt':
            path.chmod(path.stat().st_mode | 0o700)
        if read_entry(path)['files'] != data['files']:
            raise OSError(f'入口内容核验失败 {path}')
        return path
    raise FileExistsError(f'无法在 {root} 创建批次入口。')


def install_final(folder, job):
    rows = {i['id']: i for i in job['items']}
    delivered = {d['id']: d for d in job['deliveries']}
    if set(rows) != set(delivered) or not rows:
        raise ValueError('请在全部照片定稿后精简工作文件。')
    files = []
    for ident, item in rows.items():
        record = delivered[ident]
        final = Path(item['raw']).resolve()
        sidecar = final if final.suffix.lower() in RASTER_FORMATS else final.with_suffix('.xmp')
        recorded = record.get('image') or record.get('sidecar') or record.get('xmp')
        if record['version'] != item['current'] or not recorded or Path(recorded).resolve() != sidecar or not sidecar.is_file() or not final.is_file():
            raise ValueError(f'定稿文件未核对 {final.name}')
        row = {'path': str(final), 'score': record.get('score')}
        hint = job.get('catalog_previews', {}).get(ident)
        if hint:
            row['preview'] = hint
        files.append(row)
    resumed = job.get('final_entries')
    created = read_entry(resumed[0])['created'] if resumed else job['created_at']
    with entry_lock(created):
        if resumed:
            data = read_entry(resumed[0])
            updated = {row['path']: row for row in files}
            data['files'] = [updated.get(row['path'], row) for row in data['files']]
            roots = [Path(root) for root in data['roots']]
            for root in roots:
                if not root.is_dir():
                    raise FileNotFoundError(f'本批的来源文件夹当前不可用 {root}')
        else:
            state = Path(folder) / 'server.json'
            old = urlparse(read_json(state).get('url', '')) if state.is_file() else None
            default = 20000 + int(hashlib.sha256(created.encode()).hexdigest()[:8], 16) % 30000
            port = old.port if old and old.hostname == '127.0.0.1' and old.port and old.port >= 1024 else default
            roots = [Path(r) for r in job.get('source_folders') or sorted({Path(row['path']).parent for row in files})]
            data = dict(created=created, key=secrets.token_hex(24), port=port, files=files, roots=[str(r) for r in roots])
            # Reuse an already installed entry on a retried or concurrent delivery.
            for existing in roots[0].glob(batch_title(created) + '*'):
                try:
                    previous = read_entry(existing)
                    if previous['created'] == created:
                        data.update(key=previous['key'], port=previous['port'])
                        break
                except (ValueError, KeyError, IndexError, OSError):
                    continue
        links = [str(write_entry(root, data)) for root in roots]
    return {'folder': None, 'shortcuts': links, 'errors': {}, 'mode': 'final'}
