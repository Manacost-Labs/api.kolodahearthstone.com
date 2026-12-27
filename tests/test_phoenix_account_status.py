"""Refusals and access checks use local responses only."""

import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import hsreplay_client as client
from app import hsreplay_mulligan as m
from app import phoenix_transport as phoenix


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(phoenix, "_exchange", Mock(side_effect=AssertionError("unexpected public read")))
    monkeypatch.setattr(client, "log_action", Mock())
    monkeypatch.setattr(client, "api_json_attempts_per_channel", lambda: 3)
    monkeypatch.setattr(client, "_hsreplay_cookie_header", lambda: "fixture")
    monkeypatch.setattr(client, "build_fetch_headers", lambda *_a, **_kw: {})
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())


@pytest.mark.parametrize(
    "http,headers,error,kind",
    [
        (403, {}, "account_http", "access_blocked"),
        (401, {}, "account_http", "authentication"),
        (403, {"cf-mitigated": "challenge"}, "challenge_confirmed", "access_blocked"),
        (503, {"cf-mitigated": "challenge"}, "challenge_confirmed", "access_blocked"),
        (200, {"cf-mitigated": "challenge"}, "challenge_confirmed", "access_blocked"),
        (429, {}, "account_http", "rate_limited"),
    ],
)
def test_account_refusal_reports_only_observed_cause(
    local, monkeypatch, http, headers, error, kind
):
    response = httpx.Response(
        http, request=httpx.Request("GET", m.ACCOUNT_API), headers=headers,
        text="arbitrary raw response",
    )
    get = AsyncMock(return_value=response)
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    fetch = m.ScrapeDoClient(credit_cap=3)
    p = asyncio.run(m.probe_premium(fetch.fetch))
    get.assert_awaited_once()
    phoenix._exchange.assert_not_called()
    assert p["state"] not in {"ok", "not_premium"}
    assert p["http_status"] == http
    assert p["failure_reason_code"] == kind
    assert "arbitrary" not in repr(p)
    if kind != "authentication":
        assert "re-login" not in p["detail"] and "hsreplay-login" not in p["detail"]
    assert phoenix.pipeline_fields(
        m.SOURCE_ID, {"stop_reason": "premium_session", "premium_session": p}
    )["failure_reason_code"] == kind
    phoenix.provider_usage.record_call.assert_called_once()
    call = phoenix.provider_usage.record_call.call_args.kwargs
    assert call["status"] == http and call["outcome"] == "failed"
    assert call["reason"] == error and call["profile"] == "account"
    assert "arbitrary" not in repr(call) and "content" not in call


@pytest.mark.parametrize("flag,expected", [(True, "ok"), (False, "not_premium"),
                                            (None, "unknown"), (0, "unknown"), ("false", "unknown")])
def test_account_requires_explicit_boolean(local, flag, expected):
    result = m.FetchResult("ok", status=200, payload={"is_premium": flag})
    answer = asyncio.run(m.probe_premium(AsyncMock(return_value=result)))
    assert answer["state"] == expected


def test_repeated_inconclusive_checks_have_bounded_history_and_current_failure(local):
    prior = dict(state="denied", checked_at="prior", detail="previous refusal")
    for n in range(60):
        current = dict(state="unknown", checked_at=str(n), detail="session probe inconclusive",
                       failure_reason_code="rate_limited", http_status=429)
        prior = m.keep_known_denial(current, prior)
    assert prior["state"] == "denied"
    assert prior["checked_at"] == "prior"
    assert prior["failure_reason_code"] == "rate_limited"
    assert prior["http_status"] == 429
    assert prior["detail"].count("kept:") == 1
    assert len(prior["detail"]) < 200
    restored = dict(state="ok", checked_at="new", detail=None)
    assert m.keep_known_denial(restored, prior) == restored


def test_unbounded_details_are_not_accepted_as_telemetry(local):
    got = phoenix.pipeline_fields(
        m.SOURCE_ID,
        {"stop_reason": "premium_session", "premium_session": {"state": "unknown", "failure_reason_code": "private text"}},
    )
    assert got == {"stop_reason": "premium_session"}


def test_account_processing_uses_retry_after_and_drops_the_pending_header(local, monkeypatch):
    reply = httpx.Response(
        202, text="processing", headers={"Retry-After": "47"},
        request=httpx.Request("GET", m.ACCOUNT_API),
    )
    get = AsyncMock(return_value=reply)
    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    async def batch():
        client.reset_hsreplay_refresh_state()
        with pytest.raises(client._HsReplayQueryStillProcessing) as caught:
            await client._fetch_phoenix_json_body(m.ACCOUNT_API, "fixture")
        assert caught.value.retry_after == "47"
        assert not client._take_pending_target_headers("fixture", m.ACCOUNT_API)

    asyncio.run(batch())
    get.assert_awaited_once()


@pytest.mark.parametrize("http", [502, 503, 504, None])
def test_unavailable_first_party_does_not_repeat_the_failure_across_keys(
    local, monkeypatch, http
):
    options = dict(
        return_value=httpx.Response(http, request=httpx.Request("GET", m.ACCOUNT_API))
    ) if http else dict(side_effect=httpx.ConnectError("unavailable"))
    get = AsyncMock(**options)
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(client, "api_json_attempts_per_channel", lambda: 3 if http else 1)
    monkeypatch.setattr(client, "api_json_retry_delay_seconds", lambda: 0)

    async def batch():
        client.reset_hsreplay_refresh_state()
        for i in range(10):
            with pytest.raises(phoenix.PhoenixError) as caught:
                await client._fetch_phoenix_json_body(m.ACCOUNT_API, f"source_{i}")
            stop = phoenix.batch_stop(caught.value)
            assert stop is not None and stop.retryable
            assert stop.failure == ("upstream_5xx" if http else "transport")
            assert caught.value.status_code == (http or 0)
    asyncio.run(batch())
    get.assert_awaited_once()
    phoenix.provider_usage.record_call.assert_called_once()
