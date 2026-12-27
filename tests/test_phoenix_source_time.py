"""Time evidence is bound to the exact JSON response. No requests to the Internet."""

import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_client as client
from app import phoenix_transport as ph
from app.completeness import (
    HSREPLAY_ARENA_EXPECTED_PARAMS,
    build_hsreplay_arena_upstream_freshness,
)

URL = "https://hsreplay.net/api/v1/arena/card_packages/free/"
ID = "public_fixture"
DATE = "Sun, 27 Dec 2026 06:00:00 GMT"
MODIFIED = 1798351200
NOW = datetime(2026, 12, 27, 6, 30, tzinfo=UTC)
BODY = {
    "metadata": {"meta_period_id": 72},
    "selected_params": list(HSREPLAY_ARENA_EXPECTED_PARAMS),
    "data": {"ALL": [{"v": 1234}]},
}
GOOD = {"status": 200, "url": URL, "body": json.dumps(BODY)}


@pytest.fixture(autouse=True)
def reset(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "local-only"))
    client.reset_hsreplay_refresh_state()
    monkeypatch.setattr(ph.provider_usage, "record_call", lambda *a, **kw: 1)
    monkeypatch.setattr(ph, "_exchange", lambda *_: pytest.fail("unexpected request"))
    monkeypatch.setattr(
        client,
        "_download_response_direct_unproxied",
        AsyncMock(side_effect=AssertionError("not an account request")),
    )
    monkeypatch.setattr(client, "hsreplay_json_contract_for_source", lambda *_: None)
    monkeypatch.setattr(client, "get_cached_hsreplay_json", lambda key: None)
    monkeypatch.setattr(client, "set_cached_hsreplay_json", lambda *_: None)
    monkeypatch.setattr(client, "hsreplay_query_processing_attempts", lambda: 2)
    monkeypatch.setattr(client, "_reserve_query_processing_wait", lambda _: True)
    monkeypatch.setattr(client, "log_action", lambda *a, **kw: None)
    yield
    client.reset_hsreplay_refresh_state()


async def load(key=URL):
    return await client.fetch_hsreplay_json(URL, source_id=ID, cache_key=key)


@pytest.mark.parametrize(
    ("clock", "status", "reason", "seconds"),
    [
        ({"modified_unix": MODIFIED, "age_seconds": 150}, "fresh", None, 1800),
        ({"modified_unix": MODIFIED, "age_seconds": 2000}, "fresh", None, 2000),
        (
            {"modified_unix": MODIFIED, "age_seconds": 24000},
            "stale",
            "upstream_snapshot_too_old",
            24000,
        ),
        (
            {"modified_unix": MODIFIED - 26000},
            "stale",
            "upstream_snapshot_too_old",
            27800,
        ),
        (
            {"modified_unix": MODIFIED + 3700},
            "unknown",
            "source_timestamp_in_future",
            None,
        ),
        ({"modified_unix": None}, "unknown", "invalid_last_modified", None),
        (
            {"modified_unix": MODIFIED, "age_seconds": None},
            "unknown",
            "invalid_age_header",
            None,
        ),
        ({"age_seconds": 9}, "unknown", "missing_last_modified", None),
        ({}, "unknown", "missing_last_modified", None),
    ],
)
def test_time_evidence_reaches_the_arena_publication_check(
    monkeypatch, clock, status, reason, seconds
):
    exchange = Mock(return_value={**GOOD, "source_time": clock})
    monkeypatch.setattr(ph, "_exchange", exchange)
    assert asyncio.run(load("result")) == BODY
    exchange.assert_called_once()
    headers = client.get_hsreplay_json_target_headers("result")
    result = build_hsreplay_arena_upstream_freshness(
        BODY, response_headers=headers, now=NOW
    )
    assert result["status"] == status
    assert result["reason"] == reason
    assert result["age_seconds"] == seconds
    assert not client.get_hsreplay_json_target_headers(URL)
    assert not client._take_pending_target_headers(ID, URL)
    assert set(headers).issubset({"last-modified", "age"})


def test_socket_cannot_supply_extra_headers(monkeypatch):
    malicious = {
        "modified_unix": MODIFIED,
        "age_seconds": 12,
        "date": "private",
        "trace": "private",
    }
    monkeypatch.setattr(
        ph,
        "_exchange",
        lambda *_: {
            **GOOD,
            "source_time": malicious,
            "headers": {"date": "private", "etag": "private"},
            "retry_after": "private",
        },
    )
    asyncio.run(load())
    headers = client.get_hsreplay_json_target_headers(URL)
    assert headers == {"last-modified": DATE, "age": "12"}
    headers.clear()
    assert client.get_hsreplay_json_target_headers(URL)["age"] == "12"


