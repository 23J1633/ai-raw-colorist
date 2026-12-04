from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
RAW_EXTENSIONS = {'.nef', '.nrw', '.cr2', '.cr3', '.crw', '.arw', '.srf', '.sr2',
                  '.dng', '.raf', '.orf', '.rw2', '.pef', '.srw', '.raw', '.rwl', '.3fr', '.iiq'}


RASTER_FORMATS = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.png': 'PNG'}
WORKSPACE_NAME = '调色工作台'
WORKSPACE_MARKER = '.ai-raw-colorist-workspace'


def source_folders(inputs=None):
    roots = set()
    for value in inputs or [Path.cwd()]:
        path = Path(value).expanduser().resolve()
        roots.add(path if path.is_dir() else path.parent)
    return sorted(root for root in roots if not any(parent in roots for parent in root.parents))


def job_location(output=None, sources=(), *, roots=None, keep_work=False):
    if output:
        folder = Path(output).expanduser().resolve()
    else:
        roots = list(roots if roots is not None else {p.parent for p in sources})
        if not keep_work:
            parent = Path(tempfile.gettempdir()) / 'ai-raw-colorist-jobs'
        elif len(roots) == 1:
            parent = roots[0] / WORKSPACE_NAME
        else:
            local_data = Path(os.getenv('LOCALAPPDATA') or os.getenv('XDG_STATE_HOME') or (Path.home() / '.local/state'))
            parent = local_data / 'ai-raw-colorist' / 'jobs'
        folder = parent / (time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8])
    folder = folder.resolve()
    if folder.is_relative_to(ROOT.resolve()):
        raise ValueError('任务目录必须在 skill 目录之外，以便独立保存预览与评审记录。')
    for source in sources:
        if folder.is_relative_to(source.parent) and not (folder.parent.name == WORKSPACE_NAME and folder != source.parent):
            raise ValueError('请在单独的调色工作台子目录中保存任务，或选择源照片文件夹以外的位置。')
    return folder


def now():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    binary = isinstance(data, bytes)
    fd, temp = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb' if binary else 'w', **({} if binary else {'encoding': 'utf-8'})) as stream:
            stream.write(data)
        deadline = time.monotonic() + 4
        delay = .01
        while True:
            try:
                os.replace(temp, path)
                break
            except PermissionError as error:
                if getattr(error, 'winerror', None) not in (5, 32, 33) or time.monotonic() >= deadline:
                    raise
                # A Windows reader can briefly hold a file without delete sharing.
                time.sleep(delay)
                delay = min(delay * 2, .2)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def digest(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def inside(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError('路径超出了任务目录。')
    return path


def source_path(folder, photo):
    backup = photo.get('source_backup')
    return inside(folder, backup) if backup else Path(photo['raw'])


def discover(inputs=None, recursive=False):
    found = {}
    extensions = RAW_EXTENSIONS | RASTER_FORMATS.keys()
    for value in inputs or [Path.cwd()]:
        path = Path(value).expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(f'输入不存在：{path}')
        if path.is_dir():
            if (path / WORKSPACE_MARKER).is_file():
                raise ValueError(f'这是调色工作目录，请选择原片文件夹：{path}')
            def source_files():
                for parent, dirs, files in os.walk(path):
                    directory = Path(parent)
                    dirs[:] = [d for d in dirs if not (directory / d / WORKSPACE_MARKER).is_file()]
                    yield from (directory / name for name in files)
            candidates = source_files() if recursive else path.iterdir()
        else:
            candidates = [path]
        matches = [p for p in candidates if p.is_file() and p.suffix.lower() in extensions]
        if not matches:
            raise ValueError(f'没有找到支持的 RAW、JPG 或 PNG：{path}。子目录需加 --recursive。')
        for match in matches:
            found[str(match.resolve()).casefold()] = match.resolve()
    return sorted(found.values(), key=lambda p: str(p).casefold())
