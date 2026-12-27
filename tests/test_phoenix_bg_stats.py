"""Exercise browser and account failures without any live requests."""

import asyncio
import gzip
import json
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import hsreplay_bg_hero_stats as heroes
from app import hsreplay_bg_heroes as listing
from app import hsreplay_client as client
from app import phoenix_transport as phoenix

BASE = "https://hsreplay.net/api/v1/"
PUBLIC = "https://hsreplay.net/analytics/query/test_fixture/"
FIRST = heroes.query_url(heroes.DEFAULT_SLICES[0])
DATA = Path(__file__).parent / "fixtures/hsreplay_bg_hero_stats/top50_last7.json.gz"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network activity")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/phoenix-transport.sock")
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(client, "get_cached_hsreplay_json", lambda key: None)
    monkeypatch.setattr(client, "set_cached_hsreplay_json", lambda *_, **kw: None)
    monkeypatch.setattr(client, "api_json_retry_delay_seconds", lambda: 0)
    monkeypatch.setattr(client, "log_action", lambda *a, **k: None)
    monkeypatch.setattr(client, "is_direct_only_candidate_confirmation", lambda: False)
    monkeypatch.setattr(client, "hsreplay_query_processing_attempts", lambda: 1)
    monkeypatch.setattr(client, "hsreplay_json_contract_for_source", lambda *_: None)
    monkeypatch.setattr(phoenix, "_exchange", forbidden)
    client.reset_hsreplay_refresh_state()


def run(awaitable):
    return asyncio.run(awaitable)


@pytest.mark.parametrize("slice_", heroes.DEFAULT_SLICES)
def test_stats_never_use_the_anonymous_browser(slice_, monkeypatch):
    address = heroes.query_url(slice_)
    mock = AsyncMock(return_value=httpx.Response(200, json={"data": []}))
    monkeypatch.setattr(client, "_download_response_direct_unproxied", mock)
    assert phoenix.requires_account(address)
    assert run(phoenix.replay(address, heroes.SOURCE_ID)).status_code == 200
    mock.assert_awaited_once_with(address, source_id=heroes.SOURCE_ID)
    assert not phoenix.requires_account(PUBLIC)


@pytest.mark.parametrize(
    ("status", "reason"),
    [(401, "access_blocked"), (403, "access_blocked"), (429, "rate_limited")],
)
def test_hero_stats_stop_on_account_denial_and_preserve_the_snapshot(
    monkeypatch, status, reason
):
    calls = []
    with gzip.open(DATA, "rt") as source:
        rows, bad = heroes.parse_payload(json.load(source))
    previous = {"checked_at": "2026-12-01T10:00:00+00:00", "count": len(rows)}
    snapshots = {}
    for index, spec in enumerate(heroes.DEFAULT_SLICES):
        sample = [dict(rows[0], pick_rate=float(index)), *rows[1:]]
        snapshots[spec.key] = dict(
            previous, mmr=spec.mmr, period=spec.period, stats_level=heroes.STATS_LEVEL,
            rows=sample, content_hash=heroes.content_hash(sample), rejected_rows=bad,
        )
    structured = {"type": heroes.STRUCTURED_TYPE, "slices": snapshots,
                  "fetched_at": previous["checked_at"]}
    saved = Mock()
    states = []
    monkeypatch.setattr(
        heroes,
        "load_dataset",
        lambda _: {"state": "ok", "fetched_at": previous["checked_at"], "data": {"structured": structured}},
    )
    monkeypatch.setattr(heroes, "save_dataset", saved)
    monkeypatch.setattr(heroes, "save_status", lambda _, row: states.append(row))

    async def direct(url, **kwargs):
        calls.append(url)
        res = httpx.Response(status, request=httpx.Request("GET", url))
        res.raise_for_status()
        return res

    monkeypatch.setattr(client, "_download_response_direct_unproxied", direct)
    result = run(heroes.refresh_bg_hero_stats())
    assert len(calls) == 1
    assert (
        result["serving_cached_dataset"]
        and not result["published"]
        and not result["ok"]
    )
    assert result["fetched_at"] == previous["checked_at"]
    assert result["slices"][0]["state"] == reason
    assert len(result["slices"]) == 8
    assert all(
        row["state"] == "skipped"
        and row["serving_checked_at"] == previous["checked_at"]
        for row in result["slices"][1:]
    )
    assert states[-1]["last_refresh_failure_class"] == reason
    assert states[-1]["fetched_at"] == previous["checked_at"]
    saved.assert_not_called()
    again = run(heroes.refresh_bg_hero_stats())
    if status == 429:
        # A fresh collector process still shares the provider's cooldown.
        assert len(calls) == 1
        assert again["serving_cached_dataset"] and not again["published"]
        now = phoenix.account_pause.time()
        monkeypatch.setattr(phoenix.account_pause, "time", lambda: now + 31)
        run(heroes.refresh_bg_hero_stats())
    assert len(calls) == 2
    saved.assert_not_called()


