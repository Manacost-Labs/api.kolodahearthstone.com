from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from app.main import app

client = TestClient(app)


HSGURU_TABLE = """
<html><body><table>
  <thead><tr>
    <th>Archetype</th><th>Winrate</th><th>Popularity</th>
    <th>Turns</th><th>Duration</th><th>Climbing Speed</th>
  </tr></thead>
  <tbody>
    <tr><td>Big Shaman</td><td>55.4%</td><td>1.7% (5,321)</td><td>8.2</td><td>7.6 min</td><td>+2.4</td></tr>
    <tr><td>Quest Mage</td><td>51.1%</td><td>0.8% (742)</td><td>9.1</td><td>8.0 min</td><td>+0.4</td></tr>
  </tbody>
</table></body></html>
"""

EMPTY_HSGURU_TABLE = """
<html><body><table>
  <thead><tr>
    <th>Archetype</th><th>Winrate</th><th>Popularity</th>
    <th>Turns</th><th>Duration</th><th>Climbing Speed</th>
  </tr></thead>
  <tbody></tbody>
</table></body></html>
"""


def _valid_meta_row(archetype: str = "Quest Mage", games: int = 742) -> dict:
    return {
        "archetype": archetype,
        "winrate": 51.1,
        "popularity": 0.8,
        "games": games,
        "turns": 9.1,
        "duration_minutes": 8.0,
        "climbing_speed": 0.4,
    }


def _valid_current_row(format_name: str, period: str) -> dict:
    format_id = 2 if format_name == "standard" else 1
    source_url = (
        "https://www.hsguru.com/meta?"
        f"format={format_id}&rank=all&period={period}&min_games=50"
    )
    return {
        "format": format_name,
        "format_id": format_id,
        "archetype": f"Current {format_name}",
        "games": 100,
        "winrate": 51.1,
        "popularity_pct": 0.8,
        "avg_turns": 9.1,
        "avg_duration_minutes": 8.0,
        "climbing_speed_stars_per_hour": 0.4,
        "period": period,
        "rank": "all",
        "source_url": source_url,
        "archetype_url": f"https://www.hsguru.com/archetype/Current-{format_name}",
        "decks_url": f"https://www.hsguru.com/decks?format={format_id}",
        "decks": [],
    }


def _valid_current_acquisition(format_name: str, rows: int = 1) -> dict:
    return {
        "format": format_name,
        "backend": "firecrawl",
        "request_credits": 1,
        "rows": rows,
        "duplicate_rows_merged": 0,
        "duplicate_groups": [],
    }


def test_matrix_has_600_remote_slices_and_nine_local_min_game_filters() -> None:
    from app.hsguru_meta_matrix import MIN_GAMES, iter_slice_specs

    specs = list(iter_slice_specs())

    assert MIN_GAMES == (10, 25, 50, 100, 250, 500, 1000, 2500, 5000)
    assert 7500 not in MIN_GAMES
    # Any Player and both coin sides for every rank: 2 formats x 10 periods x
    # 10 ranks x 3 coins.
    assert len(specs) == 600
    assert len({spec.key for spec in specs}) == 600
    # One request per slice serves every local view down to 10 games.
    assert all(
        parse_qs(urlparse(spec.url).query)["min_games"] == ["10"] for spec in specs
    )
    assert all("7500" not in spec.url for spec in specs)
    assert {spec.period for spec in specs} == {
        "past_3_hours",
        "past_6_hours",
        "past_day",
        "past_3_days",
        "past_week",
        "past_2_weeks",
        "past_30_days",
        "patch_36.6.3",
        "black_empire",
        "black_empire_ban",
    }
    assert {spec.rank for spec in specs} == {
        "all",
        "bronze_plat",
        "diamond",
        "diamond_4to1",
        "diamond_to_legend",
        "legend",
        "top_5k",
        "top_legend",
        "top_500",
        "top_100",
    }
    assert {spec.coin for spec in specs} == {"any_player", "on_coin", "going_first"}
    assert all(
        "player_has_coin=" not in spec.url
        for spec in specs
        if spec.coin == "any_player"
    )
    assert all(
        "player_has_coin=yes" in spec.url for spec in specs if spec.coin == "on_coin"
    )
    assert all(
        "player_has_coin=no" in spec.url for spec in specs if spec.coin == "going_first"
    )
    assert {spec.rank for spec in specs if spec.coin != "any_player"} == {
        spec.rank for spec in specs
    }


def test_hsguru_table_parser_preserves_game_count_for_local_filtering() -> None:
    from app.hsguru_meta_matrix import parse_meta_rows

    rows = parse_meta_rows(HSGURU_TABLE)

    assert rows == [
        {
            "archetype": "Big Shaman",
            "winrate": 55.4,
            "popularity": 1.7,
            "games": 5321,
            "turns": 8.2,
            "duration_minutes": 7.6,
            "climbing_speed": 2.4,
        },
        {
            "archetype": "Quest Mage",
            "winrate": 51.1,
            "popularity": 0.8,
            "games": 742,
            "turns": 9.1,
            "duration_minutes": 8.0,
            "climbing_speed": 0.4,
        },
    ]


def test_hsguru_table_parser_maps_statistics_by_header_not_column_position() -> None:
    from app.hsguru_meta_matrix import parse_meta_rows

    reordered = """
    <table><thead><tr>
      <th>Popularity</th><th>Archetype</th><th>Climbing Speed</th>
      <th>Duration</th><th>Winrate↓</th><th>Turns</th>
    </tr></thead><tbody><tr>
      <td>1.7% (5,321)</td><td>Big Shaman</td><td>+2.4⭐/h</td>
      <td>7.6 min</td><td>55.4</td><td>8.2</td>
    </tr></tbody></table>
    """

    assert parse_meta_rows(reordered) == [
        {
            "archetype": "Big Shaman",
            "winrate": 55.4,
            "popularity": 1.7,
            "games": 5321,
            "turns": 8.2,
            "duration_minutes": 7.6,
            "climbing_speed": 2.4,
        }
    ]


def test_hsguru_table_parser_rejects_incomplete_statistics() -> None:
    from app.hsguru_meta_matrix import parse_meta_rows

    broken = HSGURU_TABLE.replace("<td>55.4%</td>", "<td>—</td>", 1)

    with pytest.raises(ValueError, match="invalid statistics"):
        parse_meta_rows(broken)


def test_hsguru_table_parser_merges_same_identity_duplicate_archetypes() -> None:
    from app.hsguru_meta_matrix import parse_meta_table

    duplicated = """
    <table><thead><tr>
      <th>Archetype</th><th>Winrate</th><th>Popularity</th>
      <th>Turns</th><th>Duration</th><th>Climbing Speed</th>
    </tr></thead><tbody>
      <tr>
        <td class="decklist-info deathknight"><a href="/archetype/Thal%27ena%20DK?period=past_week&amp;rank=all">Thal'ena DK</a></td>
        <td>41.1</td><td>0.1% (3378)</td><td>8.8</td><td>8.8</td><td>-1.22⭐/h</td>
      </tr>
      <tr>
        <td class="decklist-info deathknight"><a href="https://www.hsguru.com/archetype/Thal%27ena%20DK?rank=all&amp;period=past_week">Thal'ena DK</a></td>
        <td>26.9</td><td>0.0% (145)</td><td>9.1</td><td>8.6</td><td>-3.21⭐/h</td>
      </tr>
    </tbody></table>
    """

    parsed = parse_meta_table(duplicated)

    assert len(parsed.rows) == 1
    assert parsed.rows[0] == {
        "archetype": "Thal'ena DK",
        "winrate": pytest.approx(40.515555),
        "popularity": pytest.approx(0.1),
        "games": 3523,
        "turns": pytest.approx(8.812347),
        "duration_minutes": pytest.approx(8.791768),
        "climbing_speed": pytest.approx(-1.301904),
    }
    assert parsed.duplicate_rows_merged == 1
    assert parsed.duplicate_groups == [
        {
            "archetype": "Thal'ena DK",
            "rows": 2,
            "games": 3523,
            "class": "deathknight",
            "source_url": (
                "https://www.hsguru.com/archetype/Thal%27ena%20DK"
                "?period=past_week&rank=all"
            ),
        }
    ]


def test_hsguru_table_parser_rejects_same_name_with_different_identity() -> None:
    from app.hsguru_meta_matrix import HSGuruMetaDataError, parse_meta_rows

    ambiguous = """
    <table><thead><tr>
      <th>Archetype</th><th>Winrate</th><th>Popularity</th>
      <th>Turns</th><th>Duration</th><th>Climbing Speed</th>
    </tr></thead><tbody>
      <tr>
        <td class="decklist-info deathknight"><a href="/archetype/thalena-one">Thal'ena DK</a></td>
        <td>41.1</td><td>0.1% (3378)</td><td>8.8</td><td>8.8</td><td>-1.22</td>
      </tr>
      <tr>
        <td class="decklist-info deathknight"><a href="/archetype/thalena-two">Thal'ena DK</a></td>
        <td>26.9</td><td>0.0% (145)</td><td>9.1</td><td>8.6</td><td>-3.21</td>
      </tr>
    </tbody></table>
    """

    with pytest.raises(
        HSGuruMetaDataError, match="conflicting identities.*Thal'ena DK"
    ):
        parse_meta_rows(ambiguous)


