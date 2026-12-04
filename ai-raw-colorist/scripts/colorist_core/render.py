"""Develop source images using the settings read back from the working XMP."""
import colorsys
from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path
import numpy as np
from PIL import Image, ImageCms, ImageFilter, ImageOps
import rawpy
from .common import RASTER_FORMATS, ROOT, atomic_write, write_json
from .geometry import apply_geometry, geometry_active, working_edge
from .local_masks import apply_masks
from .xmp import COLORS, read_xmp

ENGINE = 'LibRaw + colorist-sRGB-v1 (Adobe-compatible parameters; approximate Adobe appearance)'
_DCRAW_TO_EXIF = (1, 2, 4, 3, 5, 8, 6, 7)
CAMERA_JPEG = 'NEF embedded camera JPEG'


def _raw_frame(raw):
    sizes = raw.sizes
    flip = sizes.flip
    return {'orientation': _DCRAW_TO_EXIF[flip] if 0 <= flip <= 7 else None,
            'native_size': [int(sizes.width), int(sizes.height)]}


def embedded_nef_preview(source, output):
    with rawpy.imread(str(source)) as raw:
        try:
            thumb = raw.extract_thumb()
        except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
            return None
        if thumb.format != rawpy.ThumbFormat.JPEG:
            return None
        frame = _raw_frame(raw)
        white_balance = list(raw.camera_whitebalance)
    with Image.open(BytesIO(thumb.data)) as image:
        upright = ImageOps.exif_transpose(image)
        width, height = upright.size
        upright.thumbnail((640, 640))
        y = np.asarray(upright.convert('L'), dtype=np.float32) / 255
    atomic_write(output, thumb.data)
    stats = dict(engine=CAMERA_JPEG, width=width, height=height, orientation=frame['orientation'],
                 size=frame['native_size'], camera_whitebalance=white_balance, mean_luma=float(y.mean()),
                 clipped_shadows=float((y <= .005).mean()), clipped_highlights=float((y >= .995).mean()))
    write_json(Path(output).with_suffix('.metrics.json'), stats)
    return stats


@lru_cache(maxsize=32)
def _read_frame(path, modified_ns, file_size):
    if Path(path).suffix.lower() in RASTER_FORMATS:
        with Image.open(path) as image:
            orientation = image.getexif().get(274, 1)
            return {'orientation': orientation if orientation in range(1, 9) else 1,
                    'native_size': list(image.size)}
    with rawpy.imread(path) as raw:
        return _raw_frame(raw)


def sidecar_geometry(item):
    metadata = item.get('metadata') or {}
    if metadata.get('orientation') and all(metadata.get('size') or [0]):
        return {'orientation': metadata['orientation'], 'native_size': metadata['size']}
    path = Path(item['raw']).resolve()
    stat = path.stat()
    return _read_frame(str(path), stat.st_mtime_ns, stat.st_size)


def kelvin_rgb(kelvin):
    t = kelvin / 100.0
    r = 255 if t <= 66 else 329.698727446 * (t - 60) ** -0.1332047592
    g = 99.4708025861 * math.log(t) - 161.1195681661 if t <= 66 else 288.1221695283 * (t - 60) ** -0.0755148492
    b = 255 if t >= 66 else (0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307)
    return np.clip([r, g, b], 10, 255) / 255


@lru_cache(maxsize=1)
def srgb_profile():
    return (ROOT / 'assets/sRGB.icc').read_bytes()


