"""Refusals stop the affected batch. No source requests or real credentials."""

import asyncio
import gzip
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import battlegrounds_comps_parse as comps
from app import hsreplay_bg_hero_details as details
from app import hsreplay_bg_minion_stats as minions
from app import hsreplay_bg_stats as bg
from app import hsreplay_bg_timewarped as tw
from app import phoenix_transport as phoenix
from app.storage import load_dataset, load_status, save_dataset

OBSERVED = "2026-10-10T11:00:00+00:00"


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    return phoenix.PhoenixError("account_http", 403)


def test_premium_filters_and_explicit_public_endpoints_are_distinct():
    for spec in tw.DEFAULT_SLICES:
        assert phoenix.requires_account(tw.query_url(spec))
        assert not phoenix.requires_account(tw.query_url(spec, premium=False))
    for endpoint in details.DETAIL_ENDPOINTS.values():
        assert phoenix.requires_account(details._query_url(endpoint, {
            "BattlegroundsMMRPercentile": details.BG_MMR,
            "BattlegroundsTimeRange": details.BG_TIME_RANGE,
        }))
    for query in minions.QUERIES:
        assert phoenix.requires_account(minions.query_url(query, minions.DEFAULT_MMR, minions.DEFAULT_TIME_RANGE))
    assert phoenix.requires_account(bg._query_url("battlegrounds_comp_stats"))
    assert not phoenix.requires_account(bg.BG_COMPOSITION_NAMES_API)


@pytest.mark.parametrize("cached", [False, True])
def test_timewarped_stops_without_anonymous_retry_or_fake_observation(local, cached):
    slices = tw.DEFAULT_SLICES[:3]
    with gzip.open(Path(__file__).parent / "fixtures/hsreplay_bg_timewarped/premium_top50_last7.json.gz", "rt") as source:
        rows, _ = tw.parse_payload(json.load(source))
    old = {s.key: {
        "mmr": s.mmr, "period": s.period, "checked_at": OBSERVED, "stats_level": "premium",
        "count": len(rows), "content_hash": tw.content_hash(rows), "rows": rows,
    } for s in slices}
    if cached:
        structured = {"type": tw.STRUCTURED_TYPE, "slices": old, "fetched_at": OBSERVED}
        save_dataset(tw.SOURCE_ID, {"state": "ok", "fetched_at": OBSERVED, "data": {"structured": structured}})
    fetch = AsyncMock(side_effect=local)
    result = asyncio.run(tw.refresh_bg_timewarped(slices=slices, fetch=fetch))
    fetch.assert_awaited_once()
    assert fetch.call_args.args[0] == tw.query_url(slices[0])
    assert not result["published"] and not result["ok"]
    if cached:
        assert load_dataset(tw.SOURCE_ID)["data"]["structured"]["slices"] == old
    status = load_status(tw.SOURCE_ID)
    for record in (result, status):
        assert record["serving_cached_dataset"] is cached
        assert record["fetched_at"] == (OBSERVED if cached else None)
        assert record["last_refresh_at"] != OBSERVED
        assert record["stop_reason"] == "phoenix_access_denied"
        assert record["failure_reason_code"] == "access_blocked"
        assert len(record["slices"]) == len(slices)
    assert status["last_refresh_at"]


def test_minion_read_does_not_preload_unused_html(local, monkeypatch):
    html = AsyncMock(side_effect=AssertionError("unused HTML"))
    fetch = AsyncMock(side_effect=local)
    monkeypatch.setattr(bg, "scrape_source", html)
    monkeypatch.setattr(bg, "fetch_hsreplay_json", fetch)
    with pytest.raises(phoenix.PhoenixError):
        asyncio.run(bg.fetch_battlegrounds_minions("fixture"))
    html.assert_not_awaited()
    fetch.assert_awaited_once()


