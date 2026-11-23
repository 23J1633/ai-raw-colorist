"""Validate published recipes and derive a first render from one cited source."""
from datetime import date
import json
import math
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

from . import xmp
from .common import ROOT


_STYLE_RANGES = {key: bounds for key, bounds in xmp.RANGES.items() if key not in xmp.GEOMETRY_KEYS}
_XMP_FIELDS = set(_STYLE_RANGES) | set(xmp.CURVES) | {'WhiteBalance'}
_ADOBE_APP = re.compile(r'\b(?:lightroom|camera\s+raw|acr)\b', re.IGNORECASE)
_LEGACY_APP = re.compile(r'\b(?:lightroom\s+[123]|(?:camera\s+raw|acr)\s+[1-6])\b|'
                         r'\b(?:pv|process\s*(?:version)?)\s*(?:2003|2010)\b', re.IGNORECASE)
_SLIDER_NAMES = {key.casefold(): key for key in _XMP_FIELDS}
_SLIDER_NAMES.update({name.casefold(): key for name, key in xmp.ALIASES.items()})
_SLIDER_NAMES.update({
    'white balance': 'WhiteBalance', 'temp': 'Temperature', 'grain amount': 'GrainAmount',
    'sharpening amount': 'Sharpness', 'sharpening radius': 'SharpenRadius',
    'post-crop vignetting amount': 'PostCropVignetteAmount',
    '曝光度': 'Exposure2012', '曝光': 'Exposure2012', '对比度': 'Contrast2012',
    '高光': 'Highlights2012', '阴影': 'Shadows2012', '白色色阶': 'Whites2012',
    '黑色色阶': 'Blacks2012', '清晰度': 'Clarity2012', '纹理': 'Texture',
    '去朦胧': 'Dehaze', '自然饱和度': 'Vibrance', '鲜艳度': 'Vibrance',
    '饱和度': 'Saturation', '色温': 'Temperature', '色调': 'Tint', '颗粒数量': 'GrainAmount',
})
for color in xmp.COLORS:
    for component in ('Hue', 'Saturation', 'Luminance'):
        _SLIDER_NAMES[f'{color} {component}'.casefold()] = f'{component}Adjustment{color}'


def _object(value, label, required, optional=()):
    if not isinstance(value, dict):
        raise ValueError(f'{label} 必须是 JSON 对象。')
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    if missing or extra:
        raise ValueError(f'{label} 字段不符。缺少 {sorted(missing)}，多出 {sorted(map(str, extra))}。')


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label} 需要非空文本。')
    return value.strip()


def _number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _points(value):
    return isinstance(value, list) and bool(value) and all(
        isinstance(point, list) and len(point) == 2 and all(_number(n) for n in point)
        for point in value
    )


def _source_url(url):
    parts = urlsplit(url)
    if (parts.scheme not in {'http', 'https'} or not parts.hostname or
            parts.username is not None or parts.password is not None or
            any(c.isspace() or ord(c) < 32 for c in url)):
        raise ValueError('来源需要可打开的 HTTP(S) 原文链接。')
    query = sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                   if not key.casefold().startswith('utm_'))
    port = parts.port if parts.port not in (80, 443) else None
    return parts.hostname.casefold().removeprefix('www.'), port, parts.path.rstrip('/'), tuple(query)


def _check_sources(sources):
    if not isinstance(sources, list) or len(sources) < 2:
        raise ValueError('至少需要两位独立作者发布的调色来源。')
    indexed, urls, authors = {}, set(), set()
    for source in sources:
        _object(source, '来源', ('id', 'author', 'title', 'url', 'locator', 'software', 'format', 'settings'))
        fields = {k: _text(source[k], k) for k in source if k != 'settings'}
        identifier, url = fields['id'], _source_url(fields['url'])
        if identifier in indexed or url in urls:
            raise ValueError(f'来源编号或原文链接重复：{identifier}。')
        if fields['format'] not in {'adobe-sliders', 'adobe-xmp', 'other'}:
            raise ValueError(f'{identifier} 的来源格式无效。')
        settings = source['settings']
        if not isinstance(settings, dict) or not settings:
            raise ValueError(f'{identifier} 需要原文实际发表的设置。')
        for name, value in settings.items():
            _text(name, '来源参数名')
            if not (_number(value) or _points(value) or type(value) is bool or
                    isinstance(value, str) and value.strip()):
                raise ValueError(f'{identifier} 的 {name} 需要数值、曲线坐标或简短的原始设置。')
        indexed[identifier] = source
        authors.add(' '.join(fields['author'].casefold().split()))
        urls.add(url)
    if len(authors) < 2:
        raise ValueError('不同文章需要至少两位独立作者。')
    return indexed