def test_hsguru_table_parser_distinguishes_missing_from_empty_table() -> None:
    from app.hsguru_meta_matrix import HSGuruMetaSchemaError, parse_meta_rows

    with pytest.raises(HSGuruMetaSchemaError, match="meta table was not found"):
        parse_meta_rows("<html><body><p>Cloudflare challenge</p></body></html>")

    empty = """
    <table><thead><tr>
      <th>Archetype</th><th>Winrate</th><th>Popularity</th>
      <th>Turns</th><th>Duration</th><th>Climbing Speed</th>
    </tr></thead><tbody></tbody></table>
    """
    assert parse_meta_rows(empty) == []


@pytest.mark.parametrize(
    ("rank", "period", "expected"),
    [
        ("top_100", "past_day", True),
        ("top_500", "past_3_days", True),
        ("top_100", "past_week", False),
        ("top_legend", "past_day", False),
        ("legend", "past_week", False),
        ("top_legend", "past_3_hours", True),
        ("legend", "past_6_hours", True),
        ("all", "past_3_hours", False),
        ("all", "past_6_hours", False),
        ("top_100", "past_30_days", False),
        ("top_100", "black_empire", False),
    ],
)
def test_empty_base_slice_policy_is_an_explicit_sparse_rank_allowlist(
    rank: str,
    period: str,
    expected: bool,
) -> None:
    from app.hsguru_meta_matrix import SliceSpec, _empty_base_slice_allowed

    spec = SliceSpec(
        "standard",
        rank,
        period,
        "any_player",
        f"standard|{rank}|{period}|any_player",
        "https://www.hsguru.com/meta",
    )

    assert _empty_base_slice_allowed(spec) is expected


def test_current_archetypes_reuse_cached_deck_catalog_without_scraping() -> None:
    from app.hsguru_meta_matrix import enrich_current_rows_with_cached_decks

    rows = [
        {
            "format": "wild",
            "archetype": "Thief Priest",
            "games": 31959,
            "decks": [],
        }
    ]
    builds = [
        {
            "archetype": "Thief Priest",
            "format": "Wild",
            "deck_code": "AAECAa0GAValidDeckCodeOne",
            "games": 250,
            "win_rate": 58.1,
            "url": "https://www.hsguru.com/deck/1",
        },
        {
            "archetype": "Thief Priest",
            "format": "Wild",
            "deck_code": "AAECAa0GAValidDeckCodeTwo",
            "games": 900,
            "win_rate": 61.2,
            "url": "https://www.hsguru.com/deck/2",
        },
    ]

    with patch(
        "app.hsguru_meta_matrix.cached_hsguru_catalog_decks",
        return_value=builds,
    ):
        enrich_current_rows_with_cached_decks(
            rows,
            sample_period="patch_36.2.0",
        )

    assert rows[0]["has_decks"] is True
    assert rows[0]["deck_count"] == 2
    assert [deck["games"] for deck in rows[0]["decks"]] == [900, 250]
    assert all(deck["sample_rank"] == "all" for deck in rows[0]["decks"])
    assert all(deck["sample_period"] == "patch_36.2.0" for deck in rows[0]["decks"])


def test_deck_catalog_refresh_can_rejoin_builds_without_refetching_meta() -> None:
    from app.hsguru_meta_matrix import refresh_current_catalog_deck_join

    dataset = {
        "source_id": "hsguru_meta_matrix",
        "data": {
            "structured": {
                "schema_version": 6,
                "current_catalog": {
                    "criteria": {"period": "patch_36.2.0"},
                    "archetypes": [
                        {
                            "format": "standard",
                            "archetype": "Face Hunter",
                            "games": 1000,
                            "decks": [],
                        }
                    ],
                },
            }
        },
    }

    def attach(rows, _cached, *, sample_period):
        assert sample_period == "patch_36.2.0"
        rows[0]["decks"] = [{"deck_code": "AAECAValidDeckCode"}]
        rows[0]["deck_count"] = 1
        rows[0]["has_decks"] = True

    with (
        patch("app.hsguru_meta_matrix.load_dataset", return_value=dataset),
        patch(
            "app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks",
            side_effect=attach,
        ),
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
    ):
        result = refresh_current_catalog_deck_join()

    assert result["with_decks"] == 1
    assert result["decks"] == 1
    assert result["coverage"]["standard"]["games"] == 1000
    assert dataset["data"]["structured"]["schema_version"] == 7
    assert (
        dataset["data"]["structured"]["current_catalog"]["deck_catalog"][
            "sample_period"
        ]
        == "patch_36.2.0"
    )
    save_dataset.assert_called_once_with("hsguru_meta_matrix", dataset)


def test_deck_catalog_join_skips_while_matrix_resource_is_locked(tmp_path) -> None:
    from app.hsguru_meta_matrix import refresh_current_catalog_deck_join
    from app.resource_locks import ResourceLockSet

    lock_dir = tmp_path / ".locks"
    with ResourceLockSet(
        ["hsguru_meta_matrix"],
        lock_dir=lock_dir,
        metadata={"run_id": "matrix-owner"},
    ):
        with (
            patch("app.resource_locks.data_dir", return_value=tmp_path),
            patch("app.hsguru_meta_matrix.load_dataset") as load_dataset,
            patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        ):
            result = refresh_current_catalog_deck_join()

    assert result["ok"] is True
    assert result["joined"] is False
    assert result["state"] == "locked"
    assert result["skipped"] is True
    assert result["locked_resource"] == "hsguru_meta_matrix"
    assert result["owner"]["run_id"] == "matrix-owner"
    load_dataset.assert_not_called()
    save_dataset.assert_not_called()


def test_refresh_publishes_one_unified_dataset_after_600_firecrawl_pages() -> None:
    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import refresh_hsguru_meta_matrix

    calls: list[str] = []

    async def scrape(spec):
        calls.append(spec.url)
        return FirecrawlScrape(
            html=HSGURU_TABLE,
            markdown="",
            screenshot=None,
            metadata={"creditsUsed": 1},
            status_code=200,
            final_url=spec.url,
        )

    async def scrape_current(format_name, period):
        return [
            {
                "format": format_name,
                "format_id": 2 if format_name == "standard" else 1,
                "archetype": "Quest Mage",
                "games": 742,
                "winrate": 51.1,
                "popularity_pct": 0.8,
                "avg_turns": 9.1,
                "avg_duration_minutes": 8.0,
                "climbing_speed_stars_per_hour": 0.4,
                "period": period,
                "rank": "all",
                "decks": [],
            }
        ], {
            "format": format_name,
            "backend": "firecrawl",
            "request_credits": 1,
            "rows": 1,
        }

    async def discover_patch(_cached):
        return "patch_36.0.3", None

    with (
        patch("app.hsguru_meta_matrix.load_dataset", return_value=None),
        patch(
            "app.hsguru_meta_matrix.resolve_current_patch_period",
            return_value="patch_36.0.3",
        ),
        patch("app.hsguru_meta_matrix._record_current_history"),
        patch("app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks"),
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status") as save_status,
    ):
        result = asyncio.run(
            refresh_hsguru_meta_matrix(
                concurrency=5,
                attempts=1,
                scrape=scrape,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
            )
        )

    assert result["ok"] is True
    assert result["base_slices"] == 600
    assert result["logical_slices"] == 5400
    assert result["firecrawl_credits_used"] == 602
    assert result["current_catalog_archetypes"] == 2
    assert len(calls) == 600
    save_dataset.assert_called_once()
    dataset = save_dataset.call_args.args[1]
    assert dataset["data"]["structured"]["dimensions"]["min_games"] == [
        10,
        25,
        50,
        100,
        250,
        500,
        1000,
        2500,
        5000,
    ]
    assert dataset["data"]["structured"]["dimensions"]["coins"] == [
        "any_player",
        "on_coin",
        "going_first",
    ]
    assert dataset["data"]["structured"]["current_catalog"]["criteria"] == {
        "period": "patch_36.0.3",
        "rank": "all",
        "minimum_games": 10,
        "formats": ["standard", "wild"],
    }
    # The Bans catalog comes from the matrix slices without another request.
    ban_catalog = dataset["data"]["structured"]["period_catalogs"]["black_empire_ban"]
    assert ban_catalog["criteria"]["period"] == "black_empire_ban"
    assert {row["format"] for row in ban_catalog["archetypes"]} == {"standard", "wild"}
    assert all(row["period"] == "black_empire_ban" for row in ban_catalog["archetypes"])
    save_status.assert_called_once()
    status = save_status.call_args.args[1]
    assert status["rows_total"] == 5400
    assert status["base_slices"] == 600
    assert status["fresh_base_slices"] == 600
    assert status["cached_base_slices"] == 0


def test_matrix_slice_uses_shared_provider_cascade_once_in_exact_order() -> None:
    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import SliceSpec, _default_scrape

    spec = SliceSpec(
        "standard",
        "legend",
        "past_day",
        "any_player",
        "standard|legend|past_day|any_player",
        "https://www.hsguru.com/meta?format=2&rank=legend&period=past_day",
    )
    fallback_result = FirecrawlScrape(
        html=HSGURU_TABLE,
        markdown="",
        screenshot=None,
        metadata={"backend": "scrapfly", "scrapflyCreditsUsed": 3},
        status_code=200,
        final_url=spec.url,
    )
    provider_calls: list[str] = []

    def fail_scrape_do(*_args, **_kwargs):
        provider_calls.append("scrape_do")
        raise RuntimeError("Scrape.do unavailable")

    def fail_firecrawl(*_args, **_kwargs):
        provider_calls.append("firecrawl")
        raise RuntimeError("Firecrawl unavailable")

    def use_scrapfly(*_args, **_kwargs):
        provider_calls.append("scrapfly")
        return fallback_result

    with (
        patch("app.firecrawl_backend.scrape_do_token", return_value="configured"),
        patch("app.firecrawl_backend.scrapfly_configured", return_value=True),
        patch(
            "app.firecrawl_backend._scrape_via_scrape_do",
            side_effect=fail_scrape_do,
        ) as scrape_do,
        patch(
            "app.firecrawl_backend._scrape_via_firecrawl",
            side_effect=fail_firecrawl,
        ) as firecrawl,
        patch(
            "app.firecrawl_backend._scrape_via_scrapfly",
            side_effect=use_scrapfly,
        ) as scrapfly,
        patch(
            "app.hsguru_meta_matrix.scrape_url",
            new=AsyncMock(side_effect=RuntimeError("legacy direct call")),
            create=True,
        ) as direct_scrape_do,
        patch(
            "app.hsguru_meta_matrix.scrape_do_token",
            return_value="configured",
            create=True,
        ),
    ):
        result = asyncio.run(_default_scrape(spec))

    assert result.backend == "scrapfly"
    assert provider_calls == ["scrape_do", "firecrawl", "scrapfly"]
    assert scrape_do.call_count == 1
    assert firecrawl.call_count == 1
    assert scrapfly.call_count == 1
    direct_scrape_do.assert_not_awaited()


