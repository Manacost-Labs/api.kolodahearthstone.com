"""Refusals and access checks use local responses only."""

import asyncio
import json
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


@pytest.mark.parametrize("reason,failure", [
    ("account_challenge_pause", "access_blocked"),
    ("account_rate_pause", "rate_limited"),
    ("account_service_pause", "upstream_5xx"),
])
def test_local_account_pause_is_not_a_new_probe(local, monkeypatch, reason, failure):
    phoenix.account_pause.remember(reason, "3600")
    cookie = Mock(side_effect=AssertionError("a local hold does not use account data"))
    monkeypatch.setattr("app.hsreplay_client._hsreplay_cookie_header", cookie)
    fetch = AsyncMock(side_effect=AssertionError("a local hold does not reach the provider"))
    answer = asyncio.run(m.probe_premium(fetch))
    assert answer["state"] == "unknown" and answer["checked_at"] is None
    assert answer["local_hold"] and answer["http_status"] is None
    assert answer["failure_reason_code"] == failure and reason in answer["detail"]
    assert m.keep_known_denial(answer, {"state": "ok", "checked_at": "old"})["checked_at"] == "old"
    assert m.keep_known_denial(answer, {"state": "ok", "checked_at": "old"})["state"] == "unknown"
    assert m.keep_known_denial(answer, {"state": "denied", "checked_at": "old"})["state"] == "denied"
    cookie.assert_not_called()
    fetch.assert_not_awaited()


def test_hold_started_between_probe_and_fetch_retains_last_observation(local):
    fetch = AsyncMock(return_value=m.FetchResult(
        "error", status=0, stop_reason="phoenix_account_challenge_pause", local_hold=True,
    ))
    answer = asyncio.run(m.probe_premium(fetch))
    assert answer["state"] == "unknown" and answer["checked_at"] is None
    assert answer["local_hold"] is True and answer["failure_reason_code"] == "access_blocked"


@pytest.mark.parametrize("reason", sorted(phoenix.account_pause.HOLD_REASONS))
def test_legacy_local_holds_do_not_report_a_fresh_account_check(local, reason):
    historical = {"premium_state": "denied", "finished_at": "finish", "detail": {"premium": {
        "state": "denied", "checked_at": "pause", "http_status": None,
        "detail": f"HSReplay account check: phoenix_{reason}",
    }}}
    answer = m.premium_session_from_run(historical)
    assert answer["checked_at"] is None and answer["state"] == "unknown"
    assert historical["detail"]["premium"]["checked_at"] == "pause"
    historical["detail"]["premium"]["detail"] = "HSReplay account check: phoenix_challenge_confirmed (HTTP 403)"
    assert m.premium_session_from_run(historical)["checked_at"] == "pause"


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
            assert caught.value.status_code == (http or 0 if i == 0 else 0)
            assert caught.value.local_hold is (i != 0)
    asyncio.run(batch())
    get.assert_awaited_once()
    phoenix.provider_usage.record_call.assert_called_once()


@pytest.mark.parametrize(
    "http,headers,delay,local_reason,expected",
    [
        (
            403,
            {"cf-mitigated": "challenge"},
            1800,
            "account_challenge_pause",
            "access_blocked",
        ),
        (
            200,
            {"cf-mitigated": "challenge", "Retry-After": "3900"},
            3900,
            "account_challenge_pause",
            "access_blocked",
        ),
        (429, {"Retry-After": "730"}, 730, "account_rate_pause", "rate_limited"),
        (429, {}, 30, "account_rate_pause", "rate_limited"),
        (503, {"Retry-After": "3611"}, 3611, "account_service_pause", "upstream_5xx"),
        (
            503,
            {"Retry-After": "999999999"},
            86400,
            "account_service_pause",
            "upstream_5xx",
        ),
    ],
)
def test_independent_refreshes_observe_confirmed_account_pause(
    local,
    tmp_path,
    monkeypatch,
    http,
    headers,
    delay,
    local_reason,
    expected,
):
    from app import phoenix_account_pause as pause

    now = [1_800_000_000.0]
    monkeypatch.setattr(pause, "time", lambda: now[0])
    request = httpx.Request("GET", m.ACCOUNT_API)
    get = AsyncMock(
        side_effect=[
            httpx.Response(
                http, request=request, headers=headers, text="untrusted content"
            ),
            httpx.Response(200, request=request, json={"is_premium": True}),
        ]
    )
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    with pytest.raises(phoenix.PhoenixError) as first:
        asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
    assert first.value.status_code == http
    for elapsed in (0, 1, delay - 1):
        now[0] = 1_800_000_000 + elapsed
        client.reset_hsreplay_refresh_state()
        state = pause.current()
        assert state == {"reason": local_reason, "retry_after": delay - elapsed}
        with pytest.raises(phoenix.PhoenixError) as held:
            asyncio.run(
                phoenix.replay(
                    "https://hsreplay.net/api/v1/battlegrounds/heroes/", "fixture"
                )
            )
        assert held.value.status_code == 0
        assert held.value.reason == local_reason
        assert phoenix.batch_stop(held.value).failure == expected
        probe = asyncio.run(m.probe_premium(m.ScrapeDoClient(credit_cap=3).fetch))
        assert probe.get("http_status") is None
        assert probe["failure_reason_code"] == expected
    assert get.await_count == 1
    phoenix.provider_usage.record_call.assert_called_once()
    phoenix._exchange.assert_not_called()
    state_text = pause.path().read_text()
    assert not any(
        word in state_text
        for word in ("fixture", "untrusted", "cf-mitigated", "https", "token")
    )
    now[0] += 1
    assert pause.current() is None
    data = asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
    assert data.status_code == 200 and get.await_count == 2


