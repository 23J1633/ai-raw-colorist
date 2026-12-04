from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest

from PIL import Image
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colorist_core import jobs, preview
from colorist_core.common import WORKSPACE_NAME, discover, read_json, write_json
from colorist_core.workspace import ensure_entries


def stop_service(state):
    requests.post(state['url'] + '/api/stop', headers={'X-Colorist-Token': state['token']}, json={}, timeout=3)
    for _ in range(40):
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1', int(state['url'].rsplit(':', 1)[1]))):
                return
        time.sleep(.1)


class WorkspaceTests(unittest.TestCase):
    def test_occupied_old_address_keeps_the_other_gallery_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / 'photo.jpg'
            Image.new('RGB', (35, 25), 'red').save(raw)
            first, _ = jobs.prepare([raw], keep_work=True)
            second, _ = jobs.prepare([raw], keep_work=True)
            worker = threading.Thread(target=preview.serve, args=(first,), daemon=True)
            worker.start()
            for _ in range(60):
                if (first / 'server.json').exists():
                    break
                time.sleep(.05)
            occupied = read_json(first / 'server.json')
            write_json(second / 'server.json', occupied)
            try:
                self.assertNotEqual(preview.launch(second, False), occupied['url'])
                for folder in (first, second):
                    state = read_json(folder / 'server.json')
                    result = requests.get(state['url'] + '/api/health', headers={'X-Colorist-Token': state['token']}, timeout=3)
                    self.assertEqual(result.json()['folder'], str(folder))
            finally:
                for folder in (second, first):
                    state = read_json(folder / 'server.json')
                    if folder == second and state == occupied:
                        continue
                    stop_service(state)
                worker.join(timeout=5)

    def test_batches_and_recursive_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / '原片 & flowers'
            sub = source / 'trees'
            sub.mkdir(parents=True)
            image = sub / 'one.png'
            Image.new('RGB', (60, 40), 'green').save(image)
            first, job = jobs.prepare([source], recursive=True, keep_work=True)
            self.assertEqual(first.parent, source / WORKSPACE_NAME)
            entry = ensure_entries(first, job)
            self.assertFalse(entry['errors'])
            self.assertEqual(Path(entry['shortcuts'][0]).parent, source)
            self.assertTrue(Path(entry['shortcuts'][0]).is_file())
            self.assertEqual(entry, ensure_entries(first))
            self.assertEqual(discover([source], recursive=True), [image])
            self.assertEqual(jobs.add_raws(first, [source], recursive=True), [])
            second, _ = jobs.prepare([source], recursive=True, keep_work=True)
            self.assertNotEqual(ensure_entries(second)['shortcuts'], entry['shortcuts'])
            self.assertTrue(Path(entry['shortcuts'][0]).exists())

    def test_reopen_closed_service_and_concurrent_clicks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / 'photo.jpg'
            Image.new('RGB', (40, 30), 'brown').save(raw)
            folder, _ = jobs.prepare([raw], keep_work=True)
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                previous_url = f'http://127.0.0.1:{probe.getsockname()[1]}'
            write_json(folder / 'server.json', {'url': previous_url, 'token': 'expired'})
            try:
                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(lambda _: preview.launch(folder, False), range(2)))
                self.assertEqual(results, [previous_url, previous_url])
                state = read_json(folder / 'server.json')
                response = requests.get(previous_url + '/api/job', headers={'X-Colorist-Token': state['token']}, timeout=3)
                self.assertEqual([p['name'] for p in response.json()['job']['items']], ['photo.jpg'])
            finally:
                state = read_json(folder / 'server.json')
                if state.get('pid'):
                    stop_service(state)
