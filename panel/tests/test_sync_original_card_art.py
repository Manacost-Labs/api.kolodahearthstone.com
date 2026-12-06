from __future__ import annotations

import hashlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.message import Message
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_original_card_art as sync

NOW = datetime(2026, 12, 6, 2, tzinfo=timezone.utc)
RECENT = "2026-12-05 00:00:00"
OLD = "2026-07-01 00:00:00"
ORIGIN = "https://art.hearthstonejson.com/v1/orig/"


def image(size=(512, 512), format="PNG"):
    stream = BytesIO()
    Image.new("RGB", size, (51, 101, 151)).save(stream, format=format)
    return stream.getvalue()


class FixtureDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = lambda cursor, row: dict(
            zip((c[0] for c in cursor.description), row)
        )
        self.conn.executescript("""
        CREATE TABLE constructed_cards (
            card_id TEXT PRIMARY KEY, created_at TEXT, wiki_full_art_title TEXT,
            wiki_full_art_url TEXT, local_wiki_full_art_url TEXT, wiki_full_art_file_page_url TEXT,
            wiki_full_art_width INTEGER, wiki_full_art_height INTEGER, wiki_full_art_size INTEGER,
            wiki_full_art_sha1 TEXT, wiki_full_art_mime TEXT, wiki_full_art_fetched_at TEXT
        );
        CREATE TABLE constructed_format_cards (card_id TEXT, format_slug TEXT, in_format INTEGER);
        CREATE TABLE battlegrounds_cards (card_id TEXT PRIMARY KEY, art_image TEXT, in_pool INTEGER, created_at TEXT);
        CREATE TABLE battlegrounds_heroes (card_id TEXT PRIMARY KEY, hero_full_art_url TEXT, status TEXT, created_at TEXT);
        CREATE TABLE battlegrounds_timewarped_cards (card_id TEXT PRIMARY KEY, art_image_url TEXT, status TEXT, created_at TEXT);
        CREATE TABLE battlegrounds_library_cards (
            card_id TEXT, library TEXT, created_at TEXT, local_full_art_url TEXT, full_art_source TEXT,
            full_art_source_url TEXT, full_art_width INTEGER, full_art_height INTEGER, full_art_size INTEGER,
            full_art_sha1 TEXT, full_art_mime TEXT, full_art_fetched_at TEXT, PRIMARY KEY (card_id,library)
        );
        """)

    @contextmanager
    def cursor(self):
        class Cursor:
            def execute(_, sql, args=()):
                return native.execute(sql.replace("%s", "?"), args)

            def __getattr__(_, key):
                return getattr(native, key)

        native = self.conn.cursor()
        try:
            yield Cursor()
        finally:
            native.close()

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()


