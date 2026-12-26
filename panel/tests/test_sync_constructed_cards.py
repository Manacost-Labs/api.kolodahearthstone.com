import sys
import unittest
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import sync_constructed_cards as sync


class HearthstoneJsonFormatFallbackTest(unittest.TestCase):
    EVENT_CARDS = {
        132666: "BE_EVENT_104",
        132665: "BE_EVENT_105",
        132663: "BE_EVENT_106",
        132533: "BE_EVENT_107",
        132536: "BE_EVENT_108",
    }

    def setUp(self):
        self.ru, self.en = {}, {}
        for dbf, card_id in self.EVENT_CARDS.items():
            self.add_hsj(dbf, card_id, "EVENT")
        self.expansion_dbf = self.add_hsj(130001, "BE_009", "BE")

    def add_hsj(self, dbf, card_id, card_set, **fields):
        for cards, locale in ((self.ru, "ru"), (self.en, "en")):
            cards[dbf] = {
                "id": card_id,
                "dbfId": dbf,
                "name": f"{card_id} {locale}",
                "set": card_set,
                "type": "MINION",
                "collectible": True,
                **fields,
            }
        return dbf

    def fallback_ids(self, blizzard_dbfs):
        return [row["id"] for row in sync.hsj_format_fallback_cards(self.ru, self.en, blizzard_dbfs)]

    def sync_format(self, format_slug, blizzard_dbfs):
        """Run the real format sync; return the saved format rows and the kept IDs."""
        blizzard = {dbf: {"id": dbf, "name": self.ru[dbf]["name"], "collectible": 1} for dbf in blizzard_dbfs}
        with ExitStack() as stack:
            stack.enter_context(patch.object(sync, "fetch_blizzard_cards", return_value=blizzard))
            stack.enter_context(patch.object(sync, "fetch_official_reveals", return_value={}))
            stack.enter_context(patch.object(sync, "existing_card_id_by_dbf", return_value=None))
            stack.enter_context(patch.object(sync, "current_hash", return_value=None))
            stack.enter_context(patch.object(sync, "save_card", return_value="changed"))
            formats = stack.enter_context(patch.object(sync, "save_format"))
            removed = stack.enter_context(patch.object(sync, "mark_removed", return_value=0))
            sync.sync_format(object(), format_slug, "us", "token", self.ru, self.en, False)
        return formats.call_args_list, removed.call_args.args[2]

    def test_sync_adds_event_cards_to_both_formats_and_never_removes_them(self):
        expected = {"BE_009", *self.EVENT_CARDS.values()}
        for format_slug in ("standard", "wild"):
            with self.subTest(format_slug):
                saved, kept = self.sync_format(format_slug, {self.expansion_dbf})
                self.assertEqual({call.args[2]["card_id"] for call in saved}, expected)
                self.assertEqual({call.args[1] for call in saved}, {format_slug})
                self.assertTrue(all("availability_status" not in call.kwargs for call in saved))
                self.assertEqual(kept, expected)

    def test_fallback_card_keeps_both_locales_and_a_render(self):
        row = sync.hsj_format_fallback_cards(self.ru, self.en, {self.expansion_dbf})[0]
        card = sync.normalize_card(row["dbf"], row["ru"], row["en"], row["ru"], row["en"])

        self.assertEqual((card["name_ru"], card["name_en"]), ("BE_EVENT_104 ru", "BE_EVENT_104 en"))
        self.assertEqual(
            card["image_url"],
            "https://art.hearthstonejson.com/v1/render/latest/ruRU/512x/BE_EVENT_104.png",
        )

    def test_card_delivered_by_blizzard_needs_no_fallback(self):
        self.assertNotIn("BE_EVENT_106", self.fallback_ids({self.expansion_dbf, 132663}))
        self.assertEqual(self.fallback_ids({self.expansion_dbf, *self.EVENT_CARDS}), [])

    def test_fallback_leaves_standard_with_the_expansion_and_stays_in_wild(self):
        next_expansion = self.add_hsj(140001, "NEXT_001", "NEXT_EXPANSION")

        _, standard = self.sync_format("standard", {next_expansion})
        _, wild = self.sync_format("wild", {next_expansion, self.expansion_dbf})

        self.assertEqual(standard, {"NEXT_001"})
        self.assertEqual(wild, {"NEXT_001", "BE_009", *self.EVENT_CARDS.values()})

    def test_event_and_core_cards_do_not_prove_that_the_expansion_is_in_the_format(self):
        # Core reprints may keep the ID of a rotated expansion, like TTN_851.
        earlier_event = self.add_hsj(132669, "BE_EVENT_100", "EVENT")
        core_reprint = self.add_hsj(130002, "BE_010", "CORE")
        renamed_reprint = self.add_hsj(140002, "CORE_BE_009", "CORE")

        self.assertEqual(self.fallback_ids({earlier_event, core_reprint, renamed_reprint}), [])

    def test_unlisted_hsj_cards_are_never_injected_into_a_format(self):
        self.add_hsj(999998, "BE_EVENT_999", "EVENT")
        self.add_hsj(999999, "UNRELATED_001", "EVENT")

        self.assertEqual(
            self.fallback_ids({self.expansion_dbf}),
            sorted(self.EVENT_CARDS.values()),
        )

    def test_non_collectible_record_is_never_injected_into_a_format(self):
        self.add_hsj(132663, "BE_EVENT_106", "EVENT", collectible=False)

        fallback = self.fallback_ids({self.expansion_dbf})

        self.assertNotIn("BE_EVENT_106", fallback)
        self.assertEqual(len(fallback), 4)


