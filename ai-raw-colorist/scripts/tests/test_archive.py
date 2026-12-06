import base64
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import jobs
from colorist_core.common import digest
from colorist_core.entries import MARK, resolve_job
from colorist_core.retention import finish, track_scratch
from test_colorist import scorecard


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.photos = self.base / 'photos'
        self.photos.mkdir()
        self.jpg = self.photos / 'a.jpg'
        Image.new('RGB', (80, 60), (42, 75, 130)).save(self.jpg)

    def grade(self, folder, ident):
        jobs.render_version(folder, ident, {'Exposure': 0.6})
        jobs.assess(folder, ident, lambda _: scorecard(91), 'independent-test')

    def test_default_archive_preserves_workbench_and_all_edit_data(self):
        png = self.photos / 'alpha.png'
        Image.new('RGBA', (45, 25), (45, 100, 120, 60)).save(png)
        originals = {path.name: digest(path) for path in (self.jpg, png)}
        folder, job = jobs.prepare([self.photos])
        self.assertEqual(folder.parent, self.photos / '调色工作台')
        for item in job['items']:
            self.grade(folder, item['id'])
        first = finish(folder, identifiers=[job['items'][0]['id']])
        result = finish(folder)
        self.assertEqual(first['workbench']['shortcuts'], result['workbench']['shortcuts'])
        self.assertEqual(result['workbench']['folder'], str(folder))
        link, = map(Path, result['workbench']['shortcuts'])
        self.assertTrue(link.is_file())
        archived = jobs.load_job(folder)
        self.assertEqual(archived['status'], 'completed')
        for item in archived['items']:
            current = item['versions'][item['current']]
            self.assertEqual(current['review']['score'], 91)
            for relative in (item['original'], current['image'], current['xmp'], current['review']['markdown']):
                self.assertTrue((folder / relative).is_file())
            self.assertEqual(digest(folder / item['source_backup']), originals[item['name']])
        with Image.open(png) as im:
            self.assertEqual(im.getpixel((0, 0))[3], 60)
        first_photo = archived['items'][0]
        photo_path = Path(first_photo['raw'])
        delivered_hash = digest(photo_path)
        edit = jobs.render_version(folder, first_photo['id'], {'Exposure': 0.25}, explicit_edit=True)
        self.assertEqual(edit['index'], 1)
        self.assertEqual(digest(photo_path), delivered_hash)

    def test_finalize_cleans_only_registered_unchanged_scratch(self):
        folder, job = jobs.prepare([self.jpg], self.base / 'job', keep_work=False)
        photo, = job['items']
        self.grade(folder, photo['id'])
        scratch = folder / 'scratch'
        scratch.mkdir()
        transient = scratch / 'script.py'
        transient.write_text('pass')
        changed = scratch / 'edited.py'
        changed.write_text('pass')
        track_scratch(folder, [transient.name, changed.name])
        changed.write_text('edited')
        unrelated = scratch / 'note.txt'
        unrelated.write_text('keep')
        finish(folder)
        self.assertFalse(transient.exists())
        self.assertEqual(changed.read_text(), 'edited')
        self.assertTrue(unrelated.is_file())
        self.assertTrue((folder / 'job.json').is_file())
        self.assertTrue((folder / photo['source_backup']).is_file())

    def test_legacy_entry_opens_the_same_editable_workspace_on_repeated_launches(self):
        saved_hash = digest(self.jpg)
        data = {'created': '2026-01-01T00:00:00+00:00', 'port': 21837,
                'key': 'a' * 48, 'files': [{'path': self.jpg.name, 'score': 89}], 'roots': ['.']}
        encoded = base64.b64encode(json.dumps(data).encode('utf-8')).decode('ascii')
        entry = self.photos / 'older.cmd'
        entry.write_text(':: ' + MARK + encoded, encoding='ascii')
        folder = resolve_job(entry)
        self.assertEqual(resolve_job(entry), folder)
        item, = jobs.load_job(folder)['items']
        self.assertEqual(item['archived_score'], 89)
        self.assertIsNone(item['current'])
        edit = jobs.render_version(folder, item['id'], {'Exposure': 0.25})
        self.assertEqual(edit['index'], 0)
        self.assertEqual(digest(self.jpg), saved_hash)

    @unittest.skipUnless(os.getenv('COLORIST_TEST_RAW'), 'Set COLORIST_TEST_RAW for RAW delivery.')
    def test_raw_and_concurrent_sidecar_changes(self):
        raw = self.photos/'real.NEF'
        shutil.copyfile(os.environ['COLORIST_TEST_RAW'],raw)
        original = digest(raw)
        side = raw.with_suffix('.xmp')
        previous = ('<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
                    'xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    '<rdf:RDF><rdf:Description xmp:Rating="5" xmp:Label="Green"><dc:subject><rdf:Bag>'
                    '<rdf:li>trees</rdf:li></rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>')
        side.write_text(previous)
        folder, job = jobs.prepare([raw], self.base/'raw-work', edge=180)
        self.grade(folder,job['items'][0]['id'])
        side.write_text('external')
        with self.assertRaisesRegex(ValueError,'XMP'):
            finish(folder)
        self.assertEqual(side.read_text(),'external')
        self.assertTrue((folder/'job.json').exists())
        side.write_text(previous)
        result = finish(folder)
        self.assertEqual(len(result['workbench']['shortcuts']), 1)
        self.assertEqual(digest(raw),original)
        self.assertTrue((folder / 'job.json').is_file())
        from xml.etree import ElementTree as ET
        packet = ET.parse(side)
        ratings = [n.get('{http://ns.adobe.com/xap/1.0/}Rating') for n in packet.iter()]
        self.assertIn('5', ratings)
        self.assertIn('trees', list(packet.getroot().itertext()))
        self.assertEqual(set(self.photos.iterdir()),{raw,side,self.jpg,Path(result['workbench']['shortcuts'][0])})
