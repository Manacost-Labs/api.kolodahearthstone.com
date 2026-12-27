import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_arena_api as arena
from app import hsreplay_arena_classes_firecrawl as classes
from app import hsreplay_legendaries_api as legends
from app import hsreplay_meta_api as meta
from app import phoenix_transport as phoenix
from app.sources import SOURCE_BY_ID


@pytest.fixture(params=[("access_denied", 403), ("paused", 429), ("challenge_confirmed", 200)])
def refused(tmp_path, monkeypatch, request):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    return phoenix.PhoenixError(*request.param)


def test_premium_meta_uses_only_the_designated_json_client(refused, monkeypatch):
    unused = AsyncMock(side_effect=RuntimeError("optional HTML must not run"))
    api = AsyncMock(side_effect=refused)
    monkeypatch.setattr(meta, "scrape_source", unused)
    monkeypatch.setattr(meta, "fetch_hsreplay_json", api)
    sources = [s for s in SOURCE_BY_ID.values() if s.id.startswith("hsreplay_meta_")]
    assert len(sources) == 4
    for source in sources:
        with pytest.raises(phoenix.PhoenixError) as caught:
            asyncio.run(meta.fetch_hsreplay_meta_archetypes(source))
        assert caught.value is refused
        assert phoenix.requires_account(api.call_args.args[0])
    assert api.await_count == len(sources)
    unused.assert_not_awaited()


def test_arena_card_tiers_preserve_refusal(refused, monkeypatch):
    api = AsyncMock(side_effect=refused)
    monkeypatch.setattr(arena, "fetch_hsreplay_json", api)
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(arena.fetch_arena_card_tiers())
    assert caught.value is refused
    api.assert_awaited_once()


def test_legendary_package_refusal_stops_before_alternate_api_and_html(refused, monkeypatch):
    api = AsyncMock(side_effect=refused)
    html = AsyncMock(side_effect=AssertionError("unexpected rendered fallback"))
    monkeypatch.setattr(legends, "fetch_hsreplay_json", api)
    monkeypatch.setattr(legends, "fetch_legendary_groups_via_firecrawl", html)
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(legends.fetch_legendary_groups())
    assert caught.value is refused
    api.assert_awaited_once()
    html.assert_not_awaited()


def test_arena_class_pages_stop_on_first_refusal_without_loading_account(refused, monkeypatch):
    monkeypatch.setattr(classes, "fetch_class_stats", AsyncMock(return_value={"classes": []}))
    cookies = Mock(return_value="")
    fetch = AsyncMock(side_effect=refused)
    monkeypatch.setattr(classes, "_cookie_header", cookies)
    monkeypatch.setattr(classes, "scrape_source_with_options", fetch)
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(classes.fetch_arena_class_pages_firecrawl())
    assert caught.value is refused
    fetch.assert_awaited_once()
    assert not fetch.call_args.kwargs.get("headers")
    cookies.assert_not_called()
