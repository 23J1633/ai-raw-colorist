"""Lightroom radial corrections and their mapping between the crop and the sensor."""
import math
import uuid
import xml.etree.ElementTree as ET

import numpy as np
from PIL import Image

from .geometry import _rotation, mask_frame

CRS = '{http://ns.adobe.com/camera-raw-settings/1.0/}'
RDF = '{http://www.w3.org/1999/02/22-rdf-syntax-ns#}'
GROUP = CRS + 'MaskGroupBasedCorrections'
_ADJUSTMENTS = {'exposure': ('LocalExposure2012', 4), 'highlights': ('LocalHighlights2012', 100),
                'saturation': ('LocalSaturation', 100), 'clarity': ('LocalClarity2012', 100)}
MASK_SCHEMA = {
    'key': 'LocalMasks', 'type': 'radial', 'coordinates': 'center 和 radius 均相对当前裁切后正向 JPG 的宽高；radius 是半径。',
    'ranges': {'feather': [0, 100], 'exposure': [-4, 4], 'highlights': [-100, 100],
               'saturation': [-100, 100], 'clarity': [-100, 100], 'angle': [-180, 180]},
    'example': [{'type': 'radial', 'name': '主体', 'center': [.45, .62], 'radius': [.13, .10],
                 'feather': 75, 'exposure': .35, 'highlights': -15, 'saturation': -10}],
}


def _number(value, key):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'局部蒙版的 {key} 必须是有限数。')
    return float(value)


def validate_masks(items):
    if not isinstance(items, list):
        raise ValueError('LocalMasks 必须是数组；传入空数组可移除全部蒙版。')
    result = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict) or item.get('type', 'radial') != 'radial':
            raise ValueError('局部蒙版仅支持 radial 羽化径向渐变。')
        allowed = {'name', 'type', 'center', 'radius', *MASK_SCHEMA['ranges']}
        if set(item) - allowed:
            raise ValueError(f'不支持的局部蒙版字段：{sorted(set(item) - allowed)}。')
        name = item.get('name', f'径向渐变 {index}')
        if not isinstance(name, str) or not name.strip() or any(ord(char) < 32 for char in name):
            raise ValueError('蒙版需要可显示的名称。')
        mask = {'type': 'radial', 'name': name}
        for key in ('center', 'radius'):
            pair = item.get(key)
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ValueError(f'径向蒙版 {key} 需要横、纵两个分量。')
            mask[key] = [_number(v, key) for v in pair]
        if min(mask['radius']) <= 0:
            raise ValueError('径向蒙版的两个半径都必须为正数。')
        for key, (low, high) in MASK_SCHEMA['ranges'].items():
            value = _number(item.get(key, 50 if key == 'feather' else 0), key)
            if not low <= value <= high:
                raise ValueError(f'局部 {key} 必须在 {low}..{high} 内。')
            mask[key] = value
        result.append(mask)
    return result


def _ellipse(center, axes, angle):
    rotation = _rotation(angle)
    quadratic = rotation @ np.diag(1 / np.square(axes)) @ rotation.T
    conic = np.empty((3, 3))
    conic[:2, :2] = quadratic
    conic[:2, 2] = conic[2, :2] = -quadratic @ center
    conic[2, 2] = center @ quadratic @ center - 1
    return conic


def _ellipse_parameters(conic):
    quadratic = conic[:2, :2]
    center = np.linalg.solve(quadratic, -conic[:2, 2])
    scale = center @ quadratic @ center - conic[2, 2]
    values, vectors = np.linalg.eigh(quadratic / scale)
    if not np.isfinite(values).all() or min(values) <= 0:
        raise ValueError('此径向蒙版在当前透视下跨越投影边界，请缩小范围。')
    index = int(np.argmax(np.abs(vectors[0])))
    angle = (math.degrees(math.atan2(vectors[1, index], vectors[0, index])) + 90) % 180 - 90
    axes = 1 / np.sqrt(values[[index, 1 - index]])
    if math.isclose(values[0], values[1], rel_tol=1e-10):
        angle = 0
    return center, axes, angle


def _native_ellipse(mask, frame):
    sensor_map, display_size, _ = frame
    inverse = np.linalg.inv(sensor_map)
    displayed = _ellipse(np.asarray(mask['center']) * display_size,
                         np.asarray(mask['radius']) * display_size, mask['angle'])
    return _ellipse_parameters(inverse.T @ displayed @ inverse)


def _as_display(center, axes, angle, frame):
    sensor_map, display_size, _ = frame
    conic = sensor_map.T @ _ellipse(center, axes, angle) @ sensor_map
    center, axes, angle = _ellipse_parameters(conic)
    return {'center': (center / display_size).round(10).tolist(),
            'radius': (axes / display_size).round(10).tolist(), 'angle': round(angle, 8)}


