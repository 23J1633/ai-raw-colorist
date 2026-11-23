"""Protect the independent noise controls, sharp boundaries and old sidecars."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import render, xmp


class NoiseReductionTests(unittest.TestCase):
    def test_optical_vignette_is_centered_on_the_sensor_before_cropping(self):
        frame = np.full((61, 101, 3), .15, dtype=np.float32)
        self.assertIs(render.correct_lens_vignette(frame, 0, 50), frame)
        wide = render.correct_lens_vignette(frame, 50, 20)
        narrow = render.correct_lens_vignette(frame, 50, 80)
        self.assertEqual(wide[30, 50, 0], frame[30, 50, 0])
        self.assertGreater(wide[0, 0, 0], wide[0, 50, 0])
        self.assertGreater(wide[0, 50, 0], narrow[0, 50, 0])
        np.testing.assert_allclose(wide, wide[::-1, ::-1])
        with tempfile.TemporaryDirectory() as temp:
            sidecar = Path(temp) / 'lens.xmp'
            xmp.write_xmp(sidecar, {'VignetteAmount': 50, 'VignetteMidpoint': 20, 'CropRight': .7}, native_size=(101, 61))
            restored = xmp.read_xmp(sidecar)
            self.assertEqual((restored['VignetteAmount'], restored['VignetteMidpoint'], restored['PostCropVignetteAmount']), (50, 20, 0))
            with patch.object(render, 'decode', return_value=(frame, {})), patch.object(render, 'save_rgb') as save:
                render.render('camera.nef', sidecar, Path(temp) / 'preview.jpg', edge=0)
            expected = render.grade(render.apply_geometry(wide, restored), restored)
            np.testing.assert_array_equal(save.call_args.args[1], expected)

    def test_standard_integer_tags_roundtrip_and_old_sidecars_keep_neutral_pixels(self):
        settings = {'LuminanceSmoothing': 37, 'ColorNoiseReduction': 68}
        image = np.random.default_rng(4).uniform(.01, .45, (11, 17, 3)).astype(np.float32)
        with tempfile.TemporaryDirectory(prefix='colorist-denoise-') as tmp:
            sidecar = Path(tmp) / 'sample.xmp'
            xmp.write_xmp(sidecar, settings)
            restored = xmp.read_xmp(sidecar)
            tree = ET.parse(sidecar)
            attrs = tree.find(f'.//{{{xmp.RDF}}}Description').attrib
            for key, value in settings.items():
                self.assertEqual(attrs.pop(f'{{{xmp.CRS}}}{key}'), str(value))
                self.assertEqual(restored[key], value)
                for invalid in (-1, 101, 2.5):
                    with self.assertRaises(ValueError):
                        xmp.validate({key: invalid})
            tree.write(sidecar, encoding='utf-8')
            old = xmp.read_xmp(sidecar)
        self.assertIs(render.reduce_noise(image, 0, 0), image)
        self.assertEqual((old['LuminanceSmoothing'], old['ColorNoiseReduction']), (0, 0))
        np.testing.assert_array_equal(render.grade(image, old), render.grade(image, xmp.defaults()))
        self.assertGreater(np.abs(render.grade(image, restored) - render.grade(image, old)).mean(), .001)

    def test_luminance_noise_decreases_with_strength_and_protects_light_edges(self):
        rng = np.random.default_rng(8)
        gray = np.full((211, 100), .25, dtype=np.float32)
        gray[:, 50:] = .75
        gray += rng.normal(0, .043, gray.shape).astype(np.float32)
        image = np.repeat(gray[:, :, None], 3, axis=2)
        mild = render.reduce_noise(image, 40, 0)
        strong = render.reduce_noise(image, 100, 0)
        sample = np.s_[:, 5:45, 0]
        self.assertLess(strong[sample].std(), mild[sample].std())
        self.assertLess(mild[sample].std(), image[sample].std())
        self.assertLess(strong[sample].std(), image[sample].std() * .55)
        self.assertGreater((strong[:, 50, 0] - strong[:, 49, 0]).mean(), .47)
        np.testing.assert_allclose(strong[:, :, 2] - strong[:, :, 0], 0, atol=1e-6)
        np.testing.assert_allclose(render.reduce_noise(image, 0, 100), image, atol=1e-6)
        # A horizontal strip boundary must not introduce a seam.
        np.testing.assert_allclose(strong[191:194], render.reduce_noise(image[184:202], 100, 0)[7:10],
                                   atol=1e-6)

    def test_chroma_reduction_retains_luma_and_equal_brightness_color_edges(self):
        rng = np.random.default_rng(11)
        red = np.full((80, 100), -.19, dtype=np.float32)
        red[:, 50:] = .19
        blue = -red.copy()
        red += rng.normal(0, .035, red.shape).astype(np.float32)
        blue += rng.normal(0, .035, blue.shape).astype(np.float32)
        image = .5 + np.stack((red, -(.2126 * red + .0722 * blue) / .7152, blue), axis=-1)
        smooth = render.reduce_noise(image, 0, 100)
        np.testing.assert_allclose(render.luma(smooth), render.luma(image), atol=2e-6)
        self.assertLess(smooth[:, 4:44, 0].std(), image[:, 4:44, 0].std() * .55)
        self.assertGreater((smooth[:, 50, 0] - smooth[:, 49, 0]).mean(), .33)
        np.testing.assert_allclose(render.reduce_noise(image, 100, 0), image, atol=1e-6)


if __name__ == '__main__':
    unittest.main()
