"""Full-RAW composition references kept outside immutable candidate versions."""
import hashlib
import math
import os
from pathlib import Path
import shutil
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance

from .common import digest, inside, job_location, read_json, source_path, write_json
from .geometry import GEOMETRY_DEFAULTS, geometry_active, mask_frame
from .local_masks import reframe_masks
from .render import render, sidecar_geometry
from .xmp import read_xmp, validate, write_xmp


PROOF_VERSION = 'full-frame-proof-v3-68pct-antialias-1200'


def full_frame_settings(item, settings):
    """Retain the grade and attach existing radial masks to their original subjects."""
    previous = validate(settings)
    full = {**previous, **GEOMETRY_DEFAULTS}
    if previous['LocalMasks'] and geometry_active(previous):
        full['LocalMasks'] = reframe_masks(previous['LocalMasks'], previous, full, **sidecar_geometry(item))
    return full


def _crop_projection(settings, frame):
    """Map normalized candidate coordinates into the upright uncropped RAW frame."""
    cropped_to_native, extent, _ = mask_frame(settings, **frame)
    full_to_native, full_size, _ = mask_frame(GEOMETRY_DEFAULTS, **frame)
    mapping = (np.diag([1 / full_size[0], 1 / full_size[1], 1])
               @ np.linalg.solve(full_to_native, cropped_to_native) @ np.diag([*extent, 1]))
    corners = np.array([(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]) @ mapping.T
    return mapping, corners[:, :2] / corners[:, 2:]


def _compose_review(image_path, candidate_path, output_path, mapping, corners):
    with Image.open(image_path) as source:
        image = ImageEnhance.Brightness(source.convert('RGB')).enhance(.68)
        profile = source.info.get('icc_profile')
    with Image.open(candidate_path) as candidate:
        # Inverse sampling supplies the actual reviewed JPEG, including post-crop
        # effects and any resolution-dependent detail, at every in-frame pixel.
        # Pillow's perspective sampler has no minification prefilter. Integrate
        # fine detail before projecting or noise/grain will alias in small crops.
        uv = np.array([[0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]])
        denominators = uv @ mapping[2]
        sample_size = []
        for axis in (0, 1):
            derivative = (mapping[:2, axis] - corners * mapping[2, axis]) / denominators[:, None]
            density = np.linalg.norm(derivative * image.size, axis=1).max()
            sample_size.append(max(1, min(candidate.size[axis], math.ceil(density))))
        samples = candidate.convert('RGB')
        if tuple(sample_size) != samples.size:
            samples = samples.resize(sample_size, Image.Resampling.LANCZOS)
        inverse = (np.diag([*samples.size, 1]) @ np.linalg.inv(mapping)
                   @ np.diag([1 / image.width, 1 / image.height, 1]))
        coefficients = (inverse / inverse[2, 2]).ravel()[:8]
        projected = samples.convert('RGBA').transform(
            image.size, Image.Transform.PERSPECTIVE, coefficients,
            resample=Image.Resampling.BICUBIC, fillcolor=(0, 0, 0, 0))
        image.paste(projected, mask=projected.getchannel('A'))
    # Coordinates are continuous RAW edges; snap only for the final annotation.
    size = np.asarray(image.size)
    points = np.clip(np.rint(corners * size), 0, size - 1).astype(int).tolist()
    outline = [tuple(point) for point in points + points[:1]]
    stroke = max(1, round(min(image.size) / 400))
    draw = ImageDraw.Draw(image)
    draw.line(outline, fill=(24, 24, 24), width=2 * stroke + 3, joint='curve')
    draw.line(outline, fill=(255, 237, 140), width=stroke, joint='curve')
    image.save(output_path, quality=94, subsampling=0, icc_profile=profile)


def _verified_cache(directory):
    try:
        info = read_json(directory / 'references.json')
        if not isinstance(info, dict) or info.get('proof_version') != PROOF_VERSION:
            return None
        paths = []
        for kind in ('full', 'outline'):
            checksum = info[kind]
            if not isinstance(checksum, str) or len(checksum) != 64 or any(c not in '0123456789abcdef' for c in checksum):
                return None
            path = directory / f'{kind}-{checksum}.jpg'
            if path.is_symlink() or digest(path) != checksum:
                return None
            paths.append(path)
        return tuple(paths)
    except (OSError, ValueError, TypeError, KeyError):
        return None


def reference_images(folder, item, version):
    """Return the full-frame grade and its masked proof with the actual candidate inside."""
    # The jobs module also uses this function from its editing workflow.
    from .jobs import check_version

    raw = source_path(folder, item).resolve()
    folder = job_location(folder, [raw])
    raw_hash = item['raw_sha256']

    def verify_sources():
        check_version(folder, version)
        if digest(raw) != raw_hash:
            raise ValueError(f"{item['name']} 的调色原图已变化，请重新准备任务。")

    verify_sources()
    sources = (raw_hash, version['xmp_sha256'], version['image_sha256'])
    full_frame = version.get('full_frame')
    if full_frame:
        sources += (full_frame['xmp_sha256'], full_frame['image_sha256'])
    key = hashlib.sha256('|'.join((PROOF_VERSION, *sources)).encode('ascii')).hexdigest()
    photo_id = item['id']
    if not photo_id or Path(photo_id).name != photo_id or photo_id in ('.', '..'):
        raise ValueError('照片标识必须是单个有效的目录名。')
    directory = folder
    for part in ('framing', photo_id, key):
        directory = directory / part
        directory.mkdir(exist_ok=True)
        # Resolve only existing directories. On Windows, resolving a missing
        # component as another process creates it may return a different path prefix.
        resolved = inside(folder, directory.relative_to(folder))
        if not resolved.is_relative_to(folder / 'framing'):
            raise ValueError('构图缓存实际路径必须在任务的 framing 目录中。')
    cached = _verified_cache(directory)
    if cached:
        return cached
    frame = sidecar_geometry({'raw': raw})
    settings = read_xmp(inside(folder, version['xmp']), fallback_geometry=lambda: frame)
    # Old jobs need not carry orientation in their saved metadata. The verified
    # RAW supplies the geometry used for both the annotation and mask rebasing.
    photo = {**item, 'metadata': {'size': frame['native_size'], 'orientation': frame['orientation']}}
    full = full_frame_settings(photo, settings)
    mapping, corners = _crop_projection(settings, frame)
    with tempfile.TemporaryDirectory(prefix='.building-', dir=directory) as temp:
        staging = Path(temp)
        if full_frame:
            # The area outside the crop must use the same RAW engine as the candidate.
            shutil.copyfile(inside(folder, full_frame['image']), staging / 'full.jpg')
        elif not geometry_active(settings):
            with Image.open(inside(folder, version['image'])) as image:
                if max(image.size) <= 1200:
                    shutil.copyfile(inside(folder, version['image']), staging / 'full.jpg')
                else:
                    image.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
                    image.save(staging / 'full.jpg', quality=94, subsampling=0, icc_profile=image.info.get('icc_profile'))
        else:
            sidecar = staging / 'full.xmp'
            write_xmp(sidecar, full, raw.name, **frame)
            render(raw, sidecar, staging / 'full.jpg', edge=1200, cached=True)
        _compose_review(staging / 'full.jpg', inside(folder, version['image']), staging / 'outline.jpg',
                        mapping, corners)
        verify_sources()
        checksums = {}
        paths = []
        for kind in ('full', 'outline'):
            source = staging / f'{kind}.jpg'
            checksum = digest(source)
            destination = directory / f'{kind}-{checksum}.jpg'
            # Immutable content names let concurrent renders publish complete pairs
            # with a single atomic manifest update, without holding a job lock.
            if destination.is_symlink() or not destination.is_file() or digest(destination) != checksum:
                try:
                    os.replace(source, destination)
                except PermissionError:
                    # Windows can deny replacement while a peer verifies the same
                    # newly published JPEG. Its complete matching bytes are sufficient.
                    if not destination.is_file() or digest(destination) != checksum:
                        raise
            checksums[kind] = checksum
            paths.append(destination)
        try:
            write_json(directory / 'references.json', {**checksums, 'proof_version': PROOF_VERSION,
                                                      'sources': list(sources), 'crop_corners': corners.tolist(),
                                                      'exterior_srgb': .68})
        except PermissionError:
            published = _verified_cache(directory)
            if not published:
                raise
            return published
    return tuple(paths)
