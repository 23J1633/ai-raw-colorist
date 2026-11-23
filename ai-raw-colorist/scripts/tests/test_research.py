"""Provenance checks for independently researched style recipes."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import research, xmp


def evidence(settings=None):
    settings = {'Contrast': 25, 'Grain Amount': 35} if settings is None else settings
    return {
        'schema_version': 1, 'style': '测试风格',
        'sources': [
            {'id': 'first', 'author': 'Author A', 'title': 'Fixture A', 'locator': 'Table 1',
             'url': 'https://a.example/recipe', 'software': 'Lightroom Classic',
             'format': 'adobe-sliders', 'settings': settings},
            {'id': 'second', 'author': 'Author B', 'title': 'Fixture B', 'locator': 'Table 2',
             'url': 'https://b.example/recipe', 'software': 'Camera', 'format': 'other',
             'settings': {'Shadow Tone': 2}},
        ],
        'selected': {'source_id': 'first', 'reason': 'Fixture', 'fields': list(settings)},
    }


class ResearchTests(unittest.TestCase):
    def test_exact_first_version_uses_one_source_and_explicit_omissions(self):
        report = evidence({'Contrast': 25, 'Green Luminance': 12, 'Grain Roughness': 65})
        report['selected'].update(fields=['Contrast', 'Green Luminance'],
                                  omitted={'Grain Roughness': '该控制没有对应的渲染字段。'})
        params = research.initial_parameters(report)
        self.assertEqual(params, {'Contrast2012': 25, 'LuminanceAdjustmentGreen': 12})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'first.xmp'
            xmp.write_xmp(path, params)
            self.assertEqual(xmp.read_xmp(path), xmp.validate(params))

    def test_no_invented_amounts_or_silent_omissions(self):
        for settings in [{'Contrast': '15–25'}, {'Exposure': 12}, {'Grain Size': 30},
                         {'Color Grading Shadows Hue': 150}, {'B&W mix red': 30},
                         {'CropLeft': 0.2}, {'PerspectiveVertical': -20},
                         {'GrainAmount': True}, {'Clarity': float('nan')},
                         {'Contrast': 3, 'Contrast2012': 9},
                         {'ToneCurvePV2012': [[0, 0], [True, 20], [255, 255]]}]:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                research.initial_parameters(evidence(settings))
        report = evidence()
        report['selected']['fields'] = ['Contrast']
        with self.assertRaises(ValueError):
            research.initial_parameters(report)
        report['selected']['fields'] = ['Contrast', 'Grain Amount', 'Saturation']
        with self.assertRaises(ValueError):
            research.initial_parameters(report)
        report['selected']['parameters'] = {'Saturation': 50}
        with self.assertRaises(ValueError):
            research.validate_research(report)

    def test_sources_must_be_distinct_and_traceable(self):
        for field, value in [('author', '  AUTHOR a '), ('url', 'http://www.a.example/recipe/?utm_source=x#copy'),
                             ('url', 'file:///copied-preset.xmp'), ('locator', ' ')]:
            report = evidence()
            report['sources'][1][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                research.validate_research(report)
        report = evidence()
        report['sources'][0]['format'] = 'other'
        with self.assertRaises(ValueError):
            research.initial_parameters(report)

    def test_legacy_and_non_adobe_scales_do_not_use_modern_slider_aliases(self):
        for software in ('Lightroom 3.4', 'Adobe Camera Raw 6.7', 'Lightroom PV2010', 'Macro Camera'):
            report = evidence()
            report['sources'][0]['software'] = software
            with self.subTest(software=software), self.assertRaises(ValueError):
                research.initial_parameters(report)
        report = evidence({'Contrast': 25})
        report['sources'][0]['format'] = 'adobe-xmp'
        with self.assertRaises(ValueError):
            research.initial_parameters(report)
        report = evidence({'crs:Contrast2012': 25, 'crs:ToneCurvePV2012': [[0, 5], [255, 248]]})
        report['sources'][0]['format'] = 'adobe-xmp'
        self.assertEqual(research.initial_parameters(report),
                         {'Contrast2012': 25, 'ToneCurvePV2012': [[0, 5], [255, 248]]})

    def test_white_balance_values_must_survive_a_full_render(self):
        for settings in [{'Tint': 10}, {'WhiteBalance': 'As Shot', 'Temperature': 4500}]:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                research.initial_parameters(evidence(settings))
        params = research.initial_parameters(evidence({'Temperature': 4500, 'Tint': -3}))
        self.assertEqual(params, {'WhiteBalance': 'Custom', 'Temperature': 4500, 'Tint': -3})

    def test_import_preserves_evidence_and_rejects_duplicate_json_keys(self):
        report = evidence()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'research.json'
            path.write_text(json.dumps(report, ensure_ascii=False), encoding='utf-8-sig')
            self.assertEqual(research.load_research(path), report)
            path.write_text('{"style":"first","style":"second"}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '重复'):
                research.load_research(path)

    def test_fresh_agent_can_read_schema_and_validate_the_included_example(self):
        prompt = research.research_prompt('自然绿植')
        self.assertIn('自然绿植', prompt)
        self.assertIn('实际联网', prompt)
        self.assertIn('ToneCurvePV2012', prompt)
        example = prompt.split('```json\n', 1)[1].split('\n```', 1)[0]
        self.assertEqual(research.initial_parameters(json.loads(example)),
                         {'LuminanceAdjustmentYellow': 25, 'LuminanceAdjustmentGreen': 25})


if __name__ == '__main__':
    unittest.main()
