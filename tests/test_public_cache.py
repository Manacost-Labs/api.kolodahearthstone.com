from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app.main import app
from app.public_cache import (
    _FETCHED_AT,
    NO_STORE_CACHE_CONTROL,
    PUBLIC_CACHE_CONTROL,
    PublicCacheMiddleware,
    cache_revision,
)
from app.storage import load_dataset, save_dataset

client = TestClient(app)


def test_canonical_v1_get_returns_etag_and_conditional_304() -> None:
    fetched_at = datetime.now(UTC).isoformat()
    payload = {
        "count": 1,
        "fetched_at": fetched_at,
        "heroes": [{"hero": "A.F. Kay", "dbfId": 1}],
    }
    with patch("app.hsreplay_bg_hero_details.list_bg_heroes", return_value=payload):
        first = client.get(
            "/v1/battlegrounds/heroes",
            headers={"Origin": "https://api.kolodahearthstone.com"},
        )
        second = client.get(
            "/v1/battlegrounds/heroes",
            headers={
                "If-None-Match": first.headers["etag"],
                "Origin": "https://api.kolodahearthstone.com",
            },
        )

    assert first.status_code == 200
    assert first.headers["cache-control"] == PUBLIC_CACHE_CONTROL
    assert first.headers["etag"].startswith('"')
    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["etag"] == first.headers["etag"]
    assert second.headers["access-control-allow-origin"] == "https://api.kolodahearthstone.com"


def test_matrix_slice_rechecks_staleness_on_conditional_get() -> None:
    captured = datetime(2026, 12, 8, 0, tzinfo=UTC)
    fetched_at = captured.isoformat()
    dataset = {
        "fetched_at": fetched_at,
        "data": {"structured": {
            "scheduled_economy": {"enabled": True},
            "slices": [{
                "key": "standard|legend|past_3_hours|any_player",
                "fetched_at": fetched_at,
                "rows": [{"games": 100, "archetype": "Fixture"}],
            }],
        }},
    }
    url = "/v1/hsguru/meta?rank=legend&period=past_3_hours"
    with (
        patch("app.routers.hsguru_meta.load_dataset", return_value=dataset),
        patch("app.routers.models.datetime", wraps=datetime) as clock,
    ):
        clock.now.return_value = captured + timedelta(hours=15)
        first = client.get(url)
        clock.now.return_value = captured + timedelta(hours=17)
        second = client.get(url, headers={"If-None-Match": first.headers.get("etag", "*")})

    assert first.status_code == second.status_code == 200
    assert first.json()["meta"]["stale"] is False
    assert second.json()["meta"]["stale"] is True
    assert second.json()["meta"]["fetched_at"] == fetched_at
    assert second.headers["cache-control"] == NO_STORE_CACHE_CONTROL


@pytest.mark.parametrize(("age_hours", "stale"), [(25, False), (29, True)])
def test_archetype_catalog_rechecks_freshness_on_conditional_get(
    age_hours: int, stale: bool
) -> None:
    captured = datetime(2026, 12, 8, 0, tzinfo=UTC)
    fetched_at = captured.isoformat()
    save_dataset(
        "hsguru_meta_matrix",
        {
            "source_id": "hsguru_meta_matrix",
            "fetched_at": (captured + timedelta(hours=12)).isoformat(),
            "data": {"structured": {
                "scheduled_economy": {"enabled": True},
                "current_catalog": {
                    "criteria": {"period": "patch_36.0.3", "rank": "all"},
                    "acquisition": [{"format": "standard", "fetched_at": fetched_at}],
                    "archetypes": [{"format": "standard", "archetype": "Fixture", "games": 100}],
                },
            }},
        },
    )
    url = "/v1/hsguru/archetypes?format=standard"
    with patch("app.routers.models.datetime", wraps=datetime) as clock:
        clock.now.return_value = captured + timedelta(hours=23)
        first = client.get(url)
        clock.now.return_value = captured + timedelta(hours=age_hours)
        second = client.get(url, headers={"If-None-Match": first.headers.get("etag", "*")})

    assert first.status_code == second.status_code == 200
    assert first.json()["meta"]["stale"] is False
    assert second.json()["meta"]["stale"] is stale
    assert second.json()["meta"]["fetched_at"] == fetched_at
    assert second.json()["data"] == first.json()["data"]
    assert second.headers["cache-control"] == NO_STORE_CACHE_CONTROL


