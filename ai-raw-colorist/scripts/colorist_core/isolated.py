"""Start one independent Codex worker with an anonymous working directory."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def _failure_message(stderr):
    detail = stderr.decode('utf-8', errors='replace').lower()
    if 'unexpected argument' in detail or 'unrecognized' in detail or 'unknown feature' in detail:
        return '当前 Codex CLI 不支持这套独立会话参数，请更新 CLI 后重试。'
    if any(word in detail for word in ('unauthorized', 'not logged in', '401 unauthorized', 'login required')):
        return '独立 Codex 会话未能登录。请检查本机 Codex 的登录状态。'
    if 'rate_limit' in detail or 'usage_limit' in detail or 'too many requests' in detail:
        return '独立 Codex 会话遇到使用额度或请求频率限制。'
    if ('model' in detail and any(word in detail for word in ('not found', 'unsupported model',
                                                                'not supported', 'not available'))):
        return '独立会话无法使用所选模型。请检查该模型的访问权限。'
    return '独立 Codex 会话未完成。请检查 CLI、网络和模型配置后重试。'


def run_agent(prompt, *, image=None, images=(), web=False, model=None, effort=None):
    """Use a fresh process and return only its final JSON object."""
    attachments = list(images)
    if image is not None and attachments:
        raise ValueError('单张盲评图和调色用的多张附图不可同时提供。')
    if web and (image is not None or attachments):
        raise ValueError('独立看图和联网调研需要各自的会话。')
    executable = shutil.which('codex')
    if not executable:
        raise RuntimeError('本机找不到 codex 可执行文件，无法启动独立会话。')
    env = os.environ.copy()
    for key in ('CODEX_THREAD_ID', 'CODEX_SESSION_ID', 'CODEX_TOOL_CALL_ID', 'GIT_DIR',
                'GIT_WORK_TREE', 'PWD', 'OLDPWD', 'INIT_CWD'):
        env.pop(key, None)
    temporary = Path(tempfile.gettempdir()).resolve()
    with tempfile.TemporaryDirectory(prefix='photo-agent-', dir=temporary) as directory:
        workspace = Path(directory)
        command = [executable]
        if web:
            command.append('--search')
        command.extend(['-a', 'never', 'exec', '--ephemeral', '--skip-git-repo-check',
                        '-C', str(workspace), '-s', 'read-only', '-c', 'project_doc_max_bytes=0',
                        '-c', 'features.memories=false', '-c', 'features.shell_tool=false',
                        '-c', 'features.skip_host_skill_discovery=true'])
        if not web:
            command.extend(['-c', 'web_search="disabled"'])
        if model is not None:
            if not isinstance(model, str) or not re.fullmatch(r'[\w][\w.\-/:]*', model):
                raise ValueError('无效的 Codex 模型名称。')
            command.extend(['-m', model])
        if effort is not None:
            if not isinstance(effort, str) or not re.fullmatch('[a-z]+', effort):
                raise ValueError('无效的模型推理强度。')
            command.extend(['-c', 'model_reasoning_effort=' + json.dumps(effort)])
        if image is not None:
            local_image = workspace / 'photo.jpg'
            shutil.copyfile(image, local_image)
            command.extend(['-i', local_image.name])
        for index, photo in enumerate(attachments, start=1):
            extension = Path(photo).suffix.lower()
            if extension not in ('.png', '.jpg', '.jpeg', '.webp'):
                raise ValueError('调色者的附图需要 PNG、JPG 或 WebP。')
            local_image = workspace / f'photo-{index}{extension}'
            shutil.copyfile(photo, local_image)
            command.extend(['-i', local_image.name])
        output = workspace / 'answer.json'
        command.extend(['--output-last-message', str(output), '-'])
        instruction = prompt.rstrip() + '\n最终只交回一个 JSON 对象，使用中文作答。'
        try:
            result = subprocess.run(command, cwd=directory, env=env, input=instruction.encode('utf-8'),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=900,
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        except subprocess.TimeoutExpired:
            raise RuntimeError('独立 Codex 会话在 15 分钟内未完成，可重试。') from None
        if result.returncode:
            raise RuntimeError(_failure_message(result.stderr))
        if not output.is_file():
            raise RuntimeError('独立 Codex 会话没有交回结果。')
        response = output.read_text(encoding='utf-8-sig').strip()
        fenced = re.fullmatch(r'```(?:json)?\s*(.*?)\s*```', response, flags=re.DOTALL | re.IGNORECASE)
        try:
            value = json.loads(fenced.group(1) if fenced else response)
        except ValueError:
            raise ValueError('独立 Codex 会话未返回有效 JSON。') from None
        if not isinstance(value, dict):
            raise ValueError('独立 Codex 会话需要返回 JSON 对象。')
        return value