class OfficialExpansionRevealTest(unittest.TestCase):
    def setUp(self):
        metadata = patch.object(sync, "fetch_metadata_reference_cards", return_value=[])
        metadata.start()
        self.addCleanup(metadata.stop)

    def test_fetches_all_revealed_pages_with_optional_fields_missing(self):
        def fake_http_json(url, headers=None, data=None):
            self.assertEqual(urlparse(url).path, "/en-us/api/cards")
            query = parse_qs(urlparse(url).query)
            self.assertEqual(query["set"], ["reign-of-the-black-empire"])
            page = int(query.get("page", ["1"])[0])
            return {
                "cardCount": 2,
                "pageCount": 2,
                "page": page,
                "cards": [{
                    "id": 130000 + page,
                    "cardSetId": 1994,
                    "collectible": 1,
                    "name": f"Revealed {page}",
                }],
            }

        with patch.object(sync, "http_json", side_effect=fake_http_json):
            cards = sync.fetch_official_reveals("en_US")

        self.assertEqual(sorted(cards), [130001, 130002])
        self.assertNotIn("image", cards[130001])

    def test_rejects_wrong_set_without_publishing_a_partial_batch(self):
        payload = {
            "cardCount": 1,
            "pageCount": 1,
            "page": 1,
            "cards": [{"id": 130001, "cardSetId": 9999, "collectible": 1, "name": "Wrong set"}],
        }
        with patch.object(sync, "http_json", return_value=payload), self.assertRaises(RuntimeError):
            sync.fetch_official_reveals("en_US")

    def test_rejects_non_textual_public_name(self):
        payload = {
            "cardCount": 1,
            "pageCount": 1,
            "page": 1,
            "cards": [{"id": 130001, "cardSetId": 1994, "collectible": 1, "name": {"hidden": True}}],
        }
        with patch.object(sync, "http_json", return_value=payload), self.assertRaises(RuntimeError):
            sync.fetch_official_reveals("en_US")

    def test_english_only_reveal_keeps_russian_name_missing(self):
        english = {
            "id": 130001,
            "name": "Amitut",
            "image": "https://d15f34w2p8l1cc.cloudfront.net/hearthstone/card.png",
            "cardSetId": 1994,
            "classId": 5,
            "cardTypeId": 4,
            "collectible": 1,
        }
        standard = [{
            "class": {"id": 5, "slug": "priest"},
            "cardType": {"id": 4, "slug": "minion"},
        }]
        card = sync.make_reveal_card(130001, None, english, standard, {}, {})

        self.assertEqual(card["card_id"], "blizzard:130001")
        self.assertIsNone(card["name_ru"])
        self.assertEqual(card["name_en"], "Amitut")
        self.assertEqual(card["card_set"], "BE")
        self.assertEqual(card["class_slug"], "priest")
        self.assertEqual(card["image_url"], "https://d15f34w2p8l1cc.cloudfront.net/hearthstone/card.png")

    def test_preview_does_not_publish_unrevealed_hearthstonejson_fields(self):
        english = {"id": 130001, "name": "Amitut", "cardSetId": 1994, "collectible": 1}
        hsj_ru = {130001: {"id": "BE_001", "name": "Скрытое имя", "text": "Скрытый текст"}}
        hsj_en = {130001: {"id": "BE_001", "name": "Secret name", "text": "Secret rules"}}

        card = sync.make_reveal_card(130001, None, english, [], hsj_ru, hsj_en)

        self.assertEqual(card["card_id"], "BE_001")
        self.assertIsNone(card["name_ru"])
        self.assertIsNone(card["text_ru"])
        self.assertIsNone(card["text_en"])
        self.assertIsNone(card["image_url"])

    def test_preview_omits_unsafe_images_and_internal_text_suffix(self):
        card = sync.make_reveal_card(
            130001,
            {"id": 130001, "name": "Карта", "cardSetId": 1994, "collectible": 1,
             "image": "javascript:alert(1)", "cropImage": "http://example.test/crop.png",
             "text": "Открытый текст ~GAMEPLAY ASPROXY BE 997"},
            None, [], {}, {},
        )

        self.assertIsNone(card["image_url"])
        self.assertIsNone(card["crop_image_url"])
        self.assertEqual(card["text_ru"], "Открытый текст")

    def test_missing_reveal_fields_do_not_erase_earlier_values(self):
        incoming = {"name_ru": None, "text_ru": None, "image_url": None, "mana_cost": None, "multi_class_json": []}
        previous = {"name_ru": "Амитут", "text_ru": "Известный текст", "image_url": "https://example.test/old.png", "mana_cost": 0, "multi_class_json": "[2, 6]"}

        merged = sync.preserve_preview_fields(incoming, previous)

        self.assertEqual(merged, {**previous, "multi_class_json": [2, 6]})

    def test_standard_sync_adds_new_reveal_without_overwriting_playable_card(self):
        playable = {"id": 130001, "name": "Playable", "cardSetId": 1994, "collectible": 1, "text": "Game Data rules"}
        announced = {"id": 130002, "name": "Announced", "cardSetId": 1994, "collectible": 1}
        gallery_image = "https://d15f34w2p8l1cc.cloudfront.net/hearthstone/card.png"

        with ExitStack() as stack:
            stack.enter_context(patch.object(sync, "fetch_blizzard_cards", return_value={130001: playable}))
            stack.enter_context(patch.object(sync, "fetch_official_reveals", side_effect=lambda locale: {
                130001: {**playable, "image": gallery_image, "text": "Gallery rules"},
                130002: announced,
            }))
            stack.enter_context(patch.object(sync, "existing_card_id_by_dbf", return_value=None))
            stack.enter_context(patch.object(sync, "current_hash", return_value=None))
            stack.enter_context(patch.object(sync, "load_existing_preview_row", return_value=None))
            save = stack.enter_context(patch.object(sync, "save_card", return_value="changed"))
            formats = stack.enter_context(patch.object(sync, "save_format"))
            removed = stack.enter_context(patch.object(sync, "mark_removed", return_value=0))
            stats = sync.sync_format(object(), "standard", "us", "token", {}, {}, False)

        self.assertEqual([item.args[1]["dbf"] for item in save.call_args_list], [130001, 130002])
        available_card = save.call_args_list[0].args[1]
        self.assertEqual(available_card["card_set"], "BE")
        self.assertEqual(available_card["text_ru"], "Game Data rules")
        self.assertEqual(available_card["image_url"], gallery_image)
        self.assertEqual(available_card.get("source", sync.SOURCE), sync.SOURCE)
        self.assertIn("official_reveal_ru", available_card["source_payload"])
        self.assertEqual(available_card["source_hash"], sync.stable_hash(available_card["source_payload"]))
        self.assertEqual(stats["preview"], 1)
        self.assertEqual(formats.call_args_list[1].kwargs["availability_status"], "preview")
        self.assertEqual(removed.call_args.args[2], {"blizzard:130001", "blizzard:130002"})

    def test_revealed_card_in_standard_feed_without_expansion_set_is_still_preview(self):
        game_card = {"id": 130001, "name": "Game Data name", "collectible": 1, "text": "Public Game Data rules"}
        reveal = {"id": 130001, "name": "Gallery name", "cardSetId": 1994, "collectible": 1}

        with ExitStack() as stack:
            stack.enter_context(patch.object(sync, "fetch_blizzard_cards", return_value={130001: game_card}))
            stack.enter_context(patch.object(sync, "fetch_official_reveals", return_value={130001: reveal}))
            stack.enter_context(patch.object(sync, "existing_card_id_by_dbf", return_value="blizzard:130001"))
            stack.enter_context(patch.object(sync, "load_existing_preview_row", return_value=None))
            save = stack.enter_context(patch.object(sync, "save_card", return_value="changed"))
            formats = stack.enter_context(patch.object(sync, "save_format"))
            stack.enter_context(patch.object(sync, "mark_removed", return_value=0))
            stats = sync.sync_format(object(), "standard", "us", "token", {}, {}, False)

        saved = save.call_args.args[1]
        self.assertEqual(saved["card_set"], "BE")
        self.assertEqual(saved["text_ru"], "Public Game Data rules")
        self.assertEqual(saved["source"], sync.REVEAL_SOURCE)
        self.assertEqual(saved["source_payload"]["game_data_ru"], game_card)
        self.assertEqual(saved["source_hash"], sync.stable_hash(saved["source_payload"]))
        self.assertEqual(stats["preview"], 1)
        self.assertEqual(formats.call_args.kwargs["availability_status"], "preview")

    def test_wild_sync_keeps_public_gallery_art_on_shared_card(self):
        game_card = {"id": 130001, "name": "Shared card", "cardSetId": 1994, "collectible": 1}
        reveal = {**game_card, "image": "https://d15f34w2p8l1cc.cloudfront.net/hearthstone/card.png"}

        with ExitStack() as stack:
            stack.enter_context(patch.object(sync, "fetch_blizzard_cards", return_value={130001: game_card}))
            source = stack.enter_context(patch.object(sync, "fetch_official_reveals", return_value={130001: reveal}))
            stack.enter_context(patch.object(sync, "existing_card_id_by_dbf", return_value=None))
            stack.enter_context(patch.object(sync, "current_hash", return_value=None))
            save = stack.enter_context(patch.object(sync, "save_card", return_value="changed"))
            stack.enter_context(patch.object(sync, "save_format"))
            stack.enter_context(patch.object(sync, "mark_removed", return_value=0))
            sync.sync_format(object(), "standard", "us", "token", {}, {}, False)
            sync.sync_format(object(), "wild", "us", "token", {}, {}, False)

        self.assertEqual(source.call_count, 4)
        self.assertEqual(save.call_args.args[1]["image_url"], reveal["image"])
        self.assertEqual(save.call_args_list[0].args[1]["source_hash"], save.call_args_list[1].args[1]["source_hash"])

    def test_two_failed_reveal_locales_abort_before_removal(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(sync, "fetch_blizzard_cards", return_value={}))
            stack.enter_context(patch.object(sync, "fetch_official_reveals", side_effect=RuntimeError("source unavailable")))
            removed = stack.enter_context(patch.object(sync, "mark_removed"))
            with self.assertRaises(RuntimeError):
                sync.sync_format(object(), "standard", "us", "token", {}, {}, False)

        removed.assert_not_called()

    def test_mark_removed_never_deactivates_preview_rows(self):
        conn = FormatConnection(available=100, leaving=0)
        sync.mark_removed(conn, "standard", {"KNOWN_1"}, False)
        self.assertIn("availability_status = 'available'", conn.sql)