@pytest.mark.parametrize("view", ["meta", "decks"])
def test_brawl_rechecks_freshness_on_conditional_get(view: str) -> None:
    captured = datetime(2026, 12, 8, 0, tzinfo=UTC)
    fetched_at = captured.isoformat()
    rows = [{"archetype": "Fixture", "games": 100}]
    save_dataset(
        "hsguru_brawl",
        {
            "source_id": "hsguru_brawl",
            "fetched_at": fetched_at,
            "data": {"structured": {
                "meta": [{"key": "all|any_player|any", "rows": rows}],
                "decks": [{"rank": "all", "rows": rows}],
            }},
        },
    )
    url = f"/v1/hsguru/brawl/{view}"
    with patch("app.routers.models.datetime", wraps=datetime) as clock:
        clock.now.return_value = captured + timedelta(hours=15)
        first = client.get(url)
        clock.now.return_value = captured + timedelta(hours=17)
        second = client.get(url, headers={"If-None-Match": first.headers.get("etag", "*")})

    assert first.status_code == second.status_code == 200
    assert first.json()["meta"]["stale"] is False
    assert second.json()["meta"]["stale"] is True
    assert second.json()["meta"]["fetched_at"] == fetched_at
    assert second.json()["data"] == first.json()["data"]


@pytest.mark.parametrize("path", [
    "/v1/hsguru/matchups",
    "/v1/hsguru/matchups/slices",
    "/v1/hsguru/mulligan",
    "/v1/hsguru/mulligan/slices",
    "/v1/hsguru/class-matchups",
])
def test_slice_views_do_not_use_dataset_validators_for_time_based_freshness(path: str) -> None:
    stale = False

    async def serve_slice(_request):
        return JSONResponse({"meta": {"stale": stale}})

    middleware_client = TestClient(
        PublicCacheMiddleware(Starlette(routes=[Route(path, serve_slice)]))
    )
    first = middleware_client.get(path)
    stale = True
    second = middleware_client.get(
        path, headers={"If-None-Match": first.headers.get("etag", "*")}
    )

    assert first.status_code == second.status_code == 200
    assert first.json()["meta"]["stale"] is False
    assert second.json()["meta"]["stale"] is True
    assert second.headers["cache-control"] == NO_STORE_CACHE_CONTROL


def test_canonical_battlegrounds_uses_dataset_specific_cache_revision() -> None:
    with (
        patch(
            "app.public_cache._dataset_timestamp",
            side_effect=lambda source_id: f"{source_id}-revision",
        ) as dataset_timestamp,
        patch("app.public_cache._latest_dataset_timestamp") as latest_timestamp,
    ):
        revision = cache_revision("/v1/battlegrounds/heroes", b"mode=solo")
        compositions = cache_revision("/v1/battlegrounds/heroes/compositions", b"")
        arena_cards = cache_revision("/v1/arena/cards", b"fields=id")

    # The list numbers come from the daily hero list when it is fresher, so
    # either dataset changes the revision.
    assert revision == (
        "hsreplay_battlegrounds_hero_details-revision:"
        "hsreplay_battlegrounds_heroes-revision"
    )
    assert compositions == (
        "hsreplay_battlegrounds_hero_details-revision:"
        "hsreplay_battlegrounds_compositions-revision"
    )
    assert arena_cards == "hsreplay_arena_cards_advanced-revision"
    assert [call.args[0] for call in dataset_timestamp.call_args_list[:2]] == [
        "hsreplay_battlegrounds_hero_details",
        "hsreplay_battlegrounds_heroes",
    ]
    latest_timestamp.assert_not_called()


