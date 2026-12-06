import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_timewarped_cards as timewarped


class TimewarpedArtStabilityTest(unittest.TestCase):
    @unittest.skipUnless(
        os.getenv("TEST_CARD_ART_MARIADB_SOCKET"), "needs a disposable MariaDB socket"
    )
    def test_catalogue_upsert_keeps_the_verified_mirror_for_the_same_card(self):
        card = "BG34_Giant_047"
        payload = timewarped.build_payload(
            {"card_id": card, "name": "Timewarped fixture"}, {}, {}, {}, {}
        )
        fallback = payload["art_image_url"]
        mirror = (
            "https://api.kolodahearthstone.com/uploads/art/"
            + card
            + "-wiki-abcdef1234567890.jpg"
        )
        with timewarped.pymysql.connect(
            unix_socket=os.environ["TEST_CARD_ART_MARIADB_SOCKET"],
            user=os.getenv("USER", "debian"),
            database="timewarped_fixture",
            cursorclass=timewarped.DictCursor,
        ) as conn:
            timewarped.ensure_schema(conn)
            try:
                timewarped.save_payload(conn, payload, dry_run=False)
                for existing, expected in (
                    (mirror, mirror),
                    (mirror.replace(card, "OTHER_CARD"), fallback),
                    (mirror + "?unverified", fallback),
                ):
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE battlegrounds_timewarped_cards SET art_image_url=%s WHERE card_id=%s",
                            (existing, card),
                        )
                    timewarped.save_payload(conn, payload, dry_run=False)
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT art_image_url FROM battlegrounds_timewarped_cards WHERE card_id=%s",
                            (card,),
                        )
                        self.assertEqual(cur.fetchone()["art_image_url"], expected)
            finally:
                conn.rollback()