def test_current_page_does_not_repeat_paid_providers_after_shared_cascade_fails() -> (
    None
):
    from app.hsguru_meta_matrix import _scrape_current_page

    with (
        patch(
            "app.hsguru_meta_matrix.scrape_source_with_options",
            new=AsyncMock(side_effect=RuntimeError("all shared providers failed")),
        ) as cascade,
        patch(
            "app.hsguru_meta_matrix.scrape_url",
            new=AsyncMock(side_effect=RuntimeError("legacy direct retry")),
            create=True,
        ) as direct_scrape_do,
        patch(
            "app.hsguru_meta_matrix.scrape_do_token",
            return_value="configured",
            create=True,
        ),
        pytest.raises(RuntimeError, match="all shared providers failed"),
    ):
        asyncio.run(_scrape_current_page("wild", "patch_36.0.3"))

    cascade.assert_awaited_once()
    direct_scrape_do.assert_not_awaited()


def test_duplicate_matrix_refresh_is_skipped_before_heartbeat_or_storage(
    tmp_path,
) -> None:
    from app.hsguru_meta_matrix import SOURCE_ID, refresh_hsguru_meta_matrix
    from app.job_run import JobRunContext
    from app.resource_locks import ResourceLockSet

    lock_dir = tmp_path / ".locks"
    with (
        ResourceLockSet(
            [SOURCE_ID],
            lock_dir=lock_dir,
            metadata={"run_id": "existing-run"},
        ),
        patch("app.resource_locks.data_dir", return_value=tmp_path),
        patch.object(
            JobRunContext,
            "start",
            side_effect=AssertionError("heartbeat must not start"),
        ) as start_run,
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status") as save_status,
    ):
        result = asyncio.run(refresh_hsguru_meta_matrix())

    assert result["ok"] is True
    assert result["published"] is False
    assert result["source_id"] == SOURCE_ID
    assert result["state"] == "locked"
    assert result["skipped"] is True
    assert result["reason"] == "resource_locked"
    assert result["locked_resource"] == SOURCE_ID
    assert result["owner"]["run_id"] == "existing-run"
    start_run.assert_not_called()
    save_dataset.assert_not_called()
    save_status.assert_not_called()


def test_refresh_does_not_retry_data_errors_and_counts_failed_parse_request() -> None:
    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import SliceSpec, refresh_hsguru_meta_matrix

    specs = (
        SliceSpec(
            "standard",
            "all",
            "past_week",
            "any_player",
            "standard|all|past_week|any_player",
            "https://www.hsguru.com/meta?format=2&rank=all&period=past_week&min_games=100",
        ),
        SliceSpec(
            "standard",
            "legend",
            "past_week",
            "any_player",
            "standard|legend|past_week|any_player",
            "https://www.hsguru.com/meta?format=2&rank=legend&period=past_week&min_games=100",
        ),
    )
    conflicting = """
    <table><thead><tr>
      <th>Archetype</th><th>Winrate</th><th>Popularity</th>
      <th>Turns</th><th>Duration</th><th>Climbing Speed</th>
    </tr></thead><tbody>
      <tr>
        <td class="deathknight"><a href="/archetype/one">Thal'ena DK</a></td>
        <td>41.1</td><td>0.1% (3378)</td><td>8.8</td><td>8.8</td><td>-1.22</td>
      </tr>
      <tr>
        <td class="deathknight"><a href="/archetype/two">Thal'ena DK</a></td>
        <td>26.9</td><td>0.0% (145)</td><td>9.1</td><td>8.6</td><td>-3.21</td>
      </tr>
    </tbody></table>
    """
    calls: list[str] = []

    async def scrape(spec):
        calls.append(spec.key)
        return FirecrawlScrape(
            html=conflicting if spec.rank == "all" else HSGURU_TABLE,
            markdown="",
            screenshot=None,
            metadata={"creditsUsed": 1},
            status_code=200,
            final_url=spec.url,
        )

    async def scrape_current(format_name, period):
        return [_valid_current_row(format_name, period)], _valid_current_acquisition(
            format_name
        )

    async def discover_patch(_cached):
        return "patch_36.0.3", None

    with (
        patch("app.hsguru_meta_matrix.iter_slice_specs", return_value=specs),
        patch("app.hsguru_meta_matrix.load_dataset", return_value={}),
        patch("app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks"),
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status") as save_status,
        patch("app.hsguru_meta_matrix.asyncio.sleep", new_callable=AsyncMock),
    ):
        result = asyncio.run(
            refresh_hsguru_meta_matrix(
                concurrency=2,
                attempts=3,
                scrape=scrape,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
            )
        )

    assert result["ok"] is False
    assert result["state"] == "partial"
    assert result["job_run"]["progress"]["phase"] == "partial"
    assert calls.count("standard|all|past_week|any_player") == 1
    assert result["firecrawl_credits_used"] == 4
    save_dataset.assert_not_called()
    status = save_status.call_args.args[1]
    assert status["firecrawl_requests"] == 4
    assert "conflicting identities" in status["errors"][0]["error"]


@pytest.mark.parametrize(("format_name", "format_id"), [("standard", 2), ("wild", 1)])
def test_empty_critical_legend_week_slice_preserves_lkg_without_publishing(
    format_name: str,
    format_id: int,
) -> None:
    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import MIN_GAMES, SliceSpec, refresh_hsguru_meta_matrix

    spec = SliceSpec(
        format_name,
        "legend",
        "past_week",
        "any_player",
        f"{format_name}|legend|past_week|any_player",
        (
            "https://www.hsguru.com/meta?"
            f"format={format_id}&rank=legend&period=past_week&min_games=100"
        ),
    )
    cached_item = {
        "key": spec.key,
        "format": spec.format,
        "rank": spec.rank,
        "period": spec.period,
        "coin": spec.coin,
        "source_url": spec.url,
        "fetched_at": "2026-08-12T12:00:00+00:00",
        "rows": [_valid_meta_row()],
        "row_counts": {str(value): int(742 >= value) for value in MIN_GAMES},
        "backend": "firecrawl",
        "quality": {"duplicate_rows_merged": 0, "duplicate_groups": []},
    }
    cached = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": "2026-08-12T12:00:00+00:00",
        "data": {
            "structured": {
                "slices": [cached_item],
                "current_catalog": {"criteria": {"period": "patch_36.2.0"}},
            }
        },
    }

    async def scrape(_spec):
        return FirecrawlScrape(
            html=EMPTY_HSGURU_TABLE,
            markdown="",
            screenshot=None,
            metadata={"creditsUsed": 1},
            status_code=200,
            final_url=spec.url,
        )

    async def scrape_current(current_format, period):
        return [_valid_current_row(current_format, period)], _valid_current_acquisition(
            current_format
        )

    async def discover_patch(_cached):
        return "patch_36.2.0", None

    with (
        patch("app.hsguru_meta_matrix.iter_slice_specs", return_value=(spec,)),
        patch("app.hsguru_meta_matrix.load_dataset", return_value=cached),
        patch("app.hsguru_meta_matrix.load_baseline", return_value=None),
        patch("app.hsguru_meta_matrix.save_baseline"),
        patch("app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks"),
        patch("app.hsguru_meta_matrix._record_current_history") as record_history,
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status"),
    ):
        result = asyncio.run(
            refresh_hsguru_meta_matrix(
                attempts=1,
                scrape=scrape,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
            )
        )

    assert result["complete"] is False
    assert result["published"] is False
    assert result["cached_base_slices"] == 1
    assert "empty table is not allowed" in result["errors"][0]["error"]
    save_dataset.assert_not_called()
    record_history.assert_not_called()