def reframe_masks(items, previous, updated, *, orientation, native_size):
    """Keep existing masks on the subject across changes to a photo's crop/warp."""
    old_frame = mask_frame(previous, orientation, native_size)
    new_frame = mask_frame(updated, orientation, native_size)
    return [{**mask, **_as_display(*_native_ellipse(mask, old_frame), new_frame)}
            for mask in validate_masks(items)]


def write_masks(description, settings, orientation, native_size, raw_name):
    if native_size is None and (any(m['angle'] for m in settings['LocalMasks']) or
                                settings['PerspectiveVertical'] or settings['PerspectiveHorizontal']):
        raise ValueError('旋转或带透视的局部蒙版需要 RAW 原始宽高。')
    frame = mask_frame(settings, orientation, native_size)
    sequence = ET.SubElement(ET.SubElement(description, GROUP), RDF + 'Seq')
    for index, mask in enumerate(settings['LocalMasks']):
        # Stable across a retry of the same photo; unique per correction and component.
        prefix = f'colorist/{raw_name}/{index}/'
        correction_id = uuid.uuid5(uuid.NAMESPACE_URL, prefix + 'correction').hex.upper()
        component_id = uuid.uuid5(uuid.NAMESPACE_URL, prefix + 'radial').hex.upper()
        entry = ET.SubElement(ET.SubElement(sequence, RDF + 'li'), RDF + 'Description')
        fields = {'What': 'Correction', 'CorrectionAmount': '1', 'CorrectionActive': 'true',
                  'CorrectionName': mask['name'], 'CorrectionSyncID': correction_id}
        for key, (tag, factor) in _ADJUSTMENTS.items():
            if key != 'clarity' or mask[key]:
                fields[tag] = format(mask[key] / factor, '.12g')
        entry.attrib.update({CRS + key: value for key, value in fields.items()})
        components = ET.SubElement(ET.SubElement(entry, CRS + 'CorrectionMasks'), RDF + 'Seq')
        center, axes, angle = _native_ellipse(mask, frame)
        # Adobe stores two opposite, already rotated corners in native pixel space.
        delta = _rotation(angle) @ axes
        left, top = (center - delta) / frame[2]
        right, bottom = (center + delta) / frame[2]
        shape = {'What': 'Mask/CircularGradient', 'MaskActive': 'true', 'MaskName': mask['name'],
                 'MaskBlendMode': '0', 'MaskInverted': 'false', 'MaskSyncID': component_id,
                 'MaskValue': '1', 'Flipped': 'true', 'Version': '2', 'Midpoint': '50', 'Roundness': '0'}
        shape.update({key: format(value, '.14g') for key, value in
                      [('Left', left), ('Top', top), ('Right', right), ('Bottom', bottom),
                       ('Angle', angle), ('Feather', mask['feather'])]})
        ET.SubElement(components, RDF + 'li', {CRS + key: value for key, value in shape.items()})


def read_masks(group, settings, orientation, native_size):
    frame = mask_frame(settings, orientation, native_size)
    result = []
    if group.find(RDF + 'Seq') is None:
        raise ValueError('XMP 局部蒙版缺少 RDF 序列。')
    entries = group.findall(f'{RDF}Seq/{RDF}li')
    for item in entries:
        entry = item.find(RDF + 'Description')
        if entry is None:
            entry = item
        fields = {k.removeprefix(CRS): v for k, v in entry.attrib.items() if k.startswith(CRS)}
        if fields.get('CorrectionActive', 'true').lower() == 'false':
            continue
        shapes = entry.findall(f'{CRS}CorrectionMasks/{RDF}Seq/{RDF}li')
        if (len(shapes) != 1 or fields.get('What') != 'Correction'
                or any(child.tag != CRS + 'CorrectionMasks' for child in entry)):
            raise ValueError('此旁车包含本地渲染器未支持的复合蒙版。')
        fields_supported = {tag for tag, _ in _ADJUSTMENTS.values()}
        for key, value in fields.items():
            if key.startswith('Local') and key not in fields_supported:
                neutral = {'LocalToningHue': 240, 'LocalCurveRefineSaturation': 100}.get(key, 0)
                if float(value) != neutral:
                    raise ValueError(f'不支持旁车中的局部调整 {key}。')
        shape = shapes[0].find(RDF + 'Description')
        if shape is None:
            shape = shapes[0]
        if len(shape):
            raise ValueError('此蒙版包含本地渲染器未支持的范围或叠加选区。')
        attrs = {key.removeprefix(CRS): value for key, value in shape.attrib.items()}
        if attrs.get('MaskActive', 'true').lower() == 'false':
            continue
        if (attrs.get('What') != 'Mask/CircularGradient' or attrs.get('Flipped', '').lower() != 'true'
                or attrs.get('MaskInverted', 'false').lower() != 'false'
                or attrs.get('MaskBlendMode', '0') != '0' or float(attrs.get('MaskValue', 1)) != 1
                or float(attrs.get('Roundness', 0)) != 0 or float(attrs.get('Midpoint', 50)) != 50):
            raise ValueError('此旁车的蒙版类型、反选或混合方式不在支持范围内。')
        raw_size = frame[2]
        first = np.array([float(attrs['Left']), float(attrs['Top'])]) * raw_size
        last = np.array([float(attrs['Right']), float(attrs['Bottom'])]) * raw_size
        angle = float(attrs.get('Angle', 0))
        if native_size is None and angle:
            raise ValueError('旋转的局部蒙版需要 RAW 原始宽高。')
        axes = np.abs(_rotation(-angle) @ ((last - first) / 2))
        if not np.isfinite(axes).all() or min(axes) <= 0:
            raise ValueError('XMP 径向蒙版的边界无效。')
        mask = _as_display((first + last) / 2, axes, angle, frame)
        mask.update(type='radial', name=fields.get('CorrectionName') or f'径向渐变 {len(result)+1}',
                    feather=float(attrs.get('Feather', 50)))
        amount = float(fields.get('CorrectionAmount', 1))
        for key, (tag, factor) in _ADJUSTMENTS.items():
            mask[key] = round(float(fields.get(tag, 0)) * factor * amount, 9)
        result.append(mask)
    return validate_masks(result)


