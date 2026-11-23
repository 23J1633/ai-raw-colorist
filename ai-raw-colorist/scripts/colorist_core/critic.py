"""The photo critic's blind input, scorecard and Chinese report."""
from io import BytesIO
from pathlib import Path
import re
import struct

from PIL import Image

from .common import ROOT, atomic_write


TEXT_FIELDS = ('title', 'introduction', 'one_line', 'strengths', 'weaknesses',
               'style', 'post_processing', 'shooting')
POINT_FIELDS = ('additions', 'deductions')
REPORT_FIELDS = set(TEXT_FIELDS) | set(POINT_FIELDS) | {'score'}
JPEG_MARKER = re.compile(rb'\xff+([\x01-\xcf\xd8-\xfe])')


def review_prompt(with_framing=False):
    """Supply the rubric and only the image-reading instructions for this packet."""
    prompt = (ROOT / 'references' / 'critic.md').read_text(encoding='utf-8')
    if with_framing:
        prompt += '\n' + (ROOT / 'references' / 'crop-review.md').read_text(encoding='utf-8')
    return prompt


def _text(value, key):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'评审字段 {key} 需要非空文字。')
    return value.strip()


def _points(value, key):
    if not isinstance(value, list):
        raise ValueError(f'评审字段 {key} 需要数组。')
    result = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {'reason', 'points'}:
            raise ValueError(f'{key} 的每项都需要 reason 和 points。')
        points = entry['points']
        if type(points) is not int or not 1 <= abs(points) <= 100:
            raise ValueError(f'{key} 的分值必须是绝对值在 1 到 100 之间的整数。')
        if (points > 0) != (key == 'additions'):
            raise ValueError('加分项必须填正数，扣分项必须填负数。')
        result.append({'reason': _text(entry['reason'], 'reason'), 'points': points})
    return result


def validate_report(value, require_framing=False):
    """Check the critic's stated score without correcting or inflating it."""
    if not isinstance(value, dict):
        raise ValueError('评审报告需要 JSON 对象。')
    optional = {'calculation', 'framing'}
    if not REPORT_FIELDS <= set(value) or set(value) - REPORT_FIELDS - optional:
        missing = sorted(REPORT_FIELDS - value.keys())
        extra = sorted(value.keys() - REPORT_FIELDS - optional)
        raise ValueError(f'评审报告字段不符。缺少 {missing}，额外 {extra}。')
    report = {key: _text(value[key], key) for key in TEXT_FIELDS}
    if not re.search(r'[\u3400-\u9fff\U00020000-\U0002fa1f]', report['introduction']):
        raise ValueError('照片简介须按评审要求使用中文。')
    score = value['score']
    if type(score) is not int or not 0 <= score <= 100:
        raise ValueError('总体评分必须是 0 到 100 之间的整数。')
    for key in POINT_FIELDS:
        report[key] = _points(value[key], key)
    computed = 100 + sum(entry['points'] for key in POINT_FIELDS for entry in report[key])
    if computed != score:
        raise ValueError(f'评审分数不一致。100 分加上逐项加减得到 {computed}，报告给出 {score}。')
    report['score'] = score
    if require_framing or 'framing' in value:
        from .composition import valid_decision
        report['framing'] = valid_decision(value.get('framing'))
    return report


def _point_lines(entries):
    return [f"  - {entry['reason']}（{entry['points']:+d} 分）" for entry in entries] or ['  - 无（0 分）']


def to_markdown(value):
    report = validate_report(value)
    added = sum(entry['points'] for entry in report['additions'])
    deducted = sum(entry['points'] for entry in report['deductions'])
    lines = [
        '## 照片名称', '', report['title'], '',
        '## 照片简介', '', report['introduction'], '',
        f"## 1. 总体评分：{report['score']}/100", '',
        f"**一句话短评**：{report['one_line']}", '',
        '## 2. 深度赏析', '',
        '- **加分项 (Points Added)**', *_point_lines(report['additions']),
        '- **扣分项 (Points Deducted)**', *_point_lines(report['deductions']),
        f"- **核算**：100 + {added} + ({deducted}) = {report['score']}", '',
        '## 3. 详细评价 (Pros & Cons)', '',
        f"- **优点**：{report['strengths']}",
        f"- **不足**：{report['weaknesses']}",
        f"- **风格判定**：{report['style']}", '',
        '## 4. 改进建议 (Improvement)', '',
        f"- **后期思路**：{report['post_processing']}",
        f"- **拍摄建议**：{report['shooting']}",
    ]
    if report.get('framing'):
        lines.append(f"- **取景依据**：{report['framing']['reason']}")
    return '\n'.join(lines) + '\n'


def _segment(marker, payload):
    return struct.pack('>BBH', 0xff, marker, len(payload) + 2) + payload


def make_blind_image(source, destination):
    """Anonymize a renderer-produced sRGB JPEG, preserving all encoded image scans."""
    target = Path(destination)
    if target.resolve() == Path(source).resolve():
        raise ValueError('盲评图需要独立路径。')
    data = Path(source).read_bytes()
    with Image.open(BytesIO(data)) as photo:
        if photo.format != 'JPEG' or photo.mode != 'RGB':
            raise ValueError('盲评需要当前版本渲染的 sRGB JPG。')
        orientation = photo.getexif().get(274, 1)

    # All candidate renders use sRGB. Write only fixed display metadata.
    result = bytearray(b'\xff\xd8')
    result.extend(_segment(0xe0, b'JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00'))
    icc = (ROOT / 'assets' / 'sRGB.icc').read_bytes()
    result.extend(_segment(0xe2, b'ICC_PROFILE\x00\x01\x01' + icc))
    if orientation in range(2, 9):
        clean = Image.Exif()
        clean[274] = orientation
        result.extend(_segment(0xe1, clean.tobytes()))

    cursor = 2
    while cursor < len(data):
        marker = JPEG_MARKER.match(data, cursor)
        if marker is None:
            break
        code = marker.group(1)[0]
        if code == 0xd9:
            result.extend(b'\xff\xd9')
            atomic_write(target, bytes(result))
            return target
        header = marker.end()
        if code == 0x01:  # Standalone TEM marker.
            result.extend(data[cursor:header])
            cursor = header
            continue
        length = int.from_bytes(data[header:header + 2], 'big')
        end = header + length
        if length < 2 or end > len(data):
            break
        if not (0xe0 <= code <= 0xef or code == 0xfe):
            result.extend(data[cursor:end])
        cursor = end
        if code == 0xda:
            # FF00 and restart markers belong to the compressed scan; copy them intact.
            following = JPEG_MARKER.search(data, cursor)
            if following is None:
                break
            result.extend(data[cursor:following.start()])
            cursor = following.start()
    raise ValueError('当前成片的 JPEG 数据不完整，无法送审。')
