"""Open current workspaces and recover older archive shortcuts into a workspace."""
import base64
from datetime import datetime
import hashlib
import json
from pathlib import Path
import tempfile

from filelock import SoftFileLock

from .common import RAW_EXTENSIONS, RASTER_FORMATS, job_location


MARK = 'COLORIST_FINAL_V1 '


def read_entry(path):
    path = Path(path).resolve()
    line = path.read_bytes().splitlines()[-1].decode('ascii')
    if not line.startswith(('# ' + MARK, ':: ' + MARK)):
        raise ValueError('请选择调色任务目录或旧版归档入口。')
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



def resolve_job(folder):
    path = Path(folder).expanduser().resolve()
    if not path.is_file():
        return path
    return restore_archive(path)


def restore_archive(entry):
    from . import jobs
    from .render import sidecar_geometry
    from .xmp import read_xmp

    archive = read_entry(entry)
    created = archive['created']
    files = {Path(row['path']): row for row in archive['files']}
    roots = [Path(root) for root in archive['roots']]
    parent = job_location(sources=files, roots=roots, keep_work=True).parent
    identifier = hashlib.sha256(created.encode()).hexdigest()[:16]
    folder = parent / ('archive-' + identifier)
    with entry_lock(created):
        if not (folder / 'job.json').is_file():
            folder, _ = jobs.prepare(list(files), folder, '恢复旧版调色归档', roots=roots)
        with jobs.lock(folder):
            job = jobs.load_job(folder)
            if job.get('legacy_archive') == created:
                return folder
            if {Path(photo['raw']) for photo in job['items']} != set(files):
                raise ValueError('归档恢复目录已被其他任务使用。')
            for photo in job['items']:
                photo['archived_score'] = files[Path(photo['raw'])].get('score')
            jobs.save_job(folder, job)
        for photo in job['items']:
            raw = Path(photo['raw'])
            sidecar = raw.with_suffix('.xmp')
            if photo.get('source_backup') or photo['versions'] or not sidecar.is_file():
                continue
            settings = read_xmp(sidecar, fallback_geometry=lambda: sidecar_geometry({'raw': raw}))
            jobs.render_version(folder, photo['id'], settings, reason='载入归档 XMP')
        with jobs.lock(folder):
            job = jobs.load_job(folder)
            job['legacy_archive'] = created
            jobs.save_job(folder, job)
        return folder
