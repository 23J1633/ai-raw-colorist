"""Check sensor/display coordinates, visible geometry and a real RAW reset."""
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
from colorist_core import geometry, render, xmp
from colorist_core.common import digest


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='colorist-geometry-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sidecar = self.root / 'sample.xmp'

    def attributes(self):
        return ET.parse(self.sidecar).find(f'.//{{{xmp.RDF}}}Description').attrib

    def test_asymmetric_upright_crop_uses_sensor_coordinates_for_each_portrait_rotation(self):
        params = dict(CropLeft=0.1, CropTop=0.2, CropRight=0.7, CropBottom=0.9)
        for orientation, expected in [(1, [.1, .2, .7, .9]),
                                      (6, [.2, .3, .9, .9]),
                                      (8, [.1, .1, .8, .7])]:
            with self.subTest(orientation=orientation):
                xmp.write_xmp(self.sidecar, params, orientation=orientation, native_size=(400, 300))
                attrs = self.attributes()
                self.assertEqual(attrs[f'{{{xmp.TIFF}}}Orientation'], str(orientation))
                self.assertEqual(attrs[f'{{{xmp.CRS}}}HasCrop'], 'True')
                actual = [float(attrs[f'{{{xmp.CRS}}}{key}']) for key in geometry.CROP_EDGES]
                np.testing.assert_allclose(actual, expected, atol=1e-10)
                restored = xmp.read_xmp(self.sidecar)
                self.assertEqual(params, {key: restored[key] for key in params})

    def test_rotated_diagonal_is_physical_and_roundtrips_with_flips_and_warp(self):
        params = dict(CropLeft=.12, CropTop=.17, CropRight=.89, CropBottom=.74, CropAngle=8.5,
                      PerspectiveHorizontal=-13, PerspectiveVertical=7)
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                xmp.write_xmp(self.sidecar, params, orientation=orientation, native_size=(428, 304))
                attrs = self.attributes()
                expected_sign = -1 if orientation in (2, 4, 5, 7) else 1
                self.assertEqual(float(attrs[f'{{{xmp.CRS}}}CropAngle']), expected_sign * 8.5)
                restored = xmp.read_xmp(self.sidecar)
                for key, value in params.items():
                    self.assertAlmostEqual(restored[key], value, places=8)
        # The two extreme corners of a square levelled 45 degrees lie at the
        # middle of the top and bottom edges of the original square.
        xmp.write_xmp(self.sidecar, {'CropAngle': 45}, native_size=(300, 300))
        attrs = self.attributes()
        diagonal = [float(attrs[f'{{{xmp.CRS}}}{key}']) for key in geometry.CROP_EDGES]
        np.testing.assert_allclose(diagonal, [.5, 0, .5, 1], atol=1e-9)

    def test_inactive_and_legacy_geometry_do_not_change_color_or_pixels(self):
        image = np.random.default_rng(2).random((80, 100, 3), dtype=np.float32)
        self.assertIs(geometry.apply_geometry(image, xmp.defaults()), image)
        params = {'Contrast': 14, 'CropLeft': .1, 'CropTop': .25, 'CropRight': .8, 'CropBottom': .75}
        cropped = geometry.apply_geometry(image, xmp.validate(params))
        np.testing.assert_array_equal(cropped, image[20:60, 10:80])
        xmp.write_xmp(self.sidecar, params, include_geometry=False)
        attrs = self.attributes()
        self.assertFalse(any(f'{{{xmp.CRS}}}{key}' in attrs
                             for key in ('HasCrop', *geometry.GEOMETRY_KEYS, 'CropConstrainToWarp')))
        restored = xmp.read_xmp(self.sidecar)
        self.assertFalse(geometry.geometry_active(restored))
        self.assertEqual(restored['Contrast2012'], 14)
        tree = ET.parse(self.sidecar)
        description = tree.find(f'.//{{{xmp.RDF}}}Description')
        description.set(f'{{{xmp.CRS}}}HasCrop', 'False')
        description.set(f'{{{xmp.CRS}}}CropTop', '.5')
        tree.write(self.sidecar, encoding='utf-8')
        self.assertFalse(geometry.geometry_active(xmp.read_xmp(self.sidecar)))

    def test_geom_validation_rejects_inverted_and_impossible_frames(self):
        for params in ({'CropRight': 0}, {'CropLeft': .8, 'CropRight': .5}, {'CropTop': 1},
                       {'CropAngle': -46}, {'PerspectiveVertical': 1.5}, {'PerspectiveHorizontal': 105}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                xmp.validate(params)
        with self.assertRaises(ValueError):
            xmp.write_xmp(self.sidecar, {'CropAngle': 10})
        with self.assertRaises(ValueError):
            xmp.write_xmp(self.sidecar, {'CropLeft': .2}, orientation=0)

    def test_positive_angle_levels_image_counter_clockwise(self):
        image = np.zeros((100, 140, 3), dtype=np.float32)
        image[47:54, 37:44, 0] = 1
        image[47:54, 97:104, 1] = 1
        result = geometry.apply_geometry(image, xmp.validate({'CropAngle': 12}))
        left_y, left_x = np.argwhere(result[:, :, 0] > .5).mean(axis=0)
        right_y, right_x = np.argwhere(result[:, :, 1] > .5).mean(axis=0)
        self.assertGreater(right_x, left_x)
        self.assertLess(right_y, left_y - 10)

    def test_vertical_and_horizontal_perspective_have_visible_direction(self):
        image = np.zeros((124, 150, 3), dtype=np.float32)
        image[36:43, 49:56, :2] = 1
        image[36:43, 94:101, :2] = 1
        image[81:88, 49:56, :2] = 1
        image[81:88, 94:101, :2] = 1
        for key in ('PerspectiveVertical', 'PerspectiveHorizontal'):
            with self.subTest(key=key):
                result = geometry.apply_geometry(image, xmp.validate({key: -60}))
                mask = result[:, :, 0] > .5
                # Compare left/right heights by transposing the measurement.
                if key == 'PerspectiveHorizontal':
                    mask = mask.T
                upper, lower = np.array_split(mask, 2)
                upper_span = np.ptp(np.where(upper)[1])
                lower_span = np.ptp(np.where(lower)[1])
                self.assertGreater(upper_span, lower_span + 3)

    def test_extreme_warps_sample_inside_frame(self):
        image = np.full((80, 122, 3), .3, dtype=np.float32)
        for angle in (-45, 15, 45):
            for vertical in (-100, 100):
                for horizontal in (-100, 100):
                    params = dict(CropAngle=angle, PerspectiveVertical=vertical, PerspectiveHorizontal=horizontal)
                    with self.subTest(params=params):
                        result = geometry.apply_geometry(image, xmp.validate(params))
                        np.testing.assert_allclose(result, .3, atol=1e-5)

    @unittest.skipUnless(os.getenv('COLORIST_TEST_RAW'), 'Set COLORIST_TEST_RAW to a sample RAW.')
    def test_actual_raw_crop_reopen_and_reset_preserve_original(self):
        source = Path(os.environ['COLORIST_TEST_RAW']).resolve()
        raw = self.root / source.name
        shutil.copyfile(source, raw)
        before = digest(raw)
        frame = render.sidecar_geometry({'raw': raw})
        params = dict(CropLeft=.13, CropTop=.21, CropRight=.84, CropBottom=.69, CropAngle=2,
                      PerspectiveVertical=-8, PerspectiveHorizontal=3)
        xmp.write_xmp(self.sidecar, {'Exposure': -.25}, raw.name, **frame)
        baseline = render.render(raw, self.sidecar, self.root / 'baseline.jpg', edge=320, cached=True)
        xmp.write_xmp(self.sidecar, dict(CropLeft=.1, CropTop=.2, CropRight=.7, CropBottom=.8,
                                         Exposure2012=-.25), raw.name, **frame)
        render.render(raw, self.sidecar, self.root / 'off-center.jpg', edge=320, cached=True)
        with Image.open(self.root / 'baseline.jpg') as full, Image.open(self.root / 'off-center.jpg') as part:
            bounds = tuple(round(fraction * size) for fraction, size in zip((.1, .2, .7, .8), full.size * 2))
            expected = np.asarray(full.crop(bounds).resize((48, 48), Image.Resampling.BOX), dtype=float)
            actual = np.asarray(part.resize((48, 48), Image.Resampling.BOX), dtype=float)
            self.assertLess(np.abs(expected - actual).mean(), 5)
        xmp.write_xmp(self.sidecar, {'Exposure': -.25, **params}, raw.name, **frame)
        result = render.render(raw, self.sidecar, self.root / 'crop.jpg', edge=320, cached=True)
        self.assertEqual(result['orientation'], frame['orientation'])
        self.assertEqual(max(result['width'], result['height']), 320)
        expected_ratio = baseline['width'] / baseline['height'] * (.84 - .13) / (.69 - .21)
        self.assertAlmostEqual(result['width'] / result['height'], expected_ratio, delta=.015)
        with Image.open(self.root / 'crop.jpg') as jpg:
            self.assertEqual(jpg.size, (result['width'], result['height']))
        self.assertNotEqual(digest(self.root / 'baseline.jpg'), digest(self.root / 'crop.jpg'))
        restored = xmp.read_xmp(self.sidecar)
        restored.update(geometry.GEOMETRY_DEFAULTS)
        self.assertEqual(restored['Exposure2012'], -.25)
        xmp.write_xmp(self.sidecar, restored, raw.name, **frame)
        render.render(raw, self.sidecar, self.root / 'reset.jpg', edge=320, cached=True)
        self.assertEqual(digest(self.root / 'reset.jpg'), digest(self.root / 'baseline.jpg'))
        self.assertEqual(digest(raw), before)


if __name__ == '__main__':
    unittest.main()
