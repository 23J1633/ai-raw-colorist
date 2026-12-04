"""Publish the definitive entry before retiring a completed working session."""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlparse

from filelock import SoftFileLock
import requests

from . import jobs
from .common import WORKSPACE_MARKER, digest, read_json
from .entries import batch_title, install_final, read_entry
from .workspace import ensure_entries


def stop_editor(folder):
    state_file = folder / 'server.json'
    if not state_file.exists():
        return
    state = read_json(state_file)
    url = urlparse(state.get('url', ''))
    if url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port or url.netloc != f'127.0.0.1:{url.port}' or url.path:
        return
    address = f'http://127.0.0.1:{url.port}'
    headers = {'X-Colorist-Token': state.get('token','')}
    try:
        response = requests.get(address + '/api/health', headers=headers, timeout=2, allow_redirects=False)
        if not response.ok or response.json().get('folder') != str(folder):
            return
        if state.get('pid') == os.getpid():
            return  # The HTTP handler shuts down after sending the new gallery URL.
        requests.post(address + '/api/stop', json={}, headers=headers, timeout=4, allow_redirects=False).raise_for_status()
        for _ in range(45):
            time.sleep(.1)
            if not requests.get(address+'/api/health', headers=headers, timeout=.4, allow_redirects=False).ok:
                return
        raise RuntimeError('旧工作台仍在使用任务文件。')
    except requests.ConnectionError:
        return


def is_link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,'st_file_attributes',0) & 0x400)


def remove_old_entries(folder, job, keep):
    record = folder / 'workbench.json'
    if not record.is_file():
        return
    roots = {Path(p).resolve() for p in job.get('source_folders', [])}
    owner = 'ai-raw-colorist/' + job['created_at']
    for name in read_json(record).get('shortcuts', []):
        path = Path(name)
        if (not path.is_file() or is_link(path) or path.parent.resolve() not in roots or
                str(path) in keep or not path.stem.startswith(batch_title(job['created_at']))):
            continue
        if os.name == 'nt' and path.suffix.lower() == '.lnk':
            script = """$l=(New-Object -ComObject WScript.Shell).CreateShortcut($env:COLORIST_OLD_LINK)
if($l.Description -eq $env:COLORIST_OLD_OWNER -and $l.WorkingDirectory -eq $env:COLORIST_OLD_JOB){Remove-Item -LiteralPath $env:COLORIST_OLD_LINK}"""
            env = dict(os.environ, COLORIST_OLD_LINK=str(path), COLORIST_OLD_OWNER=owner, COLORIST_OLD_JOB=str(folder))
            subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script], env=env,
                           check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        elif path.suffix in {'.sh','.command'}:
            body = path.read_text(encoding='utf8')
            if body.startswith('#!/bin/sh\n# '+owner+'\n') and str(folder) in body:
                path.unlink()


def clear_packets(job):
    tokens = set(job.get('retired_packets', []))
    for photo in job['items']:
        for version in photo['versions']:
            tokens.update((version.get('review_request'), (version.get('review') or {}).get('packet')))
    for token in tokens:
        if not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}',token):
            continue
        directory = jobs.packet_directory(token)
        if not directory.is_dir() or is_link(directory) or directory.resolve() != directory.absolute():
            continue
        for name in ('photo.jpg','framing.jpg','instructions.md','response.json'):
            (directory/name).unlink(missing_ok=True)
        if not any(directory.iterdir()):
            directory.rmdir()


def track_scratch(folder, paths):
    folder = Path(folder).resolve()
    scratch = folder/'scratch'
    with jobs.lock(folder):
        job = jobs.load_job(folder)
        owned = job.setdefault('temporary_files', {})
        for name in paths:
            path = (scratch/name).absolute()
            if not path.is_file() or path.resolve() != path or not path.is_relative_to(scratch):
                raise ValueError(f'只能登记任务 scratch 目录内的实际文件 {name}')
            owned[path.relative_to(folder).as_posix()] = digest(path)
        jobs.save_job(folder, job)


