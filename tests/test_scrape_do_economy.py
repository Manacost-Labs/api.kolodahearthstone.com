import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app import hsguru_matchups, metastats
from app.sources import SOURCE_BY_ID


def test_economy_matchups_defers_second_read_of_short_slice(monkeypatch):
    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "1")
    now = datetime(2026, 12, 8, 12, tzinfo=UTC)
    target = {
        "format": "standard",
        "period": "past_3_hours",
        "last_success_at": (now - timedelta(hours=2)).isoformat(),
    }
    assert hsguru_matchups.due_score(target, now) is None


def test_economy_metastats_uses_validated_direct_http(monkeypatch):
    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "1")
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, text="valid HTML")
    )
    monkeypatch.setattr(
        metastats.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=transport, **kw),
    )

    async def cloud(*args, **kwargs):
        return type("Scrape", (), {"html": "valid HTML", "backend": "scrape_do"})()

    monkeypatch.setattr(metastats, "scrape_source_with_options", cloud)
    result = asyncio.run(
        metastats._fetch_cloud_html(
            SOURCE_BY_ID["metastats_matchups"],
            accept_html=lambda html: html == "valid HTML",
        )
    )
    assert result == ("valid HTML", "direct")


def test_economy_metastats_does_not_replace_failure_with_residential_spend(monkeypatch):
    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "1")
    monkeypatch.setattr(
        metastats, "_metastats_class_html_is_usable", lambda *args: False
    )

    async def unavailable(*args, **kwargs):
        raise RuntimeError("unavailable")

    async def residential(*args, **kwargs):
        pytest.fail("unexpected paid residential fallback")

    monkeypatch.setattr(metastats, "_fetch_cloud_html", unavailable)
    monkeypatch.setattr(metastats, "_fetch_residential_html", residential)
    with pytest.raises(RuntimeError, match="invalid content"):
        asyncio.run(
            metastats._fetch_metastats_class(
                SOURCE_BY_ID["metastats_decks"],
                "DeathKnight",
                semaphore=asyncio.Semaphore(1),
                proxy_unavailable=asyncio.Event(),
            )
        )


def test_economy_matchup_is_not_stale_before_its_next_scheduled_collection(monkeypatch):
    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "1")
    now = datetime(2026, 12, 8, 12, tzinfo=UTC)
    row = {
        "format": "standard",
        "period": "past_day",
        "active": True,
        "last_success_at": (now - timedelta(hours=5, minutes=30)).isoformat(),
        "fetched_at": (now - timedelta(hours=5, minutes=30)).isoformat(),
    }
    assert not hsguru_matchups.slice_is_stale(row, now=now)


def test_brawl_source_does_not_expire_during_a_normal_long_warsaw_slot():
    assert SOURCE_BY_ID["hsguru_brawl"].stale_hours >= 14
