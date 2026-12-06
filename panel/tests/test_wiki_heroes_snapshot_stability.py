from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sync_wiki_heroes as heroes
from sync_hsj_missing_heroes import hero_payload


class SnapshotStabilityTest(unittest.TestCase):
    """Whether a page came from cache or network is not a catalog change."""

    def enrich(self, source: str) -> dict:
        parser = mock.Mock(safe_filename=lambda title: title)
        result = {"page_title": "Imperial Defender", "page_url": "https://hearthstone.wiki.gg/wiki/Imperial_Defender"}
        with (
            mock.patch.object(heroes, "related_page_title_for_card", return_value="Imperial Defender"),
            mock.patch.object(heroes, "load_or_fetch_related_card_page", return_value=(result, source)),
        ):
            return heroes.enrich_related_card_from_wiki({"card_id": "BG22_HERO_007_Buddy"}, 1, Path("."), parser, False, {})

    def test_cache_and_network_fetches_store_identical_cards(self) -> None:
        self.assertEqual(self.enrich("cache"), self.enrich("network"))
        self.assertNotIn("cache_source", self.enrich("network")["wiki"])


    @unittest.skipUnless(os.getenv('TEST_CARD_ART_MARIADB_SOCKET'), 'needs a disposable MariaDB socket')
    def test_only_verified_portrait_survives_partial_wiki_and_hsj_fallback(self) -> None:
        card_id = 'BG22_HERO_007'
        with mock.patch('sync_hsj_missing_heroes.resolve_hero_image_url', return_value='render'):
            payload = hero_payload({'id': card_id}, {'id': card_id, 'dbfId': 74991}, {}, {})
        candidate = payload['hero_full_art_url']
        mirror = 'https://api.kolodahearthstone.com/uploads/art/BG22_HERO_007-hq-cde5593c4b69f3a1.png'
        wiki = 'https://hearthstone.wiki.gg/images/verified-art.png'
        with heroes.pymysql.connect(
            unix_socket=os.environ['TEST_CARD_ART_MARIADB_SOCKET'],
            user=os.getenv('USER', 'debian'),
            database='hero_fixture',
            cursorclass=heroes.DictCursor,
        ) as conn:
            heroes.ensure_schema(conn)
            try:
                def published():
                    with conn.cursor() as cur:
                        cur.execute('SELECT hero_full_art_url FROM battlegrounds_heroes WHERE card_id=%s', (card_id,))
                        return cur.fetchone()['hero_full_art_url']

                def backfill(url):
                    with conn.cursor() as cur:
                        cur.execute('UPDATE battlegrounds_heroes SET hero_full_art_url=%s WHERE card_id=%s', (url, card_id))

                heroes.save_payload(conn, payload, dry_run=False)
                backfill(mirror)
                heroes.save_payload(conn, payload | {'hero_full_art_url': None}, dry_run=False)
                self.assertEqual(published(), mirror)
                heroes.save_payload(conn, payload, dry_run=False)
                self.assertEqual(published(), mirror)
                for suffix in ('jpg', 'png'):
                    wiki_mirror = mirror.replace('-hq-', '-wiki-').removesuffix('png') + suffix
                    backfill(wiki_mirror)
                    heroes.save_payload(conn, payload, dry_run=False)
                    self.assertEqual(published(), wiki_mirror)
                heroes.save_payload(conn, payload | {'hero_full_art_url': wiki}, dry_run=False)
                self.assertEqual(published(), wiki)
                for invalid in (
                    mirror.replace(card_id, 'WRONG_CARD'),
                    wiki_mirror.replace(card_id, 'WRONG_CARD'),
                    wiki_mirror + '?unverified',
                ):
                    backfill(invalid)
                    heroes.save_payload(conn, payload, dry_run=False)
                    self.assertEqual(published(), candidate)
            finally:
                conn.rollback()


if __name__ == "__main__":
    unittest.main()
