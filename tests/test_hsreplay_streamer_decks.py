"""HSReplay streamer decks: filters, per-format fallback and publication."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from app import hsreplay_streamer_decks as mod
from app.parser_control_schedule import _SCHEDULES as SCHEDULES
from app.sources import SOURCE_BY_ID

NOW = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
DECKSTRING = "AAECAaIHBoaoB4eoB4ioB4jZB4XrB5n3Bwz3nwTO/ga+hwfBlwfXlwftrAe0wQeN2gfP4AeAgwi4iwinkggAAA=="


def _iso(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")


def _row(
    *,
    streamer: str = "OtsunaTV",
    game_type: str = "BGT_RANKED_STANDARD",
    fmt: str = "FT_STANDARD",
    peak: int | None = 120,
    hours_ago: float = 1,
    games: int = 6,
    wins: int = 4,
    deckstring: str = DECKSTRING,
    shortid: str = "0ylpXSsJJ08jDTPn5lcczd",
) -> dict[str, Any]:
    rank = None if peak is None else {"rank": 51, "legend_rank": peak}
    return {
        "id": f"{streamer.lower()}:{shortid}:{fmt}:{game_type}",
        "streamer": {
            "slug": streamer.lower(),
            "display_name": streamer,
            "twitch_login": streamer.lower(),
            "language": "ru",
        },
        "deck": {
            "shortid": shortid,
            "deckstring": deckstring,
            "player_class": "ROGUE",
            "archetype_id": 151,
            "archetype_name": "Mill Rogue",
        },
        "format": fmt,
        "game_type": game_type,
        "games": games,
        "wins": wins,
        "winrate": 66.67,
        "peak_rank": rank,
        "latest_rank": rank,
        "floor_rank": {"rank": 48, "legend_rank": None},
        "first_played_at": _iso(hours_ago + 1),
        "last_played_at": _iso(hours_ago),
        "vod_url": "https://www.twitch.tv/videos/2950079461?t=0h48m0s",
    }


class NormalizeRowTest(unittest.TestCase):
    def _norm(
        self, row: Any, fmt: str = "standard"
    ) -> tuple[dict[str, Any] | None, str]:
        return mod.normalize_row(row, fmt, now=NOW)

    def test_ranked_top_legend_row_is_kept_with_public_fields(self) -> None:
        row, reason = self._norm(_row())
        self.assertEqual(reason, "")
        assert row is not None
        self.assertEqual(row["deck_code"], DECKSTRING)
        self.assertEqual(row["format"], "standard")
        self.assertEqual(row["archetype"], "Mill Rogue")
        self.assertEqual(row["streamer"], "OtsunaTV")
        self.assertEqual(row["twitch_url"], "https://www.twitch.tv/otsunatv")
        self.assertEqual(
            row["deck_url"], "https://hsreplay.net/decks/0ylpXSsJJ08jDTPn5lcczd/"
        )
        self.assertEqual((row["games"], row["wins"], row["losses"]), (6, 4, 2))
        self.assertEqual(row["winrate"], 66.7)
        self.assertEqual(row["peak_legend_rank"], 120)
        self.assertIsNone(row["worst_legend_rank"])
        self.assertEqual(row["last_played_at"], _iso(1))

    def test_rank_filter_matches_the_page_top_1000(self) -> None:
        self.assertIsNotNone(self._norm(_row(peak=1000))[0])
        self.assertEqual(self._norm(_row(peak=1001)), (None, "below_rank_filter"))
        self.assertEqual(self._norm(_row(peak=None)), (None, "below_rank_filter"))

    def test_unranked_games_are_dropped_outside_brawl(self) -> None:
        for game_type in (
            "BGT_FRIENDS",
            "BGT_CASUAL_STANDARD",
            "BGT_RANKED_WILD",
            "BGT_RANKED_TWIST",
        ):
            self.assertEqual(
                self._norm(_row(game_type=game_type)), (None, "not_ranked")
            )
        wild, _ = self._norm(_row(game_type="BGT_RANKED_WILD", fmt="FT_WILD"), "wild")
        self.assertIsNotNone(wild)

    def test_overlong_deckstring_and_future_time_are_rejected(self) -> None:
        self.assertEqual(
            self._norm(_row(deckstring="A" * 401)), (None, "invalid_deck_code")
        )
        self.assertEqual(self._norm(_row(hours_ago=-0.5)), (None, "invalid_time"))
        self.assertIsNotNone(self._norm(_row(hours_ago=-0.1))[0])

    def test_brawl_keeps_every_rank_but_only_brawl_games(self) -> None:
        row, _ = self._norm(
            _row(game_type="BGT_TAVERNBRAWL", fmt="FT_WILD", peak=None), "brawl"
        )
        assert row is not None
        self.assertEqual(row["format"], "brawl")
        self.assertEqual(row["deck_format"], "FT_WILD")
        self.assertIsNone(row["peak_legend_rank"])
        self.assertEqual(self._norm(_row(), "brawl"), (None, "wrong_game_type"))

    def test_old_and_malformed_rows_are_dropped(self) -> None:
        self.assertEqual(self._norm(_row(hours_ago=73)), (None, "outside_window"))
        self.assertEqual(
            self._norm(_row(deckstring="not a deck")), (None, "invalid_deck_code")
        )
        self.assertEqual(self._norm({"deck": None}), (None, "invalid_row"))
        bad_time = _row()
        bad_time["last_played_at"] = "yesterday"
        self.assertEqual(self._norm(bad_time), (None, "invalid_time"))

    def test_untrusted_links_are_not_passed_through(self) -> None:
        raw = _row(shortid="../../evil")
        raw["vod_url"] = "javascript:alert(1)"
        raw["streamer"]["twitch_login"] = "bad login/<x>"
        row, _ = self._norm(raw)
        assert row is not None
        self.assertEqual(row["deck_url"], mod.PAGE_URL)
        self.assertEqual(row["vod_url"], "")
        self.assertEqual(row["twitch_url"], "")

    def test_wins_never_exceed_games(self) -> None:
        row, _ = self._norm(_row(games=2, wins=5))
        assert row is not None
        self.assertEqual((row["wins"], row["losses"]), (2, 0))


class RefreshTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {"HS_API_DATA_DIR": self._tmp.name})
        self._env.start()
        self.saved: dict[str, Any] = {}
        self.statuses: list[dict[str, Any]] = []
        self.previous: dict[str, Any] | None = None
        patches = [
            patch.object(
                mod,
                "save_dataset",
                side_effect=lambda sid, p: self.saved.update({sid: p}),
            ),
            patch.object(
                mod, "save_status", side_effect=lambda sid, p: self.statuses.append(p)
            ),
            patch.object(mod, "load_dataset", side_effect=lambda sid: self.previous),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def _run(self, responses: dict[str, Any]) -> dict[str, Any]:
        calls: list[str] = []

        async def fetch(url: str, cache_key: str) -> dict[str, Any]:
            calls.append(url)
            value = responses[url.rsplit("=", 1)[1]]
            if isinstance(value, Exception):
                raise value
            return {"data": value}

        result = asyncio.run(mod.refresh_hsreplay_streamer_decks(fetch=fetch, now=NOW))
        self.assertEqual(len(calls), 3)
        return result

    def _rows(self) -> list[dict[str, Any]]:
        return self.saved[mod.SOURCE_ID]["data"]["structured"]["rows"]

    def test_all_formats_published_newest_first(self) -> None:
        result = self._run(
            {
                "FT_STANDARD": [
                    _row(hours_ago=5),
                    _row(streamer="Second", hours_ago=1),
                    _row(peak=3000),
                ],
                "FT_WILD": [_row(game_type="BGT_RANKED_WILD", fmt="FT_WILD", peak=7)],
                "TAVERN_BRAWL": [_row(game_type="BGT_TAVERNBRAWL", peak=None)],
            }
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["formats"], {"standard": 2, "wild": 1, "brawl": 1})
        rows = [row for row in self._rows() if row["format"] == "standard"]
        self.assertEqual([row["streamer"] for row in rows], ["Second", "OtsunaTV"])
        structured = self.saved[mod.SOURCE_ID]["data"]["structured"]
        self.assertEqual(structured["type"], "hsreplay_streamer_decks")
        self.assertEqual(
            structured["formats"]["standard"]["skipped"], {"below_rank_filter": 1}
        )
        self.assertEqual(self.statuses[-1]["state"], "ok")

    def test_failed_format_keeps_previous_rows_and_reports_partial(self) -> None:
        old_wild, _ = mod.normalize_row(
            _row(game_type="BGT_RANKED_WILD", fmt="FT_WILD", hours_ago=2),
            "wild",
            now=NOW,
        )
        expired_wild, _ = mod.normalize_row(
            _row(game_type="BGT_RANKED_WILD", fmt="FT_WILD", hours_ago=10),
            "wild",
            now=NOW,
        )
        assert old_wild and expired_wild
        expired_wild["last_played_at"] = _iso(80)
        self.previous = {
            "fetched_at": _iso(1),
            "data": {
                "structured": {
                    "type": "hsreplay_streamer_decks",
                    "rows": [old_wild, expired_wild],
                }
            },
        }
        result = self._run(
            {
                "FT_STANDARD": [_row()],
                "FT_WILD": RuntimeError("HTTP 503"),
                "TAVERN_BRAWL": [],
            }
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["published"])
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["failed_formats"], ["wild"])
        wild = [row for row in self._rows() if row["format"] == "wild"]
        self.assertEqual([row["last_played_at"] for row in wild], [_iso(2)])
        self.assertIn("HTTP 503", self.statuses[-1]["last_refresh_error"])

    def test_empty_standard_is_a_fault_but_empty_brawl_is_not(self) -> None:
        result = self._run({"FT_STANDARD": [], "FT_WILD": [], "TAVERN_BRAWL": []})
        self.assertEqual(result["failed_formats"], ["standard"])
        self.assertTrue(result["published"])

    def test_schema_drift_keeps_previous_rows_instead_of_a_thin_list(self) -> None:
        kept, _ = mod.normalize_row(_row(hours_ago=2), "standard", now=NOW)
        assert kept is not None
        self.previous = {
            "data": {"structured": {"type": "hsreplay_streamer_decks", "rows": [kept]}}
        }
        renamed = [_row() for _ in range(4)]
        for raw in renamed:
            raw["deck"]["deck_string"] = raw["deck"].pop("deckstring")
        result = self._run(
            {
                "FT_STANDARD": renamed + [_row(streamer="Ok")],
                "FT_WILD": [],
                "TAVERN_BRAWL": [],
            }
        )
        self.assertEqual(result["failed_formats"], ["standard"])
        self.assertIn("expected schema", self.statuses[-1]["last_refresh_error"])
        self.assertEqual([row["streamer"] for row in self._rows()], ["OtsunaTV"])

    def test_standard_without_usable_rows_is_a_fault(self) -> None:
        result = self._run(
            {"FT_STANDARD": [_row(peak=5000)], "FT_WILD": [], "TAVERN_BRAWL": []}
        )
        self.assertEqual(result["failed_formats"], ["standard"])
        self.assertIn("no usable rows", self.statuses[-1]["last_refresh_error"])

    def test_slow_format_is_bounded_and_others_still_publish(self) -> None:
        async def fetch(url: str, cache_key: str) -> dict[str, Any]:
            if url.endswith("FT_WILD"):
                await asyncio.sleep(5)
            return {"data": [_row()] if url.endswith("FT_STANDARD") else []}

        with patch.object(mod, "FORMAT_TIMEOUT_SECONDS", 0.05):
            result = asyncio.run(
                mod.refresh_hsreplay_streamer_decks(fetch=fetch, now=NOW)
            )
        self.assertEqual(result["failed_formats"], ["wild"])
        self.assertIn("TimeoutError", self.statuses[-1]["last_refresh_error"])
        self.assertTrue(result["published"])

    def test_second_run_is_skipped_while_the_source_is_locked(self) -> None:
        from app.resource_locks import ResourceLockSet

        holder = ResourceLockSet([mod.SOURCE_ID], metadata={"operation": "test"})
        holder.acquire()
        try:
            result = asyncio.run(
                mod.refresh_hsreplay_streamer_decks(fetch=None, now=NOW)
            )
        finally:
            holder.release()
        self.assertFalse(result["published"])
        self.assertEqual(self.saved, {})

    def test_nothing_is_published_when_every_format_fails(self) -> None:
        self.previous = {"fetched_at": _iso(3)}
        error = RuntimeError("blocked")
        result = self._run(
            {"FT_STANDARD": error, "FT_WILD": error, "TAVERN_BRAWL": error}
        )
        self.assertFalse(result["published"])
        self.assertEqual(result["state"], "fetch_error")
        self.assertNotIn(mod.SOURCE_ID, self.saved)
        self.assertTrue(self.statuses[-1]["serving_cached_dataset"])
        self.assertEqual(self.statuses[-1]["fetched_at"], _iso(3))
        self.assertEqual(result["fetched_at"], _iso(3))
        self.assertTrue(result["serving_cached_dataset"])
        self.assertEqual(result["last_refresh_at"], self.statuses[-1]["last_refresh_at"])

    def test_failed_first_attempt_does_not_create_an_observation(self) -> None:
        error = RuntimeError("unavailable")
        result = self._run(
            {"FT_STANDARD": error, "FT_WILD": error, "TAVERN_BRAWL": error}
        )
        self.assertNotIn(mod.SOURCE_ID, self.saved)
        self.assertFalse(result["published"])
        for entry in (result, self.statuses[-1]):
            self.assertIsNone(entry["fetched_at"])
            self.assertTrue(entry["last_refresh_at"])
            self.assertFalse(entry["serving_cached_dataset"])
            self.assertEqual(entry["failure_reason_code"], "unavailable")


class DefaultFetchTest(unittest.TestCase):
    """The scheduled read uses only the local FlareSolverr (free, no proxy)."""

    def test_json_inside_browser_pre_is_decoded(self) -> None:
        body = '<html><head><style>pre{}</style></head><body><pre>[{"id": "x"}]</pre></body></html>'
        with (
            patch(
                "app.hsreplay_client.fetch_text_via_flaresolverr",
                new=AsyncMock(return_value=body),
            ) as solver,
            patch("app.hsreplay_client._fetch_text_via_scrape_do") as scrape_do,
        ):
            payload = asyncio.run(mod._default_fetch(mod.format_url("FT_WILD"), "key"))
        self.assertEqual(payload, {"data": [{"id": "x"}]})
        self.assertEqual(solver.call_args.kwargs["source_id"], mod.SOURCE_ID)
        scrape_do.assert_not_called()

    def test_challenge_page_is_an_error(self) -> None:
        challenge = AsyncMock(return_value="<html>Just a moment</html>")
        with (
            patch("app.hsreplay_client.fetch_text_via_flaresolverr", new=challenge),
            self.assertRaises(ValueError),
        ):
            asyncio.run(mod._default_fetch(mod.format_url("FT_WILD"), "key"))


class RegistrationTest(unittest.TestCase):
    def test_source_and_schedule_are_registered(self) -> None:
        source = SOURCE_BY_ID[mod.SOURCE_ID]
        self.assertEqual(source.kind, "pipeline")
        self.assertEqual(source.category, "streamer_decks")
        spec = next(
            item for item in SCHEDULES if item.id == "refresh-hsreplay-streamer-decks"
        )
        self.assertEqual(spec.source_ids, frozenset({mod.SOURCE_ID}))
        self.assertEqual(len(spec.local_times), 96)


if __name__ == "__main__":
    unittest.main()
