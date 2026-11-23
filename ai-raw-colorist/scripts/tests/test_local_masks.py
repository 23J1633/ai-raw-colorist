"""Adobe radial corner encoding, XMP scoping and local pixel effects."""
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import local_masks, render, xmp
from colorist_core.common import digest


class LocalMaskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='colorist-masks-')
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.sidecar = self.folder / 'candidate.xmp'
        self.mask = dict(name='主体 & 门边', center=[.33, .62], radius=[.15, .10],
                         feather=70, exposure=1.2, highlights=-18, saturation=-35)

    def test_native_structure_units_sync_ids_and_sensor_corner_diagonal(self):
        c, r = local_masks.CRS, local_masks.RDF
        params = {'LocalMasks': [{**self.mask, 'angle': 20}, self.mask]}
        xmp.write_xmp(self.sidecar, params, 'subject.NEF', native_size=(400, 300))
        tree = ET.parse(self.sidecar)
        entries = tree.findall(f'.//{local_masks.GROUP}/{r}Seq/{r}li/{r}Description')
        shape = entries[0].find(f'{c}CorrectionMasks/{r}Seq/{r}li')
        self.assertEqual(len(entries), 2)
        self.assertNotEqual(entries[0].get(c + 'CorrectionSyncID'), entries[1].get(c + 'CorrectionSyncID'))
        self.assertEqual(entries[0].get(c + 'CorrectionName'), self.mask['name'])
        self.assertEqual(shape.get(c + 'What'), 'Mask/CircularGradient')
        self.assertEqual((shape.get(c + 'Flipped'), shape.get(c + 'MaskInverted')), ('true', 'false'))
        for key, expected in [('LocalExposure2012', .30), ('LocalHighlights2012', -.18), ('LocalSaturation', -.35)]:
            self.assertAlmostEqual(float(entries[0].get(c + key)), expected)
        rad = math.radians(20)
        dx = 60 * math.cos(rad) - 30 * math.sin(rad)
        dy = 60 * math.sin(rad) + 30 * math.cos(rad)
        expected = [.33 - dx / 400, .62 - dy / 300, .33 + dx / 400, .62 + dy / 300]
        actual = [float(shape.get(c + k)) for k in ('Left', 'Top', 'Right', 'Bottom')]
        np.testing.assert_allclose(actual, expected, atol=1e-11)
        self.assertEqual(xmp.read_xmp(self.sidecar)['LocalMasks'], xmp.validate(params)['LocalMasks'])
        entries[0].set(c + 'LocalTexture', '.8')
        tree.write(self.sidecar)
        with self.assertRaisesRegex(ValueError, 'LocalTexture'):
            xmp.read_xmp(self.sidecar)

    def test_sensor_orientation_reframe_and_rotated_projective_roundtrip(self):
        params = xmp.validate({'LocalMasks': [self.mask]})
        c = local_masks.CRS
        frame = dict(orientation=6, native_size=(400, 300))
        xmp.write_xmp(self.sidecar, params, **frame)
        attrs = next(n.attrib for n in ET.parse(self.sidecar).iter() if n.get(c + 'What') == 'Mask/CircularGradient')
        coords = [float(attrs[c + k]) for k in ('Left', 'Top', 'Right', 'Bottom')]
        np.testing.assert_allclose(coords, [.52, .52, .72, .82], atol=1e-10)
        changed = xmp.validate({**params, 'CropLeft': .18, 'CropTop': .05, 'CropRight': .94,
                                'CropAngle': 6.0, 'PerspectiveVertical': -14, 'PerspectiveHorizontal': 9})
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                frame['orientation'] = orientation
                xmp.write_xmp(self.sidecar, changed, **frame)
                self.assertEqual(xmp.read_xmp(self.sidecar)['LocalMasks'], params['LocalMasks'])
                adjusted = local_masks.reframe_masks(params['LocalMasks'], params, changed, **frame)
                back = local_masks.reframe_masks(adjusted, changed, params, **frame)[0]
                np.testing.assert_allclose(back['center'], self.mask['center'], atol=2e-8)
                np.testing.assert_allclose(back['radius'], self.mask['radius'], atol=2e-8)

    def test_negative_local_clarity_spreads_highlights_only_inside_the_mask(self):
        image = np.full((140, 220, 3), .08, dtype=np.float32)
        image[42:98, 84:132] = [.95, .77, .82]
        params = xmp.validate({'LocalMasks': [dict(name='受光花瓣', center=[.5,.5], radius=[.36,.44],
                                                feather=30, clarity=-70)]})
        frame = dict(orientation=1, native_size=(220, 140))
        xmp.write_xmp(self.sidecar, params, **frame)
        self.assertIn('LocalClarity2012="-0.7"', self.sidecar.read_text(encoding='utf-8'))
        result = local_masks.apply_masks(image, xmp.read_xmp(self.sidecar), **frame)
        self.assertGreater(result[70, 83].mean(), image[70, 83].mean() + .04)
        self.assertLess(result[70, 86].mean(), image[70, 86].mean())
        np.testing.assert_array_equal(result[:8,:8], image[:8,:8])
        np.testing.assert_allclose(result[70,110], image[70,110], atol=1e-5)

    def test_affects_only_selected_area_feather_and_native_color_channels(self):
        image = np.full((161, 201, 3), [.45, .2, .10], dtype=np.float32)
        before = xmp.defaults()
        self.assertIs(local_masks.apply_masks(image, before, 1, (201, 161)), image)
        settings = xmp.validate({'LocalMasks': [dict(center=[.5, .5], radius=[.2, .25], feather=0,
                                                     exposure=1, saturation=-100)]})
        hard = local_masks.apply_masks(image, settings, 1, (201, 161))
        np.testing.assert_allclose(hard[80, 100], 2 * render.luma(image[80, 100]), atol=2e-7)
        np.testing.assert_array_equal(hard[:10], image[:10])
        settings['LocalMasks'][0].update(feather=75, exposure=0, saturation=0, highlights=-90)
        soft = local_masks.apply_masks(image, settings, 1, (201, 161))
        self.assertLess(soft[80, 100, 0], soft[80, 133, 0])
        self.assertLess(soft[80, 133, 0], soft[80, 145, 0])
        np.testing.assert_array_equal(soft[:10], image[:10])
        xmp.write_xmp(self.sidecar, settings, include_geometry=False)
        self.assertIsNone(ET.parse(self.sidecar).find('.//' + local_masks.GROUP))
        self.assertEqual(xmp.read_xmp(self.sidecar)['LocalMasks'], [])

    @unittest.skipUnless(os.getenv('COLORIST_TEST_RAW'), 'Set COLORIST_TEST_RAW to a sample RAW.')
    def test_real_raw_cropped_preview_targets_right_region_and_removal_restores_bytes(self):
        supplied = Path(os.environ['COLORIST_TEST_RAW']).resolve()
        raw = self.folder / supplied.name
        shutil.copyfile(supplied, raw)
        before = digest(raw)
        frame = render.sidecar_geometry({'raw': raw})
        strokes = [dict(center=[.7, .4], radius=[.18, .13], exposure=.9, feather=65)]
        params = dict(CropLeft=.10, CropRight=.93, CropTop=.1, CropBottom=.89, CropAngle=2, PerspectiveVertical=-5)
        images = []
        for i, masks in enumerate(([], strokes, [])):
            dest = self.folder / f'preview-{i}.jpg'
            xmp.write_xmp(self.sidecar, {**params, 'LocalMasks': masks}, raw.name, **frame)
            render.render(raw, self.sidecar, dest, edge=600, cached=True)
            with Image.open(dest) as jpg:
                images.append(np.asarray(jpg, dtype=np.float32))
        h, w = images[0].shape[:2]
        dx = np.abs(images[1] - images[0]).mean(axis=2)
        self.assertGreater(dx[int(h*.35):int(h*.45), int(w*.63):int(w*.77)].mean(), 2)
        self.assertEqual(dx[:int(h*.10), :int(w*.25)].max(), 0)
        self.assertEqual(digest(self.folder / 'preview-0.jpg'), digest(self.folder / 'preview-2.jpg'))
        self.assertEqual(digest(raw), before)


if __name__ == '__main__':
    unittest.main()
