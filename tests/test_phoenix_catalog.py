"""Exercise catalog refusal handling without contacting any sites or providers."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsguru_deck_catalog_refresh as catalog
from app import hsguru_decks as decks
from app import phoenix_transport as phoenix


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    monkeypatch.setattr(catalog, "current_hsguru_deck_period", lambda: "past_week")
    monkeypatch.setattr(decks, "_PAGE_RETRY_DELAYS_SECONDS", (0, 0))
    monkeypatch.setattr(decks, "write_json", Mock())
    provider = AsyncMock(side_effect=phoenix.PhoenixError("paused", 429))
    monkeypatch.setattr(decks, "scrape_source_with_options", provider)
    decks.reset_hsguru_catalog_provider_state()
    yield provider
    decks.write_json.assert_not_called()


def test_single_catalog_request_stops_all_formats_and_periods(local):
    fallback = AsyncMock()
    joined = Mock()
    secondary = Mock(return_value=("past_30_days",))
    result = asyncio.run(
        catalog.refresh_all_deck_catalogs(
            refresh_fallback=fallback,
            join=joined,
            catalog_periods=secondary,
            period_formats=lambda _: ("standard", "wild"),
        )
    )
    assert local.await_count == 1
    assert result["state"] == "partial" and result["stop_reason"] == "phoenix_paused"
    assert result["failure_reason_code"] == "rate_limited"
    assert not result["datasets"] and len(result["errors"]) == 1
    assert not result["retryable"]
    fallback.assert_not_awaited()
    secondary.assert_not_called()
    joined.assert_not_called()


def test_stop_after_first_rejected_chunk_leaves_no_background_tasks(local):
    async def check():
        with pytest.raises(phoenix.PhoenixError, match="paused"):
            await decks._fetch_catalog_chunks(
                "standard",
                [f"Deck {i}" for i in range(120)],
                period="past_week",
                size=1,
            )
        await asyncio.sleep(0)
        assert not [
            task for task in asyncio.all_tasks() if task is not asyncio.current_task()
        ]

    asyncio.run(check())
    assert local.await_count == 1


@pytest.mark.parametrize("replay", [False, True])
def test_stop_fallback_window_without_classifying_it_as_empty(local, replay):
    with pytest.raises(phoenix.PhoenixError, match="paused"):
        if replay:
            asyncio.run(
                decks._fetch_replay_decks(
                    "standard",
                    "Quest Mage",
                    period="past_week",
                    windows=("past_week", "past_30_days"),
                )
            )
        else:
            asyncio.run(
                decks._fetch_fallback_decks(
                    "standard",
                    "Quest Mage",
                    batch_number=1,
                    period="past_week",
                    windows=(("past_week", 50), ("past_30_days", 50)),
                )
            )
    assert local.await_count == 1


def test_failure_after_a_completed_catalog_preserves_it_and_stops_join(local):
    refresh = AsyncMock(
        side_effect=[[{"deck": "first"}], phoenix.PhoenixError("access_denied", 403)]
    )
    joined = Mock()
    result = asyncio.run(
        catalog.refresh_all_deck_catalogs(
            refresh=refresh,
            join=joined,
            catalog_periods=lambda: (),
        )
    )
    assert refresh.await_count == 2
    assert (
        result["state"] == "partial"
        and result["stop_reason"] == "phoenix_access_denied"
    )
    assert result["datasets"] == {"standard_legend": {"decks": 1, "state": "ok"}}
    assert result["failure_reason_code"] == "access_blocked"
    joined.assert_not_called()
    local.assert_not_awaited()


def test_new_job_after_a_refusal_is_independent(local):
    async def two_runs():
        blocked = AsyncMock(side_effect=phoenix.PhoenixError("daily_limit", 429))
        first = await catalog.refresh_all_deck_catalogs(
            refresh=blocked, catalog_periods=lambda: ()
        )
        normal = AsyncMock(side_effect=RuntimeError("one isolated parse error"))
        second = await catalog.refresh_all_deck_catalogs(
            refresh=normal, catalog_periods=lambda: ()
        )
        assert first["stop_reason"] == "phoenix_daily_limit"
        assert blocked.await_count == 1 and normal.await_count == 4
        assert "stop_reason" not in second

    asyncio.run(two_runs())
