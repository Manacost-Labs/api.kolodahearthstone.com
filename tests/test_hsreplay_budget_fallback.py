from __future__ import annotations

import asyncio
import io
import json
import threading
import urllib.parse
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import app.battlegrounds_comps_parse as comps
import app.hsreplay_arena_api as arena
import app.hsreplay_arena_classes_firecrawl as arena_pages
import app.hsreplay_bg_heroes as heroes
import app.hsreplay_bg_stats as bg_stats
import app.hsreplay_bg_timewarped as timewarped
import app.hsreplay_card_periods as card_periods
import app.hsreplay_cards_api as cards
import app.hsreplay_client as client
import app.hsreplay_legendaries_api as legendaries
import app.hsreplay_meta_api as meta
from app.scrape_do_budget import ScrapeDoBudgetExceeded
from app.sources import SOURCE_BY_ID
from app.storage import load_dataset


@pytest.fixture
def refusal() -> ScrapeDoBudgetExceeded:
    return ScrapeDoBudgetExceeded("monthly limit reached")


def _block_fallback(monkeypatch, module, name):
    blocked = AsyncMock(side_effect=AssertionError(f"{name} must not start"))
    monkeypatch.setattr(module, name, blocked)
    return blocked


def test_comps_listing_refusal_skips_markdown_and_html(monkeypatch, refusal) -> None:
    monkeypatch.setattr(comps, "scrape_source", AsyncMock(side_effect=refusal))
    markdown = _block_fallback(monkeypatch, comps, "fetch_hsreplay_markdown")
    html = _block_fallback(monkeypatch, comps, "fetch_hsreplay_html")

    with pytest.raises(ScrapeDoBudgetExceeded) as caught:
        asyncio.run(comps.fetch_battlegrounds_comps())

    assert caught.value is refusal
    markdown.assert_not_awaited()
    html.assert_not_awaited()


@pytest.mark.parametrize(
    ("module", "source_id"),
    [
        (bg_stats, "hsreplay_battlegrounds_minions"),
        (meta, "hsreplay_meta_archetypes_legend_eu_1d"),
    ],
    ids=["bg-minions", "meta-archetypes"],
)
def test_optional_page_refusal_skips_new_json_chain(
    monkeypatch, refusal, module, source_id
) -> None:
    monkeypatch.setattr(module, "scrape_source", AsyncMock(side_effect=refusal))
    json_fetch = _block_fallback(monkeypatch, module, "fetch_hsreplay_json")
    collect = (
        bg_stats.fetch_battlegrounds_minions(source_id)
        if module is bg_stats
        else meta.fetch_hsreplay_meta_archetypes(SOURCE_BY_ID[source_id])
    )

    with pytest.raises(ScrapeDoBudgetExceeded) as caught:
        asyncio.run(collect)

    assert caught.value is refusal
    json_fetch.assert_not_awaited()


def test_ranked_cards_refusal_skips_rendered_period_fallback(
    monkeypatch, refusal
) -> None:
    monkeypatch.setattr(client, "fetch_hsreplay_json", AsyncMock(side_effect=refusal))
    period_fetch = _block_fallback(
        monkeypatch, card_periods, "fetch_hsreplay_card_period_json"
    )

    with pytest.raises(ScrapeDoBudgetExceeded) as caught:
        asyncio.run(
            cards.fetch_hsreplay_ranked_cards(
                SOURCE_BY_ID["hsreplay_cards_wild_platinum_patch"]
            )
        )

    assert caught.value is refusal
    period_fetch.assert_not_awaited()


@pytest.mark.parametrize("refusal_position", [0, 1], ids=["premium", "free"])
def test_legendaries_refusal_skips_remaining_fallbacks(
    monkeypatch, refusal, refusal_position
) -> None:
    json_fetch = AsyncMock(
        side_effect=[RuntimeError("origin unavailable")] * refusal_position + [refusal]
    )
    monkeypatch.setattr(legendaries, "fetch_hsreplay_json", json_fetch)
    firecrawl = _block_fallback(
        monkeypatch, legendaries, "fetch_legendary_groups_via_firecrawl"
    )

    with pytest.raises(ScrapeDoBudgetExceeded) as caught:
        asyncio.run(legendaries.fetch_legendary_groups())

    assert caught.value is refusal
    assert json_fetch.await_count == refusal_position + 1
    firecrawl.assert_not_awaited()


