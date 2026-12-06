"""Install one durable editable workbench entry per batch in the photo folders."""
import os
from pathlib import Path
import shlex
import subprocess
import sys
from filelock import FileLock

from .common import ROOT, WORKSPACE_MARKER, atomic_write, read_json, write_json
from .entries import batch_title


_WINDOWS_LINK = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($env:COLORIST_LINK)
if ((Test-Path -LiteralPath $env:COLORIST_LINK) -and $link.Description -ne $env:COLORIST_DESCRIPTION) { exit 23 }
if ($link.TargetPath -ne $env:COLORIST_PYTHON -or $link.Arguments -ne $env:COLORIST_ARGUMENTS -or
    $link.WorkingDirectory -ne $env:COLORIST_DIRECTORY -or $link.Description -ne $env:COLORIST_DESCRIPTION) {
    $link.TargetPath = $env:COLORIST_PYTHON
    $link.Arguments = $env:COLORIST_ARGUMENTS
    $link.WorkingDirectory = $env:COLORIST_DIRECTORY
    $link.Description = $env:COLORIST_DESCRIPTION
    $link.IconLocation = "$env:SystemRoot\System32\shell32.dll,14"
    $link.Save()
}
"""


def install_entry(root, folder, created):
    title = batch_title(created)
    owner = f'ai-raw-colorist/{created}'
    script = ROOT / 'scripts' / 'open_workbench.py'
    windows = os.name == 'nt'
    extension = '.lnk' if windows else '.command' if sys.platform == 'darwin' else '.sh'
    for number in range(1, 100):
        name = title if number == 1 else f'{title} ({number})'
        link = root / (name + extension)
        if windows:
            python = Path(sys.executable).with_name('pythonw.exe')
            env = dict(os.environ, COLORIST_LINK=str(link), COLORIST_PYTHON=str(python if python.is_file() else sys.executable),
                       COLORIST_ARGUMENTS=subprocess.list2cmdline([str(script), str(folder)]),
                       COLORIST_DIRECTORY=str(folder), COLORIST_DESCRIPTION=owner)
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', _WINDOWS_LINK],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode == 23:
                continue
            result.check_returncode()
        else:
            header = f'#!/bin/sh\n# {owner}\n'.encode()
            existing = link.read_bytes() if link.is_file() else None
            if existing is not None and not existing.startswith(header):
                continue
            data = header + ('exec ' + shlex.join([sys.executable, str(script), str(folder)]) + '\n').encode()
            if existing != data:
                atomic_write(link, data)
            link.chmod(link.stat().st_mode | 0o700)
        return str(link)
    raise FileExistsError(f'无法为该批次分配快捷入口：{root}')


def ensure_entries(folder, job=None):
    folder = Path(folder).resolve()
    with FileLock(str(folder / '.workbench.lock'), timeout=30):
        job = job if job is not None else read_json(folder / 'job.json')
        roots = job.get('source_folders') or sorted({str(Path(p['raw']).parent) for p in job['items']})
        (folder / WORKSPACE_MARKER).touch(exist_ok=True)
        result = {'folder': str(folder), 'shortcuts': [], 'errors': {}}
        for root in roots:
            try:
                result['shortcuts'].append(install_entry(Path(root), folder, job['created_at']))
            except (OSError, subprocess.SubprocessError) as error:
                result['errors'][str(root)] = str(error)
        write_json(folder / 'workbench.json', result)
    return result