def test_only_successfully_read_hero_slices_are_published(monkeypatch):
    with gzip.open(DATA, "rt") as source:
        payload = json.load(source)
    read = AsyncMock(side_effect=[payload, phoenix.PhoenixError("account_http", 403)])
    saved = Mock()
    monkeypatch.setattr(heroes, "load_dataset", lambda _: None)
    monkeypatch.setattr(heroes, "save_dataset", saved)
    monkeypatch.setattr(heroes, "save_status", lambda *_: None)
    result = run(heroes.refresh_bg_hero_stats(fetch=read))
    assert read.await_count == 2
    assert result["published_slices"] == [heroes.DEFAULT_SLICES[0].key]
    assert result["state"] == "partial"
    assert not result["serving_cached_dataset"]
    assert len(saved.call_args[0][1]["data"]["structured"]["slices"]) == 1


def test_per_slice_deadline_is_shorter_than_service_timeout(monkeypatch):
    assert 0 < heroes.SLICE_TIMEOUT_SECONDS * len(heroes.DEFAULT_SLICES) < 20 * 60
    monkeypatch.setattr(heroes, "SLICE_TIMEOUT_SECONDS", 0.01)
    saved = Mock()
    monkeypatch.setattr(heroes, "load_dataset", lambda _: None)
    monkeypatch.setattr(heroes, "save_dataset", saved)
    monkeypatch.setattr(heroes, "save_status", lambda *_: None)

    async def slow(*args):
        await asyncio.sleep(10)

    result = run(
        heroes.refresh_bg_hero_stats(slices=heroes.DEFAULT_SLICES[:1], fetch=slow)
    )
    assert result["slices"][0]["state"] == "timeout"
    assert not result["published"] and result["fetched_at"] is None
    saved.assert_not_called()


def test_no_alternate_route_on_error(monkeypatch):
    failure = phoenix.PhoenixError("account_http", 403)
    monkeypatch.setattr(listing, "fetch_hsreplay_json", AsyncMock(side_effect=failure))
    with pytest.raises(phoenix.PhoenixError):
        run(listing.fetch_hsreplay_battlegrounds_heroes(SimpleNamespace(id="fixture")))


@pytest.mark.parametrize("error", [ValueError("not JSON"), httpx.ReadTimeout("timeout")])
def test_malformed_hero_api_response_never_reloads_the_premium_web_page(monkeypatch, error):
    monkeypatch.setattr(listing, "fetch_hsreplay_json", AsyncMock(side_effect=error))
    fallback = Mock(side_effect=AssertionError("unexpected alternate route"))
    monkeypatch.setattr(listing, "hsreplay_cookies_for_fetch", fallback)
    with pytest.raises(type(error)):
        run(listing.fetch_hsreplay_battlegrounds_heroes(SimpleNamespace(id="fixture")))
    fallback.assert_not_called()


@pytest.mark.parametrize("status", [401, 403, 429])
def test_direct_refusal_is_terminal_on_the_first_response(monkeypatch, status):
    monkeypatch.setattr(client, "api_json_attempts_per_channel", lambda: 3)
    calls = AsyncMock(
        return_value=httpx.Response(status, request=httpx.Request("GET", FIRST))
    )
    monkeypatch.setattr(httpx.AsyncClient, "get", calls)
    monkeypatch.setattr(client, "build_fetch_headers", lambda *_a, **_k: {})
    monkeypatch.setattr(client, "log_http_error", lambda *_a, **_k: None)
    with pytest.raises(httpx.HTTPStatusError):
        run(
            client._download_response_direct_unproxied(
                FIRST, source_id=heroes.SOURCE_ID
            )
        )
    assert calls.await_count == 1


