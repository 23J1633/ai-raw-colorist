"""Exercise the comparison slider in a real browser with distinguishable pixels."""
from io import BytesIO
from pathlib import Path
import os
import sys
import tempfile
import threading
import time
import unittest

import requests
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import preview, xmp
from colorist_core.common import digest, read_json, write_json

try:
    from playwright.sync_api import Error, sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, 'Install Playwright to run browser coverage.')
class WipeTests(unittest.TestCase):
    def test_slider_uses_visible_picture_edges_and_keeps_boundary_when_swapped(self):
        with tempfile.TemporaryDirectory() as temp, sync_playwright() as browser_api:
            try:
                browser = browser_api.chromium.launch(channel='msedge' if os.name == 'nt' else 'chromium')
            except Error as error:
                self.skipTest(str(error))
            root = Path(temp)
            items = []
            for name, size in [('portrait', (430, 760)), ('landscape', (850, 390))]:
                before = name + '-before.jpg'
                after = name + '-after.jpg'
                Image.new('RGB', size, (208, 23, 38)).save(root/before)
                Image.new('RGB', size, (23, 85, 202)).save(root/after)
                metrics = dict(width=size[0], height=size[1], size=list(size))
                version = dict(index=0, parent=None, image=after, xmp='photo.xmp', image_sha256=digest(root/after),
                               xmp_sha256='fixture', parameters=xmp.defaults(), review=None, metrics=metrics, reason='')
                items.append(dict(id=name, name=name+'.NEF', raw=str(root/(name+'.NEF')), original=before,
                                  metadata=metrics, versions=[version], current=0, status='needs_review'))
            write_json(root/'job.json', dict(items=items, references=[], deliveries=[], status='needs_review',
                                             prompt='', target_score=85, updated_at='1', created_at='1', edge=850))
            snapshot = (root/'job.json').read_bytes()
            state_path = root/'server.json'
            server = threading.Thread(target=preview.serve, args=(root,), kwargs={'read_only':True, 'state_path':state_path}, daemon=True)
            server.start()
            for _ in range(100):
                if state_path.is_file():
                    break
                time.sleep(.05)
            endpoint = read_json(state_path)
            page = browser.new_page(viewport={'width':1600,'height':990})
            posts = []
            page.on('request', lambda request: posts.append(request.url) if request.method=='POST' else None)
            try:
                page.goto(endpoint['url'] + '/#view=library')
                page.wait_for_selector('#library-grid .library-card')
                self.assertEqual(page.locator('#library-grid .library-card').count(), len(items))
                page.evaluate("name => { location.hash = 'photo=' + encodeURIComponent(name) + '&view=wipe'; }", items[0]['name'])
                page.wait_for_selector('#stage.wipe-ready')
                page.locator('button[data-layout="wipe"]').click()
                page.wait_for_selector('#stage.wipe-ready')
                slider = page.locator('#wipe')
                for photo in ('portrait','landscape'):
                    page.locator(f'#filmstrip [data-photo="{photo}"]').click()
                    page.wait_for_selector('#stage.wipe-ready')
                    frame = page.locator('.wipe-rail').bounding_box()
                    img = page.locator('#after').bounding_box()
                    self.assertAlmostEqual(frame['x'], img['x'], delta=1)
                    self.assertAlmostEqual(frame['width'], img['width'], delta=1)
                    y = round(img['y'] + img['height']*.27)
                    left = round(img['x'] + img['width']*.10)
                    right = round(img['x'] + img['width']*.80)
                    for swapped in (False,True):
                        for key, fraction in [('Home',0),('quarter',.25),('End',1)]:
                            if key == 'quarter':
                                page.mouse.click(frame['x']+frame['width']/4, frame['y']+1)
                            else:
                                slider.focus()
                                page.keyboard.press(key)
                            self.assertAlmostEqual(float(slider.input_value()), fraction*100, delta=1)
                            shot = Image.open(BytesIO(page.screenshot()))
                            expected = [(point < img['x'] + img['width']*fraction) != swapped for point in (left,right)]
                            for point, red in zip((left,right), expected):
                                r, _, b = shot.getpixel((point,y))[:3]
                                self.assertEqual(r>b, red, (photo, swapped, key, point))
                        slider.evaluate("e=>{e.value=25;e.dispatchEvent(new Event('input'))}")
                        x = page.locator('#wipe-divider').bounding_box()['x'] + 12
                        page.locator('#swap').click()
                        self.assertAlmostEqual(page.locator('#wipe-divider').bounding_box()['x']+12, x, delta=.5)
                    page.mouse.move(img['x']+img['width']*.25, y)
                    page.mouse.down()
                    page.mouse.move(img['x']+img['width']*.78, y, steps=6)
                    page.mouse.up()
                    self.assertAlmostEqual(float(slider.input_value()),78,delta=1)
                self.assertEqual(posts, [])
                self.assertEqual((root/'job.json').read_bytes(), snapshot)
            finally:
                requests.post(endpoint['url']+'/api/stop', json={}, headers={'X-Colorist-Token':endpoint['token']}, timeout=5)
                server.join(timeout=5)
                browser.close()
