"""A scheduled public pause must neither refresh nor mislabel retained all-rank builds."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from hearthstone.deckstrings import write_deckstring
from hearthstone.enums import FormatType

from app import hsguru_deck_catalog_refresh as catalog
from app import hsguru_decks as deck
from app import phoenix_transport as phoenix

PERIOD = "past_week"


def code(fmt, index=0):
    cards = [(i + index, 2) for i in range(1001, 1016)]
    mode = FormatType.FT_STANDARD if fmt == "standard" else FormatType.FT_WILD
    return write_deckstring(cards, [7], mode)


def dataset(fmt, stamp):
    return {
        "source_id": f"hsguru_deck_catalog_{fmt}_all",
        "period": PERIOD,
        "fetched_at": stamp,
        "state": "ok",
        "criteria": {"format": fmt, "rank": "all", "period": PERIOD},
        "sample_state": "complete",
        "missing_archetypes": [],
        "zero_sample_archetypes": ["Control Mage"],
        "collection_version": 2,
        "data": [
            {
                "title": "Test Warrior",
                "format": fmt.upper(),
                "deck_code": code(fmt, i),
                "games": 101,
                "win_rate": 45.2,
            }
            for i in range(20)
        ],
    }


def run_job(monkeypatch, provider, *, loader=catalog.load_dataset):
    path = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "refresh-hsguru-deck-catalog.py"
    )
    spec = importlib.util.spec_from_file_location("catalog_pause_job", path)
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    secondary, join, fallback = Mock(), Mock(), AsyncMock()
    result = asyncio.run(
        catalog.refresh_all_deck_catalogs(
            refresh=provider,
            refresh_fallback=fallback,
            join=join,
            catalog_periods=secondary,
            load_persisted=loader,
        )
    )
    monkeypatch.setattr(
        script, "refresh_all_deck_catalogs", AsyncMock(return_value=result)
    )
    status = asyncio.run(script.main())
    join.assert_not_called()
    if provider.await_count == 1:
        secondary.assert_not_called()
    fallback.assert_not_awaited()
    return status, result


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(catalog, "current_hsguru_deck_period", lambda: PERIOD)
    deck._catalog_memory.clear()
    directory = tmp_path / "datasets"
    directory.mkdir()
    stamp = (datetime.now(UTC) - timedelta(days=4)).isoformat()
    result = {}
    for fmt in ("standard", "wild"):
        payload = dataset(fmt, stamp)
        path = directory / (payload["source_id"] + ".json")
        path.write_text(json.dumps(payload))
        result[fmt] = path
    yield result
    deck._catalog_memory.clear()


def pause():
    return phoenix.PhoenixError(
        "paused", 429, retry_after="1800", pause_reason="phoenix_browser_access_pause"
    )


def test_scheduled_pause_keeps_compositions_separate_from_fresh_legend(
    saved, monkeypatch
):
    initial = {fmt: (p.stat().st_mtime_ns, p.read_bytes()) for fmt, p in saved.items()}
    provider = AsyncMock(side_effect=pause())
    rc, result = run_job(monkeypatch, provider)
    provider.assert_awaited_once_with("standard", "legend", period=PERIOD)
    assert rc == 10 and result["state"] == "partial" and not result["datasets"]
    assert result["failure_reason_code"] == "access_blocked" and not result["retryable"]
    assert (
        result["stop_reason"] == "phoenix_browser_access_pause"
        and result["local_pause_seconds"] == 1800
    )
    assert set(result["errors"]) == {"standard_legend"}
    assert set(result["cached_compositions"]) == {"standard_all", "wild_all"}
    for fmt, path in saved.items():
        meta = result["cached_compositions"][f"{fmt}_all"]
        assert meta == {
            "decks": 20,
            "period": PERIOD,
            "rank": "all",
            "fetched_at": json.loads(initial[fmt][1])["fetched_at"],
        }
        assert (path.stat().st_mtime_ns, path.read_bytes()) == initial[fmt]
        rows = deck.cached_hsguru_catalog_decks(
            "Test Warrior", fmt, "legend", period=PERIOD
        )
        assert len(rows) == 20
        assert all(
            r["sample_rank"] == "all" and r["win_rate"] is None and r["games"] is None
            for r in rows
        )


@pytest.mark.parametrize(
    "reason,status",
    [
        ("access_denied", 403),
        ("challenge_confirmed", 403),
        ("upstream", 503),
        ("daily_limit", 0),
        ("health_unavailable", 0),
        ("overloaded", 0),
        ("account_challenge_pause", 0),
        ("paused", 0),
    ],
)
def test_no_retained_success_for_unverified_or_new_errors(
    saved, monkeypatch, reason, status
):
    provider = AsyncMock(
        side_effect=phoenix.PhoenixError(
            reason, status, retry_after=None if reason == "paused" else "300"
        )
    )
    rc, result = run_job(monkeypatch, provider)
    assert (
        rc == 1
        and not result.get("cached_compositions")
        and not result.get("local_pause_seconds")
    )
    assert result["state"] == "partial" and provider.await_count == 1


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "corrupt",
        "expired",
        "future",
        "other_period",
        "wrong_source",
        "rank",
        "wrong_format",
        "wrong_row",
        "no_title",
        "bad_code",
        "other_code",
        "duplicate",
        "partial",
        "too_small",
        "changed",
        "wrong_sample_period",
        "ranked_row",
        "count",
        "zero_cards",
        "title_type",
    ],
)
def test_cache_must_be_usable_in_both_formats(saved, monkeypatch, damage):
    path = saved["wild"]
    obj = json.loads(path.read_bytes())
    row = obj["data"][0]
    if damage == "missing":
        path.unlink()
    elif damage == "corrupt":
        path.write_bytes(b"{")
    elif damage in ("expired", "future"):
        obj["fetched_at"] = (
            datetime.now(UTC) + timedelta(days=1 if damage == "future" else -8)
        ).isoformat()
    elif damage == "other_period":
        obj["period"] = obj["criteria"]["period"] = "past_day"
    elif damage == "wrong_source":
        obj["source_id"] = "hsguru_deck_catalog_standard_all"
    elif damage == "rank":
        obj["criteria"]["rank"] = "legend"
    elif damage == "wrong_format":
        obj["criteria"]["format"] = "standard"
    elif damage == "wrong_row":
        row["format"] = "standard"
    elif damage == "no_title":
        row["title"] = " "
    elif damage == "bad_code":
        row["deck_code"] = "not-a-code"
    elif damage == "other_code":
        row["deck_code"] = code("standard")
    elif damage == "duplicate":
        row["deck_code"] = obj["data"][1]["deck_code"]
    elif damage == "partial":
        obj["missing_archetypes"] = ["Test"]
    elif damage == "too_small":
        obj["data"] = [row]
    elif damage == "ranked_row":
        row["sample_rank"] = "legend"
    elif damage == "wrong_sample_period":
        row["sample_period"] = "past_day"
    elif damage == "count":
        obj["data"].append(None)
    elif damage == "zero_cards":
        row["deck_code"] = write_deckstring([], [7], FormatType.FT_WILD)
    elif damage == "title_type":
        row["title"] = []
    elif damage != "changed":
        pytest.fail(damage)
    if damage not in ("missing", "corrupt"):
        path.write_text(json.dumps(obj))

    def load(name):
        data = catalog.load_dataset(name)
        if damage == "changed" and name.endswith("wild_all"):
            data["fetched_at"] = datetime.now(UTC).isoformat()
        return data

    provider = AsyncMock(side_effect=pause())
    rc, result = run_job(monkeypatch, provider, loader=load)
    assert (
        rc == 1 and not result.get("cached_compositions") and result["datasets"] == {}
    )
    assert provider.await_count == 1 and result["state"] == "partial"


def test_changed_period_and_independent_failures_stay_errors(saved, monkeypatch):
    monkeypatch.setattr(
        catalog, "current_hsguru_deck_period", Mock(side_effect=[PERIOD, "new_period"])
    )
    rc, result = run_job(monkeypatch, AsyncMock(side_effect=pause()))
    assert (
        rc == 1
        and not result.get("cached_compositions")
        and "period" in result["errors"]
    )
    monkeypatch.setattr(catalog, "current_hsguru_deck_period", lambda: PERIOD)
    rc, result = run_job(
        monkeypatch, AsyncMock(side_effect=[ValueError("schema"), pause()])
    )
    assert (
        rc == 1 and not result.get("cached_compositions") and len(result["errors"]) == 2
    )
