"""Strict, round-trippable Camera Raw settings shared by AI, renderer and UI."""
import math
from pathlib import Path
import xml.etree.ElementTree as ET
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError
from .common import atomic_write
from .geometry import (CROP_EDGES, GEOMETRY_DEFAULTS, GEOMETRY_KEYS, GEOMETRY_RANGES,
                       decode_crop, encode_crop, geometry_active)
from . import local_masks

CRS = 'http://ns.adobe.com/camera-raw-settings/1.0/'
RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#'
X = 'adobe:ns:meta/'
TIFF = 'http://ns.adobe.com/tiff/1.0/'


def retain_metadata(previous, settings, *, backed_up=False):
    """Carry non-develop RDF properties, including structured keywords, into the final sidecar."""
    if not previous or previous == settings:
        return settings
    try:
        old = minidom.parseString(previous)
    except ExpatError as error:
        if backed_up:
            return settings
        raise ValueError('已有 XMP 无法解析，已保留原文件。') from error
    result = minidom.parseString(settings)
    target = result.getElementsByTagNameNS(RDF,'RDF')[0]
    added = False
    for rdf in old.getElementsByTagNameNS(RDF,'RDF'):
        for desc in rdf.childNodes:
            if desc.nodeType != Node.ELEMENT_NODE or (desc.namespaceURI,desc.localName) != (RDF,'Description'):
                continue
            copy = result.importNode(desc, deep=True)
            meaningful = False
            for attr in list(copy.attributes.values()):
                if attr.namespaceURI == CRS or (attr.namespaceURI == TIFF and attr.localName in {'Orientation','ImageWidth','ImageLength'}):
                    copy.removeAttributeNode(attr)
                elif attr.namespaceURI not in {RDF,'http://www.w3.org/2000/xmlns/'}:
                    meaningful = True
            for child in list(copy.childNodes):
                if child.nodeType != Node.ELEMENT_NODE:
                    continue
                if child.namespaceURI == CRS or (child.namespaceURI == TIFF and child.localName in {'Orientation','ImageWidth','ImageLength'}):
                    copy.removeChild(child)
                else:
                    meaningful = True
            if not meaningful:
                continue
            ancestor = desc.parentNode
            while ancestor and ancestor.nodeType == Node.ELEMENT_NODE:
                for attr in ancestor.attributes.values():
                    if attr.namespaceURI == 'http://www.w3.org/2000/xmlns/' and not copy.hasAttribute(attr.name):
                        copy.setAttributeNS(attr.namespaceURI,attr.name,attr.value)
                ancestor = ancestor.parentNode
            target.appendChild(copy)
            added = True
    return result.toxml(encoding='utf-8') if added else settings
for prefix, namespace in [('x', X), ('rdf', RDF), ('crs', CRS), ('tiff', TIFF)]:
    ET.register_namespace(prefix, namespace)

RANGES = {'Exposure2012': (-5, 5), 'Temperature': (2000, 50000), 'Tint': (-150, 150),
          'Sharpness': (0, 150), 'SharpenRadius': (0.5, 3),
          'LuminanceSmoothing': (0, 100), 'ColorNoiseReduction': (0, 100),
          'PostCropVignetteAmount': (-100, 100), 'GrainAmount': (0, 100),
          'VignetteAmount': (-100, 100), 'VignetteMidpoint': (0, 100),
          'SplitToningBalance': (-100, 100)}
RANGES.update(GEOMETRY_RANGES)
for key in ['Contrast2012', 'Highlights2012', 'Shadows2012', 'Whites2012', 'Blacks2012',
            'Clarity2012', 'Texture', 'Dehaze', 'Vibrance', 'Saturation',
            'ParametricShadows', 'ParametricDarks', 'ParametricLights', 'ParametricHighlights']:
    RANGES[key] = (-100, 100)
COLORS = ['Red', 'Orange', 'Yellow', 'Green', 'Aqua', 'Blue', 'Purple', 'Magenta']
for channel in COLORS:
    for kind in ['Hue', 'Saturation', 'Luminance']:
        RANGES[f'{kind}Adjustment{channel}'] = (-100, 100)
for region in ['Shadow', 'Highlight']:
    RANGES[f'SplitToning{region}Hue'] = (0, 360)
    RANGES[f'SplitToning{region}Saturation'] = (0, 100)
CURVES = ['ToneCurvePV2012' + suffix for suffix in ['', 'Red', 'Green', 'Blue']]
ALIASES = {key: key + '2012' for key in ['Exposure', 'Contrast', 'Highlights', 'Shadows', 'Whites', 'Blacks', 'Clarity']}
METADATA = {'Version', 'ProcessVersion', 'RawFileName', 'AlreadyApplied', 'HasSettings', 'ToneCurveName2012'}


