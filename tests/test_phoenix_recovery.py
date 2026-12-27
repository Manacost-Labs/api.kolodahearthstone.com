from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app import convergence_worker as worker
from app.convergence_policy import SOURCE_TO_RECOVERY_COHORT, decide_recovery
from app.convergence_store import ConvergenceStore

START = datetime(2026, 12, 27, 6, 14, tzinfo=UTC)
NOW = START + timedelta(minutes=5)
GURU = (
    "hsguru_matchups_legend",
    "hsguru_matchups_diamond_4to1",
    "hsguru_matchups_wild_legend",
)


def chain(path, reasons="transport", keys=GURU):
    return ConvergenceStore(path).create_or_get_chain(
        cohort_id=SOURCE_TO_RECOVERY_COHORT[keys[0]],
        source_ids=keys,
        origin_occurrence_id="daily:20261227",
        decision=decide_recovery(outcome="lkg_served", reason_code="transport"),
        outcome="lkg_served",
        reason_code=reasons,
        observed_at=START,
        deadline_at=START + timedelta(hours=4),
    )


def deliver(reason, keys=GURU):
    return worker.RecoveryExecution(
        parser_run_id="a" * 32,
        results=tuple(
            {"sourceId": key, "outcome": "lkg_served", "reasonCode": reason}
            for key in keys
        ),
    )


def run(path, execute, now=NOW):
    return asyncio.run(
        worker.run_once(
            store=ConvergenceStore(path),
            executor=execute,
            now=now,
            owner="worker",
            mode="active",
            lease_seconds=1500,
        )
    )


@pytest.mark.parametrize("duration", [491, -7, 0])
@pytest.mark.parametrize("offline", [True, False])
def test_production_worker_accounts_for_elapsed_time(
    tmp_path, monkeypatch, duration, offline
):
    path = tmp_path / "recover.sqlite3"
    initial = chain(path)
    ticks = [NOW]

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            assert tz == UTC
            return ticks[0]

    monkeypatch.setattr(worker, "datetime", Clock)

    async def execute(claim):
        assert claim.chain.chain_id == initial.chain_id
        ticks[0] += timedelta(seconds=duration)
        if offline:
            raise OSError()
        return deliver("transport")

    result = run(path, execute, now=None)
    end = max(ticks[0], NOW)
    assert result.claimed
    with sqlite3.connect(path) as c:
        begin, finish = c.execute(
            "SELECT started_at,finished_at FROM convergence_attempts"
        ).fetchone()
        assert begin == NOW.timestamp()
        assert finish == end.timestamp()
    assert ConvergenceStore(path).get_chain(
        initial.chain_id
    ).next_attempt_at == end + timedelta(minutes=1 if offline else 20)


def test_late_result_cannot_publish_after_lease_expires(tmp_path, monkeypatch):
    path = tmp_path / "recover.sqlite3"
    initial = chain(path)
    ticks = [NOW]

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return ticks[0]

    monkeypatch.setattr(worker, "datetime", Clock)

    async def execute(_claim):
        ticks[0] += timedelta(minutes=25)
        return worker.RecoveryExecution(
            parser_run_id="b" * 32,
            results=tuple(
                {"sourceId": key, "outcome": "fresh_published"} for key in GURU
            ),
        )

    result = run(path, execute, now=None)
    assert result.claimed and result.outcome == "timed_out"
    assert result.final_state == "lease_expired"
    assert ConvergenceStore(path).get_chain(initial.chain_id).state != "fresh"
    with sqlite3.connect(path) as c:
        assert (
            c.execute("SELECT finished_at FROM convergence_attempts").fetchone()[0]
            is None
        )