def _selected_parameters(source, selected):
    settings, fields = source['settings'], selected['fields']
    omitted = selected.get('omitted', {})
    if not isinstance(fields, list) or not fields or any(not isinstance(f, str) for f in fields):
        raise ValueError('selected.fields 需要原文中的字段名列表。')
    if not isinstance(omitted, dict) or any(not isinstance(v, str) or not v.strip() for v in omitted.values()):
        raise ValueError('selected.omitted 需要按字段记录未采用的理由。')
    chosen = set(fields)
    if len(chosen) != len(fields) or chosen & omitted.keys() or chosen | omitted.keys() != settings.keys():
        raise ValueError('选中来源的每项设置必须恰好列在 fields 或 omitted 中一次。')
    source_format = source['format'].strip()
    if source_format == 'other':
        raise ValueError('此来源使用另一种软件或数值尺度，无法直接生成 Adobe 参数。')
    if source_format == 'adobe-sliders':
        software = source['software']
        if not _ADOBE_APP.search(software) or _LEGACY_APP.search(software):
            raise ValueError('adobe-sliders 需要现代处理版本的 Lightroom 或 Camera Raw 同尺度设置。')
    params = {}
    for label in fields:
        if source_format == 'adobe-xmp':
            # An unversioned Contrast tag in a native XMP is a legacy process setting.
            key = label.removeprefix('crs:')
        else:
            key = _SLIDER_NAMES.get(' '.join(label.casefold().split()))
        if key not in _XMP_FIELDS:
            raise ValueError(f'无法直接映射 {label}。请列入 omitted 或另选可复现的来源。')
        if key in params:
            raise ValueError(f'多个原文标签映射到了 {key}。')
        value = settings[label]
        if ((key in xmp.RANGES and not _number(value)) or
                (key in xmp.CURVES and not _points(value))):
            raise ValueError(f'{label} 需要明确的绝对数值或完整曲线坐标，区间与相对调整不能应用。')
        params[key] = value
    if {'Tint', 'Temperature'} & params.keys() and params.get('WhiteBalance', 'Custom') != 'Custom':
        raise ValueError('固定色温和色调需要自定义白平衡。')
    xmp.validate(params)  # Check cross-field requirements against a complete first render.
    return xmp.validate(params, partial=True)


def initial_parameters(report):
    """Return only supported, directly sourced values after validating the whole report."""
    _object(report, '调研记录', ('schema_version', 'style', 'sources', 'selected'), ('searched_on',))
    if type(report['schema_version']) is not int or report['schema_version'] != 1:
        raise ValueError('调研记录需要 schema_version 1。')
    _text(report['style'], 'style')
    if 'searched_on' in report:
        date.fromisoformat(_text(report['searched_on'], 'searched_on'))
    sources = _check_sources(report['sources'])
    selected = report['selected']
    _object(selected, 'selected', ('source_id', 'reason', 'fields'), ('omitted',))
    _text(selected['reason'], 'selected.reason')
    identifier = _text(selected['source_id'], 'selected.source_id')
    if identifier not in sources:
        raise ValueError('selected.source_id 未指向任何已记录来源。')
    return _selected_parameters(sources[identifier], selected)


def validate_research(report):
    """Return the original evidence record without replacing published values with defaults."""
    initial_parameters(report)
    return report


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'调研 JSON 含重复字段：{key}。')
        result[key] = value
    return result


def load_research(path):
    """Load an independent research result without any network or model dependency."""
    return validate_research(json.loads(Path(path).read_text(encoding='utf-8-sig'), object_pairs_hook=_unique_keys))


def research_prompt(style):
    """Build a self-contained request for a fresh agent with web search access."""
    name = _text(style, '风格名称')
    guide = (ROOT / 'references' / 'style-research.md').read_text(encoding='utf-8')
    schema = xmp.schema()
    supported = {'numeric_ranges': _STYLE_RANGES, 'WhiteBalance': schema['WhiteBalance'], 'curves': schema['curves']}
    return (f'你是本次独立风格调研者。现在实际联网搜索并打开原文，只回答一份纯 JSON。'
            f'用户给出的风格名称为 {json.dumps(name, ensure_ascii=False)}，请原样写入 style。\n\n'
            f'{guide}\n\n本次渲染器支持的规范字段和范围如下。\n'
            f'{json.dumps(supported, ensure_ascii=False)}')
