from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_archetypes_db as reports
from app import storage
from app.db import get_db_connection, init_db
from app.resource_locks import ResourceLockSet

STAMP = "2026-12-24T02:20:00Z"


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    init_db()
    with closing(get_db_connection()) as db:
        yield db


def seed(db, state="running", count=2, *, total=3, game="RANKED_STANDARD", rank="LEGEND", source=reports.SOURCE):
    with db:
        key = db.execute(
            """insert into archetype_refresh_runs (
                   source,game_type,rank_range,region,summary_time_range,deck_time_range,
                   started_at,completed_at,state,archetypes_total,archetypes_ok)
               values (?,?,?,'EU','LAST_7_DAYS','LAST_30_DAYS',?,?,?,?,?)""",
            (source, game, rank, STAMP, None if state == "running" else STAMP, state, total,
             count if state == "ok" else 0),
        ).lastrowid
        for n in range(1, count + 1):
            db.execute(
                "insert or ignore into hsreplay_archetypes(archetype_id,name,first_seen_at,updated_at) values(?,?,?,?)",
                (n, f"Example {n}", STAMP, STAMP),
            )
            snap = db.execute(
                """insert into archetype_snapshots (
                       run_id,archetype_id,source,game_type,rank_range,region,summary_time_range,
                       deck_time_range,mulligan_time_range,fetched_at)
                   values(?,?,?,?,?,'EU','LAST_7_DAYS','LAST_30_DAYS','LAST_30_DAYS',?)""",
                (key, n, source, game, rank, STAMP),
            ).lastrowid
            db.execute("insert into archetype_decks (snapshot_id,deck_id) values (?,?)", (snap, f"Id{n}"))
    return key


def test_repair_is_safe_while_a_writer_is_alive_and_after_a_hard_stop(database, monkeypatch, tmp_path):
    old = seed(database, "ok", 3)
    latest = seed(database)
    indexed = (tmp_path / "datasets" / "hsreplay_archetypes.json")
    indexed.parent.mkdir(exist_ok=True)
    indexed.write_bytes(b"untouched")
    monkeypatch.setattr(reports, "_save_source_status", Mock(side_effect=AssertionError))
    with ResourceLockSet(["derived:hsreplay-index", reports.SOURCE]):
        assert reports.reconcile_interrupted_refreshes() == 0
        assert reports.latest_run()["state"] == "running"
    assert reports.reconcile_interrupted_refreshes() == 1
    assert reports.reconcile_interrupted_refreshes() == 0
    run = reports.latest_run()
    assert run["id"] == latest and run["archetypes_ok"] == 2 and run["archetypes_total"] == 3
    assert run["state"] == "partial" and run["completed_at"] and run["error"] == reports._INTERRUPTED
    assert run["started_at"] == STAMP
    assert {row["run_id"] for row in reports.list_archetype_snapshots()["archetypes"]} == {old}
    assert database.execute("select count(*) from archetype_decks").fetchone()[0] == 5
    assert indexed.read_bytes() == b"untouched"
    with pytest.raises(ValueError):
        reports.export_latest_archetypes_json()
    assert indexed.read_bytes() == b"untouched"


def test_repair_only_considers_incomplete_runs_by_source_and_never_promotes(database):
    other = seed(database, source="unrelated")
    empty = seed(database, count=0)
    full = seed(database, count=3)
    finished = seed(database, "failed")
    assert reports.reconcile_interrupted_refreshes() == 2
    assert [tuple(r) for r in database.execute(
        "select id,state,archetypes_ok from archetype_refresh_runs order by id"
    )] == [(other, "running", 0), (empty, "failed", 0), (full, "partial", 3), (finished, "failed", 0)]
    assert reports.list_archetype_snapshots()["total"] == 0


def test_repair_does_not_create_new_db_or_assume_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    assert reports.reconcile_interrupted_refreshes() == 0
    dbpath = tmp_path / "hs_parses.db"
    assert not dbpath.exists()
    sqlite3.connect(dbpath).close()
    assert reports.reconcile_interrupted_refreshes() == 0


def test_start_next_run_reconciles_old_and_inserts_only_the_new_running_row(database):
    old = seed(database)
    with ResourceLockSet([reports.SOURCE]):
        new = reports._begin_run(game_type="RANKED_WILD", rank_range="DIAMOND", region="EU",
                                 summary_time_range="LAST_7_DAYS", deck_time_range="LAST_30_DAYS",
                                 archetypes_total=10)
    latest = reports.latest_run(rank_range="LEGEND", game_type="RANKED_STANDARD")
    assert latest["id"] == old and latest["state"] == "partial"
    assert reports.latest_run(rank_range="LEGEND", game_type="RANKED_WILD") is None
    assert reports.latest_run()["id"] == new and reports.latest_run()["state"] == "running"


def test_cancelled_refresh_rethrows_and_records_the_interruption(database, monkeypatch):
    monkeypatch.setattr(reports, "_archetypes_from_index", lambda: [{"archetype_id": 1}])
    monkeypatch.setattr(reports, "_card_indexes", lambda: ({}, {}))
    monkeypatch.setattr(reports, "_fetch_common_payloads", AsyncMock(side_effect=asyncio.CancelledError))
    monkeypatch.setattr(reports, "_archetype_name_map", AsyncMock(return_value={}))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(reports.refresh_hsreplay_archetype_database())
    latest = reports.latest_run()
    assert latest["state"] == "failed" and latest["error"] == reports._INTERRUPTED
    assert not reports.reconcile_interrupted_refreshes()


@pytest.mark.parametrize("count,total", [(0, 0), (1, 2), (2, 1)])
def test_bad_row_counts_cannot_publish(database, count, total, monkeypatch):
    seed(database, "ok", count, total=total)
    mock = Mock()
    monkeypatch.setattr(storage, "save_dataset", mock)
    with pytest.raises(ValueError):
        reports.export_latest_archetypes_json()
    mock.assert_not_called()


def test_export_refuses_wrong_run_and_underfilled_page(database, monkeypatch):
    ok = seed(database, "ok", 3)
    real = reports.list_archetype_snapshots()
    mock = Mock()
    monkeypatch.setattr(storage, "save_dataset", mock)
    monkeypatch.setattr(reports, "list_archetype_snapshots", lambda **kw: real)
    real["archetypes"][1]["run_id"] = ok - 1
    with pytest.raises(ValueError):
        reports.export_latest_archetypes_json()
    real["archetypes"].pop()
    with pytest.raises(ValueError):
        reports.export_latest_archetypes_json()
    mock.assert_not_called()


def test_export_matches_rank_and_game_even_when_the_legacy_page_limit_was_exceeded(database, monkeypatch):
    seed(database, "ok", 3)
    ok = seed(database, "ok", 501, total=501, game="RANKED_WILD", rank="BRONZE_THROUGH_GOLD")
    mock = Mock()
    monkeypatch.setattr(storage, "save_dataset", mock)
    reports.export_latest_archetypes_json()
    page = mock.call_args.args[1]["data"]["structured"]
    assert page["total"] == len(page["archetypes"]) == 501
    assert {r["run_id"] for r in page["archetypes"]} == {ok}


def test_startup_repair_failure_cannot_prevent_control_worker_start(monkeypatch):
    from app import main, parser_control

    worker = Mock()
    monkeypatch.setattr(parser_control, "parser_run_worker", lambda: worker)
    monkeypatch.setattr(reports, "reconcile_interrupted_refreshes", Mock(side_effect=sqlite3.OperationalError))
    main.start_parser_control_worker()
    worker.start.assert_called_once_with()