def retire(folder, job, workbench):
    marker = folder/WORKSPACE_MARKER
    if not marker.is_file() or is_link(marker) or folder.resolve() != folder.absolute():
        raise ValueError('工作目录缺少有效的归属标记。')
    signature = marker.read_text(encoding='utf8').strip()
    if signature not in ('', job['created_at']) or any(Path(i['raw']).resolve().is_relative_to(folder) for i in job['items']):
        raise ValueError('工作目录与照片来源重叠，或归属已变化。')
    remove_old_entries(folder, job, workbench['shortcuts'])
    clear_packets(job)
    known_files = {WORKSPACE_MARKER,'job.json','workbench.json','server.log','server.json',
                   'tutorial-analysis.json','tutorial-analysis-progress.json','.job.lock','.preview.lock','.workbench.lock'}
    owned_trees = {'photos','framing','research','references','tutorial','previous-sidecars','scratch'}
    ids = {i['id'] for i in job['items']}
    if is_link(folder):
        raise ValueError('工作目录是链接。')
    # Only walk skill-owned namespaces. Unrelated files, catalogs and link targets are preserved.
    visited = []
    for location, directories, files in os.walk(folder, topdown=True, followlinks=False):
        current = Path(location)
        parts = current.relative_to(folder).parts
        directories[:] = [n for n in directories if not is_link(current/n) and (current/n).resolve().parent == current]
        if not parts:
            directories[:] = [n for n in directories if n in owned_trees]
        elif len(parts) == 1 and parts[0] in {'photos','framing','previous-sidecars'}:
            directories[:] = [n for n in directories if n in ids]
        if parts:
            visited.append(current)
        for name in files:
            path = current/name
            if not parts and (name not in known_files or name in {'job.json',WORKSPACE_MARKER,'.job.lock'}):
                continue
            if is_link(path) or not path.is_file():
                continue
            if parts and parts[0] == 'photos' and not (
                (len(parts)==2 and (name in {'original.jpg','original.xmp','original.metrics.json'} or
                                   re.fullmatch(r'source\.(jpg|jpeg|png)',name))) or
                (len(parts)==3 and re.fullmatch(r'v\d+',parts[2]) and
                 (name in {'after.jpg','after.metrics.json','full.jpg','full.xmp','full.metrics.json','settings.xmp','critique.md'} or
                  re.fullmatch(r'delivery-[0-9a-f]{64}\.(jpeg|jpg|png)',name)))):
                continue
            if parts and parts[0] == 'framing' and not (len(parts)==3 and re.fullmatch('[0-9a-f]{64}',parts[2]) and
                    (name == 'references.json' or re.fullmatch(r'(full|outline)-[0-9a-f]{64}\.jpg',name))):
                continue
            if parts and parts[0] == 'previous-sidecars' and not (len(parts)==2 and re.fullmatch(r'[0-9a-f]{64}\.xmp',name)):
                continue
            if parts and parts[0] == 'research' and not re.fullmatch(r'[0-9a-f]{64}\.json',name):
                continue
            if parts and parts[0] == 'references' and not re.fullmatch(r'reference-\d+\.jpg',name):
                continue
            if parts and parts[0] == 'tutorial':
                allowed = job.get('tutorial') or {}
                paths = [allowed.get('path'), *(r.get('path') for r in allowed.get('frames',[])),
                         *allowed.get('contact_sheets',[]), *allowed.get('slides',[]),
                         *(r.get('file') for r in allowed.get('captions',[]))]
                if path not in {Path(p) for p in paths if p} and not (
                        len(parts)==1 and name in {'tutorial.json','audio.wav','transcript.json'}):
                    continue
            if parts and parts[0] == 'scratch':
                relative = path.relative_to(folder).as_posix()
                expected = job.get('temporary_files', {}).get(relative)
                if not expected or digest(path) != expected:
                    continue
            path.unlink()
    for current in reversed(visited):
        if not any(current.iterdir()):
            current.rmdir()
    # Keep the manifest until all preceding operations succeeded so recovery remains possible.
    (folder/'job.json').unlink(missing_ok=True)
    marker.unlink(missing_ok=True)


def remove_empty_stage(folder):
    (folder/'.job.lock').unlink(missing_ok=True)
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        if folder.parent.name == '调色工作台' and not any(folder.parent.iterdir()):
            folder.parent.rmdir()


def finish(folder, *, ready_only=False, identifiers=None, best_available=False, compact_only=False):
    folder = Path(folder).expanduser().resolve()
    if folder.is_file():
        read_entry(folder)
        return {'deliveries': [], 'workbench': {'mode':'final','shortcuts':[str(folder)],'folder':None,'errors':{}}}
    key = hashlib.sha256(os.fsencode(folder)).hexdigest()
    with SoftFileLock(str(Path(tempfile.gettempdir()) / ('colorist-finish-'+key+'.lock')), timeout=60):
        if not (folder/'job.json').is_file():
            raise FileNotFoundError('此工作任务已结束或已移动。可从原片文件夹的入口打开定稿。')
        job = jobs.load_job(folder)
        pending = job.get('pending_cleanup')
        if pending:
            entries = pending['deliveries']
        elif compact_only:
            entries = []
        else:
            entries = jobs.write_deliveries(folder, ready_only=ready_only, identifiers=identifiers,
                                            best_available=best_available)
            job = jobs.load_job(folder)
        versions = {d['id']: d['version'] for d in job['deliveries']}
        complete = bool(job['items']) and all(i['id'] in versions and i['current'] == versions[i['id']]
                                              for i in job['items'])
        if not complete or (job.get('keep_work') and not compact_only):
            if compact_only:
                raise ValueError('仍有尚未交付的照片，请先完成本批定稿。')
            return {'deliveries': entries, 'workbench': ensure_entries(folder, job)}
        # Do not interrupt the editor or discard recovery data until all shortcuts work.
        workbench = install_final(folder, job)
        stop_editor(folder)
        receipts = [{k:v for k,v in entry.items() if k != 'backup'} for entry in entries]
        with jobs.lock(folder):
            current = jobs.load_job(folder)
            if current['updated_at'] != job['updated_at']:
                raise RuntimeError('任务刚刚被修改，请按最新版本重试。')
            job['pending_cleanup'] = {'deliveries': receipts}
            jobs.save_job(folder, job)
            retire(folder, job, workbench)
        remove_empty_stage(folder)
        return {'deliveries': receipts, 'workbench': workbench}
