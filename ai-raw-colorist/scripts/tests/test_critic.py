"""Check the critic's score arithmetic and lossless, anonymous photo handoff."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import critic


def scorecard():
    return {
        'title': '雾中岸线',
        'introduction': '雾中的树影隔水相望，岸线逐渐隐入灰色的远处。',
        'one_line': '水面给树影留下一次停顿。',
        'score': 83,
        'additions': [{'reason': '两片树影的间隙给河道留出空间', 'points': 3}],
        'deductions': [{'reason': '岸边亮斑切断树影连续性', 'points': -12},
                       {'reason': '前景反光压过了远处主树', 'points': -8}],
        'strengths': '雾气叠出清楚的远近层次。', 'weaknesses': '反光分散了注意力。',
        'style': '低反差符合雾景，树冠边缘的柔化服务于氛围。',
        'post_processing': '压低前景高光，保留近岸和远岸之间的灰阶差距。',
        'shooting': '位置稍向左移动，让明亮的岸边退出构图。',
    }


class CriticTests(unittest.TestCase):
    def test_report_keeps_signed_evidence_and_all_review_sections(self):
        report = scorecard()
        actual = critic.validate_report(report)
        self.assertEqual(actual, report)
        self.assertEqual(critic.validate_report(dict(report, calculation='100 + 3 - 20 = 83')), report)
        self.assertIsNot(actual['additions'], report['additions'])
        markdown = critic.to_markdown(actual)
        self.assertIn('100 + 3 + (-20) = 83', markdown)
        for key in critic.TEXT_FIELDS:
            self.assertIn(report[key], markdown)
        for entry in report['additions'] + report['deductions']:
            self.assertIn(f"{entry['reason']}（{entry['points']:+d} 分）", markdown)
        self.assertLess(markdown.index('## 照片名称'), markdown.index('## 照片简介'))
        self.assertLess(markdown.index('## 照片简介'), markdown.index('83/100'))
        perfect = dict(report, score=100, additions=[], deductions=[])
        self.assertEqual(critic.validate_report(perfect)['score'], 100)
        minimum = dict(report, score=0, additions=[], deductions=[{'reason': '主体彻底消失', 'points': -100}])
        self.assertEqual(critic.validate_report(minimum)['score'], 0)

    def test_invalid_scores_and_missing_visual_analysis_do_not_become_reviews(self):
        variants = [
            {'score': 84}, {'score': 101}, {'score': -1}, {'score': '83'}, {'score': 83.5},
            {'score': True}, {'additions': [{'reason': '位置', 'points': -3}]},
            {'deductions': [{'reason': '反光', 'points': 17}]},
            {'deductions': [{'reason': '反光', 'points': 0}]}, {'style': '  '},
            {'additions': [{'reason': '  ', 'points': 3}]},
            {'deductions': [{'reason': '反光', 'points': True}]}, {'deductions': '扣分'},
        ]
        for change in variants:
            with self.subTest(change=change), self.assertRaises(ValueError):
                critic.to_markdown(dict(scorecard(), **change))
        incomplete = deepcopy(scorecard())
        del incomplete['shooting']
        with self.assertRaises(ValueError):
            critic.validate_report(incomplete)

    def test_anonymous_jpeg_strips_identifiers_without_changing_display_or_pixels(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'private-name.jpg'
            target = root / 'blind' / 'photo.jpg'
            image = Image.new('RGB', (64, 45))
            image.putdata([((i * 3) % 256, (i * 13) % 256, (i * 7) % 256)
                           for i in range(image.width * image.height)])
            profile = (critic.ROOT / 'assets/sRGB.icc').read_bytes()
            attributes = Image.Exif()
            attributes[315] = 'PRIVATE-REVIEWER-ID'
            attributes[274] = 8
            for progressive in (False, True):
                with self.subTest(progressive=progressive):
                    image.save(source, quality=94, icc_profile=profile, progressive=progressive,
                               comment=b'PRIVATE-ROUND', exif=attributes,
                               xmp=b'<xmp>PRIVATE-PARAMETERS</xmp>')
                    with source.open('ab') as stream:
                        stream.write(b'PRIVATE-TRAILER')
                    self.assertEqual(critic.make_blind_image(source, target), target)
                    self.assertNotIn(b'PRIVATE', target.read_bytes())
                    with Image.open(source) as original, Image.open(target) as anonymous:
                        self.assertEqual(anonymous.size, original.size)
                        self.assertIsNone(ImageChops.difference(original, anonymous).getbbox())
                        self.assertEqual(anonymous.info['icc_profile'], profile)
                        self.assertEqual(dict(anonymous.getexif()), {274: 8})
            image.save(source, quality=94, subsampling=0, icc_profile=profile)
            critic.make_blind_image(source, target)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            source.write_bytes(source.read_bytes()[:-2])
            with self.assertRaises(ValueError):
                critic.make_blind_image(source, target)


if __name__ == '__main__':
    unittest.main()
