"""Publish files and keep the editable workbench available for the next session."""
import hashlib
from pathlib import Path
import tempfile

from filelock import SoftFileLock

from . import jobs
from .common import digest
from .workspace import ensure_entries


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



def clean_scratch(folder):
    with jobs.lock(folder):
        job = jobs.load_job(folder)
        owned = job.get('temporary_files', {})
        for relative, expected in list(owned.items()):
            path = folder / relative
            if not path.is_relative_to(folder / 'scratch') or path.resolve() != path:
                continue
            if path.is_file() and digest(path) == expected:
                path.unlink()
            del owned[relative]
        if job.get('temporary_files') == {}:
            del job['temporary_files']
            jobs.save_job(folder, job)


def finish(folder, *, ready_only=False, identifiers=None, best_available=False):
    from .entries import resolve_job

    folder = resolve_job(folder)
    key = hashlib.sha256(str(folder).encode()).hexdigest()
    with SoftFileLock(str(Path(tempfile.gettempdir()) / ('colorist-finish-' + key + '.lock')), timeout=60):
        entries = jobs.write_deliveries(folder, ready_only=ready_only, identifiers=identifiers,
                                        best_available=best_available)
        job = jobs.load_job(folder)
        workbench = ensure_entries(folder, job)
        if job['status'] == 'completed' and not workbench['errors']:
            clean_scratch(folder)
        return {'deliveries': entries, 'workbench': workbench}
