"""Install a private rendering/media runtime without changing global packages."""
from pathlib import Path
import argparse
import json
import os
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / '.runtime' / 'venv'


def python_path():
    return ENV / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def ensure(asr=False, upgrade=False):
    if sys.version_info < (3, 10):
        raise RuntimeError('需要 Python 3.10 或更新版本。')
    executable = python_path()
    if not executable.exists():
        venv.EnvBuilder(with_pip=True).create(ENV)
    marker = ROOT / '.runtime' / 'installed.json'
    spec = (ROOT / 'scripts/requirements.txt').read_text(encoding='utf-8')
    state = json.loads(marker.read_text(encoding='utf-8')) if marker.exists() else {}
    if state.get('requirements') != spec or upgrade:
        subprocess.run([str(executable), '-m', 'pip', 'install', '--disable-pip-version-check',
                        *(['--upgrade'] if upgrade else []), '-r', str(ROOT / 'scripts/requirements.txt')],
                       check=True, stdout=sys.stderr)
        state['requirements'] = spec
    if asr and (not state.get('asr') or upgrade):
        subprocess.run([str(executable), '-m', 'pip', 'install', *(['--upgrade'] if upgrade else []),
                        'faster-whisper>=1.1,<2'], check=True, stdout=sys.stderr)
        state['asr'] = True
    if not marker.exists() or json.loads(marker.read_text(encoding='utf-8')) != state:
        from colorist_core.common import atomic_write
        atomic_write(marker, json.dumps(state, indent=2))
    return executable


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='自动下载 RAW 渲染、FFmpeg 和视频解析依赖')
    parser.add_argument('--asr', action='store_true', help='同时安装本地语音转写；首次转写自动下载模型')
    parser.add_argument('--upgrade', action='store_true')
    options = parser.parse_args()
    print(ensure(options.asr, options.upgrade))
