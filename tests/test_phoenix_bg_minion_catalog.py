"""An unavailable service must not replace the published minion catalog."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app import cli, hsreplay_bg_minions_db as db
from app.phoenix_transport import PhoenixError
from app.reliability_telemetry import classify_failure_reason, classify_terminal_status


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("app.parser_control.is_source_scheduled_enabled", lambda _: True)
    monkeypatch.setattr(db, "_ru_names_by_dbf", dict)
    db.init_db()
    return tmp_path / "datasets" / "hsreplay_bg_minions_db_latest.json"


def rows(n=160):
    return [
        {"minion_dbf_id": 110000+i, "name": f"Unit {i}", "games_with_minion": 100+i,
         "combat_winrate_value": 50.25, "popularity_value": 0.1, "tavern_tier": 2}
        for i in range(n)
    ]


def refresh(minions=None, *, failure=None, scheduled=True, filters=None):
    feed = AsyncMock(side_effect=failure, return_value={
        "filters": filters or {}, "minions": minions if minions is not None else rows(),
        "source": {"backend": "offline"},
    })
    with patch.object(db, "fetch_battlegrounds_minions", feed), patch(
        "app.reliability_telemetry.record_terminal_results"
    ) as record:
        code = cli.main(["refresh-bg-minions-db"] + (["--scheduled"] if scheduled else []))
    feed.assert_awaited_once()
    if not scheduled:
        record.assert_not_called()
        return code, {}
    record.assert_called_once()
    return code, record.call_args.args[1][0]


def change(query):
    conn = db.get_db_connection()
    try:
        # Simulate corruption in a legacy database predating FK enforcement.
        if query.startswith("DELETE FROM bg_minions "):
            conn.execute("PRAGMA foreign_keys=OFF")
        with conn:
            conn.execute(query)
    finally:
        conn.close()


@pytest.mark.parametrize("reason,http,expected,stop", [
    ("account_challenge_pause", 0, "access_blocked", "phoenix_account_challenge_pause"),
    ("challenge_confirmed", 403, "access_blocked", "phoenix_challenge_confirmed"),
    ("access_denied", 403, "access_blocked", "phoenix_access_denied"),
    ("rate_limited", 429, "rate_limited", "phoenix_rate_limited"),
    ("account_service_pause", 0, "upstream_5xx", "phoenix_account_service_pause"),
])
def test_scheduled_refusal_retains_real_catalog(catalog, reason, http, expected, stop):
    rc, ok = refresh()
    assert rc == 0 and classify_terminal_status(ok) == "fresh_published"
    original = catalog.read_bytes()
    published = json.loads(original)
    fetched_at = published["minions"][0]["fetched_at"]
    rc, result = refresh(failure=PhoenixError(reason, http))
    assert rc == 10 and result["published"] is result["ok"] is False
    assert result["rows_total"] == 160 and result["fetched_at"] == fetched_at
    assert result["stop_reason"] == stop and result["failure_reason_code"] == expected
    assert result.get("http_status") == (http or None)
    assert classify_terminal_status(result) == "lkg_served"
    assert classify_failure_reason(result) == expected
    assert catalog.read_bytes() == original
    assert db.latest_run()["state"] == "failed"
    assert db.latest_run()["error"] == stop
    assert db.latest_run()["minions_ok"] == 0
    assert db.list_minion_snapshots(limit=1)["minions"][0]["fetched_at"] == fetched_at
    rc, _ = refresh(failure=PhoenixError(reason, http), scheduled=False)
    assert rc == 1 and catalog.read_bytes() == original
    rc, recovered = refresh(rows(170))
    assert rc == 0 and recovered["published"] and json.loads(catalog.read_text())["total"] == 170


@pytest.mark.parametrize("corrupt", [
    None,
    "DELETE FROM bg_minion_snapshots WHERE dbf_id = 110001",
    "DELETE FROM bg_minions WHERE dbf_id = 110001",
    "UPDATE bg_minion_refresh_runs SET minions_total = 17",
    "UPDATE bg_minion_refresh_runs SET minions_ok = 157",
    "UPDATE bg_minion_refresh_runs SET completed_at = NULL",
    "UPDATE bg_minion_refresh_runs SET mmr_percentile = 'OTHER'",
    "UPDATE bg_minion_snapshots SET fetched_at = 'bogus'",
    "UPDATE bg_minion_snapshots SET fetched_at = '2050-01-01T04:05:06+00:00'",
    "UPDATE bg_minion_snapshots SET fetched_at = '2024-01-01T04:05:06+00:00' WHERE dbf_id=110001",
    "UPDATE bg_minion_snapshots SET time_range = 'OTHER'",
    "UPDATE bg_minion_snapshots SET combat_winrate = NULL",
])
def test_never_claim_invalid_or_missing_data_as_available(catalog, corrupt):
    if corrupt:
        assert refresh()[0] == 0
        change(corrupt)
    original = catalog.read_bytes() if catalog.exists() else None
    rc, result = refresh(failure=PhoenixError("account_challenge_pause"))
    assert rc == 1 and not result.get("serving_cached_dataset")
    assert result.get("fetched_at") is None and not result.get("published")
    assert classify_terminal_status(result) == "failed"
    assert result["failure_reason_code"] == "access_blocked"
    assert (catalog.read_bytes() if catalog.exists() else None) == original


def test_unexpected_error_is_not_treated_as_a_temporary_refusal(catalog):
    assert refresh()[0] == 0
    with pytest.raises(RuntimeError, match="internal bug"):
        refresh(failure=RuntimeError("internal bug"))


def test_service_accepts_degraded_only():
    unit = Path(__file__).resolve().parents[1] / "systemd/hs-data-api-docker-refresh-bg-minions-db.service"
    lines = [line for line in unit.read_text().splitlines() if line.startswith("SuccessExitStatus=")]
    assert lines == ["SuccessExitStatus=10"]


@pytest.mark.parametrize("defect", ["short", "missing", "duplicate", "filters", "unparseable", "placeholder"])
def test_rejected_candidate_does_not_change_live_names_export_or_history(catalog, defect):
    assert refresh()[0] == 0
    original = catalog.read_bytes()
    candidate = rows()
    candidate[0]["name"] = "Unpublished"
    filters = {}
    if defect == "short":
        candidate = candidate[:12]
    if defect == "missing":
        del candidate[-1]["minion_dbf_id"]
    if defect == "duplicate":
        candidate[-1]["minion_dbf_id"] = candidate[1]["minion_dbf_id"]
    if defect == "filters":
        filters = {"time_range": "WRONG_TARGET"}
    if defect in {"unparseable", "placeholder"}:
        for unit in candidate:
            unit["popularity_value"] = None
            unit["popularity"] = "N/A" if defect == "unparseable" else "no data (0 games)"
    rc, status = refresh(candidate, filters=filters)
    assert rc == 1 and not status.get("published") and status["quality_errors"]
    assert db.latest_run()["state"] != "ok" and db.latest_run()["minions_ok"] == 0
    assert catalog.read_bytes() == original
    assert db.get_minion_detail(110000)["name"] == "Unit 0"
    assert len(db.get_minion_history(110000)["history"]) == 1


def test_history_limits_the_latest_successes_and_hides_non_public_runs(catalog):
    for i, impact in enumerate((5, 6, 7, 8, 9)):
        candidate = rows()
        candidate[0]["impact"] = impact
        assert refresh(candidate)[0] == 0
        if i >= 3:
            change(f"UPDATE bg_minion_refresh_runs SET state='partial' WHERE id={i+1}")
    data = db.get_minion_history(110000, limit=2)
    assert [r["impact"] for r in data["history"]] == [6, 7]
    assert [r["y"] for r in data["chart_series"]["impact"]] == [6, 7]


def test_catalog_export_contains_all_cards_and_preserves_zero_values(catalog):
    candidate = rows(501)
    candidate[0].update(
        combat_winrate_value=0, combat_winrate="9.8%", popularity_value=0.0,
        combat_rounds=[{"combat_round": 1, "combat_winrate_value": 0.0}],
    )
    rc, result = refresh(candidate)
    assert rc == 0
    exported = json.loads(catalog.read_text())
    assert len(exported["minions"]) == exported["total"] == 501
    detail = db.get_minion_detail(110000)
    assert detail["combat_winrate"] == detail["popularity"] == 0.0
    assert detail["rounds"][0]["combat_winrate"] == 0.0
    assert result["rows_total"] == 501 and result["fetched_at"] == detail["fetched_at"]


def test_failure_marking_the_run_ok_rolls_back_changed_metadata_and_rows(catalog):
    assert refresh()[0] == 0
    change("""CREATE TRIGGER reject_completion BEFORE UPDATE OF state ON bg_minion_refresh_runs
               WHEN NEW.state='ok' BEGIN SELECT RAISE(ABORT,'no commit'); END""")
    candidate = rows(175)
    candidate[0]["name"] = "Never committed"
    with pytest.raises(sqlite3.IntegrityError, match="no commit"):
        refresh(candidate)
    assert db.get_minion_detail(110000)["name"] == "Unit 0"
    with closing(db.get_db_connection()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM bg_minion_snapshots").fetchone()[0] == 160
    assert db.latest_run()["state"] == "failed" and db.latest_run()["minions_ok"] == 0


def test_concurrent_refresh_skips_without_fetch_or_export(catalog):
    from app.resource_locks import ResourceLockSet
    with ResourceLockSet([db.SOURCE]), patch.object(db, "fetch_battlegrounds_minions") as feed:
        rc = cli.main(["refresh-bg-minions-db", "--scheduled"])
        feed.assert_not_called()
    assert rc == 10 and not catalog.exists() and db.latest_run() is None
    assert refresh()[0] == 0


def test_admin_refusal_cannot_reexport_previous_results_with_a_new_date(catalog):
    from app.main import refresh_bg_minions_db

    assert refresh()[0] == 0
    original = catalog.read_bytes()
    with patch.object(db, "fetch_battlegrounds_minions", side_effect=PhoenixError("account_challenge_pause")):
        result = asyncio.run(refresh_bg_minions_db())
    assert result.get("serving_cached_dataset") and not result.get("export_path")
    assert catalog.read_bytes() == original
