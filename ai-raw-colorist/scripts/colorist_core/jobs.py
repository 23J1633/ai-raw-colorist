from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import uuid
from filelock import FileLock, Timeout
from PIL import Image, ImageOps
from . import composition, critic
from .geometry import GEOMETRY_DEFAULTS, geometry_active
from .common import RASTER_FORMATS, ROOT, WORKSPACE_MARKER, atomic_write, digest, discover, inside, job_location, now, read_json, source_folders, source_path, write_json
from .render import ENGINE, embedded_nef_preview, export_raster, render
from .xmp import defaults, read_xmp, retain_metadata, validate, write_xmp


@contextmanager
def lock(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    job_lock = FileLock(str(folder / '.job.lock'), timeout=30)
    try:
        job_lock.acquire()
    except Timeout:
        raise RuntimeError('任务仍在写入，请稍后重试。') from None
    try:
        yield
    finally:
        job_lock.release()


DEFAULT_TARGET = 85
DEFAULT_MAX_ROUNDS = 8
DEFAULT_STALL_ROUNDS = 3


class IterationBlocked(ValueError):
    pass


def round_limit(value):
    if type(value) is not int or value < 1:
        raise ValueError('评审轮数上限必须是正整数。')
    return value


def target_value(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError('目标分须为 0 到 100 之间的有效分数。')
    return value


def signed_review(version, job=None):
    assessment = (version or {}).get('review') or {}
    if (assessment.get('kind') == 'independent' and assessment.get('scale') == 100
            and assessment.get('image_sha256') and assessment['image_sha256'] == version.get('image_sha256')
            and assessment.get('xmp_sha256') and assessment['xmp_sha256'] == version.get('xmp_sha256')
            and (not assessment.get('framing_sha256') or assessment['framing_sha256'] == version.get('framing_sha256'))
            and all(not (job or {}).get('review_' + key) or assessment.get(key) == job['review_' + key]
                    for key in ('model', 'effort'))):
        try:
            if type(assessment.get('score')) is int and critic.validate_report(assessment.get('report'))['score'] == assessment['score']:
                return assessment
        except ValueError:
            pass
    return None


def independent_review(version, job=None):
    assessment = signed_review(version, job)
    if not assessment:
        return None
    policy = job or {}
    if assessment['score'] >= policy.get('target_score', DEFAULT_TARGET) or not policy.get('crop_review_protocol'):
        return assessment
    if (assessment.get('protocol') == policy['crop_review_protocol'] and assessment.get('framing_sha256')
            and assessment['framing_sha256'] == version.get('framing_sha256')):
        return assessment
    return None


def reconcile(job):
    target = target_value(job.setdefault('target_score', DEFAULT_TARGET))
    max_rounds = round_limit(job.setdefault('max_rounds', DEFAULT_MAX_ROUNDS))
    stall_rounds = round_limit(job.setdefault('stall_rounds', DEFAULT_STALL_ROUNDS))
    for photo in job['items']:
        reviewed = [v for v in photo['versions'] if signed_review(v, job)]
        highest = max(reviewed, key=lambda v: (v['review']['score'], v['index']), default=None)
        photo['best_review_version'] = highest['index'] if highest else None
        start = photo.get('edit_start', 0)
        cycle = [v for v in reviewed if v['index'] >= start]
        first = next((v for v in cycle if v['review']['score'] >= target), None)
        reviewed_signatures = set()
        counted = set()
        best_score = -1
        stalled = 0
        for version in cycle:
            signature = (version['image_sha256'], version['xmp_sha256'])
            reviewed_signatures.add(signature)
            review_id = version['review'].get('packet') or (*signature, version['review'].get('protocol'))
            if review_id in counted:
                continue
            counted.add(review_id)
            score = version['review']['score']
            stalled = 0 if score > best_score else stalled + 1
            best_score = max(best_score, score)
        photo.update(reviewed_rounds=len(counted), pending_version=None, iteration_stop=None)
        photo['accepted_version'] = first['index'] if first else None
        if first:
            photo.update(current=first['index'], status='accepted')
            first['review']['verdict'] = 'accept'
            continue
        if photo['current'] is None:
            continue
        latest = photo['versions'][-1]
        latest_signature = (latest['image_sha256'], latest['xmp_sha256'])
        if latest_signature not in reviewed_signatures:
            photo.update(current=latest['index'], pending_version=latest['index'], status='needs_review')
            continue
        if len(counted) >= max_rounds or stalled >= stall_rounds:
            best = max(cycle, key=lambda v: (v['review']['score'], v['index']))
            reason = (f'已达到本周期 {max_rounds} 次独立评审上限。' if len(counted) >= max_rounds
                      else f'连续 {stalled} 次独立评审未刷新最高分。')
            photo.update(current=best['index'], status='iteration_stopped', iteration_stop=reason)
            continue
        assessment = independent_review(photo['versions'][photo['current']], job)
        photo['status'] = 'needs_adjustment' if assessment else 'needs_review'
        if assessment:
            assessment['verdict'] = 'adjust'
    if any(photo['status'] == 'preparation_failed' for photo in job['items']):
        job['status'] = 'preparation_failed'
    elif job['items'] and all(photo['status'] == 'accepted' for photo in job['items']):
        delivered = {d['id']: d.get('version') for d in job.get('deliveries', [])}
        if job['status'] != 'completed' or any(delivered.get(p['id']) != p['current'] for p in job['items']):
            job['status'] = 'accepted'
    elif job['items'] and all(photo['status'] in {'accepted', 'iteration_stopped'} for photo in job['items']):
        job['status'] = 'iteration_stopped'
    else:
        job['status'] = 'needs_review'
    return job


def load_job(folder):
    return reconcile(read_json(Path(folder) / 'job.json'))


def save_job(folder, job):
    reconcile(job)
    job['updated_at'] = now()
    write_json(Path(folder) / 'job.json', job)


def get_item(job, identifier):
    matches = [item for item in job['items'] if identifier in [item['id'], item['name']]]
    if len(matches) != 1:
        raise ValueError(f'照片标识不存在或不唯一：{identifier}')
    return matches[0]


def set_review_policy(folder, threshold=None, model=None, effort=None, max_rounds=None, stall_rounds=None):
    with lock(folder):
        job = load_job(folder)
        if threshold is not None:
            job['target_score'] = target_value(threshold)
        if model is not None:
            job['review_model'] = model
        if effort is not None:
            job['review_effort'] = effort
        for key, value in [('max_rounds', max_rounds), ('stall_rounds', stall_rounds)]:
            if value is not None:
                job[key] = round_limit(value)
        save_job(folder, job)
        return job


def enable_crop_context(folder):
    job = load_job(folder)
    if job.get('crop_review_protocol') != composition.PROTOCOL:
        with lock(folder):
            job = load_job(folder)
            job['crop_review_protocol'] = composition.PROTOCOL
            save_job(folder, job)
    return job


def prepare(inputs=None, output=None, prompt='', references=None, recursive=False, edge=1800, tutorial=None,
            threshold=DEFAULT_TARGET, review_model=None, review_effort=None,
            max_rounds=DEFAULT_MAX_ROUNDS, stall_rounds=DEFAULT_STALL_ROUNDS, *, roots=None, keep_work=False):
    raws = discover(inputs, recursive)
    roots = source_folders(inputs) if roots is None else roots
    folder = job_location(output, raws, roots=roots, keep_work=keep_work)
    if (folder / 'job.json').exists():
        raise ValueError('任务目录已存在，使用 render/run 继续，或指定新目录。')
    if folder.is_dir() and any(folder.iterdir()):
        folder = folder / ('batch-' + uuid.uuid4().hex)
    folder.mkdir(parents=True, exist_ok=True)
    created = now()
    atomic_write(folder / WORKSPACE_MARKER, created)
    job = {'version': 2, 'created_at': created, 'keep_work': keep_work, 'prompt': prompt, 'engine': ENGINE, 'crop_review_protocol': composition.PROTOCOL,
           'target_score': target_value(threshold), 'review_model': review_model, 'review_effort': review_effort,
           'max_rounds': round_limit(max_rounds), 'stall_rounds': round_limit(stall_rounds),
           'edge': edge, 'status': 'needs_review', 'references': [], 'tutorial': tutorial,
           'items': [], 'deliveries': [], 'source_folders': [str(root) for root in roots]}
    for index, source in enumerate(references or []):
        path = Path(source).resolve()
        target = folder / 'references' / f'reference-{index:02d}.jpg'
        target.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image).convert('RGB')
            image.thumbnail((1800, 1800))
            image.save(target, quality=94)
        job['references'].append(str(target.relative_to(folder).as_posix()))
    save_job(folder, job)
    add_raws(folder, raws, roots=roots)
    return folder, load_job(folder)


def add_raws(folder, inputs=None, recursive=False, *, roots=None):
    raws = discover(inputs, recursive)
    folder = job_location(folder, raws)
    added = []
    with lock(folder):
        job = load_job(folder)
        original_roots = job.get('source_folders', sorted({str(Path(i['raw']).parent) for i in job['items']}))
        incoming = source_folders(inputs) if roots is None else roots
        merged = source_folders([*original_roots, *incoming])
        job['source_folders'] = [str(r) for r in merged]
        known = {Path(p['raw']).resolve(): p for p in job['items']}
        for raw in raws:
            if raw not in known:
                identifier = hashlib.sha256(str(raw).encode()).hexdigest()[:12]
                photo = {'id': identifier, 'name': raw.name, 'raw': str(raw), 'raw_sha256': digest(raw),
                         'original': f'photos/{identifier}/original.jpg', 'metadata': {'size': [0, 0]},
                         'versions': [], 'current': None, 'status': 'preparing'}
                if raw.suffix.lower() in RASTER_FORMATS:
                    photo['source_backup'] = f'photos/{identifier}/source{raw.suffix.lower()}'
                else:
                    sidecar = raw.with_suffix('.xmp')
                    photo['initial_sidecar_hash'] = digest(sidecar) if sidecar.is_file() else None
                known[raw] = photo
                job['items'].append(photo)
                added.append(identifier)
        pending = [known[raw]['id'] for raw in raws if known[raw]['status'] in ('preparing', 'preparation_failed')]
        if added or job['source_folders'] != original_roots:
            save_job(folder, job)
    for identifier in pending:
        with lock(folder):
            job = load_job(folder)
            item = get_item(job, identifier)
            if item['status'] not in ('preparing', 'preparation_failed'):
                continue
            raw = Path(item['raw'])
            subdir = folder / 'photos' / identifier
            subdir.mkdir(parents=True, exist_ok=True)
            baseline = subdir / 'original.xmp'
            write_xmp(baseline, defaults(), raw.name)
            try:
                source = source_path(folder, item)
                if item.get('source_backup') and not source.exists():
                    original_bytes = raw.read_bytes()
                    if hashlib.sha256(original_bytes).hexdigest() != item['raw_sha256']:
                        raise ValueError('源照片已变化，请重新准备任务。')
                    atomic_write(source, original_bytes)
                if item.get('source_backup') and digest(source) != item['raw_sha256']:
                    raise ValueError('原图备份已变化，请重新准备任务。')
                embedded = embedded_nef_preview(source, subdir / 'original.jpg') if source.suffix.lower() == '.nef' else None
                item['metadata'] = embedded or render(source, baseline, subdir / 'original.jpg', job['edge'])
                item['status'] = 'needs_review'
                item.pop('error', None)
            except Exception as error:
                item.update(status='preparation_failed', error=str(error))
                save_job(folder, job)
                raise RuntimeError(f'无法显影 {raw.name}，任务保留了全部输入，未跳过失败照片：{error}') from error
            save_job(folder, job)
    return added


def start_style(folder, evidence, identifiers=None, *, restyle=False):
    from .research import initial_parameters, validate_research
    folder = job_location(folder)
    report = validate_research(evidence)
    settings = initial_parameters(report)
    stamp = hashlib.sha256(json.dumps(report, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    reference = f'research/{stamp}.json'
    if restyle and not identifiers:
        raise ValueError('更改既有照片的指定风格需要用 --id 选择照片。')
    with lock(folder):
        job = load_job(folder)
        photos = [get_item(job, value) for value in identifiers] if identifiers else job['items']
        if not restyle:
            photos = [photo for photo in photos if photo['status'] != 'accepted']
        if not photos:
            return reference
        for photo in photos:
            if not restyle and (photo.get('recipe') not in (None, reference) or (photo['versions'] and photo.get('recipe') != reference)):
                raise ValueError(f"{photo['name']} 已有其他首版，不能把事后调研记作首版配方。")
        write_json(folder / reference, report)
        if not restyle:
            for photo in photos:
                photo.update(recipe=reference, style=report['style'])
            save_job(folder, job)
    for photo in photos:
        if restyle:
            render_version(folder, photo['id'], settings, reason='用户指定新风格 · ' + report['style'],
                           explicit_edit=True, new_style=(reference, report['style']))
        elif not photo['versions']:
            render_version(folder, photo['id'], settings, reason='采用公开配方 · ' + report['style'], seed_only=True)
    return reference


def patched_settings(item, previous, patch):
    from .geometry import GEOMETRY_KEYS
    from .local_masks import reframe_masks
    from .render import sidecar_geometry
    updates = validate(patch, partial=True)
    settings = validate({**previous, **updates})
    if (previous.get('LocalMasks') and 'LocalMasks' not in updates
            and any(settings[key] != previous[key] for key in GEOMETRY_KEYS)):
        settings['LocalMasks'] = reframe_masks(previous['LocalMasks'], previous, settings, **sidecar_geometry(item))
    return settings


def render_version(folder, identifier, parameters, patch=False, edge=None, reason='', cached=True, seed_only=False,
                   expected_parent=None, framing_source=None, *, explicit_edit=False, expected_hash=None, new_style=None,
                   renderer=None):
    folder = job_location(folder)
    with lock(folder):
        job = load_job(folder)
        item = get_item(job, identifier)
        pinned = item['versions'][item['accepted_version']] if item['accepted_version'] is not None else None
        if pinned and not explicit_edit:
            return pinned
        if expected_parent is not None and item['current'] != expected_parent:
            raise ValueError('调色期间已切换版本，保留其他编辑。')
        if expected_hash and (item['current'] is None or item['versions'][item['current']]['image_sha256'] != expected_hash):
            raise ValueError('调色期间成片已改变，请刷新。')
        if seed_only and item['versions']:
            return item['versions'][0]
        if new_style and item['versions'] and item.get('recipe') == new_style[0]:
            return item['versions'][item['current']]
        if not new_style and item.get('recipe') and not item['versions']:
            from .research import initial_parameters
            recipe = read_json(inside(folder, item['recipe']))
            if validate(parameters) != validate(initial_parameters(recipe)):
                raise ValueError('指定风格的首版必须直接采用独立调研选中的配方。')
        if patch:
            previous = item['versions'][item['current']]['parameters'] if item['current'] is not None else defaults()
            parameters = patched_settings(item, previous, parameters)
        parameters = validate(parameters)
        if pinned and parameters == validate(pinned['parameters']):
            if new_style:
                if item.get('style'):
                    for prior in item['versions']:
                        prior.setdefault('style', item['style'])
                item.update(recipe=new_style[0], style=new_style[1])
                save_job(folder, job)
            return pinned
        repair = None
        if item['current'] is not None and not new_style:
            current = item['versions'][item['current']]
            if edge is None and renderer is None and parameters == validate(current['parameters']):
                try:
                    check_version(folder, current)
                except (ValueError, OSError):
                    if item['pending_version'] != current['index'] or current.get('full_frame'):
                        raise
                    repair = current
                else:
                    return current
            if repair is None:
                if item['iteration_stop']:
                    raise IterationBlocked(item['iteration_stop'])
                if item['pending_version'] is not None or not independent_review(current, job):
                    raise IterationBlocked(f"V{current['index'] + 1:02d} 需要先完成独立评审，才能生成下一版。")
        source = source_path(folder, item)
        if digest(source) != item['raw_sha256']:
            raise ValueError('调色使用的原图已变化，请重新准备任务。')
        index = repair['index'] if repair else len(item['versions'])
        render_edge = job['edge'] if edge is None else edge
        if repair:
            render_edge = repair.get('render_edge', render_edge)
        relative = f"photos/{item['id']}/v{index:03d}"
        directory = folder / relative
        xmp = directory / 'settings.xmp'
        from .render import sidecar_geometry
        with tempfile.TemporaryDirectory(prefix='colorist-settings-') as temporary:
            staged = Path(temporary) / 'settings.xmp'
            write_xmp(staged, parameters, item['name'], **sidecar_geometry(item))
            settings_bytes = staged.read_bytes()
            settings_hash = hashlib.sha256(settings_bytes).hexdigest()
            if not (new_style or pinned or repair or renderer):
                for prior in reversed(item['versions'][item.get('edit_start', 0):]):
                    if (prior['xmp_sha256'] == settings_hash and prior.get('render_edge', job['edge']) == render_edge
                            and independent_review(prior, job)):
                        check_version(folder, prior)
                        item['current'] = prior['index']
                        save_job(folder, job)
                        return prior
            parameters = read_xmp(staged)
            atomic_write(xmp, settings_bytes)
        full_frame = None
        if renderer is not None:
            from .framing import full_frame_settings
            full_xmp = directory / 'full.xmp'
            full_image = directory / 'full.jpg'
            write_xmp(full_xmp, full_frame_settings(item, parameters), item['name'], **sidecar_geometry(item))
            renderer(str(source), full_xmp, full_image, 1200, cached=False)
            full_frame = {'image': relative + '/full.jpg', 'image_sha256': digest(full_image),
                          'xmp': relative + '/full.xmp', 'xmp_sha256': digest(full_xmp)}
        develop = render if renderer is None else renderer
        metrics = develop(str(source), xmp, directory / 'after.jpg', render_edge, cached=cached)
        version = {'index': index, 'parent': repair['parent'] if repair else item['current'], 'created_at': now(),
                   'parameters': parameters, 'reason': repair['reason'] if repair else reason, 'render_edge': render_edge,
                   'xmp': relative + '/settings.xmp', 'image': relative + '/after.jpg',
                   'image_sha256': digest(directory / 'after.jpg'), 'xmp_sha256': settings_hash,
                   'metrics': metrics, 'review': None}
        if repair:
            framing_source = repair.get('framing_source')
        if framing_source is not None:
            version['framing_source'] = framing_source
        if full_frame is not None:
            version['full_frame'] = full_frame
        if new_style:
            for prior in item['versions']:
                if item.get('style'):
                    prior.setdefault('style', item['style'])
            item.update(recipe=new_style[0], style=new_style[1])
        if item.get('style'):
            version['style'] = item['style']
        if (index == item.get('edit_start', 0) or new_style) and item.get('recipe'):
            version['recipe'] = item['recipe']
        if pinned or (new_style and index):
            item['edit_start'] = index
            item.pop('full_frame_tried', None)
            item.pop('framing_checks', None)
        if repair:
            item['versions'][index] = version
        else:
            item['versions'].append(version)
        item['current'] = index
        item['status'] = 'needs_review'
        job['status'] = 'needs_review'
        save_job(folder, job)
        return version


def render_live_preview(folder, identifier, parameters):
    folder = Path(folder).resolve()
    job = load_job(folder)
    item = get_item(job, identifier)
    current = item['versions'][item['current']]['parameters'] if item['current'] is not None else defaults()
    settings = patched_settings(item, current, parameters)
    with tempfile.TemporaryDirectory(prefix='colorist-frame-') as temporary:
        xmp = Path(temporary) / 'settings.xmp'
        image = Path(temporary) / 'preview.jpg'
        from .render import sidecar_geometry
        write_xmp(xmp, settings, item['name'], **sidecar_geometry(item))
        render(source_path(folder, item), xmp, image, edge=min(job['edge'] or 640, 640), cached=True)
        return image.read_bytes()


def check_version(folder, version):
    records = [version, version['full_frame']] if version.get('full_frame') else [version]
    for record in records:
        for key, hash_key in [('image', 'image_sha256'), ('xmp', 'xmp_sha256')]:
            if digest(inside(folder, record[key])) != record[hash_key]:
                raise ValueError('渲染文件已改变，旧复核不再有效，请重新渲染。')


def current_version(job, identifier):
    item = get_item(job, identifier)
    if item['current'] is None:
        raise ValueError('请先渲染当轮成片。')
    return item, item['versions'][item['current']]


def best_report(folder, identifier):
    photo = get_item(load_job(folder), identifier)
    index = photo['best_review_version']
    if index is None:
        raise ValueError('这张照片还没有完整的百分制独立评审。')
    version = photo['versions'][index]
    review = version['review']
    return {'id': photo['id'], 'name': photo['name'], 'version': index, 'score': review['score'], 'style': version.get('style', photo.get('style')),
            'accepted_version': photo['accepted_version'], 'model': review.get('model'), 'effort': review.get('effort'),
            'reviewer': review.get('reviewer'), 'created_at': review.get('created_at'), 'report': review['report'],
            'markdown': str(inside(folder, review['markdown'])) if review.get('markdown') else None,
            'image': str(inside(folder, version['image'])),
            'framing_image': str(inside(folder, version['framing_image'])) if version.get('framing_image') else None}


def packet_directory(token):
    if len(token) != 32 or any(c not in '0123456789abcdef' for c in token):
        raise ValueError('无效的送审编号。')
    return Path(tempfile.gettempdir()) / 'colorist-critics' / token


def equivalent_reviewed_version(photo, version, job):
    for prior in reversed(photo['versions'][photo.get('edit_start', 0):]):
        if (prior['image_sha256'] == version['image_sha256'] and prior['xmp_sha256'] == version['xmp_sha256']
                and independent_review(prior, job)):
            return prior
    return None


def review_packet(folder, identifier, expected_hash=None, expected_version=None):
    from .framing import reference_images
    folder = job_location(folder)
    enable_crop_context(folder)
    with lock(folder):
        job = load_job(folder)
        photo, version = current_version(job, identifier)
        if photo['status'] == 'accepted':
            raise ValueError('本照片已达标，定稿已有独立评审，请查看保存的报告。')
        if photo['iteration_stop']:
            raise IterationBlocked(photo['iteration_stop'])
        check_version(folder, version)
        if (expected_hash and expected_hash != version['image_sha256']) or (
                expected_version is not None and expected_version != version['index']):
            raise ValueError('照片已切换版本，请检查最新成片。')
        if equivalent_reviewed_version(photo, version, job):
            raise ValueError('本版本已有独立评审，请查看报告或调整后再送审。')
        # Only an unresolved photograph can receive a new review protocol.
        if version.get('review'):
            prior = version
            version = {k: v for k,v in prior.items() if k not in ('review', 'review_request', 'blind_sha256',
                       'framing_sha256', 'report_dir', 'framing_source')}
            index = len(photo['versions'])
            version.update(index=index, parent=prior['index'], review=None, created_at=now(),
                           reason='独立复评 · 更新评审条件', report_dir=f"photos/{photo['id']}/v{index:03d}")
            photo['versions'].append(version)
            photo['current'] = index
        token = (version.get('review_request') if version.get('framing_protocol') == composition.PROTOCOL else None) or uuid.uuid4().hex
        if version.get('review_request') != token:
            if version.get('review_request'):
                job.setdefault('retired_packets', []).append(version['review_request'])
            version.update(review_request=token, framing_protocol=composition.PROTOCOL)
            save_job(folder, job)
        packet = packet_directory(token)
        packet.mkdir(parents=True, exist_ok=True)
        image = packet / 'photo.jpg'
        context_path = packet / 'framing.jpg'
        prompt = packet / 'instructions.md'
        if not (version.get('review_request') == token and image.is_file() and context_path.is_file() and prompt.is_file()
                and digest(image) == version.get('blind_sha256') and digest(context_path) == version.get('framing_sha256')):
            critic.make_blind_image(inside(folder, version['image']), image)
            _, marked = reference_images(folder, photo, version)
            critic.make_blind_image(marked, context_path)
            version.update(framing_sha256=digest(context_path), framing_protocol=composition.PROTOCOL,
                           framing_image=marked.relative_to(folder).as_posix(), review_request=token, blind_sha256=digest(image))
            atomic_write(prompt, critic.review_prompt(True))
            save_job(folder, job)
        return {'packet': token, 'image': str(image), 'framing_image': str(context_path),
                'has_crop': geometry_active(version['parameters']), 'images': [str(context_path), str(image)], 'instructions': str(prompt),
                'response_file': str(packet / 'response.json')}


def record_review(folder, identifier, packet, value, reviewer, model=None, effort=None):
    if not reviewer or not reviewer.strip():
        raise ValueError('请记录独立评审 agent 的标识。')
    directory = packet_directory(packet)
    with lock(folder):
        job = load_job(folder)
        photo, version = current_version(job, identifier)
        if photo['status'] == 'accepted':
            return version['review']
        check_version(folder, version)
        if version.get('review_request') != packet:
            raise ValueError('评审编号与当前成片版本不一致，请重新送审。')
        for key, actual in [('model', model), ('effort', effort)]:
            expected = job.get('review_' + key)
            if expected and actual != expected:
                raise ValueError(f'本任务指定评审 {key} 为 {expected}，收到的是 {actual}。')
        if digest(directory / 'photo.jpg') != version['blind_sha256']:
            raise ValueError('送审图片已改变，此报告不可用于当前成片。')
        mask_hash = version.get('framing_sha256')
        if mask_hash and digest(directory / 'framing.jpg') != mask_hash:
            raise ValueError('送审的裁切遮罩已改变，请重新送审。')
        report = critic.validate_report(value, require_framing=bool(mask_hash and geometry_active(version['parameters'])))
        relative = (Path(version.get('report_dir', Path(version['image']).parent)) / 'critique.md').as_posix()
        atomic_write(inside(folder, relative), critic.to_markdown(report))
        version['review'] = {'kind': 'independent', 'scale': 100, 'score': report['score'], 'notes': report['one_line'],
                             'report': report, 'markdown': relative, 'reviewer': reviewer, 'model': model,
                             'effort': effort, 'packet': packet, 'target_at_review': job['target_score'],
                             'image_sha256': version['image_sha256'], 'xmp_sha256': version['xmp_sha256'],
                             'created_at': now()}
        if mask_hash:
            version['review'].update(framing_sha256=mask_hash, protocol=version['framing_protocol'])
        if mask_hash and geometry_active(version['parameters']):
            settings = version['parameters']
            photo.setdefault('framing_checks', {})[composition.geometry_key(settings)] = {
                **report['framing'], 'version': version['index'], 'crop': list(composition.rect(settings)),
                'geometry': {k: settings.get(k, default) for k, default in GEOMETRY_DEFAULTS.items()}}
        version.pop('review_request')
        save_job(folder, job)
    for name in ('photo.jpg', 'framing.jpg', 'instructions.md', 'response.json'):
        (directory / name).unlink(missing_ok=True)
    try:
        directory.rmdir()
    except OSError:
        pass
    return version['review']


def assess(folder, identifier, callback, reviewer, model=None, effort=None, expected_hash=None, expected_version=None):
    job = load_job(folder)
    photo, version = current_version(job, identifier)
    if photo['status'] == 'accepted':
        return version['review']
    # OS file locks are released if a reviewer process exits unexpectedly.
    review_lock = inside(folder, f"photos/{photo['id']}/.review.lock")
    try:
        guard = FileLock(str(review_lock), timeout=10)
        guard.acquire()
    except Timeout:
        raise RuntimeError('这张照片已有独立评审在执行，请等待该轮结果。') from None
    try:
        job = load_job(folder)
        photo, version = current_version(job, identifier)
        if photo['status'] == 'accepted':
            return version['review']
        if (expected_hash is None or expected_hash == version['image_sha256']) and (
                expected_version is None or expected_version == version['index']):
            previous = equivalent_reviewed_version(photo, version, job)
            if previous:
                if previous['index'] != version['index']:
                    previous = select_version(folder, identifier, previous['index'], expected_parent=version['index'])
                return previous['review']
        packet = review_packet(folder, identifier, expected_hash, expected_version)
        for attempt in range(2):
            try:
                report = critic.validate_report(callback(Path(packet['image'])), require_framing=packet['has_crop'])
                break
            except ValueError:
                if attempt:
                    raise
        return record_review(folder, identifier, packet['packet'], report, reviewer, model, effort)
    finally:
        guard.release()


def select_version(folder, identifier, index, *, expected_parent=None):
    with lock(folder):
        job = load_job(folder)
        item = get_item(job, identifier)
        if item['accepted_version'] is not None:
            return item['versions'][item['accepted_version']]
        if expected_parent is not None and item['current'] != expected_parent:
            raise ValueError('当前版本已改变，保留其他编辑。')
        if not 0 <= index < len(item['versions']):
            raise ValueError('版本编号超出范围。')
        if index < item.get('edit_start', 0):
            raise ValueError('这个版本属于上次定稿，可在历史记录中查看。')
        version = item['versions'][index]
        if item['pending_version'] is not None and index != item['pending_version']:
            raise IterationBlocked('当前候选需要先完成独立评审，历史版本可在工作台查看。')
        if index != item['current'] and not independent_review(version, job):
            raise IterationBlocked('此历史版本没有有效的独立评审，请在工作台查看。')
        check_version(folder, version)
        item['current'] = index
        save_job(folder, job)
        return version


def raster_delivery(folder, photo, version, destination, prior):
    source = source_path(folder, photo)
    suffix = destination.suffix.lower()
    relative = Path(version['xmp']).parent / f"delivery-{version['xmp_sha256']}{suffix}"
    staged = inside(folder, relative)
    entry = {'id': photo['id'], 'image': str(destination), 'kind': 'image', 'backup': str(source),
             'score': version['review']['score'], 'version': version['index']}
    current_hash = digest(destination)
    if prior.get('version') == version['index'] and prior.get('image_sha256'):
        return {**entry, 'image_sha256': prior['image_sha256'],
                **({'external_changes_preserved': True} if current_hash != prior['image_sha256'] else {})}
    allowed = {photo['raw_sha256'], prior.get('image_sha256')}
    if current_hash not in allowed and (not staged.is_file() or digest(staged) != current_hash):
        raise ValueError(f"{photo['name']} 在任务外已修改，保留磁盘上的文件。")
    if not staged.exists():
        with tempfile.TemporaryDirectory(prefix='.delivery-', dir=staged.parent) as directory:
            generated = Path(directory) / staged.name
            export_raster(source, inside(folder, version['xmp']), generated, RASTER_FORMATS[suffix])
            os.replace(generated, staged)
    data = staged.read_bytes()
    output_hash = hashlib.sha256(data).hexdigest()
    if current_hash != output_hash:
        if digest(destination) != current_hash:
            raise ValueError(f"{photo['name']} 在交付期间发生变化，保留磁盘上的文件。")
        atomic_write(destination, data)
    return {**entry, 'image_sha256': output_hash}


def write_deliveries(folder, *, ready_only=False, identifiers=None, best_available=False):
    folder = job_location(folder)
    with lock(folder):
        job = load_job(folder)
        selected = ([get_item(job, key) for key in identifiers] if identifiers is not None else job['items'])
        eligible = {'accepted', 'iteration_stopped'} if best_available else {'accepted'}
        photos = {photo['id']: photo for photo in selected if photo['status'] in eligible}
        if not photos or (not ready_only and len(photos) != len(selected)):
            raise ValueError(f"仍有照片未通过 {job['target_score']}/100 的独立评审。")
        destinations = {photo['id']: Path(photo['raw']) if photo.get('source_backup') else Path(photo['raw']).with_suffix('.xmp')
                        for photo in job['items']}
        if len({str(path).casefold() for path in destinations.values()}) != len(destinations):
            raise ValueError('同目录的不同 RAW 指向同一个 XMP 文件名，需先区分文件名。')
        for photo in photos.values():
            version = photo['versions'][photo['current']]
            check_version(folder, version)
            assessment = version['review']
            if critic.validate_report(assessment['report'])['score'] != assessment['score']:
                raise ValueError(f"{photo['name']} 的总分与评审报告不一致。")
            if digest(source_path(folder, photo)) != photo['raw_sha256']:
                raise ValueError(f"{photo['name']} 的调色原图已改变，须重新准备任务。")
            if not photo.get('source_backup') and 'initial_sidecar_hash' in photo:
                previous = next((r for r in job['deliveries'] if r['id'] == photo['id']), {})
                side = destinations[photo['id']]
                actual = digest(side) if side.is_file() else None
                expected = previous.get('xmp_sha256', photo['initial_sidecar_hash'])
                if previous.get('version') != version['index'] and actual not in {expected, version['xmp_sha256']}:
                    raise ValueError(f"{photo['name']} 的 XMP 在任务外已更改，保留磁盘上的设置。")
        deliveries = []
        delivered = {delivery['id']: delivery for delivery in job['deliveries']}
        for photo in photos.values():
            sidecar = destinations[photo['id']]
            version = photo['versions'][photo['current']]
            prior = delivered.get(photo['id'], {})
            if photo.get('source_backup'):
                deliveries.append(raster_delivery(folder, photo, version, sidecar, prior))
                delivered.update({delivery['id']: delivery for delivery in deliveries})
                job['deliveries'] = list(delivered.values())
                save_job(folder, job)
                continue
            data = inside(folder, version['xmp']).read_bytes()
            entry = {'id': photo['id'], 'xmp': str(sidecar), 'sidecar': str(sidecar),
                     'xmp_sha256': version['xmp_sha256'],
                     'score': version['review']['score'], 'version': version['index']}
            if prior.get('version') == version['index'] and prior.get('backup'):
                entry['backup'] = prior['backup']
            if sidecar.exists():
                previous = sidecar.read_bytes()
                if prior.get('version') == version['index']:
                    expected = prior.get('xmp_sha256', version['xmp_sha256'])
                    entry['xmp_sha256'] = expected
                    if hashlib.sha256(previous).hexdigest() != expected:
                        entry['external_changes_preserved'] = True
                    deliveries.append(entry)
                    continue
                data = retain_metadata(previous, data, backed_up=job.get('keep_work', False))
                if previous != data:
                    old_hash = hashlib.sha256(previous).hexdigest()
                    recovery = inside(folder, f"previous-sidecars/{photo['id']}/{old_hash}.xmp")
                    if not recovery.exists():
                        atomic_write(recovery, previous)
                    entry['backup'] = str(recovery)
            if not sidecar.exists() or sidecar.read_bytes() != data:
                if 'initial_sidecar_hash' in photo:
                    expected = prior.get('xmp_sha256', photo['initial_sidecar_hash'])
                    actual = digest(sidecar) if sidecar.is_file() else None
                    if actual != expected:
                        raise ValueError(f"{photo['name']} 的 XMP 在交付期间已更改，保留磁盘上的设置。")
                atomic_write(sidecar, data)
            entry['xmp_sha256'] = hashlib.sha256(data).hexdigest()
            deliveries.append(entry)
            delivered[photo['id']] = entry
            job['deliveries'] = list(delivered.values())
            save_job(folder, job)
        delivered.update({delivery['id']: delivery for delivery in deliveries})
        job['deliveries'] = list(delivered.values())
        if all(p['status'] in eligible and delivered.get(p['id'], {}).get('version') == p['current']
               for p in job['items']):
            job['status'] = 'completed'
        save_job(folder, job)
    return deliveries


def finalize(folder, sidecars=True, *, ready_only=False, identifiers=None, best_available=False):
    from .retention import finish
    return finish(folder, ready_only=ready_only, identifiers=identifiers, best_available=best_available)['deliveries']


def filter_list():
    folder = ROOT / 'filters'
    folder.mkdir(exist_ok=True)
    return [read_json(p) for p in sorted(folder.glob('*.json')) if p.name != 'index.json']


def get_filter(identifier):
    matches = [p for p in filter_list() if identifier in [p['id'], p['name']]]
    if len(matches) != 1:
        raise ValueError('滤镜不存在或名称对应多个版本，请使用 filters list 返回的 ID。')
    return matches[0]


def apply_filter(folder, identifier, preset, *, explicit_edit=False, expected_parent=None, expected_hash=None):
    from .xmp import GEOMETRY_KEYS
    item = get_item(load_job(folder), identifier)
    current = item['versions'][item['current']]['parameters'] if item['current'] is not None else {}
    photo_keys = (*GEOMETRY_KEYS, 'LocalMasks')
    settings = {key: value for key, value in preset['parameters'].items() if key not in photo_keys}
    settings.update({key: current[key] for key in photo_keys if key in current})
    return render_version(folder, identifier, settings, reason='应用滤镜 · ' + preset['name'],
                          explicit_edit=explicit_edit, expected_parent=expected_parent, expected_hash=expected_hash)


def save_filter(folder, identifier, name, description=''):
    if not name.strip() or len(name) > 100:
        raise ValueError('滤镜名称需为 1..100 个字符。')
    job = load_job(folder)
    item = get_item(job, identifier)
    if item['current'] is None:
        raise ValueError('尚未生成调色版本。')
    version = item['versions'][item['current']]
    check_version(folder, version)
    if item['status'] != 'accepted':
        raise ValueError('请先复核接受该版本，再将参数固定为滤镜。')
    from .xmp import GEOMETRY_KEYS
    settings = {key: value for key, value in version['parameters'].items() if key not in (*GEOMETRY_KEYS, 'LocalMasks')}
    preset = {'id': uuid.uuid4().hex[:16], 'name': name.strip(), 'description': description,
              'created_at': now(), 'engine': ENGINE, 'parameters': settings,
              'score': version['review']['score'], 'source_prompt': job['prompt']}
    target = ROOT / 'filters'
    with lock(target):
        write_json(target / (preset['id'] + '.json'), preset)
        write_xmp(target / (preset['id'] + '.xmp'), preset['parameters'], include_geometry=False)
        presets = filter_list()
        write_json(target / 'index.json', [{'id': p['id'], 'name': p['name'], 'created_at': p['created_at']} for p in presets])
        lines = ['# 已保存的滤镜', '', '由 `filters save` 和预览页自动维护；复制整个 skill 文件夹会一并保留。', '']
        for p in presets:
            safe_name = p['name'].replace('\n', ' ').replace('`', '')
            lines.append(f"- {safe_name}：`{p['id']}`，保存于 {p['created_at']}。")
        atomic_write(ROOT / 'references/filter-catalog.md', '\n'.join(lines) + '\n')
    return preset