def test_dataset_etag_changes_with_fetched_at() -> None:
    source_id = "hsreplay_arena"
    first_time = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    save_dataset(
        source_id, {"source_id": source_id, "fetched_at": first_time, "data": {}}
    )
    first = client.get(f"/datasets/{source_id}")

    second_time = datetime.now(UTC).isoformat()
    save_dataset(
        source_id, {"source_id": source_id, "fetched_at": second_time, "data": {}}
    )
    second = client.get(f"/datasets/{source_id}")

    assert first.status_code == second.status_code == 200
    assert first.headers["etag"] != second.headers["etag"]


def test_health_and_ui_are_not_publicly_cached() -> None:
    health = client.get("/health")
    assert "etag" not in health.headers
    assert "cache-control" not in health.headers


def test_legacy_api_shape_is_unchanged_and_gets_cache_headers() -> None:
    expected = {
        "type": "bg_heroes",
        "mode": "solo",
        "count": 1,
        "fetched_at": None,
        "filters": {},
        "source": {},
        "heroes": [{"hero": "A.F. Kay"}],
    }
    with patch("app.hsreplay_bg_hero_details.list_bg_heroes", return_value=expected):
        response = client.get("/api/bg/heroes")

    assert response.status_code == 200
    assert response.json() == expected
    assert response.headers["cache-control"] == PUBLIC_CACHE_CONTROL
    assert "etag" in response.headers


def test_cache_revision_is_best_effort_when_storage_is_unavailable() -> None:
    _FETCHED_AT.clear()
    with patch("app.public_cache.load_dataset", side_effect=PermissionError("denied")):
        assert cache_revision("/datasets", b"") == "not-cached"


def test_dataset_revision_reads_an_unchanged_file_once() -> None:
    source_id = "hsreplay_arena"
    fetched_at = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    save_dataset(source_id, {"source_id": source_id, "fetched_at": fetched_at, "data": {}})
    _FETCHED_AT.clear()
    with patch("app.public_cache.load_dataset", wraps=load_dataset) as reads:
        first = cache_revision(f"/datasets/{source_id}", b"")
        second = cache_revision(f"/datasets/{source_id}", b"")

    assert first == second
    assert first.startswith(fetched_at)
    assert reads.call_count == 1


def test_global_revision_does_not_reparse_published_datasets_per_request() -> None:
    source_id = "hsreplay_arena"
    fetched_at = (datetime.now(UTC) - timedelta(minutes=4)).isoformat()
    save_dataset(source_id, {"source_id": source_id, "fetched_at": fetched_at, "data": {}})
    _FETCHED_AT.clear()
    first = cache_revision("/v1/hsguru/meta", b"rank=legend")
    with patch("app.public_cache.load_dataset", wraps=load_dataset) as reads:
        second = cache_revision("/v1/hsguru/meta", b"rank=legend")

    assert first == second
    assert source_id not in [call.args[0] for call in reads.call_args_list]


def test_rewritten_dataset_changes_the_memoized_revision() -> None:
    source_id = "hsreplay_arena"
    first_time = (datetime.now(UTC) - timedelta(minutes=3)).isoformat()
    save_dataset(source_id, {"source_id": source_id, "fetched_at": first_time, "data": {}})
    first = cache_revision(f"/datasets/{source_id}", b"")
    second_time = datetime.now(UTC).isoformat()
    save_dataset(source_id, {"source_id": source_id, "fetched_at": second_time, "data": {}})
    second = cache_revision(f"/datasets/{source_id}", b"")

    assert first.startswith(first_time)
    assert second.startswith(second_time)


def test_hsguru_legend_deck_revision_reads_only_its_catalog() -> None:
    with (
        patch(
            "app.public_cache._dataset_timestamp", return_value="catalog-revision"
        ) as dataset_timestamp,
        patch("app.public_cache._latest_dataset_timestamp") as latest_timestamp,
        patch(
            "app.hsguru_decks.hsguru_matrix_cache_revision",
            return_value="matrix-revision",
        ),
    ):
        revision = cache_revision(
            "/v1/constructed/hsguru-deck",
            b"archetype=XL+Mill+Druid&format_name=wild&rank=legend",
        )

    assert revision == "catalog-revision:matrix-revision"
    dataset_timestamp.assert_called_once_with("hsguru_deck_catalog_wild_legend")
    latest_timestamp.assert_not_called()


