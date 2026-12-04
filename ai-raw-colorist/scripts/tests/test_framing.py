"""Full-frame composition context, footprint geometry and immutable review assets."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import framing, render, xmp
from colorist_core.common import digest, read_json
from colorist_core.geometry import GEOMETRY_DEFAULTS


class FramingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='colorist-framing-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sources = self.root / 'raw'
        self.sources.mkdir()
        self.job = self.root / 'job'
        self.candidate = self.job / 'photos/test/v003'
        self.candidate.mkdir(parents=True)

    def record(self, raw):
        sidecar = self.candidate / 'settings.xmp'
        image = self.candidate / 'after.jpg'
        return ({'id': 'test', 'name': raw.name, 'raw': str(raw), 'raw_sha256': digest(raw)},
                {'index': 3, 'parameters': {'Exposure2012': -4},
                 'xmp': str(sidecar.relative_to(self.job)), 'image': str(image.relative_to(self.job)),
                 'xmp_sha256': digest(sidecar), 'image_sha256': digest(image)})

    def test_old_settings_fill_neutral_geometry_and_existing_mask_stays_on_subject(self):
        item = {'metadata': {'orientation': 8, 'size': [400, 300]}}
        full = framing.full_frame_settings(item, {'Exposure2012': .6, 'Saturation': -12})
        self.assertEqual(full['LocalMasks'], [])
        self.assertEqual(full['Exposure2012'], .6)
        self.assertEqual(full['Saturation'], -12)
        params = {'CropLeft': .2, 'CropTop': .1, 'CropRight': .8, 'CropBottom': .9,
                  'Exposure2012': .7, 'LocalMasks': [{'center': [.25, .75], 'radius': [.1, .2], 'exposure': .45}]}
        snapshot = deepcopy(params)
        full = framing.full_frame_settings(item, params)
        self.assertEqual(params, snapshot)
        self.assertEqual({k: full[k] for k in GEOMETRY_DEFAULTS}, GEOMETRY_DEFAULTS)
        self.assertEqual(full['Exposure2012'], .7)
        np.testing.assert_allclose(full['LocalMasks'][0]['center'], [.35, .7])
        np.testing.assert_allclose(full['LocalMasks'][0]['radius'], [.06, .16])
        self.assertEqual(full['LocalMasks'][0]['exposure'], .45)

    def test_outline_uses_all_four_rotated_and_projected_corners(self):
        for orientation in range(1, 9):
            frame = dict(orientation=orientation, native_size=(400, 400))
            _, corners = framing._crop_projection(xmp.validate({'CropAngle': 45}), frame)
            np.testing.assert_allclose(corners, [[.5, 0], [1, .5], [.5, 1], [0, .5]], atol=1e-9)
        selected = np.array([[.2, .1], [.8, .1], [.8, .7], [.2, .7]])
        params = xmp.validate(dict(CropLeft=.2, CropRight=.8, CropTop=.1, CropBottom=.7,
                                   PerspectiveVertical=50, PerspectiveHorizontal=-30))
        # Direct point transformation in the upright image; the top and bottom
        # borders acquire different lengths and neither side stays axis-aligned.
        offsets = (selected - .5) / (1 + .004 * (30 + 50))
        denominators = 1 + .008 * (-30 * offsets[:, 0] + 50 * offsets[:, 1])
        expected = .5 + offsets / denominators[:, None]
        for orientation in (1, 6, 8):
            frame = dict(orientation=orientation, native_size=(428, 302))
            _, corners = framing._crop_projection(params, frame)
            np.testing.assert_allclose(corners, expected, atol=1e-9)

    def test_proof_projects_candidate_pixels_inside_rotated_warp_and_dims_only_the_exterior(self):
        full = self.root / 'native.jpg'
        candidate = self.root / 'finished.jpg'
        base = np.full((401, 301, 3), [195, 125, 80], dtype=np.uint8)
        colors = np.array([[[205, 35, 20], [60, 205, 45]], [[55, 70, 215], [212, 182, 42]]], dtype=np.uint8)
        Image.fromarray(base).save(full, quality=96, subsampling=0)
        Image.fromarray(colors).resize((200, 260), Image.Resampling.NEAREST).save(candidate, quality=96, subsampling=0)
        points = np.array([[.25, .25, 1], [.75, .25, 1], [.25, .75, 1], [.75, .75, 1]])
        for params in [dict(CropLeft=.10, CropTop=.18, CropRight=.84, CropBottom=.9, CropAngle=16,
                            PerspectiveVertical=28, PerspectiveHorizontal=-16), dict(CropRight=.7), {}]:
            with self.subTest(params=params):
                dest = self.root / 'proof.jpg'
                mapping, corners = framing._crop_projection(xmp.validate(params), dict(orientation=8, native_size=(401, 301)))
                framing._compose_review(full, candidate, dest, mapping, corners)
                with Image.open(dest) as composite:
                    pixels = np.asarray(composite, dtype=float)
                mapped = points @ mapping.T
                xs, ys = ((mapped[:, :2] / mapped[:, 2:]) * [301, 401]).astype(int).T
                np.testing.assert_allclose(pixels[ys, xs], colors.reshape(-1, 3), atol=5)
                if params:
                    np.testing.assert_allclose(pixels[15, 290] / base[15, 290], .68, atol=.03)

    def test_small_frame_integrates_grain_instead_of_aliasing_the_reviewed_jpeg(self):
        full = self.root / 'background.jpg'
        candidate = self.root / 'grain.jpg'
        proof = self.root / 'proof.jpg'
        Image.new('RGB', (320, 240), 'gray').save(full)
        grain = np.random.default_rng(42).integers(0, 256, size=(1200, 1600, 3), dtype=np.uint8)
        Image.fromarray(grain).save(candidate, quality=96, subsampling=0)
        settings = xmp.validate({'CropLeft': .25, 'CropRight': .75, 'CropTop': .25, 'CropBottom': .75})
        mapping, corners = framing._crop_projection(settings, dict(orientation=1, native_size=(1600, 1200)))
        framing._compose_review(full, candidate, proof, mapping, corners)
        with Image.open(candidate) as original, Image.open(proof) as framed:
            expected = np.asarray(original.resize((160, 120), Image.Resampling.LANCZOS), dtype=float)[8:-8, 8:-8]
            actual = np.asarray(framed, dtype=float)[68:172, 88:232]
        # The small random grain is re-encoded as quality-94 JPEG in the proof.
        self.assertLess(np.abs(expected - actual).mean(), 4.5)

    def test_cache_handles_concurrent_publication_damage_and_changed_sources(self):
        raw = self.sources / 'sample.NEF'
        raw.write_bytes(b'fixture')
        xmp.write_xmp(self.candidate / 'settings.xmp', {'CropLeft': .25}, raw.name)
        Image.new('RGB', (70, 40), '#34a857').save(self.candidate / 'after.jpg')
        item, version = self.record(raw)
        jobsnapshot = deepcopy((item, version))
        barrier = threading.Barrier(2)
        def fake_render(raw_path, sidecar, output, edge, cached=False):
            self.assertEqual(xmp.read_xmp(sidecar)['CropLeft'], 0)
            self.assertEqual(raw_path, raw)
            self.assertEqual(edge, 1200)
            Image.new('RGB', (160, 100), '#887777').save(output)
            if barrier:
                barrier.wait(timeout=10)
        frame = {'orientation': 1, 'native_size': (400, 300)}
        with patch.object(framing, 'sidecar_geometry', return_value=frame), patch.object(
                framing, 'render', side_effect=fake_render) as develop:
            with ThreadPoolExecutor(max_workers=2) as pool:
                pairs = list(pool.map(lambda _: framing.reference_images(self.job, item, version), range(2)))
            barrier = None
            self.assertEqual(pairs[0], pairs[1])
            full, outline = pairs[0]
            self.assertTrue(full.is_relative_to(self.job / 'framing/test'))
            self.assertEqual(full.parent, outline.parent)
            self.assertEqual(framing.reference_images(self.job, item, version), pairs[0])
            self.assertEqual(develop.call_count, 2)
            with Image.open(full) as unmarked, Image.open(outline) as annotated:
                base = np.asarray(unmarked, dtype=float)
                marked = np.asarray(annotated, dtype=float)
                self.assertLess(np.abs(.68 * base[50, 25] - marked[50, 25]).max(), 4)
                self.assertGreater(marked[50, 40, 0] - base[50, 40, 0], 60)
                np.testing.assert_allclose(marked[50, 95], [52, 168, 87], atol=4)
            checksum = digest(outline)
            outline.write_bytes(b'damaged cache entry')
            framing.reference_images(self.job, item, version)
            self.assertEqual(digest(outline), checksum)
            self.assertEqual(develop.call_count, 3)
            for mismatch in ('xmp_sha256', 'image_sha256'):
                with self.subTest(mismatch=mismatch), self.assertRaises(ValueError):
                    framing.reference_images(self.job, item, {**version, mismatch: '0'*64})
            with self.assertRaisesRegex(ValueError, '原图'):
                framing.reference_images(self.job, {**item, 'raw_sha256': '0'*64}, version)
            self.assertEqual(develop.call_count, 3)
        self.assertEqual((item, version), jobsnapshot)
        self.assertEqual(digest(self.candidate / 'settings.xmp'), version['xmp_sha256'])
        self.assertEqual(digest(self.candidate / 'after.jpg'), version['image_sha256'])

    @unittest.skipUnless(os.getenv('COLORIST_TEST_RAW'), 'Set COLORIST_TEST_RAW to a sample RAW.')
    def test_real_raw_full_grade_and_outline_leave_review_untouched(self):
        supplied = Path(os.environ['COLORIST_TEST_RAW']).resolve()
        raw = self.sources / supplied.name
        shutil.copyfile(supplied, raw)
        frame = render.sidecar_geometry({'raw': raw})
        color = {'Exposure2012': .45, 'Saturation': -9, 'Highlights2012': -12, 'PostCropVignetteAmount': -55}
        radial = {'center': [.4, .6], 'radius': [.16, .24], 'exposure': .65, 'feather': 60}
        cropped = {**color, 'LocalMasks': [radial], 'CropLeft': .25, 'CropRight': .875,
                   'CropTop': .125, 'CropBottom': .75}
        sidecar = self.candidate / 'settings.xmp'
        jpg = self.candidate / 'after.jpg'
        xmp.write_xmp(sidecar, cropped, raw.name, **frame)
        render.render(raw, sidecar, jpg, edge=460)
        item, version = self.record(raw)
        full, outline = framing.reference_images(self.job, item, version)
        # Independent expected frame: the mask covers the same native region as
        # [0.5, 0.5] with radii [0.1, 0.15] when the margins are restored.
        expected = self.root / 'expected.xmp'
        xmp.write_xmp(expected, {**color, 'LocalMasks': [{**radial, 'center': [.50, .50], 'radius': [.10, .15]}]},
                      raw.name, **frame)
        render.render(raw, expected, self.root / 'expected.jpg', edge=1200)
        self.assertEqual(digest(full), digest(self.root / 'expected.jpg'))
        self.assertNotEqual(digest(full), digest(outline))
        with Image.open(full) as uncropped, Image.open(outline) as context, Image.open(jpg) as approved:
            width, height = context.size
            # Compare the projected interior directly with the real JPEG at its
            # own resolution. A neutral crop or full-frame vignette would differ.
            expected_size = (round(width * .625), round(height * .625))
            expected_inside = np.asarray(approved.resize(expected_size, Image.Resampling.BICUBIC), dtype=float)
            result = np.asarray(context, dtype=float)
            inside_left, inside_top = round(width * .25), round(height * .125)
            inside_slice = result[inside_top:inside_top + expected_size[1], inside_left:inside_left + expected_size[0]]
            delta = np.abs(inside_slice[6:-6, 6:-6] - expected_inside[6:-6, 6:-6])
            self.assertLess(delta.mean(), 3)
            top_rows = slice(0, height // 12)
            outside_reference = np.asarray(uncropped, dtype=float)[top_rows] * .68
            self.assertLess(np.abs(result[top_rows] - outside_reference).mean(), 1.6)
        np.testing.assert_allclose(read_json(full.parent / 'references.json')['crop_corners'],
                                   [[.25, .125], [.875, .125], [.875, .75], [.25, .75]], atol=1e-9)
        self.assertEqual(digest(raw), item['raw_sha256'])
        self.assertEqual(digest(sidecar), version['xmp_sha256'])
        self.assertEqual(digest(jpg), version['image_sha256'])


if __name__ == '__main__':
    unittest.main()
