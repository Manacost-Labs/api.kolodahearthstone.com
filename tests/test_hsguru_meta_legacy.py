from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from app.hsguru_meta_matrix import MIN_GAMES, SOURCE_ID, iter_slice_specs
from app.main import app
from app.sources import SOURCE_BY_ID
from app.storage import load_dataset, save_dataset

client = TestClient(app)
SOURCE = SOURCE_BY_ID["hsguru_meta_standard_legend"]
PERIOD = "patch_37.2.2"


def _matrix(*, fetched_at: str, bad_slice: str | None = None) -> dict:
    spec = next(
        spec
        for spec in iter_slice_specs((PERIOD,))
        if spec.key == f"standard|legend|{PERIOD}|any_player"
    )
    rows = [
        {
            "archetype": "Quest Mage" if i == 0 else f"Strategy {i}",
            "games": 742 if i == 0 else 180 if i < 10 else 98,
            "winrate": 51.1,
            "popularity": 0.8,
            "turns": 9.1,
            "duration_minutes": 8.0,
            "climbing_speed": -0.4,
        }
        for i in range(11)
    ]
    item = {
        "key": spec.key,
        "format": spec.format,
        "rank": spec.rank,
        "period": spec.period,
        "coin": spec.coin,
        "source_url": spec.url,
        "fetched_at": fetched_at,
        "rows": rows,
        "row_counts": {
            str(n): sum(row["games"] >= n for row in rows) for n in MIN_GAMES
        },
        "backend": "scrape_do",
        "quality": {"duplicate_rows_merged": 0, "duplicate_groups": []},
    }
    if bad_slice == "wrong_format":
        item["format"] = "wild"
    elif bad_slice == "failure_cache":
        item["quality"]["serving_cached_slice"] = True
    elif bad_slice == "bad_metrics":
        item["rows"][0]["climbing_speed"] = "unknown"
    return {
        "source_id": SOURCE_ID,
        "state": "ok",
        "fetched_at": datetime.now(UTC).isoformat(),
        "data": {
            "structured": {
                "type": SOURCE_ID,
                "current_catalog": {"criteria": {"period": PERIOD}},
                "dimensions": {"periods": [PERIOD]},
                "slices": [item],
            }
        },
    }


def _explicit_source():
    return replace(SOURCE, url=f"{SOURCE.url}&period={PERIOD}")


