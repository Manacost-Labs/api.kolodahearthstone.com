from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import sync_constructed_related_wiki_art as wiki_art  # noqa: E402


class FakeResponse(io.BytesIO):
    def info(self):
        return getattr(self, "headers", {})

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class WikiFetchTest(unittest.TestCase):
    def test_metadata_goes_to_wiki_even_with_proxy_and_provider_credentials(self) -> None:
        requests = []

        class FakeHTTPS(urllib.request.HTTPSHandler):
            def https_open(self, request):
                requests.append(request)
                response = FakeResponse(b'{"query": {"pages": []}}')
                response.code = 200
                response.msg = "OK"
                return response

        with (
            patch.dict(os.environ, {
                "HS_SCRAPE_DO_TOKEN": "fixture",
                "https_proxy": "http://proxy.invalid:8080",
                "no_proxy": "",
            }),
            patch.object(urllib.request, "HTTPSHandler", FakeHTTPS),
            patch.object(urllib.request, "_opener", None),
        ):
            payload = wiki_art.wiki_api({"action": "query", "titles": "Fireball"})

        self.assertEqual(payload, {"query": {"pages": []}})
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request.host, "hearthstone.wiki.gg")
        query = parse_qs(urlparse(request.full_url).query)
        self.assertEqual(query["titles"], ["Fireball"])
        self.assertNotIn("token", query)

    def test_downloads_original_bytes_directly_and_keeps_good_files(self) -> None:
        source = "https://hearthstone.wiki.gg/images/Fireball_full.jpg?e58398"
        image = b"\xff\xd8" + b"\0" * 24 + b"\xff\xd9"
        info = {
            "url": source,
            "mime": "image/jpeg",
            "size": len(image),
            "sha1": hashlib.sha1(image).hexdigest(),
        }
        requests = []

        class FakeHTTPS(urllib.request.HTTPSHandler):
            def https_open(self, request):
                requests.append(request)
                response = FakeResponse(image if len(requests) == 1 else image + b"wrong")
                response.code = 200
                response.msg = "OK"
                return response

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wiki_art, "UPLOAD_DIR", Path(directory)),
            patch.dict(os.environ, {"HS_SCRAPE_DO_TOKEN": "fixture"}),
            patch.object(urllib.request, "HTTPSHandler", FakeHTTPS),
            patch.object(urllib.request, "_opener", None),
        ):
            result = wiki_art.download_original({"card_id": "CARD_001"}, info, False, False)
            self.assertTrue(result[1])
            self.assertEqual(requests[0].full_url, source + "&format=original")
            stored = Path(directory) / "CARD_001.jpg"
            self.assertEqual(stored.read_bytes(), image)
            updated = info | {"sha1": "a" * 40, "size": len(image) + 2}
            with self.assertRaises(wiki_art.PayloadRejected):
                wiki_art.download_original({"card_id": "CARD_001"}, updated, False, False)
            self.assertEqual(stored.read_bytes(), image)

    def test_rejects_untrusted_urls_and_does_not_follow_redirects(self) -> None:
        requests = []

        class FakeHTTPS(urllib.request.HTTPSHandler):
            def https_open(self, request):
                requests.append(request.full_url)
                response = FakeResponse()
                response.code = 302
                response.msg = "Found"
                response.headers = {"location": "https://unexpected.invalid/image.png"}
                return response

        with patch.object(urllib.request, "HTTPSHandler", FakeHTTPS):
            for url in (
                "https://unexpected.invalid/image.png",
                "https://hearthstone.wiki.gg/api.php/extra",
                "https://hearthstone.wiki.gg/images/%2e%2e/unexpected.png",
                "https://hearthstone.wiki.gg/images/thumb/x.png",
            ):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    wiki_art.wiki_fetch(url, headers={}, timeout=1)
            self.assertEqual(requests, [])
            with self.assertRaises(HTTPError) as caught:
                wiki_art.wiki_fetch(wiki_art.WIKI_API, headers={}, timeout=1)
            self.assertEqual(caught.exception.code, 302)
            caught.exception.close()
        self.assertEqual(requests, [wiki_art.WIKI_API])

    def test_page_image_lookup_uses_mediawiki_fifty_title_batches(self) -> None:
        requests: list[dict[str, object]] = []

        def fake_wiki_api(params):
            requests.append(params)
            return {"query": {"pages": []}}

        titles = [f"Card {index}" for index in range(51)]
        with patch.object(wiki_art, "wiki_api", side_effect=fake_wiki_api):
            wiki_art.fetch_page_images(titles)

        self.assertEqual(len(requests), 2)
        self.assertEqual(len(str(requests[0]["titles"]).split("|")), 50)
        self.assertEqual(len(str(requests[1]["titles"]).split("|")), 1)

    def test_valid_stored_art_skips_external_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(
            wiki_art, "UPLOAD_DIR", Path(directory)
        ):
            payload = b"valid local image bytes"
            destination = wiki_art.UPLOAD_DIR / "CARD_001.png"
            destination.write_bytes(payload)
            card = {
                "local_wiki_full_art_url": (
                    wiki_art.UPLOAD_URL + "/CARD_001.png"
                ),
                "wiki_full_art_size": len(payload),
                "wiki_full_art_sha1": hashlib.sha1(payload).hexdigest(),
            }
            self.assertTrue(wiki_art.stored_local_art_is_valid(card))

            destination.write_bytes(payload + b"corrupt")
            self.assertFalse(wiki_art.stored_local_art_is_valid(card))


if __name__ == "__main__":
    unittest.main()
