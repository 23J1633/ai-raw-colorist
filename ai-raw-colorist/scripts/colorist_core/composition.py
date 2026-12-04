"""Compare crops against their full RAW, independently of the artistic score."""
import math
from .geometry import CROP_EDGES, GEOMETRY_DEFAULTS, GEOMETRY_KEYS, geometry_active

PROTOCOL = 'framing-pair-68-v2'


def rect(settings):
    return tuple(float(settings.get(k, GEOMETRY_DEFAULTS[k])) for k in CROP_EDGES)


def geometry_key(settings):
    return ','.join(f'{settings.get(key, default):.5f}' for key, default in GEOMETRY_DEFAULTS.items())


def visible_area(settings):
    left, top, right, bottom = rect(settings)
    return (right - left) * (bottom - top)


def valid_decision(value):
    if not isinstance(value, dict) or value.get('action') not in ('keep', 'widen', 'full'):
        raise ValueError('构图审查需要给出 keep、widen 或 full。')
    action = value['action']
    reason = value.get('reason')
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('构图审查需要写明取景依据。')
    restore = value.get('restore')
    if action != 'widen':
        restore = [1 if action == 'full' else 0] * 4
    if (not isinstance(restore, list) or len(restore) != 4
            or any(type(x) not in (float, int) or not math.isfinite(x) or not 0 <= x <= 1 for x in restore)
            or (action == 'widen' and not any(restore))):
        raise ValueError('放宽裁切需要四个 0..1 的恢复比例。')
    return {'action': action, 'reason': reason.strip(), 'restore': restore}


def rejected(photo, settings):
    match = photo.get('framing_checks', {}).get(geometry_key(settings))
    if match:
        return None if match['action'] == 'keep' else match
    for result in photo.get('framing_checks', {}).values():
        if result['action'] == 'keep':
            continue
        original = result['geometry']
        if any(abs(settings.get(k, 0) - original.get(k, 0)) > 1e-5 for k in GEOMETRY_KEYS if k not in CROP_EDGES):
            continue
        left, top, right, bottom = rect(settings)
        a,b,c,d = result['crop']
        if left >= a-1e-5 and top >= b-1e-5 and right <= c+1e-5 and bottom <= d+1e-5:
            return result
    return None


def restore_settings(photo, version, decision):
    from .jobs import patched_settings
    from .framing import full_frame_settings
    baseline = version['parameters']
    if decision['action'] == 'full':
        return full_frame_settings(photo, baseline)
    bounds = [value + (GEOMETRY_DEFAULTS[key] - value) * weight
              for key, value, weight in zip(CROP_EDGES, rect(baseline), decision['restore'])]
    widened = patched_settings(photo, baseline, dict(zip(CROP_EDGES, bounds)))
    if rejected(photo, widened) or geometry_key(widened) == geometry_key(baseline):
        return full_frame_settings(photo, baseline)
    return widened


def needs_full_comparison(photo, version):
    if not geometry_active(version['parameters']) or photo.get('full_frame_tried'):
        return False
    reviewed = [v for v in photo['versions'][photo.get('edit_start', 0):] if v.get('review') and v['review'].get('kind') == 'independent']
    areas = [visible_area(v['parameters']) for v in reviewed[-3:]]
    shrinking = len(areas) == 3 and areas[0] > areas[1] + .01 and areas[1] > areas[2] + .01
    stalled = len(reviewed) >= 3 and reviewed[-1]['review']['score'] <= max(v['review']['score'] for v in reviewed[:-1])
    return visible_area(version['parameters']) < .60 or shrinking or stalled


def recover(folder, identifier, version, decision):
    from . import jobs
    from .xmp import validate
    job = jobs.load_job(folder)
    photo = jobs.get_item(job, identifier)
    if photo.get('accepted_version') is not None:
        return photo['versions'][photo['accepted_version']]
    if photo['current'] != version['index']:
        raise ValueError('当前版本已改变，不覆盖其他编辑。')
    settings = restore_settings(photo, version, decision)
    previous = next((v for v in reversed(photo['versions'][photo.get('edit_start', 0):])
                     if jobs.independent_review(v, job) and validate(v['parameters']) == validate(settings)), None)
    if previous is not None:
        jobs.select_version(folder, identifier, previous['index'], expected_parent=version['index'])
        result = previous
    else:
        result = jobs.render_version(folder, identifier, settings, reason='取景复核 · '+decision['reason'],
                                     expected_parent=version['index'], framing_source=version['index'])
    if not geometry_active(settings):
        with jobs.lock(folder):
            job = jobs.load_job(folder)
            photo = jobs.get_item(job, identifier)
            photo['full_frame_tried'] = {'version': result['index'], 'from_version': version['index']}
            jobs.save_job(folder, job)
    return result