class FormatConnection:
    """DictCursor double: answers the removal preview, records the UPDATE."""

    def __init__(self, available, leaving):
        # MariaDB returns SUM() as Decimal; connect_db() uses DictCursor rows.
        self.counts = {"available": available, "leaving": Decimal(leaving)}
        self.sql = ""
        self.updates = 0
        self.rowcount = leaving

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, sql, params):
        self.sql = sql
        if sql.lstrip().startswith("UPDATE"):
            self.updates += 1

    def fetchone(self):
        return self.counts


class MassRemovalGuardTest(unittest.TestCase):
    def test_test_double_matches_the_production_cursor(self):
        with patch.object(sync.pymysql, "connect") as connect:
            sync.connect_db({"db": {"dsn": "mysql:host=db;dbname=generator", "user": "u", "password": "p"}})
        self.assertIs(connect.call_args.kwargs["cursorclass"], sync.DictCursor)

    def test_refuses_to_remove_a_large_share_of_a_format(self):
        conn = FormatConnection(available=1000, leaving=400)
        with self.assertRaises(sync.MassRemovalRefused):
            sync.mark_removed(conn, "standard", {"KNOWN_1"}, False)
        self.assertEqual(conn.updates, 0)

    def test_reviewed_rotation_can_remove_many_cards(self):
        conn = FormatConnection(available=1000, leaving=400)
        self.assertEqual(sync.mark_removed(conn, "standard", {"KNOWN_1"}, False, allow_mass_removal=True), 400)
        self.assertEqual(conn.updates, 1)

    def test_routine_removals_stay_automatic(self):
        conn = FormatConnection(available=1000, leaving=sync.mass_removal_limit(1000))
        sync.mark_removed(conn, "wild", {"KNOWN_1"}, False)
        self.assertEqual(conn.updates, 1)
        self.assertEqual(sync.mass_removal_limit(100), sync.MASS_REMOVAL_MIN_CARDS)

    def test_sync_format_passes_the_operator_override(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(sync, "fetch_blizzard_cards", return_value={}))
            stack.enter_context(patch.object(sync, "fetch_official_reveals", return_value={}))
            removed = stack.enter_context(patch.object(sync, "mark_removed", return_value=0))
            sync.sync_format(object(), "standard", "us", "token", {}, {}, False, allow_mass_removal=True)
        self.assertTrue(removed.call_args.args[4])