def decode_raster(path, settings, edge):
    with Image.open(path) as image:
        if RASTER_FORMATS[Path(path).suffix.lower()] != image.format or getattr(image, 'is_animated', False):
            raise ValueError('请使用文件格式与扩展名一致的静态 JPG 或 PNG。')
        if image.format == 'PNG':
            with Path(path).open('rb') as stream:
                header = stream.read(25)
            if len(header) != 25 or header[24] > 8:
                raise ValueError('普通图片调色支持 8 位及以下的 PNG。')
        size = list(image.size)
        orientation = image.getexif().get(274, 1)
        oriented = ImageOps.exif_transpose(image)
        has_alpha = 'A' in oriented.getbands() or 'transparency' in oriented.info
        if oriented.mode == 'P' or ('transparency' in oriented.info and 'A' not in oriented.getbands()):
            oriented = oriented.convert('RGBA' if has_alpha else 'RGB')
        if edge:
            oriented.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        alpha = oriented.getchannel('A') if has_alpha else None
        profile = oriented.info.get('icc_profile')
        if profile:
            if oriented.mode == 'LA':
                cms_input = oriented.getchannel('L')
            else:
                cms_input = oriented if oriented.mode in ('CMYK', 'LAB', 'L', 'RGB') else oriented.convert('RGB')
            try:
                rgb = ImageCms.profileToProfile(cms_input, BytesIO(profile), BytesIO(srgb_profile()), outputMode='RGB')
            except ImageCms.PyCMSError as error:
                raise ValueError('无法将图片的 ICC 配置转换为 sRGB。') from error
        else:
            rgb = oriented.convert('RGB')
    encoded = np.asarray(rgb, dtype=np.float32) / 255
    linear = np.where(encoded <= .04045, encoded / 12.92, ((encoded + .055) / 1.055) ** 2.4)
    if settings['WhiteBalance'] == 'Custom':
        gains = kelvin_rgb(6500) / kelvin_rgb(settings['Temperature'])
        gains[1] = 2 ** (-settings['Tint'] / 150)
        linear *= gains
    elif settings['WhiteBalance'] == 'Auto':
        averages = linear.mean(axis=(0, 1))
        linear *= np.clip(averages[1] / np.maximum(averages, .01), .5, 2)
    if alpha is not None:
        opacity = np.asarray(alpha, dtype=np.float32) / 255
        linear = np.dstack((linear, opacity))
    return linear, {'size': size, 'orientation': orientation if orientation in range(1, 9) else 1,
                    'engine': 'JPG/PNG sRGB'}


def decode(raw_path, settings, edge=1800):
    if Path(raw_path).suffix.lower() in RASTER_FORMATS:
        return decode_raster(raw_path, settings, edge)
    with rawpy.imread(str(raw_path)) as raw:
        frame = _raw_frame(raw)
        options = dict(no_auto_bright=True, gamma=(1, 1), output_bps=16,
                       output_color=rawpy.ColorSpace.sRGB, half_size=edge > 0)
        mode = settings['WhiteBalance']
        if mode == 'Custom':
            gains = kelvin_rgb(6500) / kelvin_rgb(settings['Temperature'])
            gains *= np.array([1, 2 ** (-settings['Tint'] / 150), 1])
            daylight = np.asarray(raw.daylight_whitebalance, dtype=float)
            if daylight[3] <= 0:
                daylight[3] = daylight[1]
            options['user_wb'] = (daylight * gains[[0, 1, 2, 1]]).tolist()
        else:
            options['use_camera_wb'] = mode == 'As Shot'
            options['use_auto_wb'] = mode == 'Auto'
        rgb = raw.postprocess(**options).astype(np.float32) / 65535
        metadata = {'size': frame['native_size'], 'orientation': frame['orientation'],
                    'camera_whitebalance': list(raw.camera_whitebalance), 'engine': ENGINE}
    return np.maximum(resize_to_edge(rgb, edge), 0), metadata


def resize_to_edge(rgb, edge):
    if not edge or max(rgb.shape[:2]) <= edge:
        return rgb
    ratio = edge / max(rgb.shape[:2])
    size = (max(1, round(rgb.shape[1] * ratio)), max(1, round(rgb.shape[0] * ratio)))
    return np.stack([np.asarray(Image.fromarray(rgb[:, :, c]).resize(size, Image.Resampling.LANCZOS))
                     for c in range(rgb.shape[-1])], axis=-1)


@lru_cache(maxsize=6)
def cached_decode(path, modified_ns, file_size, white_balance, temperature, tint, edge):
    settings = {'WhiteBalance': white_balance, 'Temperature': temperature, 'Tint': tint}
    return decode(path, settings, edge)