@pytest.mark.parametrize(
    "collector",
    [comps.fetch_battlegrounds_comps, legendaries.fetch_legendary_groups_via_firecrawl],
    ids=["compositions", "arena-legendaries"],
)
def test_html_provider_stops_after_concurrent_json_budget_refusal(
    monkeypatch, tmp_path, collector
) -> None:
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_SCRAPE_DO_TOKEN", "test-token")
    monkeypatch.setenv("HS_SCRAPE_DO_MONTHLY_CREDIT_LIMIT", "1000")
    monkeypatch.setenv("HS_SCRAPE_DO_PRIORITY_CREDIT_RESERVE", "0")
    monkeypatch.setattr("app.meta_intelligence.budget.begin_attempt", lambda _url: None)
    monkeypatch.setattr("app.hsreplay_auth.hsreplay_cookies_for_fetch", list)
    monkeypatch.setattr(client, "hsreplay_cookies_for_fetch", list)
    monkeypatch.setattr(client, "_channel_urls", lambda url, **_: [("scrape_do", url)])
    monkeypatch.setattr("app.firecrawl_backend.scrapfly_configured", lambda: False)
    monkeypatch.setattr(
        "app.firecrawl_backend.brightdata_configured_for_source", lambda _: False
    )
    markdown = _block_fallback(monkeypatch, comps, "fetch_hsreplay_markdown")
    _block_fallback(monkeypatch, comps, "fetch_hsreplay_html")
    monkeypatch.setattr(
        "app.firecrawl_backend._scrape_via_firecrawl",
        Mock(side_effect=RuntimeError("test Firecrawl unavailable")),
    )

    class Response(io.BytesIO):
        status = 200

        def __init__(self, value: bytes, headers=None):
            super().__init__(value)
            self.headers = headers or {}

    first_started = threading.Event()
    release_first = threading.Event()
    sends = []

    def open_provider(request, timeout):
        endpoint = urllib.parse.urlsplit(request.full_url)
        if endpoint.path == "/info":
            return Response(json.dumps({
                "IsActive": True,
                "MaxMonthlyRequest": 1000,
                "RemainingMonthlyRequest": 201,
            }).encode())
        assert endpoint.hostname == "api.scrape.do"
        sends.append(urllib.parse.parse_qs(endpoint.query)["url"][0])
        first_started.set()
        assert release_first.wait(5)
        return Response(b"<html>Access denied</html>", {"Scrape.do-Request-Cost": "1"})

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", open_provider)

    async def concurrent_refresh():
        client.reset_hsreplay_refresh_state()
        html = asyncio.create_task(collector())
        try:
            assert await asyncio.to_thread(first_started.wait, 3)
            with pytest.raises(ScrapeDoBudgetExceeded):
                await client.fetch_hsreplay_json(
                    "https://hsreplay.net/api/test",
                    source_id="hsreplay_cards_wild_platinum_patch",
                )
        finally:
            release_first.set()
        return (await asyncio.gather(html, return_exceptions=True))[0]

    result = asyncio.run(concurrent_refresh())
    assert len(sends) == 1
    assert isinstance(result, ScrapeDoBudgetExceeded)
    markdown.assert_not_awaited()


def test_bg_heroes_refusal_skips_rendered_page(monkeypatch, refusal) -> None:
    monkeypatch.setattr(heroes, "fetch_hsreplay_json", AsyncMock(side_effect=refusal))
    cookies = Mock(return_value=[])
    monkeypatch.setattr(heroes, "hsreplay_cookies_for_fetch", cookies)

    with pytest.raises(ScrapeDoBudgetExceeded) as caught:
        asyncio.run(
            heroes.fetch_hsreplay_battlegrounds_heroes(
                SOURCE_BY_ID["hsreplay_battlegrounds_heroes"]
            )
        )

    assert caught.value is refusal
    cookies.assert_not_called()


