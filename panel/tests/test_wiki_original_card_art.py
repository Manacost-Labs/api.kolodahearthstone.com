import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import wiki_original_card_art as wiki

TITLE = "File:Lightcaller full.jpg"
URL = "https://hearthstone.wiki.gg/images/Lightcaller_full.jpg?8fc98f"


def original():
    buffer = io.BytesIO()
    Image.new("RGB", (640, 800), "navy").save(buffer, "JPEG")
    return buffer.getvalue()


def imageinfo(content):
    return {
        "title": TITLE,
        "url": URL,
        "descriptionurl": "https://hearthstone.wiki.gg/wiki/File:Lightcaller_full.jpg",
        "width": 640,
        "height": 800,
        "size": len(content),
        "mime": "image/jpeg",
        "sha1": hashlib.sha1(content).hexdigest(),
    }


class WikiOriginalArtTest(unittest.TestCase):
    def test_keeps_full_resolution_wiki_originals_larger_than_game_asset_limit(self):
        size = (4500, 3653)
        buffer = io.BytesIO()
        Image.new("RGB", size, "navy").save(buffer, "JPEG")
        content = buffer.getvalue()
        info = imageinfo(content) | {"width": size[0], "height": size[1]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            art = wiki.stage_wiki_art(
                "standard", "BE_094", path, info, lambda *_: content
            )
            self.assertEqual(art["status"], "ready")
            self.assertEqual((art["width"], art["height"]), size)
            self.assertEqual((path / art["filename"]).read_bytes(), content)

    def test_exact_filename_case_is_preserved(self):
        first = imageinfo(original())
        second = first | {"title": "File:Lightcaller Full.jpg"}

        def query(params):
            if params["action"] == "cargoquery":
                return {
                    "cargoquery": [
                        {"title": {"card_id": "BE_000", "art": "Lightcaller_full.jpg"}},
                        {"title": {"card_id": "BE_001", "art": "Lightcaller_Full.jpg"}},
                    ]
                }
            return {
                "query": {
                    "pages": [
                        {"title": info["title"], "imageinfo": [info]}
                        for info in (first, second)
                    ]
                }
            }

        mapping = wiki.lookup_originals(["BE_000", "BE_001"], query)
        self.assertEqual(mapping["BE_000"]["title"], first["title"])
        self.assertEqual(mapping["BE_001"]["title"], second["title"])

    def test_exact_card_lookup_rejects_conflicting_files_and_unrequested_card(self):
        source = imageinfo(original())
        calls = []

        def query(params):
            calls.append(params)
            if params["action"] == "cargoquery":
                return {
                    "cargoquery": [
                        {"title": {"card_id": key, "art": file}}
                        for key, file in [
                            ("BE_000", "Lightcaller_full.jpg"),
                            ("CORE_BE_000", "Lightcaller_full.jpg"),
                            ("CORE_BE_000", "Other artwork full.jpg"),
                            ("OTHER_CARD", "Lightcaller_full.jpg"),
                        ]
                    ]
                }
            return {"query": {"pages": [{"title": TITLE, "imageinfo": [source]}]}}

        self.assertEqual(
            wiki.lookup_originals(["BE_000", "CORE_BE_000"], query), {"BE_000": source}
        )
        self.assertEqual(calls[0]["where"], "C.id IN ('BE_000','CORE_BE_000')")
        self.assertEqual(calls[1]["titles"], "File:Lightcaller_full.jpg")

    def test_malformed_wiki_rows_do_not_stop_the_job(self):
        def query(params):
            if params["action"] == "cargoquery":
                return {
                    "cargoquery": [
                        False,
                        {"title": "not a mapping"},
                        {"title": {"card_id": "BE_000", "art": "Lightcaller_full.jpg"}},
                    ]
                }
            return {"query": {"pages": [None, {"title": TITLE, "imageinfo": [3]}]}}

        self.assertEqual(wiki.lookup_originals(["BE_000"], query), {})

    def test_rejects_untrusted_image_hosts_and_thumbnail_paths_before_downloading(self):
        for url in (
            "https://hearthstone.wiki.gg.example.net/images/Lightcaller.jpg",
            "https://hearthstone.wiki.gg/images/thumb/Lightcaller.jpg/512px-Lightcaller.jpg",
            "https://hearthstone.wiki.gg/images/%2e%2e/not-an-image",
        ):
            with self.subTest(url=url), tempfile.TemporaryDirectory() as temp:
                status = wiki.stage_wiki_art(
                    "standard",
                    "BE_000",
                    Path(temp),
                    imageinfo(original()) | {"url": url},
                    lambda *_: self.fail("unsafe source was downloaded"),
                )
                self.assertEqual(status["status"], "invalid_image")

    def test_wrong_digest_never_writes_a_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            info = imageinfo(original())
            wrong = info | {"sha1": "a" * 40}
            status = wiki.stage_wiki_art(
                "standard", "BE_000", path, wrong, lambda *_: original()
            )
            self.assertEqual(status["status"], "invalid_image")
            self.assertEqual(list(path.iterdir()), [])