class BlizzardPaginationTest(unittest.TestCase):
    @staticmethod
    def page(page, pages=2, count=4, ids=None):
        ids = ids if ids is not None else [page * 10 + 1, page * 10 + 2]
        return {"cardCount": count, "pageCount": pages, "page": page, "cards": [{"id": card_id} for card_id in ids]}

    def fetch(self, responses):
        def fake_http_json(url, headers=None, data=None):
            page = int(parse_qs(urlparse(url).query)["page"][0])
            return responses[page - 1]

        with patch.object(sync, "http_json", side_effect=fake_http_json):
            return sync.fetch_blizzard_cards("standard", "ru_RU", "us", "token")

    def test_collects_every_page(self):
        self.assertEqual(sorted(self.fetch([self.page(1), self.page(2)])), [11, 12, 21, 22])

    def test_rejects_responses_without_pagination(self):
        for broken in ({"cards": [{"id": 1}]}, {"pageCount": 1}, ["not", "an", "object"], {"pageCount": "1", "cards": []}):
            with self.subTest(broken=broken), self.assertRaises(RuntimeError):
                self.fetch([broken])

    def test_rejects_a_missing_page_of_cards(self):
        with self.assertRaises(RuntimeError):
            self.fetch([self.page(1, count=600), self.page(2, count=600)])

    def test_rejects_pagination_that_changes_between_pages(self):
        with self.assertRaises(RuntimeError):
            self.fetch([self.page(1), self.page(2, pages=3)])


