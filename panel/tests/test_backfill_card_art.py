from __future__ import annotations

import hashlib
import io
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import backfill_card_art as backfill


def png(size=(512, 512), alpha=255):
    data = io.BytesIO()
    Image.new('RGBA', size, (90, 12, 31, alpha)).save(data, format='PNG')
    return data.getvalue()


class BackfillCardArtTest(unittest.TestCase):
    def stage(self, group, card_id, content):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            calls = []

            def fetch(url):
                calls.append(url)
                return content

            record = backfill.stage_one(group, card_id, path, fetch)
            files = {f.name: f.read_bytes() for f in path.iterdir()}
        return record, files, calls

    def test_exact_card_original_is_staged_with_its_actual_dimensions_and_digest(self):
        image = png()
        record, files, calls = self.stage('standard', 'CORE_EX1_001', image)
        self.assertEqual(calls, ['https://art.hearthstonejson.com/v1/orig/CORE_EX1_001.png'])
        self.assertEqual(record['status'], 'ready')
        self.assertEqual((record['width'], record['height']), (512, 512))
        self.assertEqual(record['sha1'], hashlib.sha1(image).hexdigest())
        self.assertEqual(files, {record['filename']: image})

    def test_placeholder_tiny_truncated_and_empty_assets_never_get_files(self):
        valid = png()
        for bad in (b'<html/>', png((511, 512)), valid[:len(valid)//2], valid[:-1], png(alpha=0)):
            with self.subTest(length=len(bad)):
                record, files, _ = self.stage('bg-card', 'BG37_039', bad)
                self.assertEqual(record['status'], 'invalid_image')
                self.assertEqual(files, {})

    def test_card_id_outside_catalog_format_is_not_requested(self):
        with self.assertRaises(ValueError):
            self.stage('bg-hero', '../../Azshara', png())

    def test_white_rectangular_padding_is_not_published_as_original(self):
        image = Image.new("RGB", (512, 512), "white")
        image.paste((50, 80, 120), (14, 15, 496, 497))
        data = io.BytesIO()
        image.save(data, format="PNG")

        record, files, _ = self.stage("standard", "BE_000", data.getvalue())

        self.assertEqual(record["status"], "white_padding")
        self.assertEqual(files, {})

    def test_white_light_on_the_edge_is_not_a_white_border(self):
        image = Image.new("RGB", (512, 512), (50, 80, 120))
        image.paste((251, 251, 251), (24, 0, 488, 30))
        data = io.BytesIO()
        image.save(data, format="PNG")

        record, files, _ = self.stage("standard", "BE_000", data.getvalue())

        self.assertEqual(record["status"], "ready")
        self.assertEqual(files, {record["filename"]: data.getvalue()})

    def test_fetch_does_not_follow_redirect_to_a_different_image(self):
        image = png()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/original':
                    self.send_response(302)
                    self.send_header('Location', '/different')
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/png')
                    self.end_headers()
                    self.wfile.write(image)

        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                with self.assertRaises(HTTPError) as caught:
                    backfill.fetch_original(f'http://127.0.0.1:{server.server_port}/original')
                self.assertEqual(caught.exception.code, 302)
            finally:
                server.shutdown()
                worker.join()

    def test_missing_original_is_not_reported_as_ready(self):
        record, files, _ = self.stage('bg-library', 'BG_FAKE', None)
        self.assertEqual(record['status'], 'upstream_404')
        self.assertEqual(files, {})


if __name__ == '__main__':
    unittest.main()