def test_critical_legend_week_regression_preserves_same_patch_lkg() -> None:
    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import MIN_GAMES, SliceSpec, refresh_hsguru_meta_matrix

    spec = SliceSpec(
        "standard",
        "legend",
        "past_week",
        "any_player",
        "standard|legend|past_week|any_player",
        "https://www.hsguru.com/meta?format=2&rank=legend&period=past_week&min_games=100",
    )
    previous_rows = [_valid_meta_row(f"Archetype {index}") for index in range(20)]
    cached_item = {
        "key": spec.key,
        "format": spec.format,
        "rank": spec.rank,
        "period": spec.period,
        "coin": spec.coin,
        "source_url": spec.url,
        "fetched_at": "2026-08-12T12:00:00+00:00",
        "rows": previous_rows,
        "row_counts": {
            str(value): sum(int(row["games"]) >= value for row in previous_rows)
            for value in MIN_GAMES
        },
        "backend": "firecrawl",
        "quality": {"duplicate_rows_merged": 0, "duplicate_groups": []},
    }
    cached = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": "2026-08-12T12:00:00+00:00",
        "data": {
            "structured": {
                "slices": [cached_item],
                "current_catalog": {"criteria": {"period": "patch_36.2.0"}},
            }
        },
    }

    async def scrape(_spec):
        return FirecrawlScrape(
            html=HSGURU_TABLE,
            markdown="",
            screenshot=None,
            metadata={"creditsUsed": 1},
            status_code=200,
            final_url=spec.url,
        )

    async def scrape_current(format_name, period):
        return [_valid_current_row(format_name, period)], _valid_current_acquisition(
            format_name
        )

    async def discover_patch(_cached):
        return "patch_36.2.0", None

    with (
        patch("app.hsguru_meta_matrix.iter_slice_specs", return_value=(spec,)),
        patch("app.hsguru_meta_matrix.load_dataset", return_value=cached),
        patch("app.hsguru_meta_matrix.load_baseline", return_value=None),
        patch("app.hsguru_meta_matrix.save_baseline"),
        patch("app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks"),
        patch("app.hsguru_meta_matrix._record_current_history") as record_history,
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status"),
        patch("app.dataset_regression.policy_for", return_value=None),
    ):
        result = asyncio.run(
            refresh_hsguru_meta_matrix(
                attempts=1,
                scrape=scrape,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
            )
        )

    assert result["complete"] is False
    assert result["published"] is False
    assert result["cached_base_slices"] == 1
    assert "Dataset regression" in result["errors"][0]["error"]
    save_dataset.assert_not_called()
    record_history.assert_not_called()


def test_refresh_timeout_stops_new_slices_and_preserves_last_known_good() -> None:
    from datetime import timedelta

    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import SliceSpec, refresh_hsguru_meta_matrix
    from app.job_run import JobRunContext

    started_at = datetime(2026, 8, 10, 20, 0, tzinfo=UTC)

    class MutableClock:
        def __init__(self) -> None:
            self.value = started_at

        def __call__(self) -> datetime:
            return self.value

        def advance(self, seconds: float) -> None:
            self.value += timedelta(seconds=seconds)

    specs = (
        SliceSpec(
            "standard",
            "all",
            "past_week",
            "any_player",
            "standard|all|past_week|any_player",
            "https://www.hsguru.com/meta?format=2&rank=all&period=past_week&min_games=100",
        ),
        SliceSpec(
            "wild",
            "all",
            "past_week",
            "any_player",
            "wild|all|past_week|any_player",
            "https://www.hsguru.com/meta?format=1&rank=all&period=past_week&min_games=100",
        ),
    )
    cached = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": "2026-08-09T20:00:00+00:00",
        "data": {
            "structured": {
                "slices": [
                    {
                        "key": spec.key,
                        "format": spec.format,
                        "rank": spec.rank,
                        "period": spec.period,
                        "coin": spec.coin,
                        "fetched_at": "2026-08-09T20:00:00+00:00",
                        "rows": [{"archetype": "Cached Mage", "games": 500}],
                    }
                    for spec in specs
                ],
                "current_catalog": {
                    "criteria": {"period": "patch_36.0.3"},
                    "archetypes": [
                        {
                            "format": format_name,
                            "archetype": f"Cached {format_name}",
                            "games": 500,
                            "period": "patch_36.0.3",
                            "rank": "all",
                        }
                        for format_name in ("standard", "wild")
                    ],
                },
            }
        },
    }
    clock = MutableClock()
    heartbeat_snapshots: list[dict] = []

    class RecordingWriter:
        def write(self, snapshot):
            heartbeat_snapshots.append(snapshot)

    run = JobRunContext.start(
        run_id="matrix-timeout-run",
        timeout_seconds=1,
        total_slices=0,
        clock=clock,
        snapshot_writer=RecordingWriter(),
        heartbeat_interval_seconds=30,
    )
    slice_calls: list[str] = []
    current_calls: list[str] = []

    async def scrape(spec):
        slice_calls.append(spec.key)
        clock.advance(2)
        return FirecrawlScrape(
            html=HSGURU_TABLE,
            markdown="",
            screenshot=None,
            metadata={"creditsUsed": 1},
            status_code=200,
            final_url=spec.url,
        )

    async def scrape_current(format_name, period):
        current_calls.append(format_name)
        return [], {"format": format_name, "backend": "firecrawl", "rows": 0}

    async def discover_patch(_cached):
        return "patch_36.0.3", None

    with (
        patch("app.hsguru_meta_matrix.iter_slice_specs", return_value=specs),
        patch("app.hsguru_meta_matrix.load_dataset", return_value=cached),
        patch("app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks"),
        patch("app.hsguru_meta_matrix._record_current_history") as record_history,
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status") as save_status,
    ):
        result = asyncio.run(
            refresh_hsguru_meta_matrix(
                concurrency=1,
                attempts=1,
                scrape=scrape,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
                run_context=run,
            )
        )

    assert slice_calls == [specs[0].key]
    assert current_calls == []
    save_dataset.assert_not_called()
    record_history.assert_not_called()
    assert result["ok"] is False
    assert result["published"] is False
    assert result["state"] == "timed_out"
    assert result["timed_out"] is True
    assert result["retryable"] is True
    assert result["failure_reason_code"] == "timeout"
    assert result["serving_cached_dataset"] is True
    assert result["job_run"] == {
        "run_id": "matrix-timeout-run",
        "started_at": "2026-08-10T20:00:00+00:00",
        "deadline_at": "2026-08-10T20:00:01+00:00",
        "heartbeat_at": "2026-08-10T20:00:02+00:00",
        "timed_out": True,
        "progress": {
            "phase": "timed_out",
            "total_slices": 4,
            "started_slices": 1,
            "completed_slices": 1,
            "succeeded_slices": 1,
            "failed_slices": 0,
            "skipped_slices": 3,
        },
    }
    status = save_status.call_args.args[1]
    assert status["state"] == "ok"
    assert status["last_refresh_state"] == "timed_out"
    assert status["cached_after_failure"] is True
    assert status["fresh_candidate_published"] is False
    assert status["effective_state"] == "ok_cached"
    assert status["timed_out"] is True
    assert status["published"] is False
    assert status["job_run"] == result["job_run"]
    assert len(heartbeat_snapshots) == 2
    assert heartbeat_snapshots[0]["progress"]["phase"] == "starting"
    assert heartbeat_snapshots[-1] == result["job_run"]


@pytest.mark.parametrize("corruption", ["row", "row_counts", "quality"])
def test_checkpoint_loader_discards_semantically_invalid_matrix_slices(
    corruption: str,
) -> None:
    from app.hsguru_meta_matrix import (
        CHECKPOINT_SCHEMA_VERSION,
        MIN_GAMES,
        SliceSpec,
        _checkpoint_target_signature,
        _checkpoint_targets,
        _load_refresh_checkpoint,
    )

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    spec = SliceSpec(
        "standard",
        "legend",
        "past_week",
        "any_player",
        "standard|legend|past_week|any_player",
        "https://www.hsguru.com/meta?format=2&rank=legend&period=past_week&min_games=100",
    )
    row = _valid_meta_row()
    item = {
        "key": spec.key,
        "format": spec.format,
        "rank": spec.rank,
        "period": spec.period,
        "coin": spec.coin,
        "source_url": spec.url,
        "fetched_at": now.isoformat(),
        "rows": [row],
        "row_counts": {str(value): int(row["games"] >= value) for value in MIN_GAMES},
        "backend": "firecrawl",
        "quality": {"duplicate_rows_merged": 0, "duplicate_groups": []},
    }
    if corruption == "row":
        del row["winrate"]
    elif corruption == "row_counts":
        item["row_counts"]["100"] = 0
    else:
        del item["quality"]
    checkpoint = {
        "state": "in_progress",
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "current_period": "patch_36.2.0",
        "started_at": now.isoformat(),
        "saved_at": now.isoformat(),
        "target_signature": _checkpoint_target_signature(
            (spec,),
            "patch_36.2.0",
        ),
        "targets": _checkpoint_targets((spec,)),
        "matrix_slices": [item],
        "current_catalog": [],
    }

    with patch("app.hsguru_meta_matrix.load_baseline", return_value=checkpoint):
        loaded = _load_refresh_checkpoint(
            specs=(spec,),
            current_period="patch_36.2.0",
            now=now,
        )

    assert loaded is not None
    assert loaded["matrix_slices"] == []


@pytest.mark.parametrize("corruption", ["row", "acquisition"])
def test_checkpoint_loader_discards_semantically_invalid_current_catalog(
    corruption: str,
) -> None:
    from app.hsguru_meta_matrix import (
        CHECKPOINT_SCHEMA_VERSION,
        SliceSpec,
        _checkpoint_target_signature,
        _checkpoint_targets,
        _load_refresh_checkpoint,
    )

    now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
    spec = SliceSpec(
        "standard",
        "legend",
        "past_week",
        "any_player",
        "standard|legend|past_week|any_player",
        "https://www.hsguru.com/meta?format=2&rank=legend&period=past_week&min_games=100",
    )
    row = _valid_current_row("standard", "patch_36.2.0")
    acquisition = _valid_current_acquisition("standard")
    if corruption == "row":
        del row["games"]
    else:
        del acquisition["backend"]
    checkpoint = {
        "state": "in_progress",
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "current_period": "patch_36.2.0",
        "started_at": now.isoformat(),
        "saved_at": now.isoformat(),
        "target_signature": _checkpoint_target_signature(
            (spec,),
            "patch_36.2.0",
        ),
        "targets": _checkpoint_targets((spec,)),
        "matrix_slices": [],
        "current_catalog": [
            {
                "format": "standard",
                "rows": [row],
                "acquisition": acquisition,
            }
        ],
    }

    with patch("app.hsguru_meta_matrix.load_baseline", return_value=checkpoint):
        loaded = _load_refresh_checkpoint(
            specs=(spec,),
            current_period="patch_36.2.0",
            now=now,
        )

    assert loaded is not None
    assert loaded["current_catalog"] == []