@pytest.mark.parametrize("header,reference", [
    ("a1b2c3d4e5f67890-WAW", "a1b2c3d4e5f67890"),
    ("A1B2C3D4E5F67890", "a1b2c3d4e5f67890"),
    ("0" * 17, None), ("a13f", None), ("a" * 16 + "-X9X", None),
    ("not-a-reference", None), ("a" * 16 + "-WAW, secret", None),
    ("0123456789abcdef-AAA\n", None), pytest.param("b" * 10000, None, id="oversize"), (None, None),
])
def test_account_challenge_event_reference_is_private_and_strict(
    local, monkeypatch, header, reference,
):
    from app import phoenix_account_pause as pause

    headers = {"CF-Mitigated": "challenge", "Retry-After": "2200"}
    if header is not None:
        headers["CF-Ray"] = header
    get = AsyncMock(return_value=httpx.Response(
        403, request=httpx.Request("GET", m.ACCOUNT_API),
        headers=headers, text="untrusted content",
    ))
    monkeypatch.setattr(pause, "time", lambda: 1_800_000_000.0)
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    with pytest.raises(phoenix.PhoenixError) as first:
        asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
    expected = {"reason": "account_challenge_pause", "since": 1800000000, "until": 1800002200}
    if reference:
        expected["event_id"] = reference
        assert reference not in str(first.value)
        assert reference not in repr(phoenix.provider_usage.record_call.call_args)
    assert json.loads(pause.path().read_bytes()) == expected
    assert pause.path().stat().st_mode & 0o077 == 0
    assert pause.current() == {"reason": "account_challenge_pause", "retry_after": 2200}
    pause.remember("account_service_pause", "30")
    assert json.loads(pause.path().read_bytes()) == expected
    pause.remember("account_service_pause", "2400")
    assert "event_id" not in json.loads(pause.path().read_bytes())
    get.assert_awaited_once()


@pytest.mark.parametrize("header", ["", "0123456789abcdef-AMS"])
def test_account_rate_pause_never_keeps_an_event_id(local, monkeypatch, header):
    from app import phoenix_account_pause as pause

    reply = httpx.Response(429, request=httpx.Request("GET", m.ACCOUNT_API),
                           headers={"CF-Ray": header})
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=reply))
    with pytest.raises(phoenix.PhoenixError):
        asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
    assert "event_id" not in json.loads(pause.path().read_bytes())


@pytest.mark.parametrize("http", [400, 401, 403, 404])
def test_one_missing_permission_does_not_close_the_entire_account(
    local, monkeypatch, http
):
    from app import phoenix_account_pause as pause

    response = httpx.Response(http, request=httpx.Request("GET", m.ACCOUNT_API))
    get = AsyncMock(return_value=response)
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    with pytest.raises(phoenix.PhoenixError):
        asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
    assert pause.current() is None


def test_cooldown_supports_http_date_and_will_not_be_shortened(local, monkeypatch):
    from email.utils import formatdate

    from app import phoenix_account_pause as pause

    epoch = 1_800_000_000
    monkeypatch.setattr(pause, "time", lambda: epoch)
    pause.remember("account_service_pause", formatdate(epoch + 2400, usegmt=True))
    pause.remember("account_rate_pause", "45")
    assert pause.current() == {"reason": "account_service_pause", "retry_after": 2400}
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/tmp/next-socket-from-compose")
    assert pause.current()["retry_after"] == 2400
    monkeypatch.delenv("HS_PHOENIX_SOCKET")
    assert not phoenix.enabled()
    assert pause.current()["retry_after"] == 2400