class OriginalArtSyncTest(unittest.TestCase):
    def setUp(self):
        self.db = FixtureDB()
        self.addCleanup(self.db.conn.close)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.uploads = Path(self.temp.name)
        self.state = {}
        self.requests = []
        self.original = image()

    def add_constructed(self, key, formats, **fields):
        data = {"card_id": key, "created_at": RECENT} | fields
        self.db.conn.execute(
            f"INSERT INTO constructed_cards ({','.join(data)}) VALUES ({','.join('?' for _ in data)})",
            tuple(data.values()),
        )
        self.db.conn.executemany(
            "INSERT INTO constructed_format_cards VALUES (?,?,?)",
            [(key, f, 1) for f in formats],
        )

    def row(self, table, key):
        return self.db.conn.execute(
            f"SELECT * FROM {table} WHERE card_id=?", (key,)
        ).fetchone()

    def run_sync(self, scope, fetch=None, *, now=NOW, limit=96, **options):
        def load(url):
            self.requests.append(url)
            return self.original if fetch is None else fetch(url)

        return sync.run(
            self.db,
            scope,
            self.uploads,
            self.state,
            now=now,
            fetch=load,
            limit=limit,
            delay=0,
            **options,
        )

    def test_exact_wiki_original_is_preferred_and_publishes_actual_provenance(self):
        self.add_constructed("BE_000", ["standard"])
        original = image((900, 1024), "JPEG")
        url = "https://hearthstone.wiki.gg/images/Lightcaller_full.jpg?8fc98f"
        file_page = "https://hearthstone.wiki.gg/wiki/File:Lightcaller_full.jpg"

        def lookup(ids):
            self.assertEqual(ids, ["BE_000"])
            return {
                "BE_000": {
                    "title": "File:Lightcaller full.jpg",
                    "url": url,
                    "descriptionurl": file_page,
                    "width": 900,
                    "height": 1024,
                    "size": len(original),
                    "mime": "image/jpeg",
                    "sha1": hashlib.sha1(original).hexdigest(),
                }
            }

        result = self.run_sync(
            "constructed", wiki_lookup=lookup, wiki_fetch=lambda _url, _mime: original
        )
        row = self.row("constructed_cards", "BE_000")
        self.assertEqual(result["published"], 1)
        self.assertEqual(self.requests, [])
        self.assertEqual(row["wiki_full_art_url"], url)
        self.assertEqual(row["wiki_full_art_title"], "File:Lightcaller full.jpg")
        self.assertEqual(row["wiki_full_art_file_page_url"], file_page)
        self.assertEqual(row["wiki_full_art_mime"], "image/jpeg")
        self.assertEqual(row["wiki_full_art_width"], 900)
        target = self.uploads / row["local_wiki_full_art_url"].removeprefix("/uploads/")
        self.assertEqual(target.read_bytes(), original)

    def test_bad_wiki_file_and_white_cdn_padding_do_not_replace_published_art(self):
        self.add_constructed(
            "BE_000",
            ["standard"],
            local_wiki_full_art_url="/old",
            wiki_full_art_width=256,
            wiki_full_art_height=256,
        )
        framed = Image.new("RGB", (512, 512), "white")
        framed.paste((50, 80, 120), (61, 0, 448, 505))
        redacted = BytesIO()
        framed.save(redacted, "PNG")

        result = self.run_sync(
            "constructed",
            lambda _: redacted.getvalue(),
            wiki_lookup=lambda _: {"BE_000": {"url": "https://example.test/other.jpg"}},
            wiki_fetch=lambda *_: self.fail("unverified file should not be fetched"),
        )

        self.assertEqual((result["published"], result["invalid"]), (0, 1))
        self.assertEqual(
            self.row("constructed_cards", "BE_000")["local_wiki_full_art_url"], "/old"
        )

    def test_interrupted_wiki_response_falls_back_to_a_valid_game_image(self):
        self.add_constructed("BE_001", ["wild"])

        def interrupted(_ids):
            raise IncompleteRead(b"partial", 40)

        result = self.run_sync("constructed", wiki_lookup=interrupted)

        self.assertEqual(result["published"], 1)
        self.assertEqual(self.requests, [ORIGIN + "BE_001.png"])

    def test_wiki_rate_limit_does_not_suspend_hearthstonejson(self):
        self.add_constructed("BE_001", ["wild"])

        def throttled(_ids):
            headers = Message()
            headers["Retry-After"] = "120"
            raise HTTPError(
                "https://hearthstone.wiki.gg/api.php", 429, "", headers, None
            )

        first = self.run_sync("constructed", wiki_lookup=throttled)
        self.add_constructed("BE_002", ["standard"])
        second = self.run_sync(
            "constructed",
            now=NOW + timedelta(seconds=30),
            wiki_lookup=lambda _: self.fail("Wiki cooldown was not honored"),
        )

        self.assertEqual((first["published"], second["published"]), (1, 1))
        self.assertEqual(self.requests, [ORIGIN + "BE_001.png", ORIGIN + "BE_002.png"])

    def test_game_cdn_rate_limit_leaves_wiki_mirrors_running(self):
        self.add_constructed("BE_001", ["wild"])
        self.add_constructed("BE_002", ["wild"])
        original = image((900, 1024), "JPEG")
        info = {
            "title": "File:Artwork full.jpg",
            "url": "https://hearthstone.wiki.gg/images/Artwork_full.jpg",
            "descriptionurl": "https://hearthstone.wiki.gg/wiki/File:Artwork_full.jpg",
            "width": 900,
            "height": 1024,
            "size": len(original),
            "mime": "image/jpeg",
            "sha1": hashlib.sha1(original).hexdigest(),
        }

        def throttled(url):
            headers = Message()
            headers["Retry-After"] = "120"
            raise HTTPError(url, 429, "", headers, None)

        opts = {
            "wiki_lookup": lambda ids: {key: info for key in ids if key != "BE_001"},
            "wiki_fetch": lambda *_: original,
        }
        same = self.run_sync("constructed", throttled, **opts)
        self.add_constructed("BE_003", ["standard"])
        later = self.run_sync(
            "constructed", throttled, now=NOW + timedelta(seconds=30), **opts
        )

        self.assertEqual((same["published"], later["published"]), (1, 1))
        self.assertEqual(self.requests, [ORIGIN + "BE_001.png"])
        self.assertEqual(self.state["retries"], {})

    def test_mirrors_a_new_timewarped_card_without_replacing_a_verified_one(self):
        table = "battlegrounds_timewarped_cards"
        card = "BG34_Giant_047"
        self.db.conn.executemany(
            f"INSERT INTO {table} VALUES (?,?,?,?)",
            [
                (card, ORIGIN + card + ".png", "ok", RECENT),
                ("BG34_INCOMPLETE", None, "error", RECENT),
            ],
        )
        self.assertEqual(self.run_sync("timewarped")["published"], 1)
        url = self.row(table, card)["art_image_url"]
        self.assertTrue(
            url.startswith("https://api.kolodahearthstone.com/uploads/art/" + card)
        )
        target = self.uploads / url.split("/uploads/", 1)[1]
        self.assertEqual(target.read_bytes(), self.original)
        self.assertEqual(self.run_sync("timewarped")["published"], 0)
        self.assertEqual(self.requests, [ORIGIN + card + ".png"])

    def test_selects_standard_and_wild_once_preserves_quality_and_publishes_verified_bytes(
        self,
    ):
        self.add_constructed("BOTH", ["standard", "wild"])
        self.add_constructed(
            "WILD",
            ["wild"],
            local_wiki_full_art_url="/old",
            wiki_full_art_width=512,
            wiki_full_art_height=256,
        )
        self.add_constructed(
            "GOOD",
            ["wild"],
            local_wiki_full_art_url="/wiki",
            wiki_full_art_width=1024,
            wiki_full_art_height=512,
        )
        self.add_constructed(
            "REMOTE_GOOD",
            ["wild"],
            wiki_full_art_url="https://hearthstone.wiki.gg/images/good.jpg",
            wiki_full_art_width=2048,
            wiki_full_art_height=1024,
        )
        self.add_constructed("EXCLUDED", ["classic"])
        result = self.run_sync("constructed")
        self.assertEqual(self.requests, [ORIGIN + "BOTH.png", ORIGIN + "WILD.png"])
        self.assertEqual(result["published"], 2)
        row = self.row("constructed_cards", "WILD")
        self.assertEqual(row["wiki_full_art_url"], ORIGIN + "WILD.png")
        self.assertEqual(
            (row["wiki_full_art_width"], row["wiki_full_art_height"]), (512, 512)
        )
        self.assertEqual(
            row["wiki_full_art_sha1"], hashlib.sha1(self.original).hexdigest()
        )
        target = self.uploads / row["local_wiki_full_art_url"].removeprefix("/uploads/")
        self.assertEqual(target.read_bytes(), self.original)
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)
        self.assertEqual(
            self.row("constructed_cards", "GOOD")["local_wiki_full_art_url"], "/wiki"
        )
        self.assertIsNone(
            self.row("constructed_cards", "REMOTE_GOOD")["local_wiki_full_art_url"]
        )
        self.assertEqual(self.run_sync("constructed")["published"], 0)

    def test_battlegrounds_upgrades_small_unframed_art_and_preserves_good_local_original(
        self,
    ):
        self.db.conn.executemany(
            "INSERT INTO battlegrounds_cards VALUES (?,?,?,?)",
            [
                ("BG_GOOD", "/uploads/art/good.jpg", 1, RECENT),
                ("BG_NEW", "/uploads/art/tiny.jpg", 0, RECENT),
                ("BG_OLD", None, 1, OLD),
            ],
        )
        (self.uploads / "art").mkdir()
        (self.uploads / "art/tiny.jpg").write_bytes(image((400, 512), "JPEG"))
        good = image((512, 800), "JPEG")
        (self.uploads / "art/good.jpg").write_bytes(good)
        self.assertEqual(self.run_sync("battlegrounds")["published"], 1)
        self.assertEqual(self.requests, [ORIGIN + "BG_NEW.png"])
        self.assertIn(
            "/uploads/art/BG_NEW-hq-",
            self.row("battlegrounds_cards", "BG_NEW")["art_image"],
        )
        self.assertEqual(
            self.row("battlegrounds_cards", "BG_GOOD")["art_image"],
            "/uploads/art/good.jpg",
        )
        self.assertEqual((self.uploads / "art/good.jpg").read_bytes(), good)

    def test_scanner_square_jpeg_is_upgraded_only_if_a_verified_original_arrives(self):
        canonical = "/uploads/art/BG_SQUARE.jpg"
        other = "/uploads/art/verified-wiki.jpg"
        self.db.conn.executemany(
            "INSERT INTO battlegrounds_cards VALUES (?,?,?,?)",
            [("BG_SQUARE", canonical, 1, RECENT), ("BG_OTHER", other, 1, RECENT)],
        )
        (self.uploads / "art").mkdir()
        jpeg = image((512, 512), "JPEG")
        for path in (canonical, other):
            (self.uploads / path.removeprefix("/uploads/")).write_bytes(jpeg)
        first = self.run_sync("battlegrounds", lambda url: None)
        self.assertEqual(
            (first["requested"], first["missing"], first["published"]), (1, 1, 0)
        )
        self.assertEqual(
            self.row("battlegrounds_cards", "BG_SQUARE")["art_image"], canonical
        )
        self.assertEqual(
            self.run_sync("battlegrounds", now=NOW + timedelta(days=1))["published"], 1
        )
        self.assertEqual(self.requests, [ORIGIN + "BG_SQUARE.png"] * 2)
        self.assertIn(
            "BG_SQUARE-hq-", self.row("battlegrounds_cards", "BG_SQUARE")["art_image"]
        )
        self.assertEqual(
            self.row("battlegrounds_cards", "BG_OTHER")["art_image"], other
        )
        self.assertEqual((self.uploads / "art/BG_SQUARE.jpg").read_bytes(), jpeg)

    def test_libraries_and_heroes_use_the_existing_api_columns(self):
        self.db.conn.execute(
            "INSERT INTO battlegrounds_library_cards (card_id,library,created_at) VALUES ('REWARD','reward',?)",
            (RECENT,),
        )
        self.db.conn.executemany(
            "INSERT INTO battlegrounds_heroes VALUES (?,?,?,?)",
            [
                ("NEW_HERO", ORIGIN + "NEW_HERO.png", "ok", RECENT),
                (
                    "EXISTING_HERO",
                    "https://hearthstone.wiki.gg/images/good.jpg",
                    "ok",
                    RECENT,
                ),
            ],
        )
        self.assertEqual(self.run_sync("libraries")["published"], 1)
        self.assertEqual(self.run_sync("heroes")["published"], 1)
        lib = self.row("battlegrounds_library_cards", "REWARD")
        self.assertEqual(lib["full_art_source"], "hearthstonejson")
        self.assertEqual(lib["full_art_width"], 512)
        self.assertIn("/uploads/library-full-art/REWARD-hq-", lib["local_full_art_url"])
        hero = self.row("battlegrounds_heroes", "NEW_HERO")
        self.assertIn(
            "https://api.kolodahearthstone.com/uploads/art/NEW_HERO-hq-",
            hero["hero_full_art_url"],
        )
        self.assertEqual(
            self.requests, [ORIGIN + "REWARD.png", ORIGIN + "NEW_HERO.png"]
        )

    def test_missing_and_undersized_originals_retry_later_without_replacing_card_images(
        self,
    ):
        self.add_constructed("A", ["wild"])
        self.add_constructed(
            "B", ["standard"], local_wiki_full_art_url="/small", wiki_full_art_width=256
        )
        result = self.run_sync(
            "constructed",
            lambda url: None if url.endswith("/A.png") else image((512, 256)),
        )
        self.assertEqual(result["published"], 0)
        self.assertEqual(
            self.run_sync("constructed", now=NOW + timedelta(hours=1))["published"], 0
        )
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(
            self.row("constructed_cards", "B")["local_wiki_full_art_url"], "/small"
        )
        self.assertEqual(
            self.run_sync("constructed", now=NOW + timedelta(days=1))["published"], 2
        )

    def test_rate_limit_stops_current_run_and_other_scopes_until_retry_after(self):
        self.add_constructed("A", ["wild"])
        self.add_constructed("B", ["standard"])
        self.db.conn.execute(
            "INSERT INTO battlegrounds_library_cards (card_id,library,created_at) VALUES ('R','reward',?)",
            (RECENT,),
        )
        headers = Message()
        headers["Retry-After"] = "7200"

        def throttled(url):
            raise HTTPError(url, 429, "too many requests", headers, None)

        self.assertEqual(
            self.run_sync("constructed", throttled)["stopped_reason"], "rate_limited"
        )
        self.assertEqual(
            self.run_sync("libraries", now=NOW + timedelta(hours=1))["published"], 0
        )
        self.assertEqual(self.requests, [ORIGIN + "A.png"])
        self.assertEqual(
            self.run_sync("libraries", now=NOW + timedelta(hours=3))["published"], 1
        )

    def test_budget_and_concurrent_better_art_preserve_changed_row(self):
        self.add_constructed("A", ["wild"])
        self.add_constructed("B", ["standard"])

        def publish_elsewhere(_):
            self.db.conn.execute(
                "UPDATE constructed_cards SET local_wiki_full_art_url='/quality', wiki_full_art_width=1024, wiki_full_art_height=1024 WHERE card_id='A'"
            )
            self.db.commit()
            return self.original

        result = self.run_sync("constructed", publish_elsewhere, limit=1)
        self.assertEqual(result["published"], 0)
        self.assertEqual(self.requests, [ORIGIN + "A.png"])
        self.assertEqual(
            self.row("constructed_cards", "A")["local_wiki_full_art_url"], "/quality"
        )
        self.assertEqual(self.run_sync("constructed", limit=1)["published"], 1)
        self.assertEqual(self.requests, [ORIGIN + "A.png", ORIGIN + "B.png"])

    def test_retry_after_starts_at_the_response_not_at_job_start(self):
        self.add_constructed("A", ["wild"])
        clock = [0.0]
        headers = Message()
        headers["Retry-After"] = "60"

        def late_throttle(url):
            clock[0] = 50.0
            raise HTTPError(url, 429, "too many requests", headers, None)

        with patch.object(sync.time, "monotonic", lambda: clock[0]):
            self.run_sync("constructed", late_throttle)
            self.assertEqual(
                self.run_sync("constructed", now=NOW + timedelta(seconds=75))[
                    "requested"
                ],
                0,
            )
            self.assertEqual(
                self.run_sync("constructed", now=NOW + timedelta(seconds=111))[
                    "published"
                ],
                1,
            )


if __name__ == "__main__":
    unittest.main()