def test_refresh_resumes_successful_slices_from_timeout_checkpoint() -> None:
    from datetime import timedelta

    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import SliceSpec, refresh_hsguru_meta_matrix
    from app.job_run import JobRunContext

    started_at = datetime(2026, 8, 13, 10, 0, tzinfo=UTC)

    class MutableClock:
        def __init__(self) -> None:
            self.value = started_at

        def __call__(self) -> datetime:
            return self.value

        def advance(self, seconds: float) -> None:
            self.value += timedelta(seconds=seconds)

    specs = (
        SliceSpec(
            "standard",
            "all",
            "past_week",
            "any_player",
            "standard|all|past_week|any_player",
            "https://www.hsguru.com/meta?format=2&rank=all&period=past_week&min_games=100",
        ),
        SliceSpec(
            "wild",
            "all",
            "past_week",
            "any_player",
            "wild|all|past_week|any_player",
            "https://www.hsguru.com/meta?format=1&rank=all&period=past_week&min_games=100",
        ),
    )
    clock = MutableClock()
    checkpoint: dict[str, object] = {}
    slice_calls: list[str] = []

    def load_checkpoint(_source_id, _label):
        return checkpoint or None

    def save_checkpoint(_source_id, _label, payload):
        checkpoint.clear()
        checkpoint.update(payload)

    async def scrape(spec):
        slice_calls.append(spec.key)
        if spec == specs[0] and len(slice_calls) == 1:
            clock.advance(2)
        return FirecrawlScrape(
            html=HSGURU_TABLE,
            markdown="",
            screenshot=None,
            metadata={"creditsUsed": 1},
            status_code=200,
            final_url=spec.url,
        )

    async def scrape_current(format_name, period):
        return [
            {
                "format": format_name,
                "archetype": f"Current {format_name}",
                "games": 100,
                "period": period,
                "rank": "all",
                "decks": [],
            }
        ], {
            "format": format_name,
            "backend": "firecrawl",
            "request_credits": 1,
            "rows": 1,
        }

    provider_started = asyncio.Event()

    async def blocked_scrape(spec):
        slice_calls.append(spec.key)
        provider_started.set()
        await asyncio.Future()

    async def discover_patch(_cached):
        return "patch_36.2.0", None

    first_run = JobRunContext.start(
        run_id="matrix-checkpoint-timeout",
        timeout_seconds=1,
        total_slices=0,
        clock=clock,
    )
    with (
        patch("app.hsguru_meta_matrix.iter_slice_specs", return_value=specs),
        patch("app.hsguru_meta_matrix.load_dataset", return_value=None),
        patch(
            "app.hsguru_meta_matrix.load_baseline",
            side_effect=load_checkpoint,
            create=True,
        ),
        patch(
            "app.hsguru_meta_matrix.save_baseline",
            side_effect=save_checkpoint,
            create=True,
        ),
        patch("app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks"),
        patch("app.hsguru_meta_matrix._record_current_history"),
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status"),
    ):
        first = asyncio.run(
            refresh_hsguru_meta_matrix(
                concurrency=1,
                attempts=1,
                scrape=scrape,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
                run_context=first_run,
            )
        )

        assert first["timed_out"] is True
        first_refresh_window_id = first["refresh_window_id"]
        assert slice_calls == [specs[0].key]
        assert checkpoint["state"] == "in_progress"
        assert [item["key"] for item in checkpoint["matrix_slices"]] == [specs[0].key]
        checkpoint_started_at = checkpoint["started_at"]
        save_dataset.assert_not_called()

        slice_calls.clear()
        second_run = JobRunContext.start(
            run_id="matrix-checkpoint-hard-timeout",
            timeout_seconds=0.03,
            total_slices=0,
        )
        second = asyncio.run(
            refresh_hsguru_meta_matrix(
                concurrency=1,
                attempts=1,
                scrape=blocked_scrape,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
                run_context=second_run,
            )
        )

        assert provider_started.is_set()
        assert second["timed_out"] is True
        assert second["refresh_window_id"] == first_refresh_window_id
        assert checkpoint["started_at"] == checkpoint_started_at
        save_dataset.assert_not_called()

        slice_calls.clear()
        third_run = JobRunContext.start(
            run_id="matrix-checkpoint-success",
            timeout_seconds=30,
            total_slices=0,
        )
        third = asyncio.run(
            refresh_hsguru_meta_matrix(
                concurrency=1,
                attempts=1,
                scrape=scrape,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
                run_context=third_run,
            )
        )

    assert slice_calls == [specs[1].key]
    assert third["ok"] is True
    assert third["complete"] is True
    assert third["resumed_base_slices"] == 1
    assert third["refresh_window_id"] == first_refresh_window_id
    assert checkpoint["state"] == "complete"
    dataset = save_dataset.call_args.args[1]
    assert [item["key"] for item in dataset["data"]["structured"]["slices"]] == sorted(
        spec.key for spec in specs
    )


def test_last_current_slice_finishing_after_deadline_is_not_published() -> None:
    from datetime import timedelta

    from app.hsguru_meta_matrix import refresh_hsguru_meta_matrix
    from app.job_run import JobRunContext

    started_at = datetime(2026, 8, 10, 20, 0, tzinfo=UTC)

    class MutableClock:
        def __init__(self) -> None:
            self.value = started_at

        def __call__(self) -> datetime:
            return self.value

        def advance(self, seconds: float) -> None:
            self.value += timedelta(seconds=seconds)

    clock = MutableClock()
    run = JobRunContext.start(
        run_id="late-current-slice-run",
        timeout_seconds=1,
        total_slices=0,
        clock=clock,
    )
    current_calls: list[str] = []

    async def scrape_current(format_name, period):
        current_calls.append(format_name)
        if format_name == "wild":
            clock.advance(2)
        return [
            {
                "format": format_name,
                "archetype": f"Current {format_name}",
                "games": 100,
                "period": period,
                "rank": "all",
                "decks": [],
            }
        ], {
            "format": format_name,
            "backend": "firecrawl",
            "request_credits": 1,
            "rows": 1,
        }

    async def discover_patch(_cached):
        return "patch_36.0.3", None

    with (
        patch("app.hsguru_meta_matrix.iter_slice_specs", return_value=()),
        patch("app.hsguru_meta_matrix.load_dataset", return_value=None),
        patch("app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks"),
        patch("app.hsguru_meta_matrix._record_current_history") as record_history,
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status") as save_status,
    ):
        result = asyncio.run(
            refresh_hsguru_meta_matrix(
                attempts=1,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
                run_context=run,
            )
        )

    assert current_calls == ["standard", "wild"]
    assert result["state"] == "timed_out"
    assert result["timed_out"] is True
    assert result["published"] is False
    assert result["job_run"]["progress"]["completed_slices"] == 2
    save_dataset.assert_not_called()
    record_history.assert_not_called()
    assert save_status.call_args.args[1]["published"] is False


def test_hard_deadline_cancels_blocked_provider_and_preserves_lkg(tmp_path) -> None:
    from app.hsguru_meta_matrix import (
        SOURCE_ID,
        SliceSpec,
        refresh_hsguru_meta_matrix,
    )
    from app.job_run import AtomicJobRunSnapshotWriter
    from app.resource_locks import ResourceLockSet

    spec = SliceSpec(
        "standard",
        "all",
        "past_week",
        "any_player",
        "standard|all|past_week|any_player",
        "https://www.hsguru.com/meta?format=2&rank=all&period=past_week&min_games=100",
    )
    cached = {
        "source_id": SOURCE_ID,
        "fetched_at": "2026-08-09T20:00:00+00:00",
        "data": {"structured": {"slices": [{"key": spec.key}]}},
    }
    provider_started = asyncio.Event()
    provider_cancelled = False
    heartbeat_snapshots: list[dict] = []

    class RecordingWriter:
        def write(self, snapshot):
            heartbeat_snapshots.append(snapshot)

    async def discover_patch(_cached):
        return "patch_36.2.0", None

    async def blocked_scrape(_spec):
        nonlocal provider_cancelled
        provider_started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            provider_cancelled = True
            raise

    async def scenario():
        return await asyncio.wait_for(
            refresh_hsguru_meta_matrix(
                concurrency=1,
                attempts=1,
                scrape=blocked_scrape,
                discover_patch=discover_patch,
                deadline_seconds=0.03,
            ),
            timeout=0.5,
        )

    with (
        patch("app.resource_locks.data_dir", return_value=tmp_path),
        patch("app.hsguru_meta_matrix.iter_slice_specs", return_value=(spec,)),
        patch("app.hsguru_meta_matrix.load_dataset", return_value=cached),
        patch.object(
            AtomicJobRunSnapshotWriter,
            "for_job",
            return_value=RecordingWriter(),
        ),
        patch("app.hsguru_meta_matrix._record_current_history") as record_history,
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status") as save_status,
    ):
        result = asyncio.run(scenario())

    assert provider_started.is_set()
    assert provider_cancelled is True
    assert result["ok"] is False
    assert result["published"] is False
    assert result["state"] == "timed_out"
    assert result["timed_out"] is True
    assert result["serving_cached_dataset"] is True
    assert result["job_run"]["progress"]["phase"] == "timed_out"
    save_dataset.assert_not_called()
    record_history.assert_not_called()
    status = save_status.call_args.args[1]
    assert status["published"] is False
    assert status["serving_cached_dataset"] is True
    assert status["state"] == "ok"
    assert status["last_refresh_state"] == "timed_out"
    assert status["cached_after_failure"] is True
    assert status["fresh_candidate_published"] is False
    assert status["effective_state"] == "ok_cached"
    assert status["job_run"] == result["job_run"]
    assert heartbeat_snapshots[-1] == result["job_run"]

    # The application-level timeout must release the cross-process lock too.
    with ResourceLockSet([SOURCE_ID], lock_dir=tmp_path / ".locks"):
        pass