def test_arena_card_tiers_preserves_typed_refusal(monkeypatch, refusal) -> None:
    monkeypatch.setattr(arena, "fetch_hsreplay_json", AsyncMock(side_effect=refusal))

    with pytest.raises(ScrapeDoBudgetExceeded) as caught:
        asyncio.run(arena.fetch_arena_card_tiers())

    assert caught.value is refusal


def test_comps_detail_refusal_does_not_start_queued_pages(monkeypatch, refusal) -> None:
    markdown = "\n".join(
        f"[Mechs - Strategy {index}](https://hsreplay.net/battlegrounds/comps/{index}/mechs-strategy-{index})"
        for index in range(1, 8)
    )
    detail_urls: list[str] = []

    async def scrape(source):
        if source.url == comps.HSREPLAY_COMPS_URL:
            return SimpleNamespace(markdown=markdown, final_url=source.url)
        detail_urls.append(source.url)
        await asyncio.sleep(0)
        if "/comps/1/" in source.url:
            raise refusal
        raise RuntimeError("detail page unavailable")

    monkeypatch.setattr(comps, "scrape_source", scrape)
    fallback = _block_fallback(monkeypatch, comps, "fetch_hsreplay_markdown")

    with pytest.raises(ScrapeDoBudgetExceeded) as caught:
        asyncio.run(comps.fetch_battlegrounds_comps())

    assert caught.value is refusal
    assert len(detail_urls) == 4  # only the first, already concurrent wave
    fallback.assert_not_awaited()


def test_arena_class_refusal_does_not_start_queued_pages(monkeypatch, refusal) -> None:
    monkeypatch.setattr(
        arena_pages, "fetch_class_stats", AsyncMock(return_value={"classes": []})
    )
    monkeypatch.setattr(arena_pages, "hsreplay_cookies_for_fetch", list)
    page_urls: list[str] = []

    async def scrape(source, **options):
        page_urls.append(source.url)
        await asyncio.sleep(0)
        if source.url.endswith("/deathknight/"):
            raise refusal
        raise RuntimeError("class page unavailable")

    monkeypatch.setattr(arena_pages, "scrape_source_with_options", scrape)

    with pytest.raises(ScrapeDoBudgetExceeded) as caught:
        asyncio.run(arena_pages.fetch_arena_class_pages_firecrawl())

    assert caught.value is refusal
    assert len(page_urls) == 3  # only the first, already concurrent wave


def test_timewarped_refusal_keeps_old_snapshot_and_skips_paid_work(
    monkeypatch, tmp_path, refusal
) -> None:
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    slices = timewarped.DEFAULT_SLICES[:2]
    from gzip import open as open_gzip
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures/hsreplay_bg_timewarped/premium_top50_last7.json.gz"
    with open_gzip(fixture, "rt") as source:
        payload = json.load(source)
    seed = asyncio.run(
        timewarped.refresh_bg_timewarped(
            slices=slices, fetch=AsyncMock(return_value=payload), now=datetime(2026, 1, 1, tzinfo=UTC)
        )
    )
    assert seed["ok"] and seed["published"]
    cached_slices = load_dataset(timewarped.SOURCE_ID)["data"]["structured"]["slices"]
    fetch = AsyncMock(side_effect=refusal)

    result = asyncio.run(
        timewarped.refresh_bg_timewarped(
            slices=slices, fetch=fetch, now=datetime(2026, 2, 1, tzinfo=UTC)
        )
    )

    assert result["serving_cached_dataset"] is True
    assert result["published"] is False
    assert (
        load_dataset(timewarped.SOURCE_ID)["data"]["structured"]["slices"]
        == cached_slices
    )
    assert fetch.await_count == 1
