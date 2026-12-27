"""Scheduling and recovery must scale with the ledger, not the number of row pairs."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app import reliability_telemetry as metrics
from app import schedule_ledger

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
END = NOW.timestamp()
START = END - 86400


@pytest.fixture
def database():
    db = sqlite3.connect(":memory:")
    schedule_ledger.ensure_schema(db)
    db.executescript("""
        CREATE TABLE source_attempts (
            attempt_id TEXT PRIMARY KEY, source_id TEXT, refresh_window_id TEXT, outcome TEXT,
            independently_ineligible_reason TEXT, recorded_at REAL, finished_at REAL
        );
        CREATE INDEX source_attempts_refresh_window_idx ON source_attempts (refresh_window_id, source_id, finished_at);
        CREATE INDEX source_attempts_finished_at_idx ON source_attempts (finished_at);
    """)
    db.execute(
        """INSERT INTO schedule_ledger_state
        (singleton,coverage_started_at,materialized_through,inventory_version,cohort_hash,
         tracked_schedule_count,catalog_schedule_count,catalog_source_count,updated_at)
        VALUES (1, ?, ?, 'test', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 1, 1, 11, ?)""",
        (START, END, END),
    )
    try:
        yield db
    finally:
        db.close()


def slots(db, total):
    db.executemany(
        """INSERT INTO schedule_source_windows
        (occurrence_id,schedule_id,scheduled_for,deadline_at,source_id,inventory_version,
         cohort_hash,eligible,exclusion_reason,recorded_at)
        VALUES (?,'test',?,?,?,'v','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',1,'',?)""",
        [
            (f"slot-{i}", START + i, START + i + 5, f"s-{i % 11}", START)
            for i in range(total)
        ],
    )
    db.executemany(
        """INSERT INTO source_attempts VALUES(?,?,?,?,?,?,?)""",
        [
            (
                f"try-{i}",
                f"s-{i % 11}",
                f"slot-{i}",
                "lkg_served",
                "",
                START + i + 5,
                START + i + 5,
            )
            for i in range(total)
        ],
    )


def recovery(db):
    return metrics._query_outcome_recovery(db, from_epoch=START, to_epoch=END)


def scheduled(db):
    return metrics._query_scheduled_reliability(
        db, from_at=NOW - timedelta(days=1), report_at=NOW
    )


@pytest.mark.parametrize("build", [scheduled, recovery])
def test_one_pass_does_not_depend_on_automatic_indexes(database, build):
    # Disable optional query-plan shortcuts. An unindexed second join or a
    # pair of EXISTS scans per incident exhausts this generous instruction cap.
    database.execute("PRAGMA automatic_index=OFF")
    slots(database, 1700)
    count = 0

    def budget():
        nonlocal count
        count += 1
        return count >= 4000

    database.set_progress_handler(budget, 1000)
    try:
        value = build(database)
    finally:
        database.set_progress_handler(None, 0)
    if build == scheduled:
        assert value["expected_slots"] == value["on_time_nonfresh"] == 1700
    else:
        assert value["lkg_served"]["unresolved"] == 1700


def test_recovery_uses_physical_evidence_within_time_boundaries(database):
    def put(s, suffix, outcome, t, *, key="", reason=""):
        database.execute(
            "INSERT INTO source_attempts VALUES(?,?,?,?,?,?,?)",
            (suffix, s, key, outcome, reason, t, t),
        )

    # Pending skips supply physical evidence even when a non-skipped attempt
    # won that window. Fresh takes priority, and equal timestamps do not count.
    for source in "abcd":
        put(source, source, "lkg_served", START)
    put("a", "e", "skipped", START + 2, key="w", reason="upstream_not_published")
    put("a", "f", "failed", START + 1, key="w")
    put("b", "g", "fresh_published", END)
    put("b", "h", "skipped", START + 10, reason="upstream_not_published")
    put("c", "i", "fresh_published", START)
    put("c", "j", "fresh_published", END + 0.1)
    put("d", "k", "skipped", START + 2)
    put("d", "l", "fresh_published", START - 0.1)
    result = recovery(database)["lkg_served"]
    assert result["events"] == 4
    assert result["unresolved"] == 2
    assert result["recovered_to_fresh"] == 1
    assert result["reclassified_upstream_pending"] == 1


def test_repeated_outcomes_are_exclusive_and_windows_are_per_source(database):
    slots(database, 3)
    database.execute(
        "UPDATE schedule_source_windows SET eligible=0 WHERE source_id='s-1'"
    )
    database.execute(
        "UPDATE schedule_source_windows SET deadline_at=? WHERE source_id='s-2'",
        (END + 1,),
    )
    database.execute("""INSERT INTO schedule_source_windows
        SELECT occurrence_id,schedule_id,scheduled_for,deadline_at,'other',inventory_version,
        cohort_hash,eligible,exclusion_reason,recorded_at
        FROM schedule_source_windows WHERE source_id='s-0'""")
    for key, source, t in [
        ("retry", "s-0", START + 5),
        ("late", "s-0", START + 7),
        ("future", "other", END + 1),
    ]:
        database.execute(
            "INSERT INTO source_attempts VALUES(?,?,'slot-0','fresh_published','',?,?)",
            (key, source, t, t),
        )
    result = scheduled(database)
    assert result["expected_slots"] == 4
    for key in ["excluded_slots", "pending_slots", "on_time_fresh", "missing"]:
        assert result[key] == 1
    assert result["late"] == result["on_time_nonfresh"] == 0


def test_concurrent_cold_reads_compute_a_single_complete_report(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event, Lock

    from app.routers import system

    calls = 0
    lock = Lock()
    gate = Barrier(7)
    started = Event()
    release = Event()
    second = Event()

    def build():
        nonlocal calls
        with lock:
            calls += 1
            if calls > 1:
                second.set()
        started.set()
        assert release.wait(5)
        return {"ok": True}

    def read():
        gate.wait(5)
        return system._cached_reliability_report()

    system._reset_reliability_report_cache_for_tests()
    monkeypatch.setattr(system, "_build_reliability_report_payload", build)
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs = [pool.submit(read) for _ in range(6)]
            gate.wait(5)
            assert started.wait(5)
            second.wait(0.1)
            release.set()
            assert all(job.result(timeout=5) == {"ok": True} for job in jobs)
        assert calls == 1
    finally:
        release.set()
        system._reset_reliability_report_cache_for_tests()


def test_refresh_launch_error_is_retried_and_expired_report_is_not_served(monkeypatch):
    import threading
    import time
    from unittest.mock import Mock

    from app.routers import system

    clock = [100.0]
    build = Mock(side_effect=[{"revision": 1}, {"revision": 2}])
    system._reset_reliability_report_cache_for_tests()
    monkeypatch.setattr(system, "_build_reliability_report_payload", build)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    worker = Mock()
    worker.return_value.start.side_effect = RuntimeError("threads unavailable")
    monkeypatch.setattr(threading, "Thread", worker)
    try:
        assert system._cached_reliability_report() == {"revision": 1}
        clock[0] += 16
        assert system._cached_reliability_report() == {"revision": 1}
        assert system._cached_reliability_report() == {"revision": 1}
        assert worker.return_value.start.call_count == 2
        clock[0] += 601
        assert system._cached_reliability_report() == {"revision": 2}
    finally:
        system._reset_reliability_report_cache_for_tests()


def test_busy_store_does_not_expose_driver_messages_or_stale_operational_status(
    monkeypatch,
):
    from unittest.mock import Mock

    from fastapi import HTTPException, Response

    from app.routers import system

    system._reset_reliability_report_cache_for_tests()
    build = Mock(side_effect=sqlite3.OperationalError("private storage path"))
    monkeypatch.setattr(system, "_build_reliability_report_payload", build)
    try:
        with pytest.raises(HTTPException) as result:
            system.parsing_reliability(Response())
        assert result.value.status_code == 503
        assert result.value.headers["Cache-Control"] == "no-store"
        assert int(result.value.headers["Retry-After"]) > 0
        assert "private" not in str(result.value.detail)
    finally:
        system._reset_reliability_report_cache_for_tests()
