import os
import errno
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import jobs
from colorist_core.common import digest
from colorist_core.entries import read_entry
from colorist_core import final_gallery
from colorist_core.final_gallery import pixels
from colorist_core.retention import finish, track_scratch
from test_colorist import scorecard


class CompactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.photos = self.base/'photos'
        self.photos.mkdir()
        self.jpg = self.photos/'a.jpg'
        Image.new('RGB', (80,60), (42,75,130)).save(self.jpg)

    def grade(self, folder, ident):
        jobs.render_version(folder, ident, {'Exposure':0.6})
        jobs.assess(folder, ident, lambda _: scorecard(91), 'independent-test')

    def test_compact_after_last_delivery_and_open_final_file(self):
        png = self.photos/'alpha.png'
        Image.new('RGBA', (45,25), (45,100,120,60)).save(png)
        folder, job = jobs.prepare([self.photos], self.base/'work')
        for i in job['items']:
            self.grade(folder, i['id'])
        finish(folder, identifiers=[job['items'][0]['id']])
        self.assertTrue((folder/'job.json').exists())
        result = finish(folder)
        link, = map(Path,result['workbench']['shortcuts'])
        self.assertFalse(folder.exists())
        self.assertEqual(set(self.photos.iterdir()), {self.jpg,png,link})
        data = read_entry(link)
        self.assertEqual({r['path'] for r in data['files']}, {str(self.jpg),str(png)})
        for path in [self.jpg,png]:
            body, _ = pixels(str(path),'after',1800,0,0)
            self.assertEqual(body,path.read_bytes())
        with Image.open(png) as im:
            self.assertEqual(im.getpixel((0,0))[3],60)

    def test_cleanup_is_resumable_and_only_removes_owned_files(self):
        folder, job = jobs.prepare([self.jpg],self.base/'job')
        photo, = job['items']
        self.grade(folder, photo['id'])
        scratch = folder/'scratch'
        scratch.mkdir()
        transient = scratch/'script.py'
        transient.write_text('pass')
        track_scratch(folder,[transient.name])
        foreign = [folder/'note.txt',folder/'photos'/photo['id']/'my.jpg',scratch/'source.NEF']
        for f in foreign:
            f.write_bytes(b'user data')
        backup = folder/photo['source_backup']
        original_unlink = Path.unlink
        def denied(path, *args, **kwargs):
            if path == backup:
                raise PermissionError('busy')
            return original_unlink(path,*args,**kwargs)
        with patch.object(Path,'unlink',denied), self.assertRaises(PermissionError):
            finish(folder)
        written = digest(self.jpg)
        result = finish(folder)
        self.assertEqual(digest(self.jpg), written)
        self.assertEqual(len(result['workbench']['shortcuts']),1)
        self.assertFalse(transient.exists())
        self.assertFalse((folder/'job.json').exists())
        self.assertTrue(all(f.read_bytes() == b'user data' for f in foreign))

    def test_reserved_port_range_does_not_prevent_reopening(self):
        folder, job = jobs.prepare([self.jpg],self.base/'port-work')
        self.grade(folder, job['items'][0]['id'])
        entry = finish(folder)['workbench']['shortcuts'][0]
        first = read_entry(entry)['port']
        chosen = []
        class Server:
            def __init__(self, address, handler):
                self.server_port = address[1]
                if abs(self.server_port-first)<100:
                    raise PermissionError(errno.EACCES, 'port range reserved')
                chosen.append(self.server_port)
            def __enter__(self):
                return self
            def __exit__(self,*exc):
                pass
            def serve_forever(self):
                pass
        with patch.object(final_gallery,'ThreadingHTTPServer',Server), patch.object(final_gallery,'running',return_value=False):
            final_gallery.serve(entry)
        self.assertEqual(len(chosen),1)
        self.assertGreater(abs(chosen[0]-first),100)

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
        self.assertEqual(len(read_entry(result['workbench']['shortcuts'][0])['files']),1)
        self.assertEqual(digest(raw),original)
        self.assertFalse(folder.exists())
        from xml.etree import ElementTree as ET
        packet = ET.parse(side)
        ratings = [n.get('{http://ns.adobe.com/xap/1.0/}Rating') for n in packet.iter()]
        self.assertIn('5', ratings)
        self.assertIn('trees', list(packet.getroot().itertext()))
        self.assertEqual(set(self.photos.iterdir()),{raw,side,self.jpg,Path(result['workbench']['shortcuts'][0])})
