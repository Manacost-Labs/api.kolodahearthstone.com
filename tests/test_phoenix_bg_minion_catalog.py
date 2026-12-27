"""An unavailable service must not replace the published minion catalog."""
from __future__ import annotations

import json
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