@pytest.mark.parametrize(
    "text",
    [
        "broken",
        "null",
        "[]",
        '{"until":NaN}',
        '{"reason":"arbitrary","until":99999999999}',
        '{"reason":"account_challenge_pause","since":0,"until":99999999999}',
    ],
)
def test_invalid_or_unbounded_pause_files_are_ignored(local, text):
    from app import phoenix_account_pause as pause

    p = pause.path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    assert pause.current() is None


def test_account_hold_does_not_block_independent_public_pages(local, monkeypatch):
    from app import phoenix_account_pause as pause

    pause.remember("account_challenge_pause", None)
    url = "https://hsreplay.net/fixture"
    read = Mock(return_value=phoenix.Page("{}", 200, url))
    monkeypatch.setattr(phoenix, "read", read)
    assert asyncio.run(phoenix.replay(url, "fixture")).status_code == 200
    read.assert_called_once()
    assert pause.current()["retry_after"] > 0


def test_local_account_hold_leaves_the_budget_available_for_public_data(
    local, monkeypatch
):
    from app import phoenix_account_pause as pause

    pause.remember("account_challenge_pause", None)
    fetch = m.ScrapeDoClient(credit_cap=1)
    probe = asyncio.run(m.probe_premium(fetch.fetch))
    assert probe["failure_reason_code"] == "access_blocked"
    assert fetch.requests == 0 and not fetch.exhausted()
    public_url = "https://hsreplay.net/fixture"
    read = Mock(return_value=phoenix.Page('{"data":[1]}', 200, public_url))
    monkeypatch.setattr(phoenix, "read", read)
    response = asyncio.run(fetch.fetch(public_url))
    assert response.outcome == "ok" and fetch.requests == 1
    assert fetch.exhausted()
    phoenix.provider_usage.record_call.assert_not_called()


def test_simultaneous_jobs_preserve_the_longest_pause(local, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app import phoenix_account_pause as pause

    monkeypatch.setattr(pause, "time", lambda: 1_800_000_000)
    delays = [3600, 3900, 30, 600, 900, 6000, 30]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(
                lambda value: pause.remember("account_rate_pause", str(value)), delays
            )
        )
    assert pause.current() == {"reason": "account_rate_pause", "retry_after": 6000}


def test_read_only_storage_keeps_the_original_refusal(local, monkeypatch):
    from app import phoenix_account_pause as pause

    monkeypatch.setattr(pause.os, "replace", Mock(side_effect=OSError("test")))
    get = AsyncMock(
        return_value=httpx.Response(
            403,
            request=httpx.Request("GET", m.ACCOUNT_API),
            headers={"cf-mitigated": "challenge"},
        )
    )
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
    assert caught.value.reason == "challenge_confirmed"
    assert caught.value.status_code == 403
    assert pause.current() is None
    get.assert_awaited_once()


def test_repeat_confirmations_increase_only_after_an_actual_retry(local, monkeypatch):
    from app import phoenix_account_pause as pause

    now = [1_800_000_000.0]
    monkeypatch.setattr(pause, "time", lambda: now[0])
    request = httpx.Request("GET", m.ACCOUNT_API)
    blocked = httpx.Response(403, request=request, headers={"cf-mitigated": "challenge"})
    valid = httpx.Response(200, request=request, json={"is_premium": True})
    get = AsyncMock(side_effect=[blocked, blocked, blocked, blocked, valid, blocked])
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    for count, duration in enumerate((1800, 3600, 7200, 7200), 1):
        client.reset_hsreplay_refresh_state()
        with pytest.raises(phoenix.PhoenixError) as first:
            asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
        assert first.value.status_code == 403
        assert pause.current() == {"reason": "account_challenge_pause", "retry_after": duration}
        now[0] += duration - 1
        for _ in range(3):
            with pytest.raises(phoenix.PhoenixError) as skipped:
                asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
            assert skipped.value.local_hold and skipped.value.status_code == 0
            assert pause.current() == {"reason": "account_challenge_pause", "retry_after": 1}
        assert get.await_count == count == phoenix.provider_usage.record_call.call_count
        now[0] += 1
        assert pause.current() is None
    client.reset_hsreplay_refresh_state()
    assert asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture")).status_code == 200
    with pytest.raises(phoenix.PhoenixError) as denied:
        asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture"))
    assert denied.value.status_code == 403
    assert pause.current() == {"reason": "account_challenge_pause", "retry_after": 1800}
    assert get.await_count == phoenix.provider_usage.record_call.call_count == 6
    phoenix._exchange.assert_not_called()


