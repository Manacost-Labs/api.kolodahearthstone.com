"""An account-wide refusal must stop overlapping jobs before they make a call."""

import asyncio
import fcntl
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import hsreplay_client as client
from app import hsreplay_mulligan as m
from app import phoenix_account_pause as pause
from app import phoenix_transport as phoenix

PUBLIC = "https://hsreplay.net/api/v1/mulligan/?LeagueRankRange=BRONZE_THROUGH_GOLD&PlayerInitiative=ALL"
ACCOUNT = m.ACCOUNT_API


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())
    monkeypatch.setattr(phoenix, "_exchange", Mock(side_effect=AssertionError("unexpected public read")))
    monkeypatch.setattr(
        client, "_download_response_direct_unproxied", AsyncMock(side_effect=AssertionError("unexpected request"))
    )
    monkeypatch.setattr(pause, "_POLL_INTERVAL", 0.005, raising=False)


def ok():
    return httpx.Response(200, text="{}")


@pytest.mark.parametrize(
    "error,status,cause",
    [
        ("challenge_confirmed", 403, "account_challenge_pause"),
        ("account_http", 429, "account_rate_pause"),
        ("account_http", 503, "account_service_pause"),
    ],
)
def test_overlapping_account_jobs_across_event_loops_share_the_first_refusal(error, status, cause):
    ready = threading.Barrier(6)
    network = client._download_response_direct_unproxied

    async def refuse(*_args, **_kwargs):
        await asyncio.sleep(0.06)
        raise phoenix.PhoenixError(error, status)

    network.side_effect = refuse

    def worker(number):
        ready.wait(timeout=10)
        with pytest.raises(phoenix.PhoenixError) as caught:
            asyncio.run(phoenix.replay(ACCOUNT, f"source-{number}"))
        return caught.value

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(6)))
    network.assert_awaited_once()
    phoenix.provider_usage.record_call.assert_called_once()
    assert sum(exc.status_code == status for exc in results) == 1
    assert sum(exc.local_hold and exc.status_code == 0 and exc.reason == cause for exc in results) == 5
    assert pause.current()["reason"] == cause


def test_a_successful_call_releases_the_next_account_without_affecting_public_traffic(monkeypatch):
    async def run():
        inside = asyncio.Event()
        finish = asyncio.Event()
        active = 0

        async def blocked(*_a, **_k):
            nonlocal active
            active += 1
            assert active == 1
            inside.set()
            await finish.wait()
            active -= 1
            return ok()

        network = client._download_response_direct_unproxied
        network.side_effect = blocked
        read = Mock(return_value=phoenix.Page("{}", 200, PUBLIC))
        monkeypatch.setattr(phoenix, "read", read)
        first = asyncio.create_task(phoenix.replay(ACCOUNT, "first"))
        await asyncio.wait_for(inside.wait(), timeout=2)
        second = asyncio.create_task(phoenix.replay(PUBLIC, "grouped", include_opponent_groups=True))
        try:
            assert (await asyncio.wait_for(phoenix.replay(PUBLIC, "open"), timeout=2)).status_code == 200
            assert not second.done()
        finally:
            finish.set()
            both = await asyncio.wait_for(asyncio.gather(first, second), timeout=3)
        assert [p.status_code for p in both] == [200, 200]
        assert network.await_count == 2
        read.assert_called_once()
        assert pause.current() is None

    asyncio.run(run())


def test_authentication_scope_does_not_close_other_account_calls():
    client._download_response_direct_unproxied.side_effect = [phoenix.PhoenixError("account_http", 401), ok()]
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(phoenix.replay(ACCOUNT, "first"))
    assert caught.value.status_code == 401
    assert asyncio.run(phoenix.replay(ACCOUNT, "second")).status_code == 200
    assert pause.current() is None


def test_a_stalled_slot_never_fabricates_provider_traffic_or_an_observation(monkeypatch):
    monkeypatch.setattr(pause, "_MAX_WAIT", 0.025, raising=False)
    slot = pause.path().with_suffix(".request.lock")
    slot.parent.mkdir(parents=True, exist_ok=True)
    with slot.open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        with pytest.raises(phoenix.PhoenixError) as caught:
            asyncio.run(asyncio.wait_for(phoenix.replay(ACCOUNT, "busy"), timeout=2))
    exc = caught.value
    assert exc.local_hold and exc.status_code == 0 and exc.reason == "account_busy"
    assert phoenix.batch_stop(exc).failure == "unavailable"
    assert pause.current() is None
    client._download_response_direct_unproxied.assert_not_awaited()
    phoenix.provider_usage.record_call.assert_not_called()