def _broad_contrast(linear):
    """Compute a linear-light large-scale luminance residual for local clarity."""
    light = linear @ np.array([.2126, .7152, .0722], dtype=np.float32)
    height, width = light.shape
    scale = min(1, 512 / max(width, height))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    reduced = np.asarray(Image.fromarray(light).resize(size, Image.Resampling.BOX))
    radius = max(1, round(max(size) * .014))
    # Three separable box convolutions approximate a Gaussian in floating point.
    for _ in range(3):
        for axis in (0, 1):
            rows = np.moveaxis(reduced, axis, 0)
            padded = np.pad(rows, ((radius + 1, radius), (0, 0)), mode='edge')
            sums = np.cumsum(padded, axis=0, dtype=np.float64)
            length = 2 * radius + 1
            reduced = np.moveaxis(((sums[length:] - sums[:-length]) / length).astype(np.float32), 0, axis)
    blurred = np.asarray(Image.fromarray(reduced).resize((width, height), Image.Resampling.BILINEAR))
    return light - blurred


def apply_masks(linear, settings, orientation, native_size):
    """Evaluate native ellipses at the pixels of the final, upright composition."""
    masks = [m for m in settings.get('LocalMasks', []) if any(m.get(k, 0) for k in _ADJUSTMENTS)]
    if not masks:
        return linear
    frame = mask_frame(settings, orientation, native_size)
    height, width = linear.shape[:2]
    mapping = frame[0] @ np.diag([frame[1][0] / width, frame[1][1] / height, 1])
    x = np.arange(width, dtype=np.float32)[None, :] + .5
    output = linear.copy()
    contrast = _broad_contrast(linear) if any(m.get('clarity') for m in masks) else None
    shapes = [(*_native_ellipse(mask, frame), mask) for mask in masks]
    for start in range(0, height, 192):
        stop = min(start + 192, height)
        y = np.arange(start, stop, dtype=np.float32)[:, None] + .5
        def component(row):
            a, b, c = mapping[row].astype(np.float32)
            return a * x + b * y + c
        divisor = component(2)
        native_x, native_y = component(0) / divisor, component(1) / divisor
        rgb = output[start:stop]
        for center, axes, angle, mask in shapes:
            dx, dy = native_x - np.float32(center[0]), native_y - np.float32(center[1])
            cosine, sine = _rotation(angle)[:, 0].astype(np.float32)
            rho = np.hypot((cosine * dx + sine * dy) / np.float32(axes[0]),
                           (cosine * dy - sine * dx) / np.float32(axes[1]))
            feather = mask['feather'] / 100
            if feather:
                # A soft ramp extends a little past the drawn ellipse, as in ACR.
                weight = np.interp(rho, [max(0, 1 - 1.4 * feather), 1 - .5 * feather, 1, 1 + .45 * feather],
                                   [1, .5, .16, 0]).astype(np.float32)
            else:
                weight = (rho < 1).astype(np.float32)
            luminance = rgb @ np.array([.2126, .7152, .0722], dtype=np.float32)
            if mask.get('clarity'):
                change = contrast[start:stop] * (.75 * mask['clarity'] / 100) * weight
                darker = np.maximum(0, 1 + np.minimum(change, 0) / np.maximum(luminance, 1e-6))
                rgb *= darker[:, :, None]
                rgb += np.maximum(change, 0)[:, :, None]
                luminance = rgb @ np.array([.2126, .7152, .0722], dtype=np.float32)
            if mask['saturation']:
                rgb += (rgb - luminance[:, :, None]) * ((mask['saturation'] / 100) * weight[:, :, None])
                np.maximum(rgb, 0, out=rgb, where=weight[:, :, None] > 0)
            ev = mask['exposure'] + mask['highlights'] / 100 * np.clip(luminance, 0, 1)**.65
            rgb *= np.exp2(ev * weight)[:, :, None]
    return output