def test_hard_timeout_reuses_active_checkpoint_refresh_window() -> None:
    from app.hsguru_meta_matrix import (
        CHECKPOINT_SCHEMA_VERSION,
        _hard_timeout_outcome,
        _refresh_window_id,
    )
    from app.job_run import JobRunContext

    now = datetime.now(UTC)
    checkpoint_started_at = (now - timedelta(minutes=20)).isoformat()
    checkpoint = {
        "state": "in_progress",
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "started_at": checkpoint_started_at,
        "saved_at": now.isoformat(),
    }
    run = JobRunContext.start(
        run_id="hard-timeout-window",
        timeout_seconds=60,
        total_slices=1,
    )

    with (
        patch("app.hsguru_meta_matrix.load_baseline", return_value=checkpoint),
        patch("app.hsguru_meta_matrix.load_dataset", return_value=None),
        patch("app.hsguru_meta_matrix.save_status"),
    ):
        result = _hard_timeout_outcome(run)

    assert result["fetched_at"] == checkpoint_started_at
    assert result["refresh_window_id"] == _refresh_window_id(checkpoint_started_at)


def test_heartbeat_failure_cannot_replace_result_or_leak_lock() -> None:
    from app.hsguru_meta_matrix import refresh_hsguru_meta_matrix

    lock = Mock()

    async def successful_refresh(**_kwargs):
        await asyncio.sleep(0.01)
        return {"ok": True, "state": "ok"}

    async def failed_heartbeat(_run):
        await asyncio.sleep(0)
        raise RuntimeError("snapshot storage unavailable")

    with (
        patch("app.hsguru_meta_matrix.ResourceLockSet", return_value=lock),
        patch(
            "app.hsguru_meta_matrix._refresh_hsguru_meta_matrix_unlocked",
            side_effect=successful_refresh,
        ),
        patch(
            "app.hsguru_meta_matrix.run_periodic_heartbeat",
            side_effect=failed_heartbeat,
        ),
    ):
        result = asyncio.run(refresh_hsguru_meta_matrix(deadline_seconds=1))

    assert result == {"ok": True, "state": "ok"}
    lock.acquire.assert_called_once_with()
    lock.release.assert_called_once_with()


def test_hsguru_matrix_systemd_unit_has_outer_hard_timeout() -> None:
    unit_path = (
        Path(__file__).parents[1]
        / "systemd"
        / "hs-data-api-docker-refresh-hsguru-meta-matrix.service"
    )
    unit = unit_path.read_text(encoding="utf-8")

    assert "TimeoutStartSec=160min" in unit
    assert "TimeoutStopSec=30s" in unit
    assert "Restart=on-failure" in unit
    assert "RestartSec=10min" in unit


def test_missing_slice_can_be_carried_forward_from_last_stable_dataset() -> None:
    from app.hsguru_meta_matrix import SliceSpec, _carry_forward_missing_slices

    spec = SliceSpec(
        "standard",
        "all",
        "past_week",
        "any_player",
        "standard|all|past_week|any_player",
        "https://www.hsguru.com/meta?format=2&rank=all&period=past_week&min_games=100",
    )
    cached = {
        "fetched_at": "2026-07-25T10:00:03+00:00",
        "data": {
            "structured": {
                "slices": [
                    {
                        "key": spec.key,
                        "format": "standard",
                        "rank": "all",
                        "period": "past_week",
                        "coin": "any_player",
                        "rows": [{"archetype": "Cached Mage", "games": 500}],
                    }
                ]
            }
        },
    }
    errors = [
        {
            "key": spec.key,
            "error": "HSGuruMetaDataError: conflicting identities",
        }
    ]

    slices, carried = _carry_forward_missing_slices(
        specs=(spec,),
        fresh_slices=[],
        cached_dataset=cached,
        errors=errors,
    )

    assert carried == 1
    assert slices[0]["rows"] == [{"archetype": "Cached Mage", "games": 500}]
    assert slices[0]["fetched_at"] == "2026-07-25T10:00:03+00:00"
    assert slices[0]["quality"]["serving_cached_slice"] is True
    assert slices[0]["quality"]["last_refresh_error"] == (
        "HSGuruMetaDataError: conflicting identities"
    )


def test_failed_current_format_uses_same_period_cached_catalog() -> None:
    from app.hsguru_meta_matrix import _carry_forward_current_catalog

    cached = {
        "data": {
            "structured": {
                "current_catalog": {
                    "criteria": {"period": "patch_36.0.3"},
                    "archetypes": [
                        {
                            "format": "wild",
                            "archetype": "Cached Wild Deck",
                            "games": 321,
                            "period": "patch_36.0.3",
                            "rank": "all",
                        },
                        {
                            "format": "standard",
                            "archetype": "Old Standard Deck",
                            "games": 123,
                            "period": "patch_36.0.3",
                            "rank": "all",
                        },
                    ],
                }
            }
        }
    }

    rows, acquisitions, cached_formats = _carry_forward_current_catalog(
        current_period="patch_36.0.3",
        fresh_rows=[
            {
                "format": "standard",
                "archetype": "Fresh Standard Deck",
                "games": 999,
                "period": "patch_36.0.3",
                "rank": "all",
            }
        ],
        acquisitions=[{"format": "standard", "backend": "scrape_do"}],
        cached_dataset=cached,
    )

    assert [row["archetype"] for row in rows] == [
        "Fresh Standard Deck",
        "Cached Wild Deck",
    ]
    assert cached_formats == ["wild"]
    assert acquisitions[-1]["backend"] == "cache"
    assert acquisitions[-1]["serving_cached_catalog"] is True


def test_failed_current_format_preserves_lkg_without_publishing_hybrid() -> None:
    from app.hsguru_meta_matrix import refresh_hsguru_meta_matrix

    period = "patch_36.0.3"
    cached = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": "2026-08-12T12:00:00+00:00",
        "data": {
            "structured": {
                "slices": [],
                "current_catalog": {
                    "criteria": {"period": period},
                    "archetypes": [
                        _valid_current_row(format_name, period)
                        for format_name in ("standard", "wild")
                    ],
                },
            }
        },
    }

    async def scrape_current(format_name, current_period):
        if format_name == "wild":
            raise RuntimeError("current Wild unavailable")
        return [
            _valid_current_row(format_name, current_period)
        ], _valid_current_acquisition(format_name)

    async def discover_patch(_cached):
        return period, None

    with (
        patch("app.hsguru_meta_matrix.iter_slice_specs", return_value=()),
        patch("app.hsguru_meta_matrix.load_dataset", return_value=cached),
        patch("app.hsguru_meta_matrix.load_baseline", return_value=None),
        patch("app.hsguru_meta_matrix.save_baseline"),
        patch("app.hsguru_meta_matrix.enrich_current_rows_with_cached_decks"),
        patch("app.hsguru_meta_matrix._record_current_history") as record_history,
        patch("app.hsguru_meta_matrix.save_dataset") as save_dataset,
        patch("app.hsguru_meta_matrix.save_status") as save_status,
    ):
        result = asyncio.run(
            refresh_hsguru_meta_matrix(
                attempts=1,
                scrape_current=scrape_current,
                discover_patch=discover_patch,
            )
        )

    assert result["complete"] is False
    assert result["published"] is False
    assert result["retryable"] is True
    assert result["cached_current_formats"] == ["wild"]
    assert result["serving_cached_dataset"] is True
    save_dataset.assert_not_called()
    record_history.assert_not_called()
    assert save_status.call_args.args[1]["published"] is False


def test_runtime_periods_replace_previous_patch_with_discovered_patch() -> None:
    from app.hsguru_meta_matrix import (
        matrix_periods,
        named_periods_from_html,
        patch_periods_from_html,
    )

    assert matrix_periods("patch_36.0.4") == (
        "past_3_hours",
        "past_6_hours",
        "past_day",
        "past_3_days",
        "past_week",
        "past_2_weeks",
        "past_30_days",
        "patch_36.0.4",
        "black_empire",
        "black_empire_ban",
    )
    html = """
    <a href="/meta?format=2&amp;period=patch_36.0.3&amp;rank=all">36.0.3</a>
    <a href="/meta?format=2&amp;period=patch_36.0.10&amp;rank=all">36.0.10</a>
    <a href="/meta?format=2&amp;period=violet_hold&amp;rank=all">Violet Hold</a>
    <a href="/meta?format=2&amp;period=most_wanted&amp;rank=all">Most Wanted</a>
    <a href="/meta?format=2&amp;period=black_empire&amp;rank=all">Black Empire</a>
    <a href="/meta?format=2&amp;period=brawl&amp;rank=all">Brawl</a>
    """
    assert patch_periods_from_html(html) == (
        "patch_36.0.3",
        "patch_36.0.10",
    )
    # Retired release windows stay out of the paid matrix even if still linked.
    assert named_periods_from_html(html) == ("black_empire",)


