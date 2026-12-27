"""Refusal telemetry must only describe responses seen by the browser."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from app import hsreplay_client
from app import phoenix_transport as phoenix

GURU = "https://www.hsguru.com/meta"
REPLAY = "https://hsreplay.net/api/v1/archetypes/"


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    exchange = Mock()
    monkeypatch.setattr(phoenix, "_exchange", exchange)
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())
    return exchange


@pytest.mark.parametrize("reason", ["challenge_confirmed", "challenge_timeout", "challenge_detected"])
@pytest.mark.parametrize("actual", [None, 200, 202, 403, 503, "secret", True, 900])
def test_local_status_never_becomes_a_false_http_403(local, reason, actual):
    local.return_value = {"status": 403, "upstream_status": actual, "error": reason}
    with pytest.raises(phoenix.PhoenixError) as caught:
        phoenix.read(GURU, kind="html")
    error = caught.value
    expected = actual if type(actual) is int and 100 <= actual <= 599 else 0
    assert (error.reason, error.status_code) == (reason, expected)
    stop = phoenix.batch_stop(error)
    assert (stop.reason, stop.failure, stop.retryable) == ("phoenix_" + reason, "access_blocked", False)
    recorded = phoenix.provider_usage.record_call.call_args.kwargs
    assert (recorded["status"], recorded["outcome"], recorded["reason"]) == (
        expected or None, "failed", reason
    )
    assert "secret" not in repr(recorded) + str(error)


@pytest.mark.parametrize("code,error", [(429, "paused"), (403, "upstream"), (429, "upstream"),
                                          (503, "upstream"), (403, "challenge_confirmed")])
def test_process_observes_issued_pause_once_per_host_and_socket(local, monkeypatch, code, error):
    now = [400.0]
    monkeypatch.setattr(phoenix, "monotonic", lambda: now[0], raising=False)
    local.return_value = {"status": code, "error": error, "retry_after": 8700}
    with pytest.raises(phoenix.PhoenixError):
        phoenix.read(GURU, kind="html")
    now[0] += 8699.9
    for _ in range(40):
        with pytest.raises(phoenix.PhoenixError) as skipped:
            phoenix.read("https://hsguru.com/matchups", kind="html")
        expected = {403: "phoenix_browser_access_pause", 503: "phoenix_browser_service_pause"}
        assert skipped.value.stop_reason == expected.get(code, "phoenix_paused")
        assert skipped.value.status_code == 0
        assert skipped.value.local_hold
    local.assert_called_once()
    phoenix.provider_usage.record_call.assert_called_once()
    local.return_value = {"status": 200, "url": REPLAY, "body": "[]"}
    assert phoenix.read(REPLAY, kind="json").status_code == 200
    local.return_value = {"status": 200, "url": GURU, "body": "<html/>"}
    with monkeypatch.context() as context:
        context.setenv("HS_PHOENIX_SOCKET", "/other/qa.sock")
        assert phoenix.read(GURU, kind="html").status_code == 200
    now[0] += 1
    assert phoenix.read(GURU, kind="html").status_code == 200
    assert local.call_count == 4


@pytest.mark.parametrize("delay", [-1, 0, "private", True, 5.0, None, 86401])
def test_invalid_delay_never_poisons_a_host(local, delay):
    local.return_value = {"status": 429, "error": "paused", "retry_after": delay}
    for _ in range(2):
        with pytest.raises(phoenix.PhoenixError):
            phoenix.read(GURU, kind="html")
    assert local.call_count == 2


def test_challenge_with_upstream_202_is_not_a_query_to_poll(local):
    local.return_value = {"status": 403, "error": "challenge_timeout", "upstream_status": 202}

    async def batch():
        hsreplay_client.reset_hsreplay_refresh_state()
        for _ in range(2):
            with pytest.raises(phoenix.PhoenixError) as caught:
                await hsreplay_client._fetch_phoenix_json_body(REPLAY, "fixture")
            assert caught.value.stop_reason == "phoenix_challenge_timeout"

    asyncio.run(batch())
    local.assert_called_once()


@pytest.mark.parametrize(
    "cause,stop,failure",
    [
        ("access_denied", "phoenix_browser_access_pause", "access_blocked"),
        ("challenge_confirmed", "phoenix_browser_access_pause", "access_blocked"),
        ("challenge_detected", "phoenix_browser_access_pause", "access_blocked"),
        ("challenge_timeout", "phoenix_browser_access_pause", "access_blocked"),
        ("unavailable", "phoenix_browser_service_pause", "upstream_5xx"),
        ("rate_limited", "phoenix_paused", "rate_limited"),
        (None, "phoenix_paused", "rate_limited"),
        ({"untrusted": "text"}, "phoenix_paused", "rate_limited"),
        ("untrusted", "phoenix_paused", "rate_limited"),
    ],
)
def test_deferred_socket_and_process_reuse_cause_without_inventing_http(
    local, cause, stop, failure
):
    local.return_value = {
        "status": 429,
        "error": "paused",
        "pause_cause": cause,
        "retry_after": 403,
        "upstream_status": 403,
    }
    for path in (GURU, "https://hsguru.com/matchups"):
        with pytest.raises(phoenix.PhoenixError) as caught:
            phoenix.read(path, kind="html")
        exc = caught.value
        assert exc.reason == "paused" and exc.status_code == 0
        assert exc.stop_reason == stop and exc.local_hold
        assert phoenix.batch_stop(exc).failure == failure
        assert phoenix.stop_fields(stop)["failure_reason_code"] == failure
        assert "HTTP" not in str(exc) and "untrusted" not in str(exc)
    local.assert_called_once()
    phoenix.provider_usage.record_call.assert_called_once()
    usage = phoenix.provider_usage.record_call.call_args.kwargs
    assert usage["reason"] == "paused" and usage["status"] is None
    assert "untrusted" not in repr(usage)


@pytest.mark.parametrize("reason,code", [("daily_limit", 429), ("overloaded", 503)])
def test_browser_capacity_signal_never_looks_like_an_http_response(local, reason, code):
    local.return_value = {
        "status": code,
        "error": reason,
        "pause_cause": "challenge_confirmed",
    }
    with pytest.raises(phoenix.PhoenixError) as caught:
        phoenix.read(GURU, kind="html")
    assert caught.value.local_hold and not caught.value.status_code
    assert caught.value.stop_reason == "phoenix_" + reason
    assert phoenix.provider_usage.record_call.call_args.kwargs["status"] is None


def test_browser_pause_does_not_spend_quota_or_affect_another_domain(local):
    from app.hsreplay_mulligan import ScrapeDoClient

    client = ScrapeDoClient(credit_cap=1)
    local.side_effect = [
        {
            "status": 429,
            "error": "paused",
            "pause_cause": "challenge_detected",
            "retry_after": 95,
        },
        {"status": 200, "url": GURU, "body": "<html/>"},
    ]
    reply = asyncio.run(client.fetch(REPLAY))
    assert reply.stop_reason == "phoenix_browser_access_pause" and reply.local_hold
    assert not reply.status and not client.requests and not client.exhausted()
    assert phoenix.read(GURU, kind="html").status_code == 200