def test_minion_batch_stops_without_publishing_a_cold_failure(local, monkeypatch):
    fetch = AsyncMock(side_effect=local)
    index = Mock(side_effect=AssertionError("unnecessary index"))
    monkeypatch.setattr(minions, "_card_index", index)
    slices = minions.DEFAULT_SLICES[:3]
    result = asyncio.run(minions.refresh_bg_minion_stats(slices=slices, fetch=fetch, names=AsyncMock(return_value={})))
    fetch.assert_awaited_once()
    index.assert_not_called()
    assert not result["published"] and not result["serving_cached_dataset"]
    for record in (result, load_status(minions.SOURCE_ID)):
        assert record["fetched_at"] is None and record["last_refresh_at"]
        assert record["stop_reason"] == "phoenix_access_denied"
        assert record["failure_reason_code"] == "access_blocked"
        assert len(record["slices"]) == len(slices)


def test_public_composition_dictionary_uses_shared_json_channel(local, monkeypatch):
    legacy = AsyncMock(side_effect=AssertionError("old service"))
    api = AsyncMock(return_value={"data": [{"comp_id": 8, "comp_name": "Mechs"}]})
    monkeypatch.setattr(bg, "fetch_hsreplay_json", api)
    monkeypatch.setattr(bg, "fetch_text_via_flaresolverr", legacy)
    monkeypatch.setattr(details, "fetch_text_via_flaresolverr", legacy, raising=False)
    assert asyncio.run(bg._fetch_composition_names("fixture")) == {8: "Механизмы"}
    assert asyncio.run(details._composition_names()) == {8: "Механизмы"}
    legacy.assert_not_awaited()
    assert api.await_count == 2
    assert all(c.args[0] == bg.BG_COMPOSITION_NAMES_API for c in api.await_args_list)


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("at_index", [False, True])
def test_hero_details_stop_at_first_refusal_and_report_actual_coverage(
    local, cached, at_index, monkeypatch
):
    index = {"heroes": [{"dbfId": n} for n in range(50)]}
    old = ({"fetched_at": OBSERVED}, {"heroes": index["heroes"], "details": {1: {}}}) if cached else None
    monkeypatch.setattr(details, "_load_valid_bg_hero_details_snapshot", lambda: old)
    load = AsyncMock(side_effect=local if at_index else None, return_value=index)
    fetch = AsyncMock(side_effect=local)
    save = Mock()
    monkeypatch.setattr(details, "fetch_hero_index", load)
    monkeypatch.setattr(details, "fetch_hero_detail", fetch)
    monkeypatch.setattr(details, "save_dataset", save)
    monkeypatch.setattr(details, "_composition_names", AsyncMock(return_value={}))
    result = asyncio.run(details.refresh_bg_hero_details(concurrency=3))
    assert load.await_count == (1 if at_index else 2)
    assert fetch.await_count == (0 if at_index else 1)
    save.assert_not_called()
    assert not result["published"]
    for record in (result, load_status(details.SOURCE_ID)):
        assert record["serving_cached_dataset"] is cached
        assert record["fetched_at"] == (OBSERVED if cached else None)
        assert record["last_refresh_at"] and record["last_refresh_at"] != OBSERVED
        assert record["stop_reason"] == "phoenix_access_denied"
        assert record["failure_reason_code"] == "access_blocked"


@pytest.mark.parametrize("at_listing", [False, True])
def test_comps_do_not_retry_another_render_or_schedule_the_remaining_pages(local, at_listing, monkeypatch):
    markdown = "\n".join(
        f"[Mechs - Strategy {i}](https://hsreplay.net/battlegrounds/comps/{i}/mechs-strategy-{i})"
        for i in range(1, 8)
    )
    page = SimpleNamespace(markdown=markdown, final_url=comps.HSREPLAY_COMPS_URL)
    scrape = AsyncMock(side_effect=local if at_listing else None, return_value=page)
    detail = AsyncMock(side_effect=local)
    retry = AsyncMock(side_effect=AssertionError("unexpected second render"))
    monkeypatch.setattr(comps, "scrape_source", scrape)
    monkeypatch.setattr(comps, "_firecrawl_detail", detail)
    monkeypatch.setattr(comps, "fetch_hsreplay_markdown", retry)
    monkeypatch.setattr(comps, "fetch_hsreplay_html", retry)
    with pytest.raises(phoenix.PhoenixError):
        asyncio.run(comps.fetch_battlegrounds_comps())
    scrape.assert_awaited_once()
    assert detail.await_count == (0 if at_listing else 1)
    retry.assert_not_called()