def test_scheduled_legacy_publication_preserves_all_heartpulse_fields(
    tmp_path, monkeypatch
):
    from app.hsguru_meta_legacy import publish_scheduled_legacy_meta

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    timestamp = (datetime.now(UTC) - timedelta(hours=5)).isoformat()
    result = asyncio.run(
        publish_scheduled_legacy_meta(_explicit_source(), _matrix(fetched_at=timestamp))
    )
    assert result["state"] == "ok"
    response = client.get(f"/datasets/{SOURCE.id}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["fetched_at"] == payload["publication"]["published_at"] == timestamp
    assert (
        payload["publication"]["source_id"] == payload["data"]["source_id"] == SOURCE.id
    )
    assert payload["publication"]["mode"] == "stable"
    table = payload["data"]["tables"][0]
    assert len(table["rows"]) == 10
    assert table["rows"][0] == [
        "Quest Mage",
        "51.1%",
        "0.8% (742)",
        "9.1",
        "8 min",
        "-0.4",
    ]
    assert table["objects"] == payload["data"]["structured"]["strategies"]
    assert table["objects"][0]["Winrate↓"] == "51.1%"
    assert table["objects"][0]["Popularity"] == "0.8% (742)"

    repeated = asyncio.run(
        publish_scheduled_legacy_meta(_explicit_source(), _matrix(fetched_at=timestamp))
    )
    assert repeated["skipped"] and not repeated["fresh_candidate_published"]
    assert repeated["fetched_at"] == timestamp


@pytest.mark.parametrize(
    "bad_slice", ["wrong_format", "failure_cache", "bad_metrics", "old"]
)
def test_scheduled_legacy_never_publishes_invalid_or_stale_matrix(
    bad_slice,
    tmp_path,
    monkeypatch,
):
    from app.hsguru_meta_legacy import publish_scheduled_legacy_meta

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    ago = timedelta(hours=30 if bad_slice == "old" else 4)
    draft = _matrix(
        fetched_at=(datetime.now(UTC) - ago).isoformat(), bad_slice=bad_slice
    )
    outcome = asyncio.run(publish_scheduled_legacy_meta(_explicit_source(), draft))
    assert outcome["fresh_candidate_published"] is False
    assert load_dataset(SOURCE.id) is None


def test_scheduled_early_legacy_matched_slice_never_enters_provider_preflight(
    tmp_path,
    monkeypatch,
):
    from app.fetcher import refresh_sources
    from app.parser_control import ParserControlStore

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "1")
    store = ParserControlStore(tmp_path)
    store.update_policy(
        expected_revision=1,
        mode="early",
        early_until=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
        reason="Test patch",
        updated_by="test",
    )
    timestamp = (datetime.now(UTC) - timedelta(hours=5)).isoformat()
    save_dataset(SOURCE_ID, _matrix(fetched_at=timestamp))
    with (
        patch(
            "scripts.seed_hs_manacost_patches.current_patch_version",
            return_value="37.2.2",
        ),
        patch(
            "app.preflight.ensure_refresh_preflight", new_callable=AsyncMock
        ) as preflight,
        patch("app.fetcher._run_browser_phase", new_callable=AsyncMock) as browser,
        patch("app.fetcher.fetch_backends", return_value=[]),
    ):
        result = asyncio.run(
            refresh_sources(
                [SOURCE.id],
                respect_section_controls=True,
                persist_reliability=False,
            )
        )

    preflight.assert_not_awaited()
    browser.assert_not_awaited()
    assert result[0]["matrix_slice_key"] == f"standard|legend|{PERIOD}|any_player"
    assert result[0]["fetched_at"] == timestamp


def test_scheduled_stable_legacy_does_not_guess_implicit_upstream_period(
    tmp_path, monkeypatch
):
    from app.fetcher import refresh_sources

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "1")
    timestamp = (datetime.now(UTC) - timedelta(hours=5)).isoformat()
    save_dataset(SOURCE_ID, _matrix(fetched_at=timestamp))
    existing_result = {
        "source_id": SOURCE.id,
        "state": "ok",
        "backend": "test-provider",
    }
    with (
        patch("app.preflight.ensure_refresh_preflight", new_callable=AsyncMock),
        patch(
            "app.fetcher._run_browser_phase",
            new=AsyncMock(return_value=[existing_result]),
        ) as browser,
        patch("app.fetcher.fetch_backends", return_value=[]),
    ):
        results = asyncio.run(
            refresh_sources(
                [SOURCE.id],
                tier="browser_protected",
                respect_section_controls=True,
                persist_reliability=False,
            )
        )

    assert results == [existing_result]
    assert browser.await_args.args[0] == [SOURCE]
    assert load_dataset(SOURCE.id) is None


def test_reused_matrix_slice_can_publish_without_claiming_a_fresh_acquisition(
    tmp_path,
    monkeypatch,
):
    from app.hsguru_meta_legacy import publish_scheduled_legacy_meta

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    timestamp = (datetime.now(UTC) - timedelta(hours=12)).isoformat()
    matrix = _matrix(fetched_at=timestamp)
    matrix["data"]["structured"]["slices"][0]["quality"]["reused_by_cadence"] = True

    outcome = asyncio.run(publish_scheduled_legacy_meta(_explicit_source(), matrix))

    assert load_dataset(SOURCE.id)["fetched_at"] == timestamp
    assert outcome["state"] == "ok"
    assert outcome["fresh_candidate_published"] is False
