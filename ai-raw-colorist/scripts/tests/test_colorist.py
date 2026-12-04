"""Behavioral checks. Set COLORIST_TEST_RAW to include actual RAW integration."""
from contextlib import contextmanager
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import ai, isolated, jobs, media, render, xmp
from colorist_core.common import digest, discover, inside, read_json, write_json


def scorecard(score):
    return {'title': '枝头', 'introduction': '花与叶片在光线中相交。', 'score': score, 'one_line': '花朵受光突出。',
            'additions': [], 'deductions': [{'reason': '背景抢眼', 'points': score - 100}] if score < 100 else [],
            'strengths': '花瓣纹理清楚。', 'weaknesses': '背景偏亮。', 'style': '自然观察。',
            'post_processing': '压住高光，抬升主体。', 'shooting': '避开亮斑。'}


@contextmanager
def working_directory(path):
    original = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(original)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='colorist-tests-')
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_discovery_respects_cwd_explicit_photo_and_recursion(self):
        (self.root / 'one.NEF').touch()
        (self.root / 'one.jpg').touch()
        sub = self.root / 'nested'
        sub.mkdir()
        (sub / 'two.CR3').touch()
        with working_directory(self.root):
            self.assertEqual(set(discover()), {self.root / 'one.NEF', self.root / 'one.jpg'})
            self.assertEqual(discover(['one.jpg']), [self.root / 'one.jpg'])
            self.assertEqual(len(discover(recursive=True)), 3)
        with self.assertRaises(FileNotFoundError):
            discover([self.root / 'absent.jpg'])

    def test_xmp_roundtrip_escapes_xml_and_omits_unused_whitebalance(self):
        target = self.root / 'settings.xmp'
        expected = xmp.validate({'Exposure': 1.25, 'ToneCurvePV2012': ['0, 10', '128, 135', '255, 250']})
        xmp.write_xmp(target, expected, 'sample & <test>.NEF')
        self.assertEqual(expected, xmp.read_xmp(target))
        self.assertNotIn('crs:Temperature=', target.read_text())
        self.assertIn('sample &amp; &lt;test&gt;', target.read_text())

    def test_invalid_or_unimplemented_parameters_fail(self):
        for params in [{'Exposure': float('nan')}, {'Exposure': 8}, {'LensProfileEnable': 1},
                       {'WhiteBalance': 'Custom'}, {'ToneCurvePV2012': [[0, 0], [0, 32], [255, 255]]}]:
            with self.subTest(params=params), self.assertRaises(ValueError):
                xmp.validate(params)

    def test_explicit_temperature_is_applied_without_silent_as_shot_override(self):
        self.assertEqual(xmp.validate({'Temperature': 5200})['WhiteBalance'], 'Custom')
        self.assertEqual(xmp.validate({'Temperature': 5200}, partial=True)['WhiteBalance'], 'Custom')

    def test_exposure_and_hsl_change_actual_pixels(self):
        data = np.random.default_rng(7).uniform(0.01, 0.4, (80, 100, 3)).astype(np.float32)
        neutral = render.grade(data, xmp.defaults())
        bright = render.grade(data, xmp.validate({'Exposure': 1}))
        self.assertGreater(bright.mean(), neutral.mean() + 0.1)
        colored = render.grade(data, xmp.validate({'HueAdjustmentRed': 70, 'SaturationAdjustmentBlue': -60}))
        self.assertGreater(np.abs(neutral - colored).mean(), 0.005)
        gray = np.full((20, 20, 3), 0.2, dtype=np.float32)
        adjusted = render.grade(gray, xmp.validate({'HueAdjustmentGreen': 50}))
        self.assertLess(np.ptp(adjusted, axis=2).max(), 1e-6)

    def test_douyin_and_xiaohongshu_realistic_page_shapes(self):
        douyin = {'loaderData': {'video_(id)/page': {'videoInfoRes': {'item_list': [
            {'aweme_id': '123', 'desc': '最终曝光 +0.3', 'video': {'play_addr': {'url_list': ['https://example.com/movie.mp4']}}}]}}}}
        page = '<script>window._ROUTER_DATA = ' + json.dumps(douyin) + ';</script>'
        result = media.parse_page(page, 'douyin', '123')
        self.assertEqual(result['urls'], ['https://example.com/movie.mp4'])
        xhs = {'note': {'noteDetailMap': {'abc': {'note': {'noteId': 'abc', 'title': '调色',
            'video': {'media': {'stream': {'h264': [{'masterUrl': 'https://example.com/lesson.mp4'}]}}}}}}}}
        result = media.parse_page('<script>window.__INITIAL_STATE__=' + json.dumps(xhs) + '</script>', 'xiaohongshu', 'abc')
        self.assertEqual(result['urls'], ['https://example.com/lesson.mp4'])
        share = '分享 https://www.xiaohongshu.com/explore/abc?xsec_token=a%2Bb=。'
        self.assertEqual(media.extract_url(share), 'https://www.xiaohongshu.com/explore/abc?xsec_token=a%2Bb=')
        slides = {'note': {'noteId': 'abc', 'desc': '教程', 'imageList': [{'urlDefault': 'https://example.com/slide.jpg'}]}}
        result = media.parse_page('<script>window.__INITIAL_STATE__=' + json.dumps(slides) + '</script>', 'xiaohongshu', 'abc')
        self.assertEqual(result['images'], ['https://example.com/slide.jpg'])

    def test_directory_traversal_rejected(self):
        with self.assertRaises(ValueError):
            inside(self.root, '../outside.json')

    def test_cancelled_worker_exits_with_its_process(self):
        cancel = threading.Event()
        launched = []
        popen = subprocess.Popen

        def launch(command, *args, **kwargs):
            if command[0] != 'test-codex':
                return popen(command, *args, **kwargs)
            process = popen([sys.executable, '-c', 'import time; time.sleep(60)'], *args, **kwargs)
            launched.append(process)
            cancel.set()
            return process

        with patch.object(isolated.shutil, 'which', return_value='test-codex'), patch.object(subprocess, 'Popen', side_effect=launch):
            with self.assertRaises(RuntimeError):
                isolated.run_agent('Check this photo', cancel=cancel, timeout=1)
        self.assertEqual(len(launched), 1)
        self.assertIsNotNone(launched[0].poll())


class RasterAndIterationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='colorist-raster-tests-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def prepare_raster(self, **policy):
        sources = self.root / 'sources'
        sources.mkdir()
        source = sources / 'source.jpg'
        Image.new('RGB', (96, 64), (65, 90, 135)).save(source)
        folder, job = jobs.prepare([source], self.root / 'job', edge=40, **policy)
        return source, folder, job['items'][0]['id']

    def test_pending_gate_survives_reload_and_serializes_concurrent_renders(self):
        _, folder, photo = self.prepare_raster()
        with ThreadPoolExecutor(max_workers=2) as pool:
            retries = [pool.submit(jobs.render_version, folder, photo, {'Exposure': .3}) for _ in range(2)]
            self.assertEqual([future.result()['index'] for future in retries], [0, 0])
        with self.assertRaises(jobs.IterationBlocked):
            jobs.render_version(folder, photo, {'Exposure': .7})
        packet = jobs.review_packet(folder, photo)
        with patch('colorist_core.framing.reference_images', side_effect=AssertionError('rebuilding blind packet')):
            self.assertEqual(jobs.review_packet(folder, photo)['packet'], packet['packet'])
        jobs.record_review(folder, photo, packet['packet'], scorecard(80), 'first')
        second = jobs.render_version(folder, photo, {'Exposure': .7})
        self.assertEqual(second['index'], 1)
        with self.assertRaises(jobs.IterationBlocked):
            jobs.select_version(folder, photo, 0)
        (folder / second['image']).unlink()
        repaired = jobs.render_version(folder, photo, {'Exposure': .7})
        self.assertEqual((repaired['index'], repaired['image_sha256']), (1, second['image_sha256']))

    def test_cycle_limits_stop_before_proposing_again_and_keep_best_preview(self):
        _, folder, photo = self.prepare_raster(max_rounds=8, stall_rounds=2)
        for index, score in enumerate((82, 80, 81)):
            jobs.render_version(folder, photo, {'Exposure': index * .2})
            jobs.assess(folder, photo, lambda image: scorecard(score), f'reviewer-{index}')
        current = jobs.get_item(jobs.load_job(folder), photo)
        self.assertEqual((current['status'], current['current'], current['reviewed_rounds']), ('iteration_stopped', 0, 3))
        with self.assertRaises(jobs.IterationBlocked):
            jobs.render_version(folder, photo, {'Exposure': .7})
        with self.assertRaises(ValueError):
            jobs.finalize(folder)
        self.assertEqual(ai.run_loop(folder, None)[0]['rounds'], 0)
        jobs.set_review_policy(folder, max_rounds=4, stall_rounds=4)
        jobs.render_version(folder, photo, {'Exposure': .8})
        jobs.assess(folder, photo, lambda image: scorecard(83), 'fourth-reviewer')
        self.assertEqual(jobs.load_job(folder)['items'][0]['status'], 'iteration_stopped')

    def test_legacy_history_recovers_only_the_latest_pending_version(self):
        _, folder, photo = self.prepare_raster()
        jobs.render_version(folder, photo, {'Exposure': .2})
        jobs.assess(folder, photo, lambda image: scorecard(80), 'first')
        second = jobs.render_version(folder, photo, {'Exposure': .3})
        manifest = read_json(folder / 'job.json')
        legacy = manifest['items'][0]
        legacy['current'] = 0
        legacy['versions'].append({**second, 'index': 2, 'parent': 1})
        write_json(folder / 'job.json', manifest)
        current = jobs.get_item(jobs.load_job(folder), photo)
        self.assertEqual((current['current'], current['pending_version'], current['reviewed_rounds']), (2, 2, 1))
        with self.assertRaises(jobs.IterationBlocked):
            jobs.render_version(folder, photo, {'Exposure': .9})
        jobs.assess(folder, photo, lambda image: scorecard(84), 'latest')
        self.assertEqual(jobs.best_report(folder, photo)['version'], 2)
        self.assertIsNone(jobs.get_item(jobs.load_job(folder), photo)['versions'][1]['review'])

    def test_save_jpeg_and_transparent_png_in_place_and_preserve_originals(self):
        source, folder, photo = self.prepare_raster(keep_work=True)
        png = source.with_suffix('.png')
        rgba = Image.new('RGBA', (120, 80), (60, 100, 140, 255))
        rgba.putpixel((0, 0), (60, 100, 140, 0))
        rgba.save(png)
        png_id, = jobs.add_raws(folder, [png])
        originals = {path: path.read_bytes() for path in (source, png)}
        for identifier in (photo, png_id):
            jobs.render_version(folder, identifier, {'Exposure': 1.0})
            jobs.assess(folder, identifier, lambda image: scorecard(85), 'fresh')
        self.assertTrue(all(path.read_bytes() == data for path, data in originals.items()))
        entries = jobs.finalize(folder)
        self.assertEqual(entries, jobs.finalize(folder))
        shortcuts = read_json(folder / 'workbench.json')['shortcuts']
        self.assertEqual(len(shortcuts), 1)
        self.assertEqual(set(source.parent.iterdir()), {source, png, Path(shortcuts[0])})
        for entry in entries:
            path = Path(entry['image'])
            self.assertNotEqual(path.read_bytes(), originals[path])
            self.assertEqual(Path(entry['backup']).read_bytes(), originals[path])
        with Image.open(png) as changed:
            self.assertEqual((changed.mode, changed.size, changed.getpixel((0, 0))[3]), ('RGBA', rgba.size, 0))
        with Image.open(source) as changed:
            self.assertEqual(changed.size, (96, 64))
        Image.new('RGB', (96, 64), 'white').save(source)
        self.assertTrue(jobs.finalize(folder, identifiers=[photo])[0]['external_changes_preserved'])