class FallbackIdConnection:
    """DictCursor double for the fallback-ID reconcile pass and its rename."""

    def __init__(self, rows, existing_ids=()):
        self.rows = [dict(row) for row in rows]
        self.existing_ids = set(existing_ids)
        self.renames = []
        self.rowcount = 0
        self._result = []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, sql, params=()):
        statement = " ".join(sql.split())
        if statement.startswith("SELECT card_id, dbf FROM constructed_cards WHERE card_id LIKE"):
            self._result = [row for row in self.rows if row["card_id"].startswith("blizzard:")]
        elif statement.startswith("SELECT dbf FROM constructed_cards WHERE card_id ="):
            self._result = [{"dbf": 1}] if params[0] in self.existing_ids else []
        elif statement.startswith("SELECT base_card_id FROM constructed_diamond_cards"):
            self._result = []
        elif statement.startswith("UPDATE constructed_cards SET card_id"):
            new_id, old_id, dbf = params
            matched = [row for row in self.rows if row["card_id"] == old_id and row["dbf"] == dbf]
            for row in matched:
                row["card_id"] = new_id
            self.renames.append((old_id, new_id))
            self.rowcount = len(matched)
        else:
            raise AssertionError(f"unexpected SQL: {statement}")

    def fetchall(self):
        return self._result

    def fetchone(self):
        return self._result[0] if self._result else None


