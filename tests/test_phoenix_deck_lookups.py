"""An upstream refusal must not fan out into rank, format or spelling retries."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from app import archetype_coverage as coverage
from app import hsguru_decks as decks
from app import phoenix_transport as phoenix

START = datetime(2026, 12, 14, tzinfo=UTC)
PERIOD = "past_30_days"


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    monkeypatch.setattr(decks, "_catalog_memory", {})
    monkeypatch.setattr(decks, "_cache", {})
    monkeypatch.setattr(decks, "_inflight", {})
    monkeypatch.setattr(decks, "_current_deck_period", lambda: PERIOD)
    monkeypatch.setattr(decks, "_fetch_attempt", AsyncMock(side_effect=AssertionError))
    monkeypatch.setattr(decks, "datetime", Mock(wraps=datetime))
    decks.datetime.now.return_value = START
    return tmp_path


def save(local, monkeypatch, stamp, *, title="Plague DK"):
    path = local / "catalog.json"
    monkeypatch.setattr(decks, "dataset_path", lambda _: path)
    decks.write_json(
        path,
        {
            "period": PERIOD,
            "state": "ok",
            "fetched_at": stamp,
            "data": [{"archetype": title, "format": "Standard", "deck_code": "stub"}],
        },
    )
    return path


@pytest.mark.parametrize(("rank", "days"), [("legend", 1), ("all", 7), ("fallback", 7)])
def test_unchanged_files_age_out_of_a_hot_worker(local, monkeypatch, rank, days):
    save(local, monkeypatch, START.isoformat())

    def read():
        return decks._catalog_rows("standard", rank, expected_period=PERIOD)

    assert len(read()) == 1
    monkeypatch.setattr(
        decks, "read_json", Mock(side_effect=AssertionError("disk hit"))
    )
    decks.datetime.now.return_value = START + timedelta(days=days)
    assert len(read()) == 1
    decks.datetime.now.return_value += timedelta(seconds=1)
    assert not read()
    assert not read()


def test_clock_skew_does_not_poison_a_catalog(local, monkeypatch):
    save(local, monkeypatch, (START + timedelta(seconds=10)).isoformat())
    assert not decks._catalog_snapshot("standard")
    decks.datetime.now.return_value += timedelta(seconds=15)
    assert decks._catalog_snapshot("standard") is not None
    decks.datetime.now.return_value = START
    assert not decks._catalog_snapshot("standard")


@pytest.mark.parametrize(
    "stamp", [START.replace(tzinfo=None).isoformat(), "", "invalid"]
)
def test_require_offset_to_enforce_ttl(local, monkeypatch, stamp):
    save(local, monkeypatch, stamp)
    assert not decks._catalog_snapshot("standard")


def test_atomic_replace_honors_equal_mtime(local, monkeypatch):
    path = save(local, monkeypatch, START.isoformat())
    mtime = path.stat().st_mtime_ns
    assert decks._catalog_snapshot("standard").rows[0]["archetype"] == "Plague DK"
    path.replace(local / "old.json")
    save(local, monkeypatch, START.isoformat(), title="Other Mage")
    os.utime(path, ns=(mtime, mtime))
    assert decks._catalog_snapshot("standard").rows[0]["archetype"] == "Other Mage"


@pytest.mark.parametrize("shape", [[], ["bad"], 42])
def test_malformed_catalog_is_a_miss(local, monkeypatch, shape):
    path = save(local, monkeypatch, START.isoformat())
    path.write_text(json.dumps(shape), encoding="utf-8")
    assert decks._catalog_snapshot("standard") is None


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        ("access_denied", 403),
        ("challenge_confirmed", 403),
        ("upstream", 429),
        ("paused", 429),
        ("overloaded", 503),
        ("FileNotFoundError", 0),
    ],
)
def test_exact_refusal_stops_before_all_rank_lookup(local, reason, code):
    stop = phoenix.PhoenixError(reason, code)
    decks._fetch_attempt.side_effect = [stop, [{"archetype": "x"}]]
    with pytest.raises(phoenix.PhoenixError) as err:
        asyncio.run(decks._fetch_exact("Plague DK", "standard", "legend"))
    assert err.value is stop
    decks._fetch_attempt.assert_awaited_once()


@pytest.mark.parametrize("cause", ["challenge_confirmed", "paused", "upstream"])
def test_no_format_or_name_fanout_on_refusal(local, monkeypatch, cause):
    lookup = AsyncMock(side_effect=phoenix.PhoenixError(cause, 429))
    monkeypatch.setattr(decks, "exact_hsguru_decks", lookup)
    result = asyncio.run(
        coverage._fetch_hsguru_deck_code(
            "Plague DK", semaphore=asyncio.Semaphore(1), db_path=local / "test.db"
        )
    )
    assert result is None
    lookup.assert_awaited_once_with("Plague DK", "standard", "legend")


def test_empty_result_still_checks_other_formats(local, monkeypatch):
    lookup = AsyncMock(return_value=[])
    monkeypatch.setattr(decks, "exact_hsguru_decks", lookup)
    assert (
        asyncio.run(
            coverage._fetch_hsguru_deck_code(
                "Plague DK", semaphore=asyncio.Semaphore(1), db_path=local / "test.db"
            )
        )
        is None
    )
    assert lookup.await_count == 4


def test_disconnecting_one_consumer_keeps_a_shared_read_alive(local, monkeypatch):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def lookup(*args, **kwargs):
        entered.set()
        await finish.wait()
        return [{"archetype": "Plague DK"}]

    fetch = AsyncMock(side_effect=lookup)
    monkeypatch.setattr(decks, "_fetch_exact", fetch)

    def call():
        return decks.exact_hsguru_decks("Plague DK", "standard", "legend")

    async def jobs():
        first = asyncio.create_task(call())
        await asyncio.wait_for(entered.wait(), timeout=1)
        second = asyncio.create_task(call())
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        third = asyncio.create_task(call())
        await asyncio.sleep(0)
        finish.set()
        answers = await asyncio.gather(second, third, return_exceptions=True)
        assert answers == [[{"archetype": "Plague DK"}]] * 2
        assert await call() == answers[0]
        assert not decks._inflight

    asyncio.run(jobs())
    fetch.assert_awaited_once()


def test_rejection_reaches_every_consumer_and_recovery_can_run(local, monkeypatch):
    stop = phoenix.PhoenixError("challenge_confirmed", 403)
    fetch = AsyncMock(side_effect=[stop, [{"archetype": "Plague DK"}]])
    monkeypatch.setattr(decks, "_fetch_exact", fetch)

    async def jobs():
        args = "Plague DK", "standard", "legend"
        rejected = await asyncio.gather(
            *(decks.exact_hsguru_decks(*args) for _ in range(12)),
            return_exceptions=True,
        )
        assert all(r is stop for r in rejected)
        assert not decks._inflight and not decks._cache
        assert await decks.exact_hsguru_decks(*args) == [{"archetype": "Plague DK"}]
        assert not decks._inflight

    asyncio.run(jobs())
    assert fetch.await_count == 2


def test_distinct_non_latin_names_do_not_share_a_result(local, monkeypatch):
    async def fetch(name, *args, **kwargs):
        return [{"archetype": name}]

    monkeypatch.setattr(decks, "_fetch_exact", fetch)

    async def jobs():
        for name in ("Фриз Маг", "Вихрь"):
            assert await decks.exact_hsguru_decks(name, "standard", "legend") == [
                {"archetype": name}
            ]

    asyncio.run(jobs())


def test_catalog_does_not_conflate_non_latin_names(local, monkeypatch):
    save(local, monkeypatch, START.isoformat(), title="Фриз Маг")
    assert not decks.cached_hsguru_catalog_decks("Вихрь", "standard", "legend")
    assert decks.cached_hsguru_catalog_decks("Фриз маг", "standard", "legend")


def test_rank_cache_reclaims_expired_entries_and_bounds_the_rest(local, monkeypatch):
    monkeypatch.setattr(decks, "_fetch_exact", AsyncMock(return_value=[]))
    monkeypatch.setattr(decks, "cached_hsguru_catalog_decks", lambda *a, **k: [])
    monkeypatch.setattr(decks, "_EXACT_CACHE_LIMIT", 4, raising=False)
    monotonic = Mock(return_value=200)
    monkeypatch.setattr(decks, "time", Mock(monotonic=monotonic))

    async def jobs():
        for i in range(6):
            assert await decks.exact_hsguru_decks(f"Deck {i}", "standard", "all") == []
        assert len(decks._cache) == 4
        monotonic.return_value += 1000
        assert await decks.exact_hsguru_decks("New", "standard", "all") == []
        assert len(decks._cache) == 1

    asyncio.run(jobs())


def test_distinct_lookups_are_serial_and_abandoned_queue_does_no_work(
    local, monkeypatch
):
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = []

    async def read(name, *args, **kwargs):
        calls.append(name)
        entered.set()
        await finish.wait()
        return []

    monkeypatch.setattr(decks, "_fetch_exact", read)
    monkeypatch.setattr(decks, "_EXACT_PENDING_LIMIT", 2, raising=False)

    async def run():
        def create(name):
            return asyncio.create_task(
                decks.exact_hsguru_decks(name, "standard", "all")
            )

        a = create("A Mage")
        await asyncio.wait_for(entered.wait(), 1)
        b = create("B Hunter")
        second = create("A Mage")
        for _ in range(3):
            await asyncio.sleep(0)
        c = create("C Priest")
        for _ in range(3):
            await asyncio.sleep(0)
        before = list(calls)
        b.cancel()
        with pytest.raises(asyncio.CancelledError):
            await b
        d = create("D Druid")
        finish.set()
        results = await asyncio.wait_for(
            asyncio.gather(a, second, c, d, return_exceptions=True), 2
        )
        assert before == ["A Mage"]
        assert results[:2] == [[], []] and results[3] == []
        assert isinstance(results[2], phoenix.PhoenixError)
        assert results[2].reason == "overloaded" and results[2].status_code == 0
        assert calls == ["A Mage", "D Druid"] and not decks._inflight

    asyncio.run(run())


def test_wait_limit_applies_to_real_browser_and_socket_pauses(local, monkeypatch):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from app.routers import constructed

    api = FastAPI()
    api.include_router(constructed.router)
    client = TestClient(api)
    clock = Mock(return_value=100.25)
    monkeypatch.setattr(phoenix, "monotonic", clock)
    monkeypatch.setattr(phoenix, "_pauses", {})
    data = {
        "status": 403,
        "error": "challenge_confirmed",
        "upstream_status": 403,
        "retry_after": 1850,
    }
    exchange = Mock(return_value=data)
    monkeypatch.setattr(phoenix, "_exchange", exchange)
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())

    async def call(*args, **kwargs):
        return phoenix.read("https://www.hsguru.com/decks", kind="html")

    monkeypatch.setattr(constructed, "exact_hsguru_decks", call)
    url = "/v1/constructed/hsguru-deck?archetype=Plague%20DK"
    for now, remaining in ((100.25, 1850), (100.9, 1850), (632.0, 1319), (1950.2, 1)):
        clock.return_value = now
        response = client.get(url)
        assert response.status_code == 503
        assert response.headers["Retry-After"] == str(remaining)
        assert response.headers["Cache-Control"] == "no-store"
        assert "challenge" not in response.text.lower()
    exchange.assert_called_once()
    clock.return_value = 1950.25
    exchange.return_value = {
        "status": 200,
        "body": "<html>ok</html>",
        "url": "https://www.hsguru.com/decks",
    }
    assert phoenix.read("https://www.hsguru.com/decks", kind="html").status_code == 200
    assert exchange.call_count == 2


@pytest.mark.parametrize(
    "reason,status,delay,expected",
    [
        ("paused", 429, 32, 32),
        ("daily_limit", 429, 86400, 86400),
        ("upstream", 503, 70, 70),
        ("upstream", 429, 90, 90),
        ("access_denied", 403, 630, 630),
        ("challenge_timeout", 403, 1, 1),
        ("paused", 429, "120", 0),
        ("paused", 429, -1, 0),
        ("paused", 429, True, 0),
        ("paused", 429, 86401, 0),
        ("upstream", 500, 720, 0),
    ],
)
def test_socket_retry_interval_is_bounded(
    local, monkeypatch, reason, status, delay, expected
):
    monkeypatch.setattr(
        phoenix,
        "_exchange",
        Mock(
            return_value={
                "status": status,
                "error": reason,
                "retry_after": delay,
            }
        ),
    )
    monkeypatch.setattr(phoenix, "_pauses", {})
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())
    with pytest.raises(phoenix.PhoenixError) as err:
        phoenix.read("https://www.hsguru.com/meta", kind="html")
    assert err.value.delay == expected


@pytest.mark.parametrize(
    "exception,expected",
    [
        (phoenix.PhoenixError("overloaded"), 503),
        (phoenix.PhoenixError("invalid_document"), 502),
        (ValueError("test"), 502),
    ],
)
def test_local_backpressure_is_distinct_from_unknown_errors(
    local, monkeypatch, exception, expected
):
    from fastapi import HTTPException

    from app.routers import constructed

    monkeypatch.setattr(
        constructed, "exact_hsguru_decks", AsyncMock(side_effect=exception)
    )
    with pytest.raises(HTTPException) as err:
        asyncio.run(constructed.hsguru_deck("Plague DK", "standard", "legend"))
    assert err.value.status_code == expected
    assert "retry-after" not in {k.lower() for k in err.value.headers or {}}


def test_a_shorter_concurrent_failure_does_not_shorten_a_hold(local, monkeypatch):
    clock = Mock(return_value=100.25)
    monkeypatch.setattr(phoenix, "monotonic", clock)
    monkeypatch.setattr(phoenix, "_pauses", {})
    assert (
        phoenix._remember_pause("hsguru.com", 1800, "phoenix_browser_access_pause")
        == "1800"
    )
    clock.return_value += 119.5
    assert phoenix._remember_pause("hsguru.com", 30, "phoenix_paused") == "1681"
    assert phoenix._paused("hsguru.com") == ("phoenix_browser_access_pause", "1681")
    assert phoenix._paused("hsreplay.net") is None