def test_hsguru_all_rank_deck_revision_reads_its_preloaded_catalog() -> None:
    with (
        patch(
            "app.public_cache._dataset_timestamp", return_value="all-catalog-revision"
        ) as dataset_timestamp,
        patch("app.public_cache._latest_dataset_timestamp") as latest_timestamp,
        patch(
            "app.hsguru_decks.hsguru_matrix_cache_revision",
            return_value="matrix-revision",
        ),
    ):
        revision = cache_revision(
            "/v1/constructed/hsguru-deck",
            b"archetype=XL+HL+Exodia+Mage&format_name=wild&rank=all",
        )

    assert revision == "all-catalog-revision:matrix-revision"
    dataset_timestamp.assert_called_once_with("hsguru_deck_catalog_wild_all")
    latest_timestamp.assert_not_called()


def test_hsguru_other_rank_revision_uses_the_all_rank_fallback_catalog() -> None:
    with (
        patch(
            "app.public_cache._dataset_timestamp", return_value="all-catalog-revision"
        ) as dataset_timestamp,
        patch("app.public_cache._latest_dataset_timestamp") as latest_timestamp,
        patch(
            "app.hsguru_decks.hsguru_matrix_cache_revision",
            return_value="matrix-revision",
        ),
    ):
        revision = cache_revision(
            "/v1/constructed/hsguru-deck",
            b"archetype=Weapon+Rogue&format_name=wild&rank=diamond_4to1",
        )

    assert revision == "all-catalog-revision:matrix-revision"
    dataset_timestamp.assert_called_once_with("hsguru_deck_catalog_wild_all")
    latest_timestamp.assert_not_called()


def test_hsguru_archetype_revision_tracks_deck_join() -> None:
    with patch(
        "app.hsguru_decks.hsguru_matrix_cache_revision",
        return_value="patch_36.2.0:joined-at",
    ):
        revision = cache_revision("/v1/hsguru/archetypes", b"format=wild")

    assert revision == "patch_36.2.0:joined-at"


def test_hsguru_analysis_endpoint_never_returns_a_precomputed_304() -> None:
    fetched_at = datetime.now(UTC).isoformat()
    dataset = {
        "source_id": "hsguru_archetype_analysis",
        "fetched_at": fetched_at,
        "data": {
            "structured": {
                "type": "hsguru_archetype_analysis",
                "archetypes": [
                    {
                        "format": "standard",
                        "archetype": "Void Soul DH",
                        "updated_at": fetched_at,
                    }
                ],
            }
        },
    }
    status = {
        "state": "ok",
        "published": True,
        "serving_cached_dataset": False,
        "fetched_at": fetched_at,
    }
    url = (
        "/v1/hsguru/archetypes/analysis?"
        "archetype=Void%20Soul%20DH&format=standard"
    )
    with (
        patch("app.routers.hsguru_meta.load_dataset", return_value=dataset),
        patch("app.storage.load_status", return_value=status),
    ):
        first = client.get(url)
        second = client.get(url, headers={"If-None-Match": '"stale"'})

    assert first.status_code == second.status_code == 200
    assert "etag" not in first.headers
    assert first.headers["cache-control"] == NO_STORE_CACHE_CONTROL
    assert second.headers["cache-control"] == NO_STORE_CACHE_CONTROL
    assert second.json()["meta"]["fresh_candidate_published"] is True


def test_live_hsguru_deck_endpoint_never_returns_disk_based_304() -> None:
    first_row = {
        "archetype": "Big Shaman",
        "format": "Wild",
        "deck_code": "AAECAaoIFirstLiveDeckCode1234567890==",
    }
    second_row = {
        **first_row,
        "deck_code": "AAECAaoISecondLiveDeckCode123456789==",
    }
    url = (
        "/v1/constructed/hsguru-deck?"
        "archetype=Big%20Shaman&format_name=wild&rank=legend"
    )
    with patch(
        "app.routers.constructed.exact_hsguru_decks",
        side_effect=[[first_row], [second_row]],
    ):
        first = client.get(url)
        second = client.get(
            url,
            headers={"If-None-Match": first.headers.get("etag", '"stale"')},
        )

    assert first.status_code == 200
    assert second.status_code == 200
    assert "etag" not in first.headers
    assert first.json()["data"][0]["deck_code"] != second.json()["data"][0]["deck_code"]