@pytest.mark.parametrize("account", [False, True])
def test_batch_failure_is_per_refresh_and_isolated_between_routes(monkeypatch, account):
    refused, other = (FIRST, PUBLIC) if account else (PUBLIC, FIRST)
    calls = []

    async def read(url, source_id):
        calls.append(url)
        await asyncio.sleep(0)
        if url == refused:
            if account:
                raise phoenix.PhoenixError("account_http", 403)
            raise phoenix.PhoenixError("paused", 429)
        return phoenix.Page('{"data":[{"hero_dbf_id":1000}]}', 200, url)

    monkeypatch.setattr(phoenix, "replay", read)

    async def check():
        client.reset_hsreplay_refresh_state()
        results = await asyncio.gather(
            *(
                client.fetch_hsreplay_json(
                    refused, source_id="fixture", cache_key=str(i)
                )
                for i in range(6)
            ),
            return_exceptions=True,
        )
        assert all(isinstance(exc, phoenix.PhoenixError) for exc in results)
        assert calls == [refused]
        assert (await client.fetch_hsreplay_json(other, source_id="fixture"))["data"]
        client.reset_hsreplay_refresh_state()
        with pytest.raises(phoenix.PhoenixError):
            await client.fetch_hsreplay_json(refused, source_id="fixture")
        assert calls == [refused, other, refused]

    run(check())


@pytest.mark.parametrize("body", ["", '{"data":[{"incomplete":true}]}'])
def test_processing_status_cannot_be_mistaken_for_a_complete_response(
    monkeypatch, body
):
    read = AsyncMock(return_value=phoenix.Page(body, 202, FIRST))
    monkeypatch.setattr(phoenix, "replay", read)
    with pytest.raises(client.HsReplayQueryProcessingError):
        run(client.fetch_hsreplay_json(FIRST, source_id=heroes.SOURCE_ID))
    assert read.await_count == 1


def test_recoverable_slice_error_does_not_close_the_transport(monkeypatch):
    read = AsyncMock(
        side_effect=[
            phoenix.PhoenixError("account_http", 404),
            phoenix.Page('{"data":[{"one":1}]}', 200, FIRST),
        ]
    )
    monkeypatch.setattr(phoenix, "replay", read)

    async def check():
        with pytest.raises(phoenix.PhoenixError):
            await client.fetch_hsreplay_json(
                FIRST, source_id="fixture", cache_key="first"
            )
        assert (
            await client.fetch_hsreplay_json(
                FIRST, source_id="fixture", cache_key="second"
            )
        )["data"]
        assert read.await_count == 2

    run(check())


@pytest.mark.parametrize("status", [200, 302])
def test_first_party_denial_is_not_retried_or_sent_to_another_channel(
    monkeypatch, status
):
    monkeypatch.setattr(client, "api_json_attempts_per_channel", lambda: 3)
    calls = AsyncMock(
        return_value=httpx.Response(status, request=httpx.Request("GET", FIRST))
    )
    monkeypatch.setattr(httpx.AsyncClient, "get", calls)
    monkeypatch.setattr(client, "build_fetch_headers", lambda *_a, **_k: {})
    monkeypatch.setattr(client, "is_session_blocked", lambda *_a: True)
    with pytest.raises(phoenix.PhoenixError) as caught:
        run(client.fetch_hsreplay_json(FIRST, source_id=heroes.SOURCE_ID))
    assert caught.value.reason == "access_denied"
    assert caught.value.status_code == status
    assert calls.await_count == 1


def test_empty_response_never_replaces_a_completed_snapshot(monkeypatch):
    read = AsyncMock(return_value=phoenix.Page("", 204, FIRST))
    monkeypatch.setattr(phoenix, "replay", read)
    with pytest.raises(phoenix.PhoenixError) as caught:
        run(client.fetch_hsreplay_json(FIRST, source_id=heroes.SOURCE_ID))
    assert caught.value.status_code == 204
    assert read.await_count == 1


def test_duos_heroes_use_the_same_first_party_route():
    assert phoenix.requires_account(
        BASE + "battlegrounds/duos/heroes/?BattlegroundsMMRPercentile=ALL"
    )
    assert not phoenix.requires_account(BASE + "battlegrounds/other/?format=json")


def test_failure_never_invents_a_publication_timestamp(monkeypatch):
    states = []
    monkeypatch.setattr(heroes, "load_dataset", lambda _: None)
    monkeypatch.setattr(heroes, "save_status", lambda _, row: states.append(row))
    read = AsyncMock(side_effect=phoenix.PhoenixError("account_http", 401))
    result = run(heroes.refresh_bg_hero_stats(fetch=read))
    assert not result["published"] and not result["serving_cached_dataset"]
    assert result["fetched_at"] is None and states[0]["fetched_at"] is None
    assert states[0]["last_refresh_at"] and states[0]["http_status"] is None
    assert states[0]["stop_reason"] == result["stop_reason"] == "phoenix_access_denied"
    assert read.await_count == 1
