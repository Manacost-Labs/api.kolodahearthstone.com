"""Exercise the actual HSReplay channel dispatcher, never a remote site."""

import asyncio
import json
import socket
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import hsreplay_arena_api as arena
from app import hsreplay_client as client
from app import phoenix_transport as phoenix
from app.refresh_context import direct_only_candidate_confirmation
from app.sources import SOURCE_BY_ID
from app.trinket_slices import (
    LEGACY_DEFAULT_TRINKET_SOURCE_IDS,
    TRINKET_SLICE_SOURCE_IDS,
)

BOTH_TIERS = sorted(TRINKET_SLICE_SOURCE_IDS | set(LEGACY_DEFAULT_TRINKET_SOURCE_IDS))
FILTERED = [SOURCE_BY_ID[key].fetch_url for key in BOTH_TIERS]
ARENA = arena.ARENA_CARD_STATS_API_URL
PUBLIC = arena.CLASSES_STATS_API_URL
HEROES = "https://hsreplay.net/api/v1/battlegrounds/heroes/?format=json"


def forbidden(*args, **kwargs):
    pytest.fail("unexpected transport or socket")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture.sock")
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(client, "_download_response_direct_unproxied", forbidden)
    monkeypatch.setattr(client, "_download_text_direct_unproxied", forbidden)
    monkeypatch.setattr(client, "get_cached_hsreplay_json", lambda key: None)
    monkeypatch.setattr(client, "set_cached_hsreplay_json", lambda *args: None)
    monkeypatch.setattr(client, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(client, "hsreplay_query_processing_attempts", lambda: 1)
    monkeypatch.setattr(client, "api_json_retry_delay_seconds", lambda: 0)
    monkeypatch.setattr(phoenix, "_exchange", forbidden)
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())
    client.reset_hsreplay_refresh_state()


@pytest.mark.parametrize("address", [*FILTERED, ARENA])
def test_filtered_endpoints_are_never_sent_to_the_anonymous_browser(address):
    assert phoenix.requires_account(address)
    assert not phoenix.requires_account(PUBLIC)
    assert not phoenix.requires_account(arena.WINNING_DECKS_API_URL)
    assert not phoenix.requires_account(
        "https://hsreplay.net/api/v1/battlegrounds/compositions/?hl=en"
    )
    with pytest.raises(phoenix.PhoenixError) as err:
        phoenix.read(address, kind="json", timeout_ms=1000)
    assert err.value.reason == "account_required"


@pytest.mark.parametrize("address", [FILTERED[0], FILTERED[-1], HEROES, ARENA])
def test_confirmation_skips_network_while_the_account_is_paused(address):
    phoenix.account_pause.remember("account_challenge_pause", "2400")
    with (
        direct_only_candidate_confirmation(),
        pytest.raises(phoenix.PhoenixError) as err,
    ):
        asyncio.run(client.fetch_hsreplay_json(address, source_id="fixture"))
    assert err.value.local_hold
    assert err.value.status_code == 0
    assert err.value.stop_reason == "phoenix_account_challenge_pause"
    phoenix.provider_usage.record_call.assert_not_called()


@pytest.mark.parametrize("active", [True, False])
def test_confirmation_remains_direct_for_public_and_legacy_requests(
    monkeypatch, active
):
    if not active:
        monkeypatch.delenv("HS_PHOENIX_SOCKET")
    url = PUBLIC if active else FILTERED[0]
    direct = AsyncMock(return_value=json.dumps({"data": [{"fixture": 1}]}))
    monkeypatch.setattr(client, "_download_text_direct_unproxied", direct)
    monkeypatch.setattr(client, "hsreplay_json_contract_for_source", lambda *_: None)
    with direct_only_candidate_confirmation():
        data = asyncio.run(client.fetch_hsreplay_json(url, source_id="fixture"))
    assert data == {"data": [{"fixture": 1}]}
    direct.assert_awaited_once_with(url, source_id="fixture")
    phoenix.provider_usage.record_call.assert_not_called()


def test_candidate_confirmation_uses_only_the_direct_client_and_records_a_challenge(
    monkeypatch,
):
    calls = AsyncMock(side_effect=phoenix.PhoenixError("challenge_confirmed", 403))
    monkeypatch.setattr(client, "_download_response_direct_unproxied", calls)
    with (
        direct_only_candidate_confirmation(),
        pytest.raises(phoenix.PhoenixError) as err,
    ):
        asyncio.run(client.fetch_hsreplay_json(FILTERED[1], source_id="fixture"))
    assert err.value.stop_reason == "phoenix_challenge_confirmed"
    calls.assert_awaited_once_with(FILTERED[1], source_id="fixture")
    record = phoenix.provider_usage.record_call
    record.assert_called_once()
    assert record.call_args.kwargs["status"] == 403
    assert record.call_args.kwargs["profile"] == "account"
    assert phoenix.account_pause.current()["reason"] == "account_challenge_pause"