def test_patch_discovery_prefers_advertised_current_named_release() -> None:
    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import _discover_hsguru_patch_period

    html = """
    <a href="/meta?period=black_empire">Black Empire</a>
    <a href="/meta?period=patch_36.6.3">36.6.3</a>
    <a href="/meta?period=past_3_hours">Past 3 Hours</a>
    """
    response = FirecrawlScrape(
        html=html,
        markdown="",
        screenshot=None,
        metadata={"creditsUsed": 1},
        status_code=200,
        final_url="https://www.hsguru.com/meta",
    )
    with (
        patch(
            "app.hsguru_meta_matrix.resolve_current_patch_period",
            return_value="patch_36.2.0",
        ),
        patch(
            "app.hsguru_meta_matrix.scrape_source_with_options",
            new=AsyncMock(return_value=response),
        ),
    ):
        period, evidence = asyncio.run(_discover_hsguru_patch_period(None))

    assert period == "black_empire"
    assert evidence is not None
    assert evidence["selected_patch_period"] == "patch_36.6.3"
    assert evidence["selected_period"] == "black_empire"
    assert evidence["named_periods_found"] == ["black_empire"]


def test_patch_discovery_ignores_external_patches() -> None:
    from app.firecrawl_backend import FirecrawlScrape
    from app.hsguru_meta_matrix import _discover_hsguru_patch_period

    html = """
    <a href="https://example.org/meta?period=patch_40.0">40</a>
    <a href="/other?period=black_empire">Other</a>
    <a href="/meta?period=arcane_seal_nerf">Arcane Seal Nerf</a>
    <a href="/meta?period=patch_37.2.2">37.2.2</a>
    <a href="/meta?period=past_3_hours">Past 3 Hours</a>
    """
    response = FirecrawlScrape(
        html=html,
        markdown="",
        screenshot=None,
        metadata={"creditsUsed": 1},
        status_code=200,
        final_url="https://www.hsguru.com/meta",
    )
    with (
        patch(
            "app.hsguru_meta_matrix.resolve_current_patch_period",
            return_value="patch_36.2.0",
        ),
        patch(
            "app.hsguru_meta_matrix.scrape_source_with_options",
            new=AsyncMock(return_value=response),
        ),
    ):
        period, evidence = asyncio.run(_discover_hsguru_patch_period(None))

    assert period == "arcane_seal_nerf"
    assert evidence is not None
    assert evidence["selected_patch_period"] == "patch_37.2.2"
    assert evidence["selected_period"] == "arcane_seal_nerf"
    assert evidence["named_periods_found"] == []


def test_v1_hsguru_meta_filters_unified_dataset_by_min_games() -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": fetched_at,
        "backend": "firecrawl",
        "data": {
            "structured": {
                "type": "hsguru_meta_matrix",
                "schema_version": 1,
                "dimensions": {
                    "formats": ["standard", "wild"],
                    "ranks": [
                        "all",
                        "diamond",
                        "diamond_4to1",
                        "diamond_to_legend",
                        "legend",
                        "top_5k",
                        "top_legend",
                        "top_500",
                        "top_100",
                    ],
                    "periods": ["past_day", "past_3_days", "past_week", "past_2_weeks"],
                    "coins": ["any_player"],
                    "min_games": [100, 250, 500, 1000, 2500, 5000],
                },
                "slices": [
                    {
                        "key": "standard|legend|past_day|any_player",
                        "format": "standard",
                        "rank": "legend",
                        "period": "past_day",
                        "coin": "any_player",
                        "source_url": "https://www.hsguru.com/meta?format=2&rank=legend&period=past_day&min_games=100",
                        "rows": [
                            {"archetype": "Big Shaman", "games": 5321, "winrate": 55.4},
                            {"archetype": "Quest Mage", "games": 742, "winrate": 51.1},
                        ],
                    }
                ],
            }
        },
    }

    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get(
            "/v1/hsguru/meta?format=standard&rank=legend&period=past_day&coin=any_player&min_games=2500"
        )

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["items"] == [
        {"archetype": "Big Shaman", "games": 5321, "winrate": 55.4}
    ]
    assert body["data"]["min_games"] == 2500
    assert body["meta"]["source_id"] == "hsguru_meta_matrix"
    assert body["meta"]["count"] == 1
    assert body["meta"]["available_periods"] == [
        "past_day",
        "past_3_days",
        "past_week",
        "past_2_weeks",
    ]
    assert body["meta"]["current_patch_period"] is None


def test_v1_hsguru_archetypes_returns_current_patch_catalog() -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": fetched_at,
        "data": {
            "structured": {
                "current_catalog": {
                    "criteria": {
                        "period": "patch_36.0.3",
                        "rank": "all",
                        "minimum_games": 50,
                    },
                    "coverage": {
                        "standard": {"archetypes": 1},
                        "wild": {"archetypes": 1},
                    },
                    "archetypes": [
                        {
                            "format": "standard",
                            "archetype": "Quest Mage",
                            "games": 742,
                            "winrate": 51.1,
                            "popularity_pct": 0.8,
                            "decks": [],
                        },
                        {
                            "format": "wild",
                            "archetype": "Pirate Rogue",
                            "games": 98,
                            "winrate": 50.0,
                            "popularity_pct": 0.2,
                            "decks": [],
                        },
                    ],
                }
            }
        },
    }

    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get("/v1/hsguru/archetypes?format=wild&min_games=50")

    assert response.status_code == 200
    body = response.json()
    assert [row["archetype"] for row in body["data"]] == ["Pirate Rogue"]
    assert body["criteria"]["period"] == "patch_36.0.3"


def test_v1_hsguru_archetypes_can_filter_to_rows_with_builds() -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": fetched_at,
        "data": {
            "structured": {
                "current_catalog": {
                    "criteria": {"period": "patch_36.0.3", "minimum_games": 50},
                    "archetypes": [
                        {
                            "format": "wild",
                            "archetype": "Thief Priest",
                            "games": 31959,
                            "decks": [{"deck_code": "AAECAa0GAValidDeckCode"}],
                        },
                        {
                            "format": "wild",
                            "archetype": "Unused Test Archetype",
                            "games": 51,
                            "decks": [],
                        },
                    ],
                }
            }
        },
    }

    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get(
            "/v1/hsguru/archetypes?format=wild&min_games=50&has_decks=true"
        )

    assert response.status_code == 200
    assert [row["archetype"] for row in response.json()["data"]] == ["Thief Priest"]


def test_v1_hsguru_meta_rejects_removed_min_games_value() -> None:
    response = client.get(
        "/v1/hsguru/meta?format=standard&rank=legend&period=past_day&coin=any_player&min_games=7500"
    )

    assert response.status_code == 422


def test_v1_hsguru_meta_rejects_unknown_coin_mode() -> None:
    response = client.get(
        "/v1/hsguru/meta?format=standard&rank=legend&period=past_day&coin=second&min_games=100"
    )

    assert response.status_code == 422


def test_v1_hsguru_meta_accepts_all_ranks_and_any_player() -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": fetched_at,
        "data": {
            "structured": {
                "slices": [
                    {
                        "key": "standard|all|past_day|any_player",
                        "source_url": "https://www.hsguru.com/meta?format=2&rank=all&period=past_day&min_games=100",
                        "rows": [
                            {"archetype": "Big Shaman", "games": 5321, "winrate": 55.4}
                        ],
                    }
                ]
            }
        },
    }

    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get(
            "/v1/hsguru/meta?format=standard&rank=all&period=past_day&coin=any_player&min_games=100"
        )

    assert response.status_code == 200
    assert response.json()["data"]["rank"] == "all"
    assert response.json()["data"]["coin"] == "any_player"


@pytest.mark.parametrize("rank", ["diamond", "diamond_to_legend"])
def test_v1_hsguru_meta_accepts_extended_diamond_ranks(rank: str) -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": fetched_at,
        "data": {
            "structured": {
                "slices": [
                    {
                        "key": f"standard|{rank}|past_day|any_player",
                        "source_url": (
                            "https://www.hsguru.com/meta?"
                            f"format=2&rank={rank}&period=past_day&min_games=100"
                        ),
                        "rows": [
                            {"archetype": "Big Shaman", "games": 5321, "winrate": 55.4}
                        ],
                    }
                ]
            }
        },
    }

    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get(
            f"/v1/hsguru/meta?format=standard&rank={rank}"
            "&period=past_day&coin=any_player&min_games=100"
        )

    assert response.status_code == 200
    assert response.json()["data"]["rank"] == rank


@pytest.mark.parametrize("period", ["patch_36.0.3", "violet_hold", "most_wanted"])
def test_v1_hsguru_meta_accepts_extended_periods(period: str) -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": fetched_at,
        "data": {
            "structured": {
                "dimensions": {
                    "periods": [
                        "past_day",
                        "patch_36.0.3",
                        "violet_hold",
                        "most_wanted",
                    ]
                },
                "current_catalog": {"criteria": {"period": "most_wanted"}},
                "patch_discovery": {"selected_period": "patch_36.0.3"},
                "slices": [
                    {
                        "key": f"standard|legend|{period}|any_player",
                        "source_url": (
                            "https://www.hsguru.com/meta?"
                            f"format=2&rank=legend&period={period}&min_games=100"
                        ),
                        "rows": [
                            {"archetype": "Quest Mage", "games": 742, "winrate": 51.1}
                        ],
                    }
                ],
            }
        },
    }

    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get(
            f"/v1/hsguru/meta?format=standard&rank=legend&period={period}"
            "&coin=any_player&min_games=100"
        )

    assert response.status_code == 200
    body = response.json()
    assert body["data"]["period"] == period
    assert body["meta"]["available_periods"] == [
        "past_day",
        "patch_36.0.3",
        "violet_hold",
        "most_wanted",
    ]
    assert body["meta"]["current_patch_period"] == "patch_36.0.3"
    assert body["meta"]["current_period"] == "most_wanted"