def defaults():
    data = {key: 0 for key in RANGES}
    data.update(GEOMETRY_DEFAULTS)
    data.update(WhiteBalance='As Shot', Temperature=6500, Tint=0, SharpenRadius=1.0,
                VignetteMidpoint=50, LocalMasks=[])
    data.update({key: [[0, 0], [255, 255]] for key in CURVES})
    return data


def validate(data, partial=False):
    if not isinstance(data, dict):
        raise ValueError('调色参数必须是 JSON 对象。')
    result = {} if partial else defaults()
    for name, value in data.items():
        key = ALIASES.get(name, name)
        if key in RANGES:
            if isinstance(value, bool):
                raise ValueError(f'{key} 不能是布尔值。')
            number = float(value)
            low, high = RANGES[key]
            if not math.isfinite(number) or not low <= number <= high:
                raise ValueError(f'{key} 必须在 {low}..{high} 内。')
            if key in ('PerspectiveVertical', 'PerspectiveHorizontal', 'LuminanceSmoothing',
                       'ColorNoiseReduction', 'VignetteAmount', 'VignetteMidpoint') and not number.is_integer():
                raise ValueError(f'{key} 必须为整数。')
            result[key] = number
        elif key == 'LocalMasks':
            result[key] = local_masks.validate_masks(value)
        elif key == 'WhiteBalance':
            if value not in ['As Shot', 'Custom', 'Auto']:
                raise ValueError('WhiteBalance 仅支持 As Shot / Custom / Auto。')
            result[key] = value
        elif key in CURVES:
            if not isinstance(value, list) or not 2 <= len(value) <= 32:
                raise ValueError(f'{key} 需要 2..32 个曲线点。')
            points = []
            for point in value:
                values = point.split(',') if isinstance(point, str) else point
                if not isinstance(values, (list, tuple)) or len(values) != 2:
                    raise ValueError(f'{key} 曲线点格式错误。')
                pair = [float(v) for v in values]
                if any(not math.isfinite(v) or not 0 <= v <= 255 for v in pair):
                    raise ValueError(f'{key} 曲线坐标需在 0..255 内。')
                points.append(pair)
            if points[0][0] != 0 or points[-1][0] != 255 or any(a[0] >= b[0] for a, b in zip(points, points[1:])):
                raise ValueError(f'{key} 的 x 坐标必须从 0 到 255 严格递增。')
            result[key] = points
        else:
            raise ValueError(f'渲染器不支持参数 {name}，不能把未验证的效果写入成品。')
    if ('Temperature' in data or 'Tint' in data) and 'WhiteBalance' not in data:
        result['WhiteBalance'] = 'Custom'
    if not partial and result['WhiteBalance'] == 'Custom' and 'Temperature' not in data:
        raise ValueError('自定义白平衡必须指定 Temperature。')
    for start, end in [('CropLeft', 'CropRight'), ('CropTop', 'CropBottom')]:
        if start in result and end in result and result[start] >= result[end]:
            raise ValueError(f'裁切框不能为空：{start} 必须小于 {end}。')
    return result


def write_xmp(path, data, raw_name='', *, orientation=1, native_size=None, include_geometry=True):
    settings = validate(data)
    root = ET.Element(f'{{{X}}}xmpmeta')
    rdf = ET.SubElement(root, f'{{{RDF}}}RDF')
    description = ET.SubElement(rdf, f'{{{RDF}}}Description', {f'{{{RDF}}}about': ''})
    fixed = {'Version': '18.0', 'ProcessVersion': '15.4', 'RawFileName': raw_name,
             'HasSettings': 'True', 'AlreadyApplied': 'False', 'ToneCurveName2012': 'Custom'}
    fields = {**fixed, **{key: value for key, value in settings.items()
                          if key not in GEOMETRY_KEYS and key != 'LocalMasks'}}
    if settings['VignetteAmount'] == 0 and settings['VignetteMidpoint'] == 50:
        del fields['VignetteAmount'], fields['VignetteMidpoint']
    if include_geometry:
        active = geometry_active(settings)
        fields['HasCrop'] = 'True' if active else 'False'
        fields['PerspectiveVertical'] = settings['PerspectiveVertical']
        fields['PerspectiveHorizontal'] = settings['PerspectiveHorizontal']
        if active:
            fields.update(encode_crop(settings, orientation, native_size))
            fields['CropConstrainToWarp'] = int(bool(fields['PerspectiveVertical'] or fields['PerspectiveHorizontal']))
        if active or settings['LocalMasks']:
            description.set(f'{{{TIFF}}}Orientation', str(orientation))
            if native_size is not None:
                description.set(f'{{{TIFF}}}ImageWidth', str(int(native_size[0])))
                description.set(f'{{{TIFF}}}ImageLength', str(int(native_size[1])))
        if settings['LocalMasks']:
            local_masks.write_masks(description, settings, orientation, native_size, raw_name)
    for key, value in fields.items():
        if key in CURVES:
            sequence = ET.SubElement(ET.SubElement(description, f'{{{CRS}}}{key}'), f'{{{RDF}}}Seq')
            for x, y in value:
                ET.SubElement(sequence, f'{{{RDF}}}li').text = f'{x:g}, {y:g}'
        elif key in ['Temperature', 'Tint'] and settings['WhiteBalance'] != 'Custom':
            continue
        elif key in CROP_EDGES:
            description.set(f'{{{CRS}}}{key}', format(value, '.12g'))
        else:
            description.set(f'{{{CRS}}}{key}', f'{value:g}' if isinstance(value, (float, int)) else value)
    ET.indent(root)
    atomic_write(path, ET.tostring(root, encoding='utf-8', xml_declaration=True))
    return settings