def srgb(linear):
    return np.where(linear <= 0.0031308, linear * 12.92, 1.055 * np.maximum(linear, 0) ** (1 / 2.4) - 0.055)


def luma(rgb):
    return rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


def correct_lens_vignette(linear, amount, midpoint):
    """Approximate manual lens gain around the full sensor's optical center."""
    if not amount:
        return linear
    height, width = linear.shape[:2]
    x = (2 * np.arange(width, dtype=np.float32) + 1 - width) ** 2
    y = (2 * np.arange(height, dtype=np.float32) + 1 - height) ** 2
    radial_squared = (y[:, None] + x) / (width ** 2 + height ** 2)
    falloff = radial_squared ** (.55 + 1.7 * midpoint / 100)
    return linear * np.exp2(falloff * (1.6 * amount / 100))[:, :, None]


def reduce_noise(rgb, luminance, color):
    """Joint bilateral smoothing in perceptual Y, R-Y and B-Y before sharpening."""
    if not luminance and not color:
        return rgb
    strength = np.array([luminance, color, color], dtype=np.float32) / 100
    sigma_y = .045 + .075 * max(strength[0], .45 * strength[1])
    sigma_color = .05 + .10 * strength[1]
    # A five-pixel neighbourhood covers single-pixel noise and small colour speckles.
    taps = [(dy, dx, math.exp(-(dx * dx + dy * dy) / 3))
            for dy in range(-2, 3) for dx in range(-2, 3) if 0 < dx * dx + dy * dy <= 4]
    height, width = rgb.shape[:2]
    result = np.empty_like(rgb)
    for start in range(0, height, 192):
        stop = min(start + 192, height)
        # Process overlapping strips to bound temporary storage on full-resolution RAWs.
        source = rgb[max(0, start - 2):min(height, stop + 2)]
        padded = np.pad(source, ((max(0, 2 - start), max(0, stop + 2 - height)),
                                 (2, 2), (0, 0)), mode='edge')
        light = luma(padded)
        planes = np.stack((light, padded[:, :, 0] - light, padded[:, :, 2] - light), axis=-1)
        center = planes[2:-2, 2:-2]
        accumulated = np.zeros_like(center)
        weight_sum = np.ones_like(center[:, :, 0])
        for dy, dx, spatial_weight in taps:
            neighbor = planes[2 + dy:2 + dy + stop - start, 2 + dx:2 + dx + width]
            delta = neighbor - center
            distance = np.square(delta[:, :, 0] / sigma_y)
            distance += (np.square(delta[:, :, 1]) + np.square(delta[:, :, 2])) / (2 * sigma_color**2)
            weight = spatial_weight * np.exp(-.5 * distance)
            accumulated += delta * weight[:, :, None]
            weight_sum += weight
        change_y, change_red, change_blue = np.moveaxis(
            accumulated * strength / weight_sum[:, :, None], -1, 0)
        result[start:stop, :, 0] = rgb[start:stop, :, 0] + change_y + change_red
        result[start:stop, :, 1] = (rgb[start:stop, :, 1] + change_y
                                    - (.2126 * change_red + .0722 * change_blue) / .7152)
        result[start:stop, :, 2] = rgb[start:stop, :, 2] + change_y + change_blue
    return np.clip(result, 0, 1)


def curve(rgb, points):
    points = np.asarray(points) / 255
    return np.interp(rgb, points[:, 0], points[:, 1]).astype(np.float32)


def rgb_hsv(rgb):
    maximum, minimum = rgb.max(axis=-1), rgb.min(axis=-1)
    delta = maximum - minimum
    safe = np.maximum(delta, 1e-7)
    hue = np.zeros_like(maximum)
    for channel, offset in [(0, 0), (1, 2), (2, 4)]:
        mask = (rgb.argmax(axis=-1) == channel) & (delta > 1e-7)
        hue[mask] = (((rgb[..., (channel + 1) % 3] - rgb[..., (channel + 2) % 3]) / safe + offset)[mask] / 6) % 1
    saturation = delta / np.maximum(maximum, 1e-7)
    return hue, saturation, maximum


