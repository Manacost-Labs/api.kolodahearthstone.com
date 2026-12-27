"""Serving previous data may degrade a job. It must not pass as a fresh publication."""

import json
from unittest.mock import AsyncMock, Mock

import pytest

from app import cli, hsguru_matchups, hsguru_mulligan, hsguru_streamers
from app import parser_control, phoenix_transport as phoenix, reliability_telemetry as metrics


T = "2026-12-24T11:35:10+00:00"


@pytest.mark.parametrize("module,command,count", [
    (hsguru_streamers, "refresh-hsguru-streamers", "decks"),
    (hsguru_matchups, "refresh-hsguru-matchups", "slices_with_data"),
    (hsguru_mulligan, "refresh-hsguru-mulligan", "targets_with_data"),
])
@pytest.mark.parametrize("scenario,code,outcome", [
    ("cached", 10, "lkg_served"), ("cold", 1, "failed"), ("manual", 1, "lkg_served"),
    ("fresh", 0, "fresh_published"), ("failure", 1, "failed"),
    ("paused", 10, "lkg_served"), ("empty", 1, "failed"),
])
def test_scheduled_cache_exit_matches_what_the_api_can_serve(
    tmp_path, monkeypatch, capsys, module, command, count, scenario, code, outcome
):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    monkeypatch.setattr(parser_control, "is_source_scheduled_enabled", lambda _: True)
    telemetry = Mock()
    monkeypatch.setattr(metrics, "record_terminal_results", telemetry)
    cached = scenario in {"cached", "manual", "paused"}
    success = scenario == "fresh"
    result = {
        "source_id": module.SOURCE_ID, "state": "ok" if success else "fetch_error",
        "ok": success, "published": success, "fetched_at": T if success or cached else None,
        "serving_cached_dataset": cached, count: 10 if success or cached else 0,
        "stop_reason": None if success or scenario == "failure" else (
            "phoenix_paused" if scenario == "paused" else "phoenix_challenge_confirmed"
        ),
    }
    fake = AsyncMock(return_value=result)
    monkeypatch.setattr(module, command.replace("-", "_"), fake)
    args = [command] + ([] if scenario == "manual" else ["--scheduled"])
    assert cli.main(args) == code
    printed = json.loads(capsys.readouterr().out)
    assert printed["published"] is success and printed["ok"] is success
    fake.assert_awaited_once()
    telemetry.assert_called_once()
    attempt = telemetry.call_args.args[1][0]
    assert metrics.classify_terminal_status(attempt) == outcome
    if scenario == "cached":
        assert metrics.classify_failure_reason(attempt) == "access_blocked"


@pytest.mark.parametrize("key,entity", [("hsguru_matchups", "slices"), ("hsguru_mulligan", "targets")])
def test_nothing_due_requires_actual_coverage_and_no_failures(key, entity):
    state = {
        "state": "ok", "ok": True, "published": False, "attempted": 0, "fetched_at": T,
        "serving_cached_dataset": True, entity: 100, entity+"_with_data": 100,
        entity+"_due": 0, "failed": 0, "stop_reason": None,
    }
    assert phoenix.pipeline_fields(key, state) == {"skipped": True, "reason": "nothing_due"}
    for change in ({"attempted": 1}, {"stop_reason": "phoenix_paused"}, {"failed": 1},
                   {entity+"_with_data": 99}, {entity+"_due": 1}, {"fetched_at": None}):
        assert not phoenix.nothing_due(key, {**state, **change})


def test_cache_claim_requires_data_valid_age_and_a_matching_manifest(monkeypatch):
    from app import hsguru_publication as pub

    key = "hsguru_mulligan"
    checked = "2026-12-27T00:50:00+00:00"
    structured = dict(type=key, targets_with_data=10, fetched_at=T)
    observed = dict(state="ok", fetched_at=T, data={"structured": structured})
    read = Mock(return_value=observed)
    monkeypatch.setattr(pub, "load_dataset", read)
    assert pub.cached_observation(key, rows=0, checked_at=checked) is None
    read.assert_not_called()
    assert pub.cached_observation(key, rows=8, checked_at=checked) == T
    assert pub.cached_observation(key, rows=8, checked_at="2026-12-23T00:00:00Z") is None
    for bad in (None, {}, [], dict(observed, fetched_at=None), dict(observed, state="error"),
                dict(observed, fetched_at="invalid"), dict(observed, data={}),
                dict(observed, data={"structured": dict(structured, type="hsguru_matchups")}),
                dict(observed, data={"structured": dict(structured, targets_with_data=True)}),
                dict(observed, data={"structured": dict(structured, targets_with_data=0)}),
                dict(observed, data={"structured": dict(structured, fetched_at=checked)})):
        read.return_value = bad
        assert pub.cached_observation(key, rows=8, checked_at=checked) is None
    read.side_effect = ValueError("invalid JSON file")
    assert pub.cached_observation(key, rows=8, checked_at=checked) is None


@pytest.mark.parametrize("module,unit", [(hsguru_matchups, "slices"), (hsguru_mulligan, "targets")])
def test_completed_ttl_check_skips_only_fully_covered_work(module, unit):
    result = {
        "ok": True, "state": "ok", "published": False, "attempted": 0, "failed": 0,
        "serving_cached_dataset": True, "fetched_at": T, unit: 5, unit + "_with_data": 5,
        unit + "_due": 0,
    }
    assert cli._hsguru_refresh_exit(module.SOURCE_ID, result, scheduled=True) == 0
    assert cli._hsguru_refresh_exit(
        module.SOURCE_ID, {**result, unit + "_with_data": 4}, scheduled=True
    ) == 1
    assert cli._hsguru_refresh_exit(module.SOURCE_ID, result, scheduled=False) == 1
