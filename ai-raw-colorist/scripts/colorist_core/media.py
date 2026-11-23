"""Resolve tutorials, preserve captions, and sample actual video frames/audio."""
import html
import http.cookiejar
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlparse
import imageio_ffmpeg
import requests
from PIL import Image, ImageDraw
from .common import write_json

MOBILE_UA = ('Mozilla/5.0 (Linux; Android 13; Pixel 7 Pro) AppleWebKit/537.36 '
             '(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36')


def extract_url(text):
    match = re.search(r'https?://[^\s<>"\u3000]+', text)
    if not match:
        raise ValueError('分享文案中没有 HTTP/HTTPS 链接。')
    return match.group(0).rstrip('.,;!?)\]}，。；！）》」')


def ffmpeg():
    return shutil.which('ffmpeg') or imageio_ffmpeg.get_ffmpeg_exe()


def run_ffmpeg(args, timeout=600):
    result = subprocess.run([ffmpeg(), '-nostdin', '-hide_banner', '-y', *map(str, args)],
                            capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError('视频处理失败：' + result.stderr.decode('utf-8', 'replace')[-1800:])
    return result


def json_states(page):
    from yt_dlp.utils import js_to_json
    decoder = json.JSONDecoder()
    for marker in [r'window\._ROUTER_DATA\s*=', r'window\.__INITIAL_STATE__\s*=',
                   r'<script[^>]+id=["\']RENDER_DATA["\'][^>]*>',
                   r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>']:
        for match in re.finditer(marker, page):
            tail = html.unescape(page[match.end():].split('</script>', 1)[0]).strip()
            if tail.startswith('%'):
                tail = unquote(tail)
            try:
                yield decoder.raw_decode(tail)[0]
            except ValueError:
                try:
                    yield json.loads(js_to_json(tail.rstrip(';')))
                except ValueError:
                    continue


def objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from objects(child)


def parse_page(page, platform, target_id=None):
    for state in json_states(page):
        for obj in objects(state):
            if platform == 'douyin' and ('video' in obj or 'images' in obj) and ('aweme_id' in obj or 'desc' in obj):
                if target_id and str(obj.get('aweme_id', '')) != target_id:
                    continue
                video = obj.get('video') or {}
                urls = (video.get('play_addr') or {}).get('url_list', [])
                for rate in video.get('bit_rate', []):
                    urls += (rate.get('play_addr') or {}).get('url_list', [])
                images = [(entry.get('url_list') or [''])[0] for entry in obj.get('images') or []]
                if urls or any(images):
                    return {'title': obj.get('desc', ''), 'urls': urls, 'images': list(filter(None, images))}
            if platform == 'xiaohongshu' and ('video' in obj or 'imageList' in obj) and ('noteId' in obj or 'desc' in obj):
                if target_id and str(obj.get('noteId', target_id)) != target_id:
                    continue
                urls = []
                for stream in objects(obj.get('video', {})):
                    if stream.get('masterUrl'):
                        urls.append(stream['masterUrl'])
                    urls.extend(stream.get('backupUrls') or [])
                images = [entry.get('urlDefault') or entry.get('urlPre') for entry in obj.get('imageList') or []]
                if urls or any(images):
                    return {'title': obj.get('title') or obj.get('desc', ''), 'urls': urls, 'images': list(filter(None, images))}
    if platform == 'douyin':
        # Mirrors the mobile-share fallback in AIcamera's DouyinService.
        matches = re.findall(r'https:[^"\s<>]*?playwm[^"\s<>]*', page)
        if matches:
            urls = []
            for match in matches:
                try:
                    urls.append(html.unescape(json.loads('"' + match + '"')))
                except ValueError:
                    continue
            if urls:
                return {'title': '抖音教程', 'urls': urls, 'images': []}
    raise ValueError('分享页未返回可用媒体，可能需要登录、完整分享链接或作品已不可用。')


def stream_download(session, url, target, referer):
    temporary = target.with_suffix(target.suffix + '.part')
    try:
        with session.get(url, headers={'Referer': referer}, timeout=(20, 90), stream=True) as response:
            response.raise_for_status()
            if 'text/html' in response.headers.get('Content-Type', ''):
                raise ValueError('媒体地址返回网页，未下载有效视频。')
            total = 0
            with temporary.open('wb') as output:
                for chunk in response.iter_content(1024 * 1024):
                    total += len(chunk)
                    if total > 2 * 1024 ** 3:
                        raise ValueError('单个视频超过 2 GiB，请提供教程片段。')
                    output.write(chunk)
        if not total:
            raise ValueError('下载文件为空。')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def download_tutorial(source, folder, cookies=None):
    from yt_dlp import YoutubeDL
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    url = extract_url(source)
    session = requests.Session()
    session.headers['User-Agent'] = MOBILE_UA
    if cookies:
        jar = http.cookiejar.MozillaCookieJar(str(Path(cookies).resolve()))
        jar.load(ignore_discard=True, ignore_expires=True)
        session.cookies.update(jar)
    host = urlparse(url).hostname or ''
    if host in {'v.douyin.com', 'b23.tv', 'xhslink.com', 'www.xhslink.com'}:
        response = session.get(url, timeout=(20, 40))
        response.raise_for_status()
        url = response.url
    warnings = []

    class Logger:
        def debug(self, message):
            pass
        def warning(self, message):
            pass
        def error(self, message):
            pass

    options = {'outtmpl': str(folder / 'tutorial.%(ext)s'), 'noplaylist': True,
               'format': 'bv*[height<=1080]+ba/b[height<=1080]/b', 'merge_output_format': 'mp4',
               'ffmpeg_location': ffmpeg(), 'writesubtitles': True, 'writeautomaticsub': True,
               'subtitleslangs': ['zh.*', 'ai-zh.*', 'en.*'], 'subtitlesformat': 'vtt/srt/best',
               'socket_timeout': 35, 'retries': 2, 'fragment_retries': 2,
               'max_filesize': 2 * 1024 ** 3, 'logger': Logger(), 'quiet': True}
    if cookies:
        options['cookiefile'] = str(Path(cookies).resolve())
    try:
        with YoutubeDL(options) as downloader:
            info = downloader.extract_info(url, download=True)
        paths = [p for p in folder.glob('tutorial.*') if p.suffix.lower() in {'.mp4', '.webm', '.mkv', '.flv', '.mov'}]
        if not paths:
            raise ValueError('解析器没有生成视频文件。')
        return {'source': source, 'url': url, 'title': info.get('title', ''), 'path': str(paths[0].resolve()),
                'description': info.get('description', ''), 'extractor': info.get('extractor'), 'warnings': warnings}
    except Exception as error:
        warnings.append(f'通用解析器未成功（{type(error).__name__}），已尝试移动分享页回退。')
    host = urlparse(url).hostname or ''
    platform = 'douyin' if host.endswith(('.douyin.com', '.iesdouyin.com')) else 'xiaohongshu' if host.endswith('.xiaohongshu.com') else None
    if not platform:
        raise RuntimeError('视频解析失败。可使用 --cookies 指定你导出的 Netscape cookies 文件，或提供本地视频；未获取到内容时不能推断教程参数。')
    target = re.search(r'/(?:video|note|explore|discovery/item|share/video)/(\w+)', url)
    target_id = target.group(1) if target else None
    if platform == 'douyin' and target_id:
        url = f'https://www.iesdouyin.com/share/video/{target_id}/'
    response = session.get(url, timeout=(20, 45))
    response.raise_for_status()
    parsed = parse_page(response.text, platform, target_id)
    if not parsed['urls'] and parsed['images']:
        images = []
        for i, address in enumerate(parsed['images']):
            path = folder / f'slide-{i:03d}.jpg'
            stream_download(session, address, path, url)
            with Image.open(path) as im:
                im.convert('RGB').save(path)
            images.append(str(path.resolve()))
        return {'source': source, 'url': url, 'title': parsed['title'], 'slides': images, 'warnings': warnings}
    for address in dict.fromkeys(parsed['urls']):
        try:
            target_path = folder / 'tutorial.mp4'
            stream_download(session, address, target_path, url)
            return {'source': source, 'url': url, 'title': parsed['title'], 'path': str(target_path.resolve()), 'warnings': warnings}
        except (requests.RequestException, ValueError):
            continue
    raise RuntimeError('平台拒绝了媒体下载。请提供有效 cookies、完整分享链接或本地视频；不会绕过登录或验证码。')


def contact_sheets(frames, folder):
    sheets = []
    for start in range(0, len(frames), 16):
        batch = frames[start:start + 16]
        sheet = Image.new('RGB', (1280, math.ceil(len(batch) / 4) * 205), '#17191c')
        draw = ImageDraw.Draw(sheet)
        for i, frame in enumerate(batch):
            with Image.open(frame['path']) as im:
                im.thumbnail((312, 174))
                x, y = (i % 4) * 320, (i // 4) * 205
                sheet.paste(im, (x, y + 22))
                draw.text((x + 4, y + 4), f"{frame['seconds']:.1f}s  #{start+i+1}", fill='white')
        path = folder / f'contact-{start // 16:02d}.jpg'
        sheet.save(path, quality=90)
        sheets.append(str(path.resolve()))
    return sheets


def extract_frames(path, folder, interval=4, limit=120, at=None):
    if interval <= 0 or limit < 1:
        raise ValueError('抽帧间隔和上限必须大于零。')
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    probe = subprocess.run([ffmpeg(), '-hide_banner', '-i', str(path)], capture_output=True, timeout=45)
    text = probe.stderr.decode('utf-8', 'replace')
    match = re.search(r'Duration:\s*(\d+):(\d+):([\d.]+)', text)
    if not match:
        raise ValueError('文件不是可解码的视频或无法读取时长。')
    duration = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
    if duration <= 0:
        raise ValueError('视频时长为零。')
    times = at if at is not None else [i * max(interval, duration / limit) for i in range(min(limit, math.ceil(duration / interval)))]
    if any(t < 0 or t >= duration for t in times):
        raise ValueError('抽帧时间超出视频长度。')
    frames = []
    for index, seconds in enumerate(times):
        output = folder / f'frame-{index:04d}-{seconds:.2f}.jpg'
        run_ffmpeg(['-ss', seconds, '-i', path, '-frames:v', '1', '-vf', 'scale=1280:-2', '-q:v', '2', output], 120)
        if not output.exists():
            continue
        frames.append({'seconds': seconds, 'path': str(output.resolve())})
    if not frames:
        raise ValueError('没有提取到任何视频帧。')
    return {'duration': duration, 'frames': frames, 'contact_sheets': contact_sheets(frames, folder),
            'has_audio': 'Audio:' in text, 'sample_interval': max(interval, duration / limit)}


def transcribe(path, folder, model='base'):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        subprocess.run([sys.executable, '-m', 'pip', 'install', 'faster-whisper>=1.1,<2'], check=True)
        from faster_whisper import WhisperModel
    from .common import ROOT
    audio = folder / 'audio.wav'
    run_ffmpeg(['-i', path, '-vn', '-ac', '1', '-ar', '16000', audio])
    engine = WhisperModel(model, device='cpu', compute_type='int8', download_root=str(ROOT / '.runtime' / 'asr-models'))
    segments, info = engine.transcribe(str(audio), beam_size=5, vad_filter=True)
    result = {'language': info.language, 'segments': [{'start': s.start, 'end': s.end, 'text': s.text} for s in segments]}
    write_json(folder / 'transcript.json', result)
    return result


def prepare_tutorial(source, folder, cookies=None, asr=True, interval=4, limit=120):
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if not re.search(r'https?://', source) and Path(source).is_file():
        info = {'source': str(Path(source).resolve()), 'path': str(Path(source).resolve()), 'title': Path(source).stem, 'warnings': []}
    else:
        info = download_tutorial(source, folder, cookies)
    if info.get('path'):
        info.update(extract_frames(info['path'], folder / 'frames', interval, limit))
        captions = []
        for path in folder.glob('*'):
            if path.suffix in {'.srt', '.vtt', '.json3'}:
                captions.append({'file': str(path), 'text': path.read_text(encoding='utf-8-sig')})
        info['captions'] = captions
        if info['has_audio'] and not captions and asr:
            try:
                info['transcript'] = transcribe(info['path'], folder)
            except Exception as error:
                info['warnings'].append(f'语音转写失败：{type(error).__name__}。必须检查画面证据；缺少关键语音时不能声称完整理解教程。')
        elif info['has_audio'] and not captions:
            info['warnings'].append('未进行语音转写；仅有视频帧。')
    write_json(folder / 'tutorial.json', info)
    return info