def hsv_rgb(hue, saturation, value):
    sector = hue * 6
    index = np.floor(sector).astype(int) % 6
    f = sector - np.floor(sector)
    p, q, t = value * (1 - saturation), value * (1 - f * saturation), value * (1 - (1 - f) * saturation)
    options = [(value, t, p), (q, value, p), (p, value, t), (p, q, value), (t, p, value), (value, p, q)]
    return np.stack([np.choose(index, [o[c] for o in options]) for c in range(3)], axis=-1)


def grade(linear, p):
    rgb = linear * 2 ** p['Exposure2012']
    y = np.clip(luma(rgb), 0, 1)
    masks = {'Shadows2012': (1 - y) ** 2, 'Blacks2012': (1 - y) ** 5,
             'Highlights2012': y ** 2, 'Whites2012': y ** 5}
    adjustment = sum(p[key] / 100 * mask * (0.7 if 'Blacks' not in key else 0.35) for key, mask in masks.items())
    rgb *= (2 ** adjustment)[..., None]
    rgb = np.clip(srgb(rgb), 0, 1)
    rgb = reduce_noise(rgb, p.get('LuminanceSmoothing', 0), p.get('ColorNoiseReduction', 0))
    rgb = np.clip((rgb - 0.5) * 2 ** (p['Contrast2012'] / 100) + 0.5, 0, 1)
    y = luma(rgb)
    for key, center in [('ParametricShadows', 0.12), ('ParametricDarks', 0.35),
                        ('ParametricLights', 0.65), ('ParametricHighlights', 0.88)]:
        rgb += (p[key] / 100 * 0.15 * np.exp(-((y - center) / 0.2) ** 2))[..., None]
    rgb = curve(np.clip(rgb, 0, 1), p['ToneCurvePV2012'])
    for c, name in enumerate(['Red', 'Green', 'Blue']):
        rgb[..., c] = curve(rgb[..., c], p['ToneCurvePV2012' + name])
    h, s, v = rgb_hsv(rgb)
    dh, ds, dv = np.zeros_like(h), np.zeros_like(h), np.zeros_like(h)
    for color, center in zip(COLORS, [0, 30, 60, 120, 180, 240, 270, 300]):
        distance = np.abs((h * 360 - center + 180) % 360 - 180)
        weight = np.maximum(0, 1 - distance / (40 if color in ['Red', 'Green', 'Aqua', 'Blue'] else 30))
        dh += weight * p['HueAdjustment' + color] / 100 * (20 / 360)
        ds += weight * p['SaturationAdjustment' + color] / 100
        dv += weight * p['LuminanceAdjustment' + color] / 100 * 0.25
    rgb = hsv_rgb((h + dh) % 1, np.clip(s * (1 + ds), 0, 1), np.clip(v + dv * s, 0, 1))
    y = luma(rgb)[..., None]
    saturation = 1 + p['Saturation'] / 100 + p['Vibrance'] / 100 * (1 - s[..., None])
    rgb = np.clip(y + (rgb - y) * saturation, 0, 1)
    balance = p['SplitToningBalance'] / 200
    y = luma(rgb)
    for region, mask in [('Shadow', np.clip(1 - y + balance, 0, 1) ** 2),
                         ('Highlight', np.clip(y - balance, 0, 1) ** 2)]:
        amount = p[f'SplitToning{region}Saturation'] / 100 * 0.35
        tint = np.asarray(colorsys.hsv_to_rgb(p[f'SplitToning{region}Hue'] / 360, 1, 1))
        tint -= luma(tint)
        rgb += amount * mask[..., None] * tint
    if p['Dehaze']:
        amount = p['Dehaze'] / 100
        rgb = (rgb - 0.08 * amount) * (1 + 0.3 * amount)
    for key, radius, multiplier in [('Clarity2012', 12, 0.7), ('Texture', 2, 0.6),
                                    ('Sharpness', p['SharpenRadius'], 0.5)]:
        if p[key]:
            clipped = np.clip(rgb, 0, 1)
            blur = np.asarray(Image.fromarray((clipped * 255).astype(np.uint8)).filter(
                ImageFilter.GaussianBlur(radius)), dtype=np.float32) / 255
            rgb += (clipped - blur) * p[key] / 100 * multiplier
    if p['PostCropVignetteAmount']:
        yy, xx = np.mgrid[-1:1:complex(rgb.shape[0]), -1:1:complex(rgb.shape[1])]
        rgb *= (2 ** (p['PostCropVignetteAmount'] / 100 * (xx * xx + yy * yy)))[..., None]
    if p['GrainAmount']:
        rgb += np.random.default_rng(2026).normal(0, p['GrainAmount'] / 5000, (*rgb.shape[:2], 1))
    return np.clip(rgb, 0, 1)


