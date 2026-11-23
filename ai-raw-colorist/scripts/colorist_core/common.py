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


def job_location(output=None, sources=()):
    if output:
        folder = Path(output).expanduser().resolve()
    else:
        local_data = Path(os.getenv('LOCALAPPDATA') or os.getenv('XDG_STATE_HOME') or (Path.home() / '.local/state'))
        folder = local_data / 'ai-raw-colorist' / 'jobs' / (time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8])
    folder = folder.resolve()
    if folder.is_relative_to(ROOT.resolve()):
        raise ValueError('任务目录必须在 skill 目录之外，以便独立保存预览与评审记录。')
    if any(folder.is_relative_to(source.parent) for source in sources):
        raise ValueError('请选择源照片文件夹之外的任务目录，源目录仅用于存放最终 XMP。')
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


def discover(inputs=None, recursive=False):
    found = {}
    for value in inputs or [Path.cwd()]:
        path = Path(value).expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(f'输入不存在：{path}')
        if path.is_dir():
            candidates = path.rglob('*') if recursive else path.iterdir()
        elif path.suffix.lower() in RAW_EXTENSIONS:
            candidates = [path]
        else:
            # A specified JPEG selects its matching RAW, never unrelated photos.
            candidates = [p for p in path.parent.iterdir() if p.stem.casefold() == path.stem.casefold()]
        matches = [p for p in candidates if p.is_file() and p.suffix.lower() in RAW_EXTENSIONS]
        if not matches:
            raise ValueError(f'没有找到 RAW：{path}。子目录需加 --recursive。')
        for match in matches:
            found[str(match.resolve()).casefold()] = match.resolve()
    return sorted(found.values(), key=lambda p: str(p).casefold())