def _consumer_decks_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE decks (
          id INTEGER, source_id TEXT, title TEXT, archetype TEXT, class TEXT,
          format TEXT, deck_code TEXT, win_rate REAL, updated_at TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO decks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            1,
            "consumer-test",
            "Spell Mage",
            "Spell Mage",
            "Mage",
            "standard",
            "AAECA-test",
            52.5,
            "2026-07-12T08:00:00+00:00",
        ),
    )
    return conn


def test_deckview_legacy_decks_contract_remains_unchanged() -> None:
    with patch(
        "app.db.get_db_connection",
        side_effect=[_consumer_decks_connection(), _consumer_decks_connection()],
    ):
        response = client.get("/api/db/decks?source_id=consumer-test&limit=50&offset=0")

    assert response.status_code == 200
    assert response.json() == {
        "total": 1,
        "limit": 50,
        "offset": 0,
        "decks": [
            {
                "id": 1,
                "source_id": "consumer-test",
                "title": "Spell Mage",
                "archetype": "Spell Mage",
                "class": "Mage",
                "format": "standard",
                "deck_code": "AAECA-test",
                "win_rate": 52.5,
                "updated_at": "2026-07-12T08:00:00+00:00",
            }
        ],
    }


def test_global_revision_reads_parser_control_state_once() -> None:
    from app import public_cache
    from app.parser_control import EARLY_SOURCE_IDS, ParserControlStore

    for source_id in sorted(EARLY_SOURCE_IDS)[:3]:
        save_dataset(
            source_id,
            {"source_id": source_id, "fetched_at": datetime.now(UTC).isoformat(), "data": {}},
        )
    unshared = max(
        value
        for source in public_cache.SOURCES
        if (value := public_cache._dataset_timestamp(source.id))
    )
    with patch.object(
        ParserControlStore, "read_state", autospec=True, side_effect=ParserControlStore.read_state
    ) as reads:
        shared = cache_revision("/v1/hsguru/meta", b"rank=legend")

    assert shared == unshared
    assert reads.call_count == 1


def test_health_freshness_is_bounded_like_the_diagnostics_outside_tests() -> None:
    from app.routers import system

    system._public_freshest = None
    with (
        patch("app.config.python_environment", return_value="production"),
        patch.object(system, "_public_freshest_timestamp", return_value="2026-10-20T10:00:00+00:00") as compute,
    ):
        first = system._cached_public_freshest_timestamp()
        second = system._cached_public_freshest_timestamp()
    system._public_freshest = None

    assert first == second == "2026-10-20T10:00:00+00:00"
    assert compute.call_count == 1


def test_same_size_rewrite_within_timestamp_granularity_changes_the_revision() -> None:
    import os

    from app.config import data_dir

    source_id = "hsreplay_arena"
    first_time = "2026-10-20T10:00:00.000000+00:00"
    second_time = "2026-10-20T16:00:00.000000+00:00"
    save_dataset(source_id, {"source_id": source_id, "fetched_at": first_time, "data": {}})
    path = data_dir() / "datasets" / f"{source_id}.json"
    pinned = path.stat()
    first = cache_revision(f"/datasets/{source_id}", b"")
    save_dataset(source_id, {"source_id": source_id, "fetched_at": second_time, "data": {}})
    # A coarse clock gives the rewrite the same timestamps and size.
    os.utime(path, ns=(pinned.st_atime_ns, pinned.st_mtime_ns))
    assert path.stat().st_size == pinned.st_size
    second = cache_revision(f"/datasets/{source_id}", b"")

    assert first.startswith(first_time)
    assert second.startswith(second_time)
