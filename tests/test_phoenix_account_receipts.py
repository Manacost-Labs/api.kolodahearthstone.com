"""Run receipts on both readers. All checks use isolated data and suppress network access."""
from __future__ import annotations

import asyncio
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app import hsreplay_card_choices_store as choice
from app import hsreplay_mulligan as m
from app import hsreplay_mulligan_store as mull
from app.db import get_db_connection, init_db
from app.graphql_api.repository import PostgresGraphQLRepository
from app.source_state import SourceState

AT = datetime(2026, 9, 10, 8, tzinfo=UTC)
OBSERVED = {
    "state": "denied", "checked_at": AT.isoformat(), "failure_reason_code": "access_blocked",
    "http_status": 403, "detail": "HSReplay refused access",
}
DETAIL = {"premium": OBSERVED, "public_observations": {"888": {"snapshot_id": 321}}}


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    init_db()
    with closing(get_db_connection()) as conn:
        yield conn


def seed(conn, store, payload):
    key = store.start_run(conn, started_at=AT.isoformat())
    with conn:
        conn.execute(
            f"UPDATE {store.RUNS} SET state=?,finished_at=?,detail_json=?,premium_state=? WHERE id=?",
            (SourceState.PARTIAL, AT.isoformat(), payload, "ok", key),
        )
    return key


@pytest.mark.parametrize("store", [mull, choice])
def test_interrupted_ledger_entry_keeps_the_last_account_observation_and_supplements(local, store):
    first = seed(local, store, json.dumps(DETAIL))
    abandoned = store.start_run(local, started_at=(AT+timedelta(hours=1)).isoformat())
    store.start_run(local, started_at=(AT+timedelta(hours=9)).isoformat())
    saved = store.latest_finished_run(local)
    assert saved["id"] == first and saved["detail"] == DETAIL
    assert m.premium_session_from_run(saved) == OBSERVED
    rows = local.execute(f"SELECT id,state FROM {store.RUNS} ORDER BY id").fetchall()
    assert len(rows) == 3 and rows[1]["id"] == abandoned and rows[1]["state"] == SourceState.TIMED_OUT
    if store is mull:
        assert m.coverage_report(runs=1)["premium_session"] == OBSERVED
        assert m.coverage_report(runs=3)["premium_session"] == OBSERVED
        assert len(m.coverage_report(runs=1)["runs"]) == 1
        assert m.coverage_report(runs=3)["runs"][1]["state"] == SourceState.TIMED_OUT


def test_a_running_row_is_not_the_previous_check_in_short_coverage(local):
    seed(local, mull, json.dumps(DETAIL))
    mull.start_run(local, started_at=(AT+timedelta(hours=1)).isoformat())
    assert m.coverage_report(runs=1)["premium_session"] == OBSERVED


@pytest.mark.parametrize("store", [mull, choice])
@pytest.mark.parametrize("raw", ["{unfinished", "[1,2]", '"a string"', "null", '{"missing": NaN}',
                                 '{"infinite":1e1000}', '{"premium":"broken"}',
                                 '{"public_observations":[]}', '{"private":"\\udc00"}'])
def test_invalid_receipt_cannot_confirm_access_or_crash_other_reads(local, raw, store):
    seed(local, store, raw)
    saved = store.latest_finished_run(local)
    assert saved["detail"]["invalid_run_detail"] is True
    view = m.premium_session_from_run(saved)
    assert view["state"] == "unknown" and view["checked_at"] is None
    assert view["failure_reason_code"] == "contract"
    if store is mull:
        coverage = m.coverage_report(runs=1)
        assert coverage["premium_session"] == view
        json.dumps(coverage, ensure_ascii=False, allow_nan=False).encode()
    assert local.execute(f"SELECT detail_json FROM {store.RUNS}").fetchone()[0] == raw


def test_invalid_latest_mulligan_detail_stops_before_replacing_public_references(local, monkeypatch):
    from app.storage import load_dataset, save_dataset

    seed(local, mull, "{bad")
    original = {"fetched_at": AT.isoformat(), "state": SourceState.OK, "data": {"structured": {"items": [1]}}}
    save_dataset(m.SOURCE_ID, original)
    previous = load_dataset(m.SOURCE_ID)
    fake = AsyncMock(side_effect=AssertionError("no fetch with damaged receipts"))
    monkeypatch.setattr(m, "probe_premium", fake)
    result = asyncio.run(m.refresh_hsreplay_mulligan(now=AT+timedelta(hours=9), call_json=fake))
    assert not result["ok"] and not result["published"] and result["requests"] == 0
    assert result["failure_reason_code"] == "contract" and result["serving_cached_dataset"]
    assert load_dataset(m.SOURCE_ID) == previous
    assert local.execute(f"SELECT COUNT(*) FROM {mull.RUNS}").fetchone()[0] == 1
    fake.assert_not_awaited()


@pytest.mark.parametrize("raw", [json.dumps(DETAIL), DETAIL, "{bad", '["string"]', {"premium": ["bad"]}])
@pytest.mark.parametrize("is_card", [True, False])
def test_postgres_reader_uses_the_same_detail_contract_and_excludes_interruptions(raw, is_card):
    repo = PostgresGraphQLRepository()
    captured = []

    async def one(sql, args):
        captured.append((sql,args))
        if "_runs" in sql:
            return {"finished_at": AT.isoformat(), "premium_state": "ok", "detail_json": raw}
        return None

    repo._fetch_one = one
    repo._fetch_all = AsyncMock(return_value=[])
    if is_card:
        read = asyncio.run(repo.hsreplay_card_choices(card_id="fixture", format_name="standard", rank="legend"))
    else:
        read = asyncio.run(repo.hsreplay_mulligan(
            deck_id="fixture", format_name="standard", rank="legend", initiative="all",
            period="last_30_days", opponent_class="any",
        ))
    sql, args = captured[0]
    assert "finished_at IS NOT NULL" in sql and "state <>" in sql
    assert SourceState.TIMED_OUT in args.values()
    view = read["premium_session"]
    if raw == DETAIL or raw == json.dumps(DETAIL):
        assert view == OBSERVED
    else:
        assert view["state"] == "unknown" and view["failure_reason_code"] == "contract"
        assert view["checked_at"] is None