def save_rgb(path, rgb):
    Image.fromarray(np.round(rgb * 255).astype(np.uint8)).save(path, format='JPEG', quality=94, subsampling=0, icc_profile=srgb_profile())


def develop(raw_path, settings, edge, cached=False):
    decode_edge = edge
    if edge and geometry_active(settings):
        decode_edge = working_edge(edge, settings, sidecar_geometry({'raw': raw_path}))
    if cached and decode_edge:
        stat = Path(raw_path).stat()
        linear, metadata = cached_decode(str(Path(raw_path).resolve()), stat.st_mtime_ns, stat.st_size,
                                         settings['WhiteBalance'], settings['Temperature'], settings['Tint'], decode_edge)
    else:
        linear, metadata = decode(raw_path, settings, decode_edge)
    rgb = correct_lens_vignette(linear[:, :, :3], settings['VignetteAmount'], settings['VignetteMidpoint'])
    corrected = np.concatenate((rgb, linear[:, :, 3:]), axis=2) if linear.shape[-1] == 4 else rgb
    framed = resize_to_edge(apply_geometry(corrected, settings), edge)
    alpha = np.clip(framed[:, :, 3], 0, 1) if framed.shape[-1] == 4 else None
    framed = framed[:, :, :3]
    if settings['LocalMasks']:
        framed = apply_masks(framed, settings, metadata['orientation'], metadata['size'])
    return grade(framed, settings), alpha, metadata


def render(raw_path, xmp_path, output, edge=1800, cached=False):
    settings = read_xmp(xmp_path, fallback_geometry=lambda: sidecar_geometry({'raw': raw_path}))
    rgb, alpha, metadata = develop(raw_path, settings, edge, cached)
    if alpha is not None:
        opacity = alpha[:, :, None]
        rgb = rgb * opacity + .16 * (1 - opacity)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    save_rgb(output, rgb)
    y = luma(rgb)
    stats = {'mean_luma': float(y.mean()), 'clipped_highlights': float(np.mean(y >= 0.995)),
             'clipped_shadows': float(np.mean(y <= 0.005)), 'width': rgb.shape[1], 'height': rgb.shape[0], **metadata}
    write_json(Path(output).with_suffix('.metrics.json'), stats)
    return stats


def export_raster(source, sidecar, output, image_format):
    settings = read_xmp(sidecar, fallback_geometry=lambda: sidecar_geometry({'raw': source}))
    rgb, alpha, _ = develop(source, settings, edge=0)
    pixels = np.round(rgb * 255).astype(np.uint8)
    image = Image.fromarray(pixels)
    if alpha is not None:
        image.putalpha(Image.fromarray(np.round(alpha * 255).astype(np.uint8)))
    options = {'icc_profile': srgb_profile()}
    with Image.open(source) as original:
        exif = original.getexif()
        exif.pop(274, None)
        for tag, dimension in ((256, image.width), (257, image.height)):
            if tag in exif:
                exif[tag] = dimension
        if exif:
            options['exif'] = exif.tobytes()
        if original.info.get('dpi'):
            options['dpi'] = original.info['dpi']
    if image_format == 'JPEG':
        options.update(quality=96, subsampling=0)
    image.save(output, format=image_format, **options)