def test_retry_delay_is_a_floor_and_expires_after_quiet_hours(local, monkeypatch):
    from app import phoenix_account_pause as pause

    now = [1_800_000_000.0]
    monkeypatch.setattr(pause, "time", lambda: now[0])
    pause.remember("account_challenge_pause", "1")
    now[0] += 1800
    pause.remember("account_challenge_pause", "9900")
    assert pause.current()["retry_after"] == 9900
    # Redundant writes inside an active pause cannot count as new observations.
    pause.remember("account_challenge_pause", None)
    assert pause.current()["retry_after"] == 9900
    now[0] += 9900
    pause.remember("account_challenge_pause", None)
    assert pause.current()["retry_after"] == 7200
    now[0] += 7200 + 6 * 3600
    pause.remember("account_challenge_pause", None)
    assert pause.current()["retry_after"] == 1800
    now[0] += 1800
    pause.remember("account_challenge_pause", "9999999")
    assert pause.current()["retry_after"] == 86400


@pytest.mark.parametrize("reason", ["account_rate_pause", "account_service_pause"])
def test_account_overload_keeps_its_own_floor(local, monkeypatch, reason):
    from app import phoenix_account_pause as pause

    now = [1_800_000_000.0]
    monkeypatch.setattr(pause, "time", lambda: now[0])
    for _ in range(4):
        pause.remember(reason, None)
        assert pause.current() == {"reason": reason, "retry_after": 30}
        now[0] += 30
    pause.remember("account_challenge_pause", None)
    assert pause.current()["retry_after"] == 1800


@pytest.mark.parametrize("bad_count", [0, -1, True, 99999, [], "untrusted", 2.5])
def test_untrusted_escalation_metadata_cannot_change_a_valid_hold(local, monkeypatch, bad_count):
    from app import phoenix_account_pause as pause

    now = [1_800_000_000.0]
    monkeypatch.setattr(pause, "time", lambda: now[0])
    pause.remember("account_challenge_pause", "2100")
    state = json.loads(pause.path().read_bytes())
    state["count"] = bad_count
    pause.path().write_text(json.dumps(state))
    assert pause.current() == {"reason": "account_challenge_pause", "retry_after": 2100}
    now[0] += 2100
    pause.remember("account_challenge_pause", "1")
    assert pause.current() == {"reason": "account_challenge_pause", "retry_after": 3600}
    assert "untrusted" not in pause.path().read_text()


def test_late_success_does_not_clear_a_newer_pause(local, monkeypatch):
    from app import phoenix_account_pause as pause

    now = [1_800_000_000.0]
    monkeypatch.setattr(pause, "time", lambda: now[0])
    pause.remember("account_challenge_pause", "5100")
    previous = pause.path().read_bytes()
    pause.recovered()
    assert pause.current()["retry_after"] == 5100
    assert pause.path().read_bytes() == previous


def test_a_failed_cleanup_cannot_trigger_an_extra_account_request(local, monkeypatch):
    from pathlib import Path

    from app import phoenix_account_pause as pause

    now = [1_800_000_000.0]
    monkeypatch.setattr(pause, "time", lambda: now[0])
    pause.remember("account_challenge_pause", None)
    now[0] += 1801
    original = Path.unlink

    def protected(path, *args, **kwargs):
        if path == pause.path():
            raise OSError("read-only")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", protected)
    get = AsyncMock(return_value=httpx.Response(
        200, request=httpx.Request("GET", m.ACCOUNT_API), json={"is_premium": True},
    ))
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    assert asyncio.run(phoenix.replay(m.ACCOUNT_API, "fixture")).status_code == 200
    assert pause.current() is None
    assert get.await_count == 1


@pytest.mark.parametrize(
    "http,kind",
    [(403, "access_blocked"), (401, "authentication"), (429, "rate_limited"),
     (200, "access_blocked"), (503, "upstream_5xx"), (None, "transport"), (None, "contract")],
)
def test_account_report_preserves_the_observed_outcome_without_private_fields(http, kind):
    record = {
        "state": "denied" if http in {401, 403} else "unknown", "checked_at": "seen",
        "detail": "public note", "http_status": http, "failure_reason_code": kind,
        "debug": "not for publication", "extra": ["private"],
    }
    read = m.premium_session_from_run({"detail": {"premium": record}})
    assert read["failure_reason_code"] == kind and read.get("http_status") == http
    assert read["checked_at"] == "seen"
    assert "private" not in repr(read) and "debug" not in read and "local_hold" not in read
    assert record["extra"] == ["private"]


