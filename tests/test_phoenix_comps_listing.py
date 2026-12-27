from __future__ import annotations

import asyncio
import html as escaping
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import battlegrounds_comps_parse as comps
from app import phoenix_transport as phoenix
from app import provider_usage


def react(groups, *, escaped=False):
    data = json.dumps(groups)
    return '<script id="react_context">' + (escaping.escape(data) if escaped else data) + '</script>'


def rows(n=4):
    return [{"comp_id": k, "comp_name": f"Mech - Team {k}", "comp_slug": f"t-{k}",
             "comp_tier": 1, "comp_difficulty": 3, "comp_core_cards": [7, "9"],
             "comp_hidden": False, "comp_summary": 'Test & "build"'}
            for k in range(1, n + 1)]


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    cards = {i: {"id": f"Test_{i}", "name": f"Mech {i}", "dbfId": i} for i in (7, 9)}
    monkeypatch.setattr(comps, "cards_by_dbfid", lambda: cards)
    monkeypatch.setattr(comps, "cards_by_id", dict)
    listing = AsyncMock(return_value=SimpleNamespace(
        html=react(rows()), final_url=comps.HSREPLAY_COMPS_URL, status_code=200,
        metadata={"usageCallId": 445}, markdown="",
    ))
    detail = AsyncMock(side_effect=AssertionError("unexpected page"))
    rejected = Mock()
    monkeypatch.setattr(comps, "scrape_source", listing)
    monkeypatch.setattr(provider_usage, "mark_rejected", rejected)
    for name in ("_firecrawl_detail", "fetch_hsreplay_html", "fetch_hsreplay_markdown",
                 "parse_hsreplay_comp_detail"):
        monkeypatch.setattr(comps, name, detail)
    return listing, detail, rejected


@pytest.mark.parametrize("escaped", [False, True])
@pytest.mark.parametrize("wrapped", [False, True])
def test_one_listing_all_cards_no_hidden_guides(local, wrapped, escaped):
    listing, detail, rejected = local
    groups = rows(22) + [{"comp_hidden": True, "comp_core_cards": [1010]}]
    listing.return_value.html = react({"comps": groups} if wrapped else groups, escaped=escaped)
    data = asyncio.run(comps.fetch_battlegrounds_comps())
    assert len(data["comps"]) == 22
    assert [row["comp_id"] for row in data["comps"]] == list(range(1, 23))
    assert all([c["dbfId"] for c in r["core_cards"]] == [7, 9] for r in data["comps"])
    assert data["source"]["comps_with_cards"] == 22
    assert data["comps"][0]["description"] == 'Test & "build"'
    assert data["source"]["backend"] == "hsreplay_phoenix"
    assert not data["source"]["errors"] and not data["blocked"]
    listing.assert_awaited_once()
    detail.assert_not_called()
    rejected.assert_not_called()


@pytest.mark.parametrize("change", [
    {"comp_id": True}, {"comp_id": 1.5}, {"comp_id": "   "}, {"comp_id": 2},
    {"comp_core_cards": [7, 5000]}, {"comp_core_cards": [7, False]},
    {"comp_core_cards": [7.0]}, {"comp_core_cards": None}, {"comp_core_cards": "79"},
    {"comp_core_cards": []}, {"comp_hidden": "false"}, {"comp_hidden": 1},
    {"comp_name": " "}, {"comp_name": ["old"]}, {"comp_slug": ""}, {"comp_slug": "guide/old"},
])
def test_rejects_one_bad_public_row_in_valid_group(local, change):
    listing, detail, rejected = local
    groups = rows()
    groups[0].update(change)
    listing.return_value.html = react({"comps": groups})
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(comps.fetch_battlegrounds_comps())
    assert caught.value.status_code == 200 and caught.value.reason == "invalid_document"
    rejected.assert_called_once_with(445)
    listing.assert_awaited_once()
    detail.assert_not_called()


@pytest.mark.parametrize("markup", [
    react(rows(2)), react(rows(513)), react(rows() + [None]), react({}),
    react(rows()) + react(rows()), '<script id="react_context">{</script>', "<h1>No groups</h1>",
])
def test_broken_listing_cannot_fall_back_to_old_links_or_another_request(local, markup):
    listing, detail, rejected = local
    links = "".join(f'<a href="/battlegrounds/comps/{i}/mechs/">Mechs {i}</a>' for i in range(5, 12))
    listing.return_value.html = markup + (links if "react_context" in markup else "")
    with pytest.raises(phoenix.PhoenixError):
        asyncio.run(comps.fetch_battlegrounds_comps())
    listing.assert_awaited_once()
    rejected.assert_called_once_with(445)
    detail.assert_not_called()


def test_inline_comps_never_need_the_detail_allowance(local):
    listing, detail, rejected = local
    listing.return_value.html = react(rows(55))
    result = asyncio.run(comps.fetch_battlegrounds_comps(detail_limit=0))
    assert len(result["comps"]) == 55 and not result["blocked"]
    listing.assert_awaited_once()
    detail.assert_not_called()
    rejected.assert_not_called()


@pytest.mark.parametrize("broken", [False, True])
def test_one_managed_html_receipt_and_no_markdown_retry(local, monkeypatch, broken):
    from app.firecrawl_backend import scrape_source

    _, detail, rejected = local
    content = "<html><title>Battlegrounds</title>" + react(rows(2 if broken else 22)) + "</html>"
    reader = Mock(return_value=phoenix.Page(content, 200, comps.HSREPLAY_COMPS_URL, usage_call_id=82))
    monkeypatch.setattr(phoenix, "read", reader)
    monkeypatch.setattr(comps, "scrape_source", scrape_source)
    if broken:
        with pytest.raises(phoenix.PhoenixError):
            asyncio.run(comps.fetch_battlegrounds_comps())
        rejected.assert_called_once_with(82)
    else:
        response = asyncio.run(comps.fetch_battlegrounds_comps())
        assert response["source"]["comps_with_cards"] == 22
        rejected.assert_not_called()
    reader.assert_called_once()
    assert reader.call_args.args[0] == comps.HSREPLAY_COMPS_URL
    assert reader.call_args.kwargs["kind"] == "html"
    detail.assert_not_called()


def test_no_retry_after_ordinary_listing_error(local):
    listing, detail, rejected = local
    listing.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        asyncio.run(comps.fetch_battlegrounds_comps())
    listing.assert_awaited_once()
    detail.assert_not_called()
    rejected.assert_not_called()


def test_redirect_instead_of_expected_list_does_not_publish(local):
    listing, detail, rejected = local
    listing.return_value.final_url = "https://hsreplay.net/battlegrounds/"
    with pytest.raises(phoenix.PhoenixError):
        asyncio.run(comps.fetch_battlegrounds_comps())
    listing.assert_awaited_once()
    detail.assert_not_called()
    rejected.assert_called_once_with(445)