class FallbackIdReconcileTest(unittest.TestCase):
    hsj = {129205: {"id": "BE_017t5", "dbfId": 129205}}

    def test_renames_a_released_token_kept_under_its_fallback_id(self):
        conn = FallbackIdConnection([{"card_id": "blizzard:129205", "dbf": 129205}])
        result = sync.reconcile_fallback_card_ids(conn, self.hsj, self.hsj, False)
        self.assertEqual(result, {"renamed": 1, "conflicts": []})
        self.assertEqual(conn.renames, [("blizzard:129205", "BE_017t5")])
        self.assertEqual(conn.rows[0]["card_id"], "BE_017t5")

    def test_keeps_the_fallback_until_both_locales_agree_on_one_id(self):
        rows = [{"card_id": "blizzard:129205", "dbf": 129205}, {"card_id": "blizzard:7", "dbf": 7}]
        conn = FallbackIdConnection(rows)
        english = {129205: {"id": "BE_017t9", "dbfId": 129205}}
        result = sync.reconcile_fallback_card_ids(conn, self.hsj, english, False)
        self.assertEqual(result["renamed"], 0)
        self.assertEqual(conn.renames, [])

    def test_never_overwrites_a_card_that_already_owns_the_real_id(self):
        conn = FallbackIdConnection([{"card_id": "blizzard:129205", "dbf": 129205}], existing_ids={"BE_017t5"})
        result = sync.reconcile_fallback_card_ids(conn, self.hsj, self.hsj, False)
        self.assertEqual(result["renamed"], 0)
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertEqual(conn.renames, [])

    def test_dry_run_reports_without_renaming(self):
        conn = FallbackIdConnection([{"card_id": "blizzard:129205", "dbf": 129205}])
        result = sync.reconcile_fallback_card_ids(conn, self.hsj, self.hsj, True)
        self.assertEqual(result["renamed"], 1)
        self.assertEqual(conn.renames, [])


class FailedRunLogTest(unittest.TestCase):
    def test_failed_import_keeps_an_error_run_after_rollback(self):
        events = []

        class Connection:
            def rollback(self):
                events.append("rollback")

            def commit(self):
                events.append("commit")

            def close(self):
                events.append("close")

        def finish_run(conn, run_id, stats, status="ok", error=None):
            events.append(("finish", run_id, status, error))

        with ExitStack() as stack:
            stack.enter_context(patch.object(sys, "argv", ["sync_constructed_cards.py", "--format", "standard"]))
            for name, value in (("ensure_schema", None), ("blizzard_token", ("us", "token")), ("fetch_hsj", {}), ("load_php_config", {})):
                stack.enter_context(patch.object(sync, name, return_value=value))
            stack.enter_context(patch.object(sync, "connect_db", return_value=Connection()))
            stack.enter_context(patch.object(sync, "start_run", side_effect=[1, 2]))
            stack.enter_context(patch.object(sync, "finish_run", side_effect=finish_run))
            stack.enter_context(patch.object(sync, "sync_format", side_effect=sync.MassRemovalRefused("too many")))
            with self.assertRaises(sync.MassRemovalRefused):
                sync.main()

        self.assertEqual(events, ["rollback", ("finish", 2, "error", "MassRemovalRefused: too many"), "commit", "close"])


if __name__ == "__main__":
    unittest.main()


class PatchImageOverrideTest(unittest.TestCase):
    def test_replaces_only_the_exact_stale_blizzard_render(self):
        stale = sync.PATCH_IMAGE_OVERRIDES["BE_009"]["stale_url"]
        image, override = sync.patch_image("BE_009", stale)
        self.assertEqual(image, "https://art.hearthstonejson.com/v1/render/latest/ruRU/512x/BE_009.png")
        self.assertIs(override, sync.PATCH_IMAGE_OVERRIDES["BE_009"])

    def test_expires_once_blizzard_publishes_a_new_render(self):
        fresh = "https://d15f34w2p8l1cc.cloudfront.net/hearthstone/" + "0" * 64 + ".png"
        self.assertEqual(sync.patch_image("BE_009", fresh), (fresh, None))
        self.assertEqual(sync.patch_image("BE_349", fresh), (fresh, None))

    def test_cards_without_override_keep_their_render(self):
        url = sync.PATCH_IMAGE_OVERRIDES["BE_009"]["stale_url"]
        self.assertEqual(sync.patch_image("TIME_713", url), (url, None))