@unittest.skipUnless(os.getenv('COLORIST_TEST_RAW'), 'Set COLORIST_TEST_RAW for camera-file integration')
class RawIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='colorist-raw-tests-')
        self.root = Path(self.temp.name)
        source = Path(os.environ['COLORIST_TEST_RAW'])
        source_folder = self.root / 'sources'
        source_folder.mkdir()
        self.raw = source_folder / source.name
        shutil.copyfile(source, self.raw)
        self.job, self.data = jobs.prepare([self.raw], self.root / 'job', '明亮自然', edge=320, keep_work=True)
        self.identifier = self.data['items'][0]['id']

    def tearDown(self):
        self.temp.cleanup()

    def test_render_review_delivery_and_persistent_filter(self):
        original_sidecar = self.raw.with_suffix('.xmp')
        original_sidecar.write_text('original-sidecar', encoding='utf-8')
        self.job, _ = jobs.prepare([self.raw], self.root/'with-sidecar', edge=320, keep_work=True)
        with self.assertRaises(ValueError):
            jobs.prepare([self.raw], self.raw.parent / 'previews')
        original_hash = digest(self.raw)
        version = jobs.render_version(self.job, self.identifier, {'Exposure': 0.8, 'Vibrance': -10})
        self.assertNotEqual(digest(self.job / self.data['items'][0]['original']), version['image_sha256'])
        with self.assertRaises(ValueError):
            jobs.finalize(self.job)
        with self.assertRaises(ValueError):
            jobs.review_packet(self.job, self.identifier, 'stale-image-hash')
        jobs.assess(self.job, self.identifier, lambda image: scorecard(85), 'test-independent-critic')
        deliveries = jobs.finalize(self.job, sidecars=True)
        self.assertEqual(Path(deliveries[0]['backup']).read_text(), 'original-sidecar')
        self.assertTrue(Path(deliveries[0]['backup']).is_relative_to(self.job))
        self.assertEqual(digest(self.raw), original_hash)
        self.assertEqual(digest(deliveries[0]['xmp']), version['xmp_sha256'])
        self.assertEqual(set(self.raw.parent.glob(self.raw.stem + '.*')), {self.raw, original_sidecar})
        self.assertFalse((self.job / 'exports').exists())
        with patch.object(jobs, 'ROOT', self.root / 'isolated-skill'):
            preset = jobs.save_filter(self.job, self.identifier, '测试滤镜')
            self.assertEqual(xmp.validate(jobs.get_filter(preset['id'])['parameters']), version['parameters'])
            loaded = jobs.get_filter('测试滤镜')
            applied = jobs.apply_filter(self.job, self.identifier, loaded, explicit_edit=True)
            self.assertEqual(applied['index'], version['index'])
            self.assertEqual(jobs.load_job(self.job)['items'][0]['status'], 'accepted')
            jobs.render_version(self.job, self.identifier, {'Exposure': -.5}, explicit_edit=True)
            self.assertEqual(jobs.load_job(self.job)['items'][0]['status'], 'needs_review')
            with self.assertRaises(jobs.IterationBlocked):
                jobs.apply_filter(self.job, self.identifier, loaded)
            jobs.assess(self.job, self.identifier, lambda image: scorecard(82), 'manual-critic')
            self.assertEqual(jobs.apply_filter(self.job, self.identifier, loaded)['image_sha256'], version['image_sha256'])

    def test_first_pass_stays_locked_while_latest_highest_report_is_independent_of_selection(self):
        jobs.set_review_policy(self.job, 100)
        for index, score in enumerate([79, 85, 84, 85]):
            jobs.render_version(self.job, self.identifier, {'Exposure': .2 * index})
            card = dict(scorecard(score), title=f'真实第{index + 1}版')
            jobs.assess(self.job, self.identifier, lambda image, card=card: card, 'test-critic')
        data = read_json(self.job / 'job.json')
        data['crop_review_protocol'] = 'previous-format'
        data['tutorial'] = {'frames': []}
        item = data['items'][0]
        for version in item['versions']:
            version['review'].pop('protocol')
        broken = deepcopy(item['versions'][0])
        broken['index'] = 4
        broken['review'].update(score=100, image_sha256='wrong')
        item['versions'].append(broken)
        write_json(self.job / 'job.json', data)
        jobs.set_review_policy(self.job, 85)
        with patch.object(ai, 'ThreadPoolExecutor', side_effect=AssertionError), patch.object(ai, 'analyze_tutorial', side_effect=AssertionError):
            self.assertEqual(ai.run_loop(self.job, None)[0]['rounds'], 0)
        recovered = jobs.get_item(jobs.load_job(self.job), self.identifier)
        self.assertEqual((recovered['current'], recovered['accepted_version'], recovered['best_review_version']), (1, 1, 3))
        self.assertEqual(jobs.select_version(self.job, self.identifier, 2)['index'], 1)
        self.assertEqual(jobs.render_version(self.job, self.identifier, {'Exposure': 2})['index'], 1)
        self.assertEqual(jobs.assess(self.job, self.identifier, lambda image: self.fail(), 'fresh')['score'], 85)
        with self.assertRaisesRegex(ValueError, '已达标'):
            jobs.review_packet(self.job, self.identifier)
        snapshot = (self.job / 'job.json').read_bytes()
        details = jobs.best_report(self.job, self.identifier)
        self.assertEqual((details['version'], details['accepted_version'], details['report']['title']), (3, 1, '真实第4版'))
        self.assertIn('真实第4版', Path(details['markdown']).read_text(encoding='utf-8'))
        self.assertEqual((self.job / 'job.json').read_bytes(), snapshot)
        job = jobs.set_review_policy(self.job, 86)
        self.assertIsNone(job['items'][0]['accepted_version'])

    def test_parallel_assess_and_framing_suggestion_stop_at_threshold(self):
        jobs.render_version(self.job, self.identifier, {'CropLeft': .1, 'CropRight': .9})
        calls = []
        def examine(image):
            self.assertTrue(image.with_name('framing.jpg').is_file())
            calls.append(image)
            return dict(scorecard(85), framing={'action':'full', 'reason':'边缘仍然有叶子。', 'restore':[1, 1, 1, 1]})
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(jobs.assess, self.job, self.identifier, examine, 'fresh') for _ in range(2)]
            self.assertEqual([future.result()['score'] for future in futures], [85, 85])
        self.assertEqual(len(calls), 1)
        self.assertEqual(ai.edit_photo(self.job, self.identifier, None, None, None, None)['rounds'], 0)
        self.assertEqual(len(jobs.load_job(self.job)['items'][0]['versions']), 1)
        manual = jobs.render_version(self.job, self.identifier, {'Exposure': .5}, patch=True, explicit_edit=True, expected_parent=0)
        photo = jobs.load_job(self.job)['items'][0]
        self.assertEqual((photo['edit_start'], photo['accepted_version'], manual['index']), (1, None, 1))
        self.assertEqual(photo['best_review_version'], 0)

    def test_pair_guides_full_frame_recovery_before_next_review(self):
        jobs.render_version(self.job, self.identifier, {'CropLeft': .14, 'Exposure': .3})
        visits = []
        def assess(folder, key):
            def examine(image):
                visits.append(digest(image))
                self.assertEqual(image.name, 'photo.jpg')
                self.assertTrue(image.with_name('framing.jpg').is_file())
                if len(visits) == 1:
                    return dict(scorecard(82), framing={'action':'full','reason':'左侧花瓣需要放回。','restore':[1,1,1,1]})
                return scorecard(85)
            return jobs.assess(folder, key, examine, 'independent')
        result = ai.run_loop(self.job, None, assessment=assess)[0]
        self.assertEqual((result['status'], result['rounds'], len(set(visits))), ('accepted', 2, 2))
        photo = jobs.load_job(self.job)['items'][0]
        self.assertEqual(photo['versions'][1]['parameters']['CropLeft'], 0)
        self.assertEqual(photo['versions'][1]['parameters']['Exposure2012'], .3)

    def test_ai_loop_views_new_render_and_retries_before_acceptance(self):
        seen_hashes, critiques_seen = [], []

        class Editor:
            def ask(self, prompt, images):
                critiques_seen.append(prompt)
                return {'parameters': {'Exposure': 0.7 if len(critiques_seen) > 1 else 0.2}, 'reason': 'adjust exposure'}

        def assess(folder, identifier):
            def fresh(image):
                self.assertEqual(image.name, 'photo.jpg')
                self.assertFalse(image.is_relative_to(self.job))
                seen_hashes.append(digest(image))
                return scorecard(84 if len(seen_hashes) == 1 else 85)
            return jobs.assess(folder, identifier, fresh, 'test-critic')

        result = ai.run_loop(self.job, Editor(), assessment=assess)
        self.assertEqual(result[0]['status'], 'accepted')
        self.assertEqual(len(set(seen_hashes)), 2)
        self.assertIn('压住高光', critiques_seen[1])
        photo = jobs.load_job(self.job)['items'][0]
        self.assertNotEqual(photo['versions'][0]['review']['packet'], photo['versions'][1]['review']['packet'])
        jobs.set_review_policy(self.job, 90)
        with self.assertRaises(ValueError):
            jobs.finalize(self.job)
        jobs.set_review_policy(self.job, 80)
        self.assertEqual(jobs.load_job(self.job)['items'][0]['status'], 'accepted')

    def test_old_acceptance_and_stale_packet_cannot_approve_a_new_version(self):
        first = jobs.render_version(self.job, self.identifier, {'Exposure': 0.4})
        packet = jobs.review_packet(self.job, self.identifier)
        jobs.record_review(self.job, self.identifier, packet['packet'], scorecard(84), 'critic')
        jobs.render_version(self.job, self.identifier, {'Exposure': 0.5})
        with self.assertRaises(ValueError):
            jobs.record_review(self.job, self.identifier, packet['packet'], scorecard(99), 'critic')
        data = jobs.load_job(self.job)
        data['items'][0]['versions'][0]['review'] = {'score': 10, 'verdict': 'accept', 'image_sha256': first['image_sha256']}
        data['items'][0]['status'] = 'accepted'
        write_json(self.job / 'job.json', data)
        with self.assertRaises(ValueError):
            jobs.finalize(self.job)

    def test_invalid_scorecard_retries_once_and_valid_low_score_is_final(self):
        jobs.render_version(self.job, self.identifier, {'Exposure': .4})
        responses = iter([dict(scorecard(82), score=93), scorecard(82)])
        result = jobs.assess(self.job, self.identifier, lambda image: next(responses), 'fresh-critic')
        self.assertEqual(result['score'], 82)
        with self.assertRaisesRegex(ValueError, '已有独立评审'):
            jobs.review_packet(self.job, self.identifier)

    def test_identical_visual_and_settings_reuse_the_existing_independent_report(self):
        first = jobs.render_version(self.job, self.identifier, {'Exposure': .4})
        original = jobs.assess(self.job, self.identifier, lambda image: scorecard(83), 'independent')
        duplicate = jobs.render_version(self.job, self.identifier, {'Exposure': .4})
        self.assertEqual(duplicate['image_sha256'], first['image_sha256'])
        with self.assertRaisesRegex(ValueError, '已有独立评审'):
            jobs.review_packet(self.job, self.identifier)
        reused = jobs.assess(self.job, self.identifier, lambda image: self.fail('repeated review'), 'unused')
        self.assertEqual(reused['packet'], original['packet'])
        self.assertEqual(jobs.load_job(self.job)['items'][0]['current'], first['index'])

    def test_ready_delivery_leaves_other_raw_pending(self):
        second_raw = self.raw.with_name('second.NEF')
        shutil.copyfile(self.raw, second_raw)
        folder, data = jobs.prepare([self.raw, second_raw], self.root / 'batch', edge=128)
        item = data['items'][0]
        jobs.render_version(folder, item['id'], {'Contrast': 15})
        jobs.assess(folder, item['id'], lambda image: scorecard(87), 'test-critic')
        result = jobs.finalize(folder, ready_only=True)
        self.assertEqual(len(result), 1)
        self.assertEqual(list(self.raw.parent.glob('*.xmp')), [Path(item['raw']).with_suffix('.xmp')])
        self.assertNotEqual(jobs.load_job(folder)['status'], 'completed')
        other = data['items'][1]
        jobs.render_version(folder, other['id'], {'Contrast': 14})
        reviewed_ids = []
        def accept_second(path, key):
            reviewed_ids.append(key)
            return jobs.assess(path, key, lambda image: scorecard(87), 'independent')
        result = ai.run_loop(folder, None, assessment=accept_second)
        self.assertEqual(reviewed_ids, [other['id']])
        self.assertEqual([row['rounds'] for row in result], [0, 1])

    def test_targeted_delivery_and_lightroom_sidecar_changes(self):
        other = self.raw.with_name('other.NEF')
        shutil.copyfile(self.raw, other)
        folder, data = jobs.prepare([self.raw, other], self.root / 'separate', edge=128, keep_work=True)
        first, second = data['items']
        for photo in (first, second):
            jobs.render_version(folder, photo['id'], {'Contrast': 12})
            jobs.assess(folder, photo['id'], lambda image: scorecard(88), 'independent')
        jobs.finalize(folder, identifiers=[first['name']])
        protected = Path(first['raw']).with_suffix('.xmp')
        protected.write_bytes(b'manual-lightroom-settings')
        self.assertFalse(Path(second['raw']).with_suffix('.xmp').exists())
        jobs.finalize(folder, identifiers=[second['id']])
        self.assertEqual(protected.read_bytes(), b'manual-lightroom-settings')
        rows = jobs.finalize(folder)
        self.assertTrue(next(row for row in rows if row['id'] == first['id'])['external_changes_preserved'])
        self.assertEqual(protected.read_bytes(), b'manual-lightroom-settings')

    def test_external_renderer_supplies_both_signed_review_images(self):
        from colorist_core import framing, render
        calls = []
        def develop(raw, sidecar, output, edge, cached=False):
            calls.append(xmp.read_xmp(sidecar)['CropRight'])
            return render.render(raw, sidecar, output, min(edge, 200))
        version = jobs.render_version(self.job, self.identifier, {'CropRight': .84}, renderer=develop)
        self.assertEqual(calls, [1, .84])
        photo = jobs.get_item(jobs.load_job(self.job), self.identifier)
        with patch.object(framing, 'render', side_effect=AssertionError('mixed render engines')):
            full, outline = framing.reference_images(self.job, photo, version)
        self.assertEqual(digest(full), version['full_frame']['image_sha256'])
        self.assertTrue(outline.is_file())
        (self.job / version['full_frame']['image']).write_bytes(b'changed')
        with self.assertRaises(ValueError):
            framing.reference_images(self.job, photo, version)

    def test_published_first_render_reaches_critic_before_editor(self):
        from test_research import evidence
        from colorist_core import research
        report = evidence({'Contrast': 25, 'Green Luminance': 12})
        jobs.start_style(self.job, report)
        first = jobs.get_item(jobs.load_job(self.job), self.identifier)['versions'][0]
        self.assertEqual(first['parameters'], xmp.validate(research.initial_parameters(report)))
        def accept(folder, key):
            return jobs.assess(folder, key, lambda image: scorecard(85), 'first-review')
        result = ai.run_loop(self.job, None, assessment=accept)
        self.assertEqual(result[0]['status'], 'accepted')
        self.assertEqual(len(jobs.get_item(jobs.load_job(self.job), self.identifier)['versions']), 1)

    def test_append_raw_and_explicit_style_change_only_touch_the_named_photos(self):
        from test_research import evidence
        jobs.render_version(self.job, self.identifier, {'Exposure': .2})
        jobs.assess(self.job, self.identifier, lambda image: scorecard(85), 'critic')
        old = jobs.load_job(self.job)['items'][0]['versions'][0]
        second = self.raw.with_name('new.NEF')
        shutil.copyfile(self.raw, second)
        new_ids = jobs.add_raws(self.job, [self.raw.parent])
        self.assertEqual(len(new_ids), 1)
        self.assertEqual(jobs.add_raws(self.job, [self.raw.parent]), [])
        report = evidence({'Contrast': 34})
        with self.assertRaises(ValueError):
            jobs.start_style(self.job, report, restyle=True)
        jobs.start_style(self.job, report, [self.identifier, new_ids[0]], restyle=True)
        job = jobs.load_job(self.job)
        changed = jobs.get_item(job, self.identifier)
        self.assertEqual((changed['edit_start'], changed['accepted_version'], changed['current']), (1, None, 1))
        self.assertEqual(changed['versions'][0]['image_sha256'],old['image_sha256'])
        self.assertEqual(jobs.best_report(self.job, self.identifier)['score'],85)
        for item in job['items']:
            self.assertEqual(item['versions'][item['current']]['parameters'], xmp.validate({'Contrast': 34}))
        jobs.start_style(self.job, report, [self.identifier], restyle=True)
        self.assertEqual(len(jobs.load_job(self.job)['items'][0]['versions']), 2)

    def test_tampered_xmp_invalidates_review(self):
        version = jobs.render_version(self.job, self.identifier, {'Exposure': 0.4})
        jobs.assess(self.job, self.identifier, lambda image: scorecard(90), 'test-critic')
        xmp.write_xmp(self.job / version['xmp'], {'Exposure': 2})
        with self.assertRaises(ValueError):
            jobs.finalize(self.job)

    def test_live_preview_changes_pixels_without_committing_and_reuses_raw_decode(self):
        before = (self.job / 'job.json').read_bytes()
        raw_hash = digest(self.raw)
        render.cached_decode.cache_clear()
        with patch.object(render, 'decode', wraps=render.decode) as decode:
            dark = jobs.render_live_preview(self.job, self.identifier, {'Exposure': -0.5})
            bright = jobs.render_live_preview(self.job, self.identifier, {'Exposure': 1.5})
            self.assertEqual(decode.call_count, 1)
        dark_pixels = np.asarray(Image.open(BytesIO(dark)), dtype=float)
        bright_pixels = np.asarray(Image.open(BytesIO(bright)), dtype=float)
        self.assertGreater(bright_pixels.mean(), dark_pixels.mean() + 10)
        self.assertEqual((self.job / 'job.json').read_bytes(), before)
        self.assertEqual(digest(self.raw), raw_hash)
        self.assertFalse((self.job / '.live-preview').exists())
        version = jobs.render_version(self.job, self.identifier, {'Exposure': 1.5}, cached=True)
        self.assertEqual(xmp.read_xmp(self.job / version['xmp'])['Exposure2012'], 1.5)
        self.assertEqual((self.job / version['image']).read_bytes(), bright)
        self.assertEqual(jobs.load_job(self.job)['items'][0]['status'], 'needs_review')

    def test_wipe_before_uses_version_geometry_without_writing_job_or_inheriting_grade(self):
        from colorist_core.preview import comparison_before
        # Keep coverage for older jobs whose before image was developed from RAW.
        state = jobs.load_job(self.job)
        photo = jobs.get_item(state, self.identifier)
        original = self.job / photo['original']
        photo['metadata'] = render.render(self.raw, original.with_suffix('.xmp'), original, state['edge'])
        jobs.save_job(self.job, state)
        geometry = dict(CropLeft=.16, CropRight=.88, CropTop=.13, CropBottom=.84, CropAngle=3, PerspectiveVertical=-8)
        neutral = jobs.render_version(self.job, self.identifier, geometry)
        jobs.assess(self.job, self.identifier, lambda image: dict(scorecard(84), framing={'action':'keep', 'reason':'取景完整。'}), 'neutral')
        candidate = jobs.render_version(self.job, self.identifier, {**geometry, 'Exposure': 1.1}, edge=480)
        shot = jobs.get_item(jobs.load_job(self.job), self.identifier)
        manifest = (self.job/'job.json').read_bytes()
        data = comparison_before(self.job, self.identifier, str(neutral['index']))
        self.assertEqual(data, (self.job/neutral['image']).read_bytes())
        full = comparison_before(self.job, self.identifier, str(candidate['index']))
        with Image.open(BytesIO(full)) as image:
            self.assertEqual(image.size, (candidate['metrics']['width'], candidate['metrics']['height']))
        self.assertNotEqual(full, (self.job/candidate['image']).read_bytes())
        draft = xmp.validate({**geometry, 'CropLeft':.28})
        frame = {k:draft[k] for k in xmp.GEOMETRY_KEYS}
        self.assertEqual(comparison_before(self.job,self.identifier,str(neutral['index']),frame),
                         jobs.render_live_preview(self.job,self.identifier,{**frame, 'Exposure':0}))
        self.assertEqual(comparison_before(self.job,self.identifier,'original'), (self.job/shot['original']).read_bytes())
        self.assertEqual(manifest,(self.job/'job.json').read_bytes())

    def test_embedded_nef_original_and_registered_camera_comparison(self):
        from colorist_core.preview import comparison_before
        photo = jobs.get_item(jobs.load_job(self.job), self.identifier)
        if photo['metadata']['engine'] != render.CAMERA_JPEG:
            self.skipTest('Sample has no embedded NEF JPEG.')
        with render.rawpy.imread(str(self.raw)) as raw:
            expected = raw.extract_thumb().data
        self.assertEqual(comparison_before(self.job, self.identifier, 'original'), expected)
        geometry = {'CropLeft': .15, 'CropRight': .88, 'CropTop': .12, 'CropBottom': .9}
        version = jobs.render_version(self.job, self.identifier, {**geometry, 'Exposure': 1.1})
        with patch.object(render.rawpy, 'imread', side_effect=AssertionError('before decoded from RAW')):
            data = comparison_before(self.job, self.identifier, str(version['index']))
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.size, (version['metrics']['width'], version['metrics']['height']))
        self.assertNotEqual(data, (self.job / version['image']).read_bytes())

    def test_incomplete_prepare_keeps_failed_raw_in_manifest(self):
        invalid = self.raw.parent / 'bad.NEF'
        invalid.write_bytes(b'not a raw file')
        output = self.root / 'broken'
        with self.assertRaises(RuntimeError):
            jobs.prepare([self.raw, invalid], output, edge=320)
        saved = jobs.load_job(output)
        self.assertEqual(len(saved['items']), 2)
        self.assertEqual(saved['status'], 'preparation_failed')
        with self.assertRaises(ValueError):
            jobs.finalize(output)


if __name__ == '__main__':
    unittest.main(verbosity=2)