@pytest.mark.parametrize("value", [90, 600, True, 403.0, "403", ["raw"], {}, None])
def test_account_report_drops_untrusted_http_and_failure_fields(value):
    record = {
        "state": "unknown", "checked_at": "seen", "detail": "pending", "local_hold": "true",
        "http_status": value, "failure_reason_code": value,
    }
    read = m.premium_session_from_run({"detail": {"premium": record}})
    assert read == {"state": "unknown", "checked_at": "seen", "detail": "pending"}


@pytest.mark.parametrize("field", [1, [], ["broken"], "bad input", None])
def test_account_damaged_projection_cannot_turn_into_a_positive_check(field):
    bad = {"finished_at": "now", "premium_state": "ok", "detail": {"premium": field}}
    answer = m.premium_session_from_run(bad)
    assert answer["state"] == "unknown" and answer["checked_at"] is None
    if field is not None:
        answer = m.premium_session_from_run({**bad, "detail": field})
        assert answer["state"] == "unknown" and answer["checked_at"] is None
    legacy = m.premium_session_from_run({"finished_at": "then", "premium_state": "ok"})
    assert legacy == {"state": "ok", "checked_at": "then", "detail": None}


@pytest.mark.parametrize("reason", sorted(phoenix.account_pause.HOLD_REASONS))
def test_deferred_account_report_distinguishes_pause_and_observation(reason):
    fields = m._deferred_account(f"phoenix_{reason}")
    fields.update(state="denied", checked_at="prior", http_status=403)
    result = m.premium_session_from_run({"detail": {"premium": fields}})
    assert result["local_hold"] is True and result["checked_at"] == "prior"
    assert result.get("http_status") is None
    assert result["failure_reason_code"] == fields["failure_reason_code"]
    legacy = {"detail": {"premium": {
        "state": "denied", "checked_at": "not-an-observation",
        "detail": f"HSReplay account check: phoenix_{reason}",
    }}}
    old = m.premium_session_from_run(legacy)
    assert old["local_hold"] and old.get("http_status") is None
    assert old["checked_at"] is None and old["state"] == "unknown"
    assert old["failure_reason_code"] == fields["failure_reason_code"]


@pytest.mark.parametrize("state", ["denied", "unknown"])
@pytest.mark.parametrize("by_class", [True, False])
def test_access_block_is_distinct_from_an_invalid_login(state, by_class):
    observed = {"state": state, "detail": "public note", "failure_reason_code": "access_blocked"}
    if state == "unknown":
        observed["local_hold"] = True
    else:
        observed["http_status"] = 403
    target = {"premium": not by_class, "state": "pending"}
    selector = m.Selector("deck", "standard", "legend", opponent_class="MAGE")
    found = {"premium_session": observed, "target": target, "snapshot": {"id": 2} if by_class else None}
    with pytest.raises(m.SliceUnavailable) as err:
        m.resolve_slice(found, selector)
    assert err.value.status == 503
    assert err.value.premium_session == observed
    assert "access" in err.value.detail.lower() and "premium" in err.value.detail.lower()
    assert "session is not working" not in err.value.detail and "login" not in err.value.detail
    assert ("paused" in err.value.detail) == (state == "unknown")


def test_retained_denial_separates_last_account_time_from_new_inconclusive_check():
    prior = {"state": "denied", "checked_at": "prior", "detail": "previous refusal"}
    for stamp in ("first", "next"):
        current = {"state": "unknown", "checked_at": stamp, "detail": "inconclusive",
                   "failure_reason_code": "rate_limited", "http_status": 429}
        prior = m.keep_known_denial(current, prior)
        view = m.premium_session_from_run({"detail": {"premium": prior}})
        assert view["checked_at"] == "prior" and view["attempted_at"] == stamp
        assert view["failure_reason_code"] == "rate_limited" and view["http_status"] == 429
        assert view["retained_denial"] is True
    now = m.keep_known_denial(m._deferred_account("phoenix_account_rate_pause"), prior)
    assert now["checked_at"] == "prior" and "attempted_at" not in now
    assert now["http_status"] is None and now["local_hold"]


@pytest.mark.parametrize("code,cause", [(401, "authentication"), (403, "access_blocked")])
def test_legacy_fetch_result_without_stop_label_has_an_explicit_observed_cause(local, code, cause):
    result = m.FetchResult("denied", status=code)
    read = asyncio.run(m.probe_premium(AsyncMock(return_value=result)))
    assert read["http_status"] == code and read["failure_reason_code"] == cause
    if code == 403:
        assert "login" not in read["detail"]