def test_v1_hsguru_meta_rejects_period_outside_published_dimensions() -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": fetched_at,
        "data": {
            "structured": {
                "dimensions": {"periods": ["past_day", "patch_36.0.3"]},
                "slices": [],
            }
        },
    }

    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get(
            "/v1/hsguru/meta?format=standard&rank=legend&period=patch_99.0.0"
            "&coin=any_player&min_games=100"
        )

    assert response.status_code == 422
    assert response.json()["detail"]["allowed_periods"] == [
        "past_day",
        "patch_36.0.3",
    ]


def test_coin_and_bans_slices_may_be_empty_except_all_over_a_full_window() -> None:
    from app.hsguru_meta_matrix import _empty_base_slice_allowed, iter_slice_specs

    specs = {spec.key: spec for spec in iter_slice_specs()}

    assert _empty_base_slice_allowed(specs["standard|top_legend|past_week|on_coin"])
    assert _empty_base_slice_allowed(specs["wild|all|past_3_hours|going_first"])
    assert _empty_base_slice_allowed(
        specs["standard|legend|black_empire_ban|any_player"]
    )
    assert not _empty_base_slice_allowed(specs["standard|all|past_week|on_coin"])
    assert not _empty_base_slice_allowed(
        specs["standard|all|black_empire_ban|any_player"]
    )
    assert not _empty_base_slice_allowed(specs["standard|legend|past_week|any_player"])


def test_v1_hsguru_meta_serves_a_coin_slice() -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_meta_matrix",
        "fetched_at": fetched_at,
        "data": {
            "structured": {
                "slices": [
                    {
                        "key": "standard|legend|black_empire_ban|going_first",
                        "source_url": "https://www.hsguru.com/meta?format=2&rank=legend&period=black_empire_ban&min_games=100&player_has_coin=no",
                        "rows": [
                            {"archetype": "Zoolock", "games": 7732, "winrate": 56.1}
                        ],
                    }
                ],
                "dimensions": {"periods": ["past_day", "black_empire_ban"]},
            }
        },
    }
    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get(
            "/v1/hsguru/meta?format=standard&rank=legend&period=black_empire_ban&coin=going_first&min_games=100"
        )

    assert response.status_code == 200
    assert response.json()["data"]["coin"] == "going_first"
    assert [row["archetype"] for row in response.json()["data"]["items"]] == ["Zoolock"]


def test_scheduled_economy_refreshes_due_slices_without_retimestamping_cache(
    tmp_path, monkeypatch
) -> None:
    from app import hsguru_meta_matrix as matrix
    from app.firecrawl_backend import FirecrawlScrape
    from app.storage import load_status

    now = datetime(2026, 12, 8, 11, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "true")
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(matrix, "datetime", Clock)
    monkeypatch.setattr(matrix, "RANKS", ("all", "legend", "top_5k"))
    monkeypatch.setattr(matrix, "FORMATS", ("standard",))
    monkeypatch.setattr(matrix, "enrich_current_rows_with_cached_decks", Mock())
    history = Mock()
    monkeypatch.setattr(matrix, "_record_current_history", history)

    calls: set[str] = set()
    fail_key = None

    async def scrape(spec):
        calls.add(spec.key)
        if spec.key == fail_key:
            raise RuntimeError("unavailable")
        return FirecrawlScrape(
            html=HSGURU_TABLE,
            markdown="",
            screenshot=None,
            metadata={"creditsUsed": 1},
            status_code=200,
            final_url=spec.url,
        )

    async def discover(_cached):
        return "patch_37.2.2", {"selected_patch_period": "patch_37.2.2"}

    scrape_current = AsyncMock(
        side_effect=AssertionError("identical matrix slice exists")
    )

    def refresh():
        calls.clear()
        return asyncio.run(
            matrix.refresh_hsguru_meta_matrix(
                scheduled=True,
                attempts=1,
                scrape=scrape,
                scrape_current=scrape_current,
                discover_patch=discover,
            )
        )

    short = {
        f"standard|{rank}|{period}|any_player"
        for rank in ("all", "legend")
        for period in ("past_3_hours", "past_6_hours")
    }
    first = refresh()
    assert first["published"]
    assert not first["complete"]
    assert {key for key in calls if "_hours|" in key} > short
    assert "standard|top_5k|past_30_days|on_coin" in calls
    assert history.call_count == 1

    now += timedelta(hours=12)
    second = refresh()
    assert calls == short
    assert second["published"] and second["scheduled_targets_complete"]
    assert not second["complete"] and not second["retryable"]
    assert load_status(matrix.SOURCE_ID)["fresh_candidate_published"] is False
    dataset = matrix.load_dataset(matrix.SOURCE_ID)
    structured = dataset["data"]["structured"]
    assert history.call_count == 1
    assert (
        structured["current_catalog"]["acquisition"][0]["fetched_at"]
        == "2026-12-08T11:00:00+00:00"
    )
    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        for route in (
            "/v1/hsguru/meta?period=past_30_days",
            "/v1/hsguru/archetypes",
        ):
            response = client.get(route)
            assert response.status_code == 200
            assert response.json()["meta"]["fetched_at"] == "2026-12-08T11:00:00+00:00"
        response = client.get("/v1/hsguru/meta?period=past_3_hours&rank=top_5k")
        assert response.status_code == 200
        assert response.json()["meta"]["fetched_at"] == "2026-12-08T11:00:00+00:00"

    now += timedelta(hours=12)
    fail_key = "standard|all|past_day|any_player"
    failed = refresh()
    assert fail_key in calls and "standard|all|past_week|any_player" in calls
    assert "standard|all|past_30_days|any_player" not in calls
    assert not failed["published"] and failed["retryable"]
    assert matrix.load_dataset(matrix.SOURCE_ID) == dataset

    fail_key = None
    now += timedelta(hours=48)
    assert refresh()["published"]
    assert "standard|all|past_2_weeks|any_player" in calls
    assert "standard|all|past_30_days|any_player" in calls
    scrape_current.assert_not_awaited()


def test_v1_matrix_meta_uses_selected_slice_timestamp_and_not_dataset_timestamp() -> (
    None
):
    fetched = datetime.now(UTC)
    dataset = {
        "fetched_at": fetched.isoformat(),
        "data": {
            "structured": {
                "slices": [
                    {
                        "key": "standard|all|past_day|any_player",
                        "fetched_at": (fetched - timedelta(hours=40)).isoformat(),
                        "rows": [_valid_meta_row()],
                    }
                ]
            }
        },
    }
    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get("/v1/hsguru/meta")

    assert response.status_code == 200
    assert (
        response.json()["meta"]["fetched_at"]
        == (fetched - timedelta(hours=40)).isoformat()
    )
    assert response.json()["meta"]["stale"] is True
    assert "expected_refresh_hours" not in response.json()["meta"]
    assert "stale_after_hours" not in response.json()["meta"]


@pytest.mark.parametrize(
    ("rank", "period", "coin", "cadence", "age", "stale"),
    [
        ("legend", "past_3_hours", "any_player", 12, 13, False),
        ("legend", "past_6_hours", "on_coin", 24, 25, False),
        ("all", "past_30_days", "any_player", 72, 75.5, False),
        ("all", "past_30_days", "any_player", 72, 77, True),
    ],
)
def test_v1_economy_freshness_accounts_for_job_runtime_and_dst(
    monkeypatch, rank, period, coin, cadence, age, stale
) -> None:
    now = datetime(2026, 12, 8, 12, tzinfo=UTC)
    captured = (now - timedelta(hours=age)).isoformat()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr("app.routers.models.datetime", Clock)
    dataset = {
        "fetched_at": now.isoformat(),
        "data": {
            "structured": {
                "scheduled_economy": {"enabled": True},
                "slices": [
                    {
                        "key": f"standard|{rank}|{period}|{coin}",
                        "fetched_at": captured,
                        "rows": [_valid_meta_row()],
                    },
                ],
            },
        },
    }
    with patch("app.routers.hsguru_meta.load_dataset", return_value=dataset):
        response = client.get(f"/v1/hsguru/meta?rank={rank}&period={period}&coin={coin}")

    assert response.status_code == 200
    meta = response.json()["meta"]
    assert meta["fetched_at"] == captured
    assert meta["stale"] is stale
    assert meta["expected_refresh_hours"] == cadence
    assert meta["stale_after_hours"] == cadence + 4


def test_balance_window_follows_menu_order_and_expires() -> None:
    from app.hsguru_meta_matrix import active_balance_window, resolve_current_hsguru_period

    patch_id = "patch_37.2.2"
    numeric = '<a href="/meta?period=patch_37.2.2">37.2.2</a>'
    hotfix = '<a href="/meta?period=arcane_seal_nerf">Arcane Seal Nerf</a>'
    assert active_balance_window(hotfix + numeric, patch_id) == "arcane_seal_nerf"
    assert active_balance_window(numeric + hotfix, patch_id) is None
    assert active_balance_window(hotfix, patch_id) is None
    assert active_balance_window(hotfix.replace("Arcane Seal Nerf", "Brawl") + numeric, patch_id) is None
    assert active_balance_window(hotfix.replace("/meta", "https://example.org/meta") + numeric, patch_id) is None
    catalog = {"criteria": {"period": "arcane_seal_nerf"}}
    cached = {"data": {"structured": {"current_catalog": catalog}}}
    assert resolve_current_hsguru_period(cached) == "arcane_seal_nerf"