def read_xmp(path, fallback_geometry=None):
    root = ET.fromstring(Path(path).read_bytes())
    values = {}
    tiff = {}
    groups = []
    # Nested descriptions are independent mask records, not global develop settings.
    for node in (desc for rdf in root.iter(f'{{{RDF}}}RDF') for desc in rdf.findall(f'{{{RDF}}}Description')):
        for tag, value in node.attrib.items():
            if tag.startswith('{' + CRS + '}'):
                key = tag.split('}', 1)[1]
                if key not in METADATA:
                    values[key] = value
            elif tag.startswith('{' + TIFF + '}'):
                tiff[tag.split('}', 1)[1]] = value
        for child in node:
            key = child.tag.split('}', 1)[-1]
            if child.tag == local_masks.GROUP:
                groups.append(child)
            elif child.tag.startswith('{' + CRS + '}') and key not in METADATA:
                if key in CURVES:
                    values[key] = [item.text for item in child.iter(f'{{{RDF}}}li')]
                else:
                    values[key] = (child.text or '').strip()
            elif child.tag.startswith('{' + TIFF + '}') and child.text:
                tiff[key] = child.text.strip()
    has_crop = values.pop('HasCrop', 'False').strip().lower()
    if has_crop not in ('true', 'false', '1', '0'):
        raise ValueError('XMP 的 HasCrop 必须是布尔值。')
    if values.pop('PerspectiveUpright', '0') != '0':
        raise ValueError('仅支持手动透视校正，无法还原此 XMP 的 Upright 变形。')
    if values.pop('CropConstrainToWarp', '0') not in ('0', '1'):
        raise ValueError('无效的 XMP CropConstrainToWarp。')
    cropped = has_crop in ('true', '1')
    if cropped or groups:
        supplemental = {}
        if fallback_geometry and any(key not in tiff for key in ('Orientation', 'ImageWidth', 'ImageLength')):
            supplemental = fallback_geometry()
        orientation = int(tiff['Orientation']) if 'Orientation' in tiff else supplemental.get('orientation', 1)
        size = ([int(tiff['ImageWidth']), int(tiff['ImageLength'])]
                if 'ImageWidth' in tiff and 'ImageLength' in tiff else supplemental.get('native_size'))
    if cropped:
        validate({key: values[key] for key in ('CropAngle', 'PerspectiveVertical', 'PerspectiveHorizontal')
                  if key in values}, partial=True)
        values.update(decode_crop(values, orientation, size))
    else:
        for key in (*CROP_EDGES, 'CropAngle'):
            values.pop(key, None)
    settings = validate(values)
    if groups:
        settings['LocalMasks'] = [mask for group in groups
                                  for mask in local_masks.read_masks(group, settings, orientation, size)]
    return settings


def schema():
    return {'numeric_ranges': RANGES, 'WhiteBalance': ['As Shot', 'Auto', 'Custom'],
            'geometry_keys': list(GEOMETRY_KEYS),
            'local_masks': local_masks.MASK_SCHEMA,
            'geometry_coordinates': '按正向预览坐标裁切；0..1 对应校直、透视后去掉空白边的完整画面。CropAngle 正值使画面逆时针旋转。',
            'curves': {key: '[[0,0],...,[255,255]]; x 严格递增' for key in CURVES},
            'note': 'LibRaw 本地预览与 Adobe Camera Raw 不是同一引擎，效果近似；不得输出未列出的参数。'}
