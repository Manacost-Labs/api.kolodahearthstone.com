from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app import phoenix_transport as phoenix
from app import recovery_condition as recovery

SOURCE = "hsguru_streamer_decks_legend_1000"
NOW = datetime(2026, 12, 27, 7, 30, tzinfo=UTC)


@pytest.fixture
def world(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "unused.sock"))
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(phoenix, "_pauses", {})
    monkeypatch.setattr(recovery, "_utc_now", lambda: NOW)
    exchange = Mock()
    monkeypatch.setattr(phoenix, "_exchange", exchange)
    status = tmp_path / "statuses" / f"{SOURCE}.json"
    status.parent.mkdir()
    status.write_text(
        json.dumps(
            {
                "source_id": SOURCE,
                "state": "ok",
                "serving_cached_dataset": True,
                "last_refresh_state": "fetch_error",
                "last_refresh_at": (NOW - timedelta(minutes=10)).isoformat(),
                "last_refresh_failure_reason_code": "access_blocked",
                "last_refresh_stop_reason": "phoenix_browser_access_pause",
            }
        )
    )

    def run():
        original = status.read_bytes()
        code = recovery.main(["--source", SOURCE, "--min-age-seconds", "300"])
        assert status.read_bytes() == original
        out = capsys.readouterr().out
        assert "private-diagnostic" not in out
        return code, json.loads(out)

    return exchange, run, status


def health(**overrides):
    return {
        "version": 1,
        "status": 200,
        "retry_after": {},
        "event_id": "private-diagnostic",
        **overrides,
    }


@pytest.mark.parametrize(
    "cause,reason",
    [
        ("challenge_confirmed", "phoenix_browser_access_pause"),
        ("access_denied", "phoenix_browser_access_pause"),
        ("unavailable", "phoenix_browser_service_pause"),
        ("private-diagnostic", "phoenix_paused"),
    ],
)
def test_first_recovery_condition_skips_the_worker_during_public_hold(
    world, cause, reason
):
    exchange, run, _ = world
    exchange.return_value = health(
        retry_after={"hsguru.com": 73}, pause_cause={"hsguru.com": cause}
    )
    code, data = run()
    assert code == 1 and not data["run"] and data["ok"]
    assert data["reason"] == reason and data["retry_after"] == 73
    assert "http_status" not in data and "url" not in data and "event_id" not in data
    exchange.assert_called_once_with({"health": True})


def test_hold_expiry_allows_fresh_decision_without_mutating_previous_attempt(
    world, monkeypatch
):
    exchange, run, _ = world
    clock = [100]
    monkeypatch.setattr(phoenix, "monotonic", lambda: clock[0])
    exchange.side_effect = [health(retry_after={"hsguru.com": 12}), health()]
    assert run()[0] == 1
    clock[0] += 9
    assert run()[1]["retry_after"] == 3
    clock[0] += 3
    code, data = run()
    assert code == 0 and data["run"] and data["reason"] == "latest_attempt_failed"
    assert exchange.call_count == 2


@pytest.mark.parametrize(
    "reply",
    [
        health(retry_after={"hsguru.com": False}),
        health(retry_after="private-diagnostic"),
        health(version=2),
        OSError("private-diagnostic"),
        None,
        ["private-diagnostic"],
    ],
)
def test_invalid_health_or_socket_defers_only_this_tick(world, reply):
    exchange, run, _ = world
    exchange.side_effect = [reply, health()]
    code, data = run()
    assert code == 1 and not data["run"] and data["ok"] is False
    assert data["reason"] == "phoenix_health_unavailable"
    assert "retry_after" not in data
    assert run()[0] == 0


def test_exhausted_daily_quota_stops_recovery_even_without_hold(world):
    exchange, run, _ = world
    exchange.return_value = health(limit=100, requests={"hsguru.com": 100})
    code, data = run()
    assert code == 1 and data["reason"] == "phoenix_daily_limit" and not data["run"]


def test_other_host_not_interchangeable(world):
    exchange, run, _ = world
    exchange.return_value = health(
        retry_after={"hsreplay.net": 111}, requests={"hsreplay.net": 100}, limit=100
    )
    code, data = run()
    assert code == 0 and data["run"] and data["reason"] == "latest_attempt_failed"
    exchange.assert_called_once_with({"health": True})


@pytest.mark.parametrize(
    "changes",
    [
        {"last_refresh_state": "ok", "serving_cached_dataset": False},
        {"last_refresh_at": NOW.isoformat()},
        {"last_refresh_at": "not-a-time"},
        {"last_refresh_empty_window_verified": True},
        {"last_refresh_at": "0001-01-01T00:00:00+05:00"},
        {"last_refresh_at": "9999-12-31T23:59:59-05:00"},
    ],
)
def test_ineligible_attempts_need_no_socket_check(world, changes):
    exchange, run, status = world
    status.write_text(json.dumps({**json.loads(status.read_text()), **changes}))
    assert run()[0] == 1
    exchange.assert_not_called()


def test_other_sources_status_is_not_a_valid_retry(world):
    exchange, run, status = world
    status.write_text(
        json.dumps({**json.loads(status.read_text()), "source_id": "unrelated"})
    )
    code, payload = run()
    assert code == 1 and not payload["run"] and not payload["ok"]
    assert payload["reason"] == "status_source_mismatch"
    exchange.assert_not_called()


def test_disabled_transport_has_no_new_dependency(world, monkeypatch):
    exchange, run, _ = world
    monkeypatch.delenv("HS_PHOENIX_SOCKET")
    assert run()[0] == 0
    exchange.assert_not_called()