@pytest.mark.parametrize(
    "value", [-1, False, True, 253402300800, 1.2, "1798351200", "private", [], {}]
)
def test_invalid_modified_field_cannot_be_used_as_a_time_or_copied(monkeypatch, value):
    monkeypatch.setattr(
        ph, "_exchange", lambda *_: {**GOOD, "source_time": {"modified_unix": value}}
    )
    asyncio.run(load())
    assert client.get_hsreplay_json_target_headers(URL) == {"last-modified": "invalid"}


@pytest.mark.parametrize("value", [-1, True, 1000000000000, 1.2, "private"])
def test_invalid_age_field_is_not_evidence(monkeypatch, value):
    monkeypatch.setattr(
        ph, "_exchange", lambda *_: {**GOOD, "source_time": {"age_seconds": value}}
    )
    asyncio.run(load())
    assert client.get_hsreplay_json_target_headers(URL) == {"age": "invalid"}


def test_cache_hit_preserves_evidence_but_a_new_reply_without_headers_replaces_it(
    monkeypatch,
):
    cache = {}
    monkeypatch.setattr(client, "get_cached_hsreplay_json", cache.get)
    monkeypatch.setattr(
        client, "set_cached_hsreplay_json", lambda k, v: cache.__setitem__(k, v)
    )
    exchange = Mock(
        side_effect=[{**GOOD, "source_time": {"modified_unix": MODIFIED}}, GOOD]
    )
    monkeypatch.setattr(ph, "_exchange", exchange)

    async def batch():
        first = await load()
        assert await load() == first and exchange.call_count == 1
        assert client.get_hsreplay_json_target_headers(URL) == {"last-modified": DATE}
        cache.clear()
        await load()
        assert not client.get_hsreplay_json_target_headers(URL)

    asyncio.run(batch())
    assert exchange.call_count == 2


@pytest.mark.parametrize(
    "pending",
    [
        {"status": 202, "body": "null"},
        {
            "status": 200,
            "body": json.dumps({"msg": "Query is processing. Check back later."}),
        },
    ],
)
@pytest.mark.parametrize("wait", [45, 75])
def test_wait_uses_the_bounded_hint_or_defers_this_job_without_early_poll(
    monkeypatch, pending, wait
):
    exchange = Mock(
        side_effect=[
            {
                **GOOD,
                **pending,
                "retry_after": wait,
                "source_time": {"modified_unix": MODIFIED},
            },
            GOOD,
        ]
    )
    snooze = AsyncMock()
    monkeypatch.setattr(ph, "_exchange", exchange)
    monkeypatch.setattr(client.asyncio, "sleep", snooze)
    if wait > 60:
        with pytest.raises(client.HsReplayQueryProcessingError):
            asyncio.run(load())
        exchange.assert_called_once()
        snooze.assert_not_awaited()
    else:
        assert asyncio.run(load()) == BODY
        assert exchange.call_count == 2
        snooze.assert_awaited_once_with(wait)
    assert not client.get_hsreplay_json_target_headers(URL)
    assert not client._take_pending_target_headers(ID, URL)


def test_concurrent_distinct_cache_keys_do_not_swap_dates_from_the_same_url(
    monkeypatch,
):
    first = asyncio.Event()
    second = asyncio.Event()

    async def response(*args, **kw):
        if not first.is_set():
            client._record_pending_target_headers(ID, URL, {"age": "1"})
            first.set()
            await second.wait()
        else:
            client._record_pending_target_headers(ID, URL, {"age": "2"})
            second.set()
        return GOOD["body"]

    monkeypatch.setattr(client, "_fetch_body_with_proxy_probe_gate", response)

    async def load_both():
        await asyncio.gather(load("first"), load("second"))
        assert client.get_hsreplay_json_target_headers("first") == {"age": "1"}
        assert client.get_hsreplay_json_target_headers("second") == {"age": "2"}

    asyncio.run(load_both())


def test_interrupted_read_never_donates_time_evidence_to_the_next_key(monkeypatch):
    async def interrupted(*args, **kw):
        client._record_pending_target_headers(ID, URL, {"age": "3600"})
        raise asyncio.CancelledError

    async def load_both():
        monkeypatch.setattr(client, "_fetch_body_with_proxy_probe_gate", interrupted)
        with pytest.raises(asyncio.CancelledError):
            await load("first")
        monkeypatch.setattr(
            client,
            "_fetch_body_with_proxy_probe_gate",
            AsyncMock(return_value=GOOD["body"]),
        )
        await load("second")
        assert client.get_hsreplay_json_target_headers("second") == {}

    asyncio.run(load_both())
