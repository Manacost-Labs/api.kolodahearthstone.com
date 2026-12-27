"""Public and subscriber-specific HSReplay requests must remain independent."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import hsreplay_card_periods as periods
from app import hsreplay_cards_api as cards
from app import hsreplay_client as client
from app import phoenix_transport as phoenix
from app.sources import SOURCE_BY_ID

RESTRICTED = SOURCE_BY_ID["hsreplay_cards_legend_3d"]
PUBLIC = SOURCE_BY_ID["hsreplay_cards_legend_included_popularity"]


@pytest.fixture
def public_browser(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())
    monkeypatch.setattr(client, "get_cached_hsreplay_json", lambda _key: None)
    monkeypatch.setattr(client, "log_action", Mock())
    monkeypatch.setattr(client, "_hsreplay_cookie_header", lambda: None)
    exchange = Mock(return_value={"status": 429, "error": "paused"})
    monkeypatch.setattr(phoenix, "_exchange", exchange)
    return exchange


def test_ranked_batch_stops_after_one_refusal_without_publishing_a_public_slice(
    public_browser, monkeypatch
):
    account = AsyncMock(side_effect=phoenix.PhoenixError("account_http", 403))
    monkeypatch.setattr(client, "_download_response_direct_unproxied", account)

    async def batch():
        client.reset_hsreplay_refresh_state()
        return await asyncio.gather(
            *(
                cards.fetch_hsreplay_ranked_cards(SOURCE_BY_ID[source_id])
                for source_id in periods.HSREPLAY_CARD_PERIOD_SOURCE_IDS
            ),
            return_exceptions=True,
        )

    errors = asyncio.run(batch())
    assert len(errors) == 40
    account.assert_awaited_once()
    public_browser.assert_not_called()
    assert all(isinstance(e, phoenix.PhoenixError) for e in errors)
    assert all(phoenix.batch_stop(e).failure == "access_blocked" for e in errors)
    assert sum(e.reason == "account_http" and e.status_code == 403 for e in errors) == 1
    assert sum(e.local_hold and not e.status_code for e in errors) == 39


@pytest.mark.parametrize("source", [RESTRICTED, PUBLIC], ids=lambda s: s.id)
@pytest.mark.parametrize(
    "error", [phoenix.PhoenixError("access_denied", 403), httpx.ReadTimeout("timeout"),
              RuntimeError("no valid API result")]
)
def test_no_render_retry_on_phoenix_error(source, error, public_browser, monkeypatch):
    primary = AsyncMock(side_effect=error)
    fallback = AsyncMock(side_effect=AssertionError("unexpected rendered fallback"))
    monkeypatch.setattr(client, "fetch_hsreplay_json", primary)
    monkeypatch.setattr(periods, "fetch_hsreplay_card_period_json", fallback)
    with pytest.raises(type(error)) as raised:
        asyncio.run(cards.fetch_hsreplay_ranked_cards(source))
    assert raised.value is error
    primary.assert_awaited_once()
    fallback.assert_not_awaited()
    public_browser.assert_not_called()


@pytest.mark.parametrize("kind", ["html", "json", "screenshot", "xml"])
def test_account_route_cannot_enter_the_socket_by_other_callers(public_browser, kind):
    url = cards._analytics_card_list_url(RESTRICTED)
    assert phoenix.requires_account(url)
    with pytest.raises(phoenix.PhoenixError) as raised:
        phoenix.read(url, kind=kind)
    public_browser.assert_not_called()
    assert raised.value.reason == "account_required"
    assert raised.value.status_code == 0


def test_correct_public_rank_still_uses_json_after_a_subscriber_error(
    public_browser, monkeypatch
):
    account = AsyncMock(side_effect=phoenix.PhoenixError("account_http", 403))
    monkeypatch.setattr(client, "_download_response_direct_unproxied", account)
    url = cards._analytics_card_list_url(PUBLIC)
    assert not phoenix.requires_account(url)
    public_browser.return_value = {"status": 200, "body": '{"data":[]}', "url": url}

    async def batch():
        client.reset_hsreplay_refresh_state()
        with pytest.raises(phoenix.PhoenixError):
            await cards.fetch_hsreplay_ranked_cards(RESTRICTED)
        return await client._fetch_phoenix_json_body(url, PUBLIC.id)

    assert asyncio.run(batch()) == '{"data":[]}'
    account.assert_awaited_once()
    public_browser.assert_called_once()
    options = public_browser.call_args.args[0]
    assert (options["kind"], options["url"]) == ("json", url)