def test_confirmation_preserves_success_and_coalesces_separate_refusals(monkeypatch):
    payload = {"data": [{"fixture": 1}]}
    calls = AsyncMock(
        side_effect=[
            httpx.Response(200, json=payload),
            phoenix.PhoenixError("account_http", 403),
        ]
    )
    monkeypatch.setattr(client, "_download_response_direct_unproxied", calls)
    monkeypatch.setattr(client, "hsreplay_json_contract_for_source", lambda *_: None)

    async def work():
        with direct_only_candidate_confirmation():
            assert (
                await client.fetch_hsreplay_json(ARENA, source_id="fixture") == payload
            )
            results = await asyncio.gather(
                *(
                    client.fetch_hsreplay_json(url, source_id=key, cache_key=str(i))
                    for i, (url, key) in enumerate(
                        zip(FILTERED, BOTH_TIERS, strict=True)
                    )
                ),
                return_exceptions=True,
            )
            assert all(isinstance(exc, phoenix.PhoenixError) for exc in results)
            assert all(
                phoenix.batch_stop(exc).failure == "access_blocked" for exc in results
            )
            assert calls.await_count == 2

    asyncio.run(work())
    assert phoenix.account_pause.current() is None
    assert phoenix.provider_usage.record_call.call_count == 2


@pytest.mark.parametrize(
    ("address", "error", "failure"),
    [
        (FILTERED[0], phoenix.PhoenixError("account_http", 403), "access_blocked"),
        (ARENA, phoenix.PhoenixError("account_http", 401), "access_blocked"),
        (HEROES, phoenix.PhoenixError("challenge_confirmed", 200), "access_blocked"),
        (PUBLIC, phoenix.PhoenixError("challenge_detected", 403), "access_blocked"),
        (PUBLIC, phoenix.PhoenixError("upstream", 429), "rate_limited"),
        (PUBLIC, phoenix.PhoenixError("upstream", 503), "upstream_5xx"),
        (
            PUBLIC,
            phoenix.PhoenixError("paused", pause_reason="phoenix_browser_access_pause"),
            "access_blocked",
        ),
        (
            PUBLIC,
            phoenix.PhoenixError(
                "paused", pause_reason="phoenix_browser_service_pause"
            ),
            "upstream_5xx",
        ),
        (PUBLIC, phoenix.PhoenixError("daily_limit"), "rate_limited"),
        (ARENA, phoenix.PhoenixError("account_challenge_pause"), "access_blocked"),
        (ARENA, phoenix.PhoenixError("account_transport"), "transport"),
        (PUBLIC, phoenix.PhoenixError("overloaded"), "unavailable"),
    ],
)
def test_queue_retains_the_original_stop_without_fabricating_http_responses(
    address, error, failure, monkeypatch
):
    from app import fetcher

    mocked = AsyncMock(side_effect=error)
    logged = Mock()
    monkeypatch.setattr(phoenix, "replay", mocked)
    monkeypatch.setattr(client, "log_action", logged)
    monkeypatch.setattr(fetcher, "log_action", Mock())
    monkeypatch.setattr(fetcher, "_save_failure_status", lambda source, status: status)

    async def work():
        return await asyncio.gather(
            *(
                client.fetch_hsreplay_json(
                    address, source_id="fixture", cache_key=f"s-{i}"
                )
                for i in range(5)
            ),
            return_exceptions=True,
        )

    results = asyncio.run(work())
    mocked.assert_awaited_once()
    assert results[0] is error
    source = SOURCE_BY_ID[BOTH_TIERS[0]]
    states = []
    for exc in results:
        assert isinstance(exc, phoenix.PhoenixError)
        assert phoenix.batch_stop(exc).failure == failure
        states.append(
            fetcher._record_phoenix_failure(source, "2026-12-26T22:00:00Z", exc)
        )
    assert [s.get("http_status") for s in states] == [error.status_code or None] + [
        None
    ] * 4
    assert {s["failure_reason_code"] for s in states} == {failure}
    assert {s["stop_reason"] for s in states} == {error.stop_reason}
    assert all(exc.local_hold for exc in results[1:])
    assert all("HTTP" not in str(exc) for exc in results[1:])
    details = [
        c.kwargs["detail"]
        for c in logged.call_args_list
        if c.args == ("api.route.fail",)
    ]
    assert len(details) == 5
    assert all("HTTP" not in detail for detail in details[1:])
    if error.status_code:
        assert f"HTTP {error.status_code}" in details[0]
    else:
        assert "HTTP" not in details[0]
