"""Reversible display-space geometry and Adobe's sensor-space crop diagonal."""
import math

import numpy as np
from PIL import Image


CROP_EDGES = ('CropLeft', 'CropTop', 'CropRight', 'CropBottom')
GEOMETRY_DEFAULTS = dict(zip(CROP_EDGES, (0, 0, 1, 1)))
GEOMETRY_DEFAULTS.update(CropAngle=0, PerspectiveVertical=0, PerspectiveHorizontal=0)
GEOMETRY_KEYS = tuple(GEOMETRY_DEFAULTS)
GEOMETRY_RANGES = {key: (0, 1) for key in CROP_EDGES}
GEOMETRY_RANGES.update(CropAngle=(-45, 45), PerspectiveVertical=(-100, 100),
                       PerspectiveHorizontal=(-100, 100))

# EXIF maps the stored pixel array into the image the photographer sees. The
# linear part suffices for positions expressed relative to the centre.
_ORIENTATION = {
    1: ((1, 0), (0, 1)), 2: ((-1, 0), (0, 1)),
    3: ((-1, 0), (0, -1)), 4: ((1, 0), (0, -1)),
    5: ((0, 1), (1, 0)), 6: ((0, -1), (1, 0)),
    7: ((0, -1), (-1, 0)), 8: ((0, 1), (-1, 0)),
}


def geometry_active(settings):
    return any(settings.get(key, value) != value for key, value in GEOMETRY_DEFAULTS.items())


def _rotation(angle):
    rad = math.radians(angle)
    cosine, sine = math.cos(rad), math.sin(rad)
    return np.array([[cosine, -sine], [sine, cosine]])


def _inverse_and_fit(size, settings):
    """Map an upright, straightened frame back to source pixels, about its centre."""
    width, height = size
    undo_rotation = np.eye(3)
    undo_rotation[:2, :2] = _rotation(settings['CropAngle'])
    undo_perspective = np.eye(3)
    # Adobe does not publish its lens-dependent manual transform model. This
    # bounded projective approximation uses the same sliders, signs and pivot.
    undo_perspective[2, :2] = (settings['PerspectiveHorizontal'] * 0.008 / width,
                               settings['PerspectiveVertical'] * 0.008 / height)
    inverse = undo_perspective @ undo_rotation

    # Largest centred frame with the original aspect whose four inverse-mapped
    # corners fit in the raw. Solve the homogeneous edge inequalities directly.
    corners = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * (np.array(size) / 2)
    directions = corners @ inverse[:, :2].T
    constraints = 2 * np.abs(directions[:, :2]) / size - directions[:, 2:3]
    fit = 1 / max(1.0, float(np.max(constraints)))
    return inverse, fit


def _sensor_space(orientation, native_size, angle):
    if orientation not in _ORIENTATION:
        raise ValueError('无法确定照片方向。裁切和透视需要有效的 EXIF Orientation（1..8）。')
    if native_size is None and angle:
        raise ValueError('旋转裁切需要原始 RAW 宽高才能换算 Lightroom 裁切坐标。')
    raw_size = np.asarray(native_size if native_size is not None else (1, 1), dtype=float)
    if raw_size.shape != (2,) or not np.isfinite(raw_size).all() or (raw_size <= 0).any():
        raise ValueError('RAW 的原始宽高必须为正数。')
    orient = np.array(_ORIENTATION[orientation])
    visual_size = np.abs(orient) @ raw_size
    handedness = int(round(np.linalg.det(orient)))
    return raw_size, visual_size, orient, handedness


def _orient_rectangle(diagonal, matrix):
    # The input rectangle is axis aligned. Restore top-left/bottom-right
    # ordering after the right-angle rotations and flips.
    transformed = diagonal @ matrix.T
    return np.stack([transformed.min(axis=0), transformed.max(axis=0)])


def encode_crop(settings, orientation, native_size):
    """Encode two physical corners before straightening, in sensor coordinates."""
    angle = settings['CropAngle']
    raw_size, size, orient, handedness = _sensor_space(orientation, native_size, angle)
    _, fit = _inverse_and_fit(size, settings)
    displayed = np.array([settings[key] for key in CROP_EDGES]).reshape(2, 2)
    levelled = _orient_rectangle((displayed - 0.5) * size * fit, orient.T)
    raw_angle = angle * handedness
    diagonal = (levelled @ _rotation(raw_angle).T) / raw_size + 0.5
    # A corner lying exactly on the edge can differ by a final floating-point bit.
    return {**dict(zip(CROP_EDGES, diagonal.ravel().round(12).tolist())), 'CropAngle': raw_angle}


