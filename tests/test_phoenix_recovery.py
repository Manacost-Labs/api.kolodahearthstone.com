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


@pytest.mark.parametrize("keys", [GURU, ("hsreplay_cards_legend_1d",)])
@pytest.mark.parametrize(
    "order", [("transport", "access_blocked"), ("access_blocked", "transport")]
)
def test_planner_pauses_shared_denied_cohort_for_either_event_order(
    tmp_path, monkeypatch, keys, order
):
    from app.convergence_planner import plan_once
    from app.reliability_telemetry import record_terminal_results

    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "unused.sock"))
    path = tmp_path / "recover.sqlite3"
    for i, reason in enumerate(order):
        record_terminal_results(
            f"occurrence-{i}",
            [
                {
                    "source_id": keys[i % len(keys)],
                    "state": "fetch_error",
                    "failure_reason_code": reason,
                }
            ],
            path=path,
            finished_at=START + timedelta(seconds=i),
            refresh_window_id="same-schedule",
        )
    plan_once(path=path, now=NOW, mode="shadow")
    plan_once(path=path, now=NOW + timedelta(minutes=1), mode="shadow")
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT action,state,paid_fetch_allowed,next_attempt_at,last_reason_code FROM convergence_chains"
        ).fetchall() == [("pause_provider", "paused", 0, None, "access_blocked")]
        assert db.execute(
            "SELECT COUNT(*) FROM convergence_chain_sources"
        ).fetchone() == (min(2, len(keys)),)
    assert not ConvergenceStore(path).has_due(now=NOW + timedelta(hours=1))


@pytest.mark.parametrize("keys", [GURU, ("hsreplay_cards_legend_1d",)])
def test_existing_retry_denied_before_the_new_policy_never_calls_an_executor(
    tmp_path, monkeypatch, keys
):
    from unittest.mock import AsyncMock

    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "unused.sock"))
    path = tmp_path / "recover.sqlite3"
    earlier = chain(path, reasons="access_blocked", keys=keys)
    assert earlier.paid_fetch_allowed
    execute = AsyncMock(side_effect=RuntimeError("should not run"))
    summary = run(path, execute)
    execute.assert_not_awaited()
    assert summary.claimed and summary.outcome == "skipped"
    assert summary.reason_code == "access_blocked"
    target = ConvergenceStore(path).get_chain(earlier.chain_id)
    assert target.state == "paused" and target.action == "pause_provider"
    assert not target.paid_fetch_allowed and not target.next_attempt_at
    assert target.paid_requests_total == target.paid_cost_microusd_total == 0
    assert not run(path, execute, NOW + timedelta(hours=1)).claimed
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT parser_run_id, outcome,reason_code,paid_requests,paid_cost_microusd FROM convergence_attempts"
        ).fetchall() == [(None, "skipped", "access_blocked", 0, 0)]


@pytest.mark.parametrize(
    "other", ["failed", "timed_out", "skipped", "provisional", "lkg_served"]
)
def test_worker_stops_mixed_denied_group_before_any_future_retry(
    tmp_path, monkeypatch, other
):
    from unittest.mock import AsyncMock

    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "unused.sock"))
    path = tmp_path / "recover.sqlite3"
    initial = chain(path)
    execute = AsyncMock(
        return_value=worker.RecoveryExecution(
            parser_run_id="a" * 32,
            results=(
                {
                    "sourceId": GURU[0],
                    "outcome": other,
                    "reasonCode": "transport",
                    "upstreamPending": other == "skipped",
                },
                {
                    "sourceId": GURU[1],
                    "outcome": "lkg_served",
                    "reasonCode": "access_blocked",
                },
                {"sourceId": GURU[2], "outcome": "fresh_published"},
            ),
        )
    )
    result = run(path, execute)
    assert result.final_state == "paused" and result.reason_code == "access_blocked"
    assert not ConvergenceStore(path).get_chain(initial.chain_id).paid_fetch_allowed
    assert not run(path, execute, NOW + timedelta(minutes=80)).claimed
    execute.assert_awaited_once()


@pytest.mark.parametrize(
    ("keys", "socket", "reason"),
    [
        (GURU, False, "access_blocked"),
        (GURU, True, "rate_limited"),
        (("metastats_decks",), True, "access_blocked"),
        (GURU, True, "transport"),
    ],
)
def test_unaffected_recovery_remains_bounded(
    tmp_path, monkeypatch, keys, socket, reason
):
    from unittest.mock import AsyncMock

    monkeypatch.setenv(
        "HS_PHOENIX_SOCKET", str(tmp_path / "unused.sock") if socket else ""
    )
    path = tmp_path / "recover.sqlite3"
    initial = chain(path, reasons=reason, keys=keys)
    execute = AsyncMock(return_value=deliver(reason, keys))
    result = run(path, execute)
    execute.assert_awaited_once()
    assert result.final_state == "waiting"
    assert ConvergenceStore(path).get_chain(
        initial.chain_id
    ).next_attempt_at == NOW + timedelta(minutes=20)


def test_new_scheduled_publications_close_the_paused_chain_only_after_all_siblings(
    tmp_path, monkeypatch
):
    from app.convergence_planner import plan_once
    from app.reliability_telemetry import record_terminal_results

    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "unused.sock"))
    path = tmp_path / "recover.sqlite3"
    record_terminal_results(
        "blocked",
        [
            {
                "source_id": k,
                "state": "fetch_error",
                "failure_reason_code": "access_blocked",
            }
            for k in GURU
        ],
        path=path,
        finished_at=START,
        refresh_window_id="same-schedule",
    )
    plan_once(path=path, now=NOW, mode="shadow")
    for i, source in enumerate(GURU):
        record_terminal_results(
            f"scheduled-{i}",
            [{"source_id": source, "state": "ok"}],
            path=path,
            finished_at=NOW + timedelta(seconds=i + 1),
            refresh_window_id="new-schedule",
        )
        plan_once(path=path, now=NOW + timedelta(seconds=i + 1), mode="shadow")
        with sqlite3.connect(path) as db:
            assert db.execute(
                "SELECT state,next_attempt_at,paid_fetch_allowed FROM convergence_chains"
            ).fetchall() == [("paused" if i < 2 else "fresh", None, 0)]
            assert db.execute(
                "SELECT COUNT(*) FROM convergence_attempts"
            ).fetchone() == (0,)


def test_late_denial_cannot_change_existing_worker_lease(tmp_path, monkeypatch):
    from app.convergence_planner import plan_once
    from app.reliability_telemetry import record_terminal_results

    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "unused.sock"))
    path = tmp_path / "recover.sqlite3"
    original = chain(path)
    store = ConvergenceStore(path)
    claimed = store.claim_due(owner="worker", now=NOW)
    assert claimed and claimed.chain.chain_id == original.chain_id
    record_terminal_results(
        "primary-late",
        [
            {
                "source_id": GURU[0],
                "state": "fetch_error",
                "failure_reason_code": "access_blocked",
            }
        ],
        path=path,
        finished_at=NOW + timedelta(seconds=1),
        refresh_window_id=original.origin_occurrence_id,
    )
    plan_once(path=path, now=NOW + timedelta(seconds=2), mode="shadow")
    assert store.get_chain(original.chain_id) == claimed.chain