def test_busy_account_does_not_consume_the_final_public_request(monkeypatch):
    monkeypatch.setattr(pause, "_MAX_WAIT", 0.02)
    slot = pause.path().with_suffix(".request.lock")
    slot.parent.mkdir(parents=True, exist_ok=True)
    fetch = m.ScrapeDoClient(credit_cap=1)
    read = Mock(return_value=phoenix.Page('{"data":[1]}', 200, PUBLIC))
    monkeypatch.setattr(phoenix, "read", read)
    with slot.open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        result = asyncio.run(fetch.fetch(ACCOUNT))
        assert result.local_hold and result.stop_reason == "phoenix_account_busy"
        assert not fetch.exhausted() and fetch.requests == 0
        assert asyncio.run(fetch.fetch(PUBLIC)).outcome == "ok"
    assert fetch.exhausted() and fetch.requests == 1 and fetch.credits == 0
    read.assert_called_once()
    client._download_response_direct_unproxied.assert_not_awaited()
    phoenix.provider_usage.record_call.assert_not_called()


def test_only_regular_private_files_are_valid_slots(tmp_path):
    slot = pause.path().with_suffix(".request.lock")
    slot.parent.mkdir(parents=True, exist_ok=True)
    shared = tmp_path / "other-file"
    shared.write_text("unchanged", encoding="utf-8")
    slot.hardlink_to(shared)
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(phoenix.replay(ACCOUNT, "closed"))
    assert caught.value.local_hold and caught.value.reason == "account_gate_unavailable"
    assert shared.read_text(encoding="utf-8") == "unchanged"
    client._download_response_direct_unproxied.assert_not_awaited()


def test_unusable_slot_fails_locally_and_never_opens_the_network():
    slot = pause.path().with_suffix(".request.lock")
    slot.mkdir(parents=True)
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(phoenix.replay(ACCOUNT, "closed"))
    assert caught.value.local_hold and caught.value.status_code == 0
    assert caught.value.reason == "account_gate_unavailable"
    assert phoenix.batch_stop(caught.value).failure == "unavailable"
    client._download_response_direct_unproxied.assert_not_awaited()
    phoenix.provider_usage.record_call.assert_not_called()


def test_cancellation_releases_an_active_slot_and_a_cancelled_waiter_never_runs():
    async def run():
        entered = asyncio.Event()

        async def park(*_a, **_k):
            entered.set()
            await asyncio.Event().wait()

        network = client._download_response_direct_unproxied
        network.side_effect = park
        owner = asyncio.create_task(phoenix.replay(ACCOUNT, "owner"))
        await asyncio.wait_for(entered.wait(), timeout=2)
        waiting = asyncio.create_task(phoenix.replay(ACCOUNT, "cancel"))
        await asyncio.sleep(0.03)
        for task in (waiting, owner):
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        network.assert_awaited_once()
        network.side_effect = [ok()]
        result = await asyncio.wait_for(phoenix.replay(ACCOUNT, "new"), timeout=2)
        assert result.status_code == 200
        assert network.await_count == 2
        assert pause.current() is None
        slot = pause.path().with_suffix(".request.lock")
        assert slot.stat().st_mode & 0o077 == 0 and slot.read_bytes() == b""

    asyncio.run(run())


def test_cancellation_during_hold_write_cannot_let_a_second_client_through(monkeypatch):
    writing = threading.Event()
    release = threading.Event()
    remember = pause.remember

    def blocked(*args, **kwargs):
        writing.set()
        assert release.wait(5)
        remember(*args, **kwargs)

    monkeypatch.setattr(pause, "remember", blocked)

    async def run():
        network = client._download_response_direct_unproxied
        network.side_effect = [phoenix.PhoenixError("challenge_confirmed", 403), ok()]
        first = asyncio.create_task(phoenix.replay(ACCOUNT, "cancelled"))
        assert await asyncio.to_thread(writing.wait, 3)
        first.cancel()
        await asyncio.sleep(0)
        first.cancel()
        waiting = asyncio.create_task(phoenix.replay(ACCOUNT, "next"))
        try:
            await asyncio.sleep(0.03)
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(phoenix.PhoenixError) as deferred:
            await asyncio.wait_for(waiting, 2)
        assert deferred.value.reason == "account_challenge_pause"
        network.assert_awaited_once()
        phoenix.provider_usage.record_call.assert_called_once()
        assert json.loads(pause.path().read_bytes())["reason"] == "account_challenge_pause"

    asyncio.run(run())