def decode_crop(values, orientation, native_size):
    """Invert the stored diagonal before validating the upright crop rectangle."""
    raw_angle = float(values.get('CropAngle', 0))
    raw_size, size, orient, handedness = _sensor_space(orientation, native_size, raw_angle)
    settings = {key: float(values.get(key, default)) for key, default in GEOMETRY_DEFAULTS.items()}
    settings['CropAngle'] = raw_angle * handedness
    _, fit = _inverse_and_fit(size, settings)
    diagonal = np.array([settings[key] for key in CROP_EDGES]).reshape(2, 2)
    if not np.isfinite(diagonal).all():
        raise ValueError('XMP 裁切坐标必须是有限数。')
    levelled = ((diagonal - 0.5) * raw_size) @ _rotation(-raw_angle).T
    if np.any(levelled[1] <= levelled[0]):
        raise ValueError('XMP 中的旋转裁切框为空或倒置。')
    displayed = (_orient_rectangle(levelled, orient) / (size * fit) + 0.5).round(9)
    return {**dict(zip(CROP_EDGES, displayed.ravel().tolist())), 'CropAngle': settings['CropAngle']}


def working_edge(edge, settings, frame):
    """Choose a reusable decode size with enough detail inside the final crop."""
    _, size, _, _ = _sensor_space(frame['orientation'], frame['native_size'], settings['CropAngle'])
    _, fit = _inverse_and_fit(size, settings)
    extent = size * fit * [settings['CropRight'] - settings['CropLeft'],
                           settings['CropBottom'] - settings['CropTop']]
    required = edge * max(size) / max(extent)
    # A half-size RAW decode cannot supply crops beyond this resolution.
    if required > math.ceil(max(size) / 2):
        return 0
    candidate = edge
    while candidate < required:
        candidate *= 2
    return candidate


def mask_frame(settings, orientation, native_size):
    """Map a pixel in the final crop to native sensor pixels, including perspective."""
    raw_size, size, orient, _ = _sensor_space(orientation, native_size, settings['CropAngle'])
    inverse, fit = _inverse_and_fit(size, settings)
    edges = np.array([settings[key] for key in CROP_EDGES]).reshape(2, 2)
    first, last = (edges - .5) * size * fit
    origin = np.eye(3)
    origin[:2, 2] = first
    sensor = np.eye(3)
    sensor[:2, :2] = orient.T
    sensor[:2, 2] = raw_size / 2
    return sensor @ inverse @ origin, last - first, raw_size


def apply_geometry(linear, settings):
    """Sample only the cropped region. The input is LibRaw's upright RGB image."""
    if not geometry_active(settings):
        return linear
    height, width = linear.shape[:2]
    size = np.asarray([width, height], dtype=float)
    diagonal = np.array([settings[key] for key in CROP_EDGES]).reshape(2, 2)
    if not any(settings[key] for key in ('CropAngle', 'PerspectiveVertical', 'PerspectiveHorizontal')):
        left, top = np.minimum(np.rint(diagonal[0] * size).astype(int), (width - 1, height - 1))
        right, bottom = np.maximum(np.rint(diagonal[1] * size).astype(int), (left + 1, top + 1))
        return linear[top:bottom, left:right]

    inverse, fit = _inverse_and_fit(size, settings)
    left_top, right_bottom = (diagonal - 0.5) * size * fit
    extent = right_bottom - left_top
    out_width, out_height = (max(1, round(value)) for value in extent)
    to_frame = np.diag([extent[0] / out_width, extent[1] / out_height, 1.0])
    to_frame[:2, 2] = left_top
    to_image = np.eye(3)
    to_image[:2, 2] = size / 2
    sampler = to_image @ inverse @ to_frame
    coefficients = (sampler / sampler[2, 2]).ravel()[:8]
    # Use floating-point planes to preserve RAW latitude for subsequent grading.
    channels = [np.asarray(Image.fromarray(linear[:, :, c]).transform(
        (out_width, out_height), Image.Transform.PERSPECTIVE, coefficients,
        resample=Image.Resampling.BICUBIC)) for c in range(linear.shape[-1])]
    return np.maximum(np.stack(channels, axis=-1), 0)
