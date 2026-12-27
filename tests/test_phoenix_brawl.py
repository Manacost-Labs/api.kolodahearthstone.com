"""Report only a Brawl table which the API can still read."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app import cli, parser_control
from app import hsguru_brawl as brawl
from app import phoenix_transport as phoenix
from app import reliability_telemetry as metrics
from app.storage import dataset_path, load_status, write_json

KEY = brawl.SOURCE_ID
COMMAND = "refresh-hsguru-brawl"
OLD = "2026-10-24T00:00:00+00:00"


def snapshot():
    return {
        "source_id": KEY,
        "state": "ok",
        "fetched_at": OLD,
        "data": {
            "structured": {
                "type": KEY,
                "fetched_at": OLD,
                "period": brawl.PERIOD,
                "format_id": brawl.FORMAT_ID,
                "meta": [
                    {
                        "key": brawl.BASE_KEY,
                        "rank": "all",
                        "coin": "any_player",
                        "opponent_class": "any",
                        "rows": [
                            {"archetype": "Priest", "games": 10},
                            {"archetype": "Mage", "games": 50},
                        ],
                    }
                ],
                "decks": [],
            }
        },
    }


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    monkeypatch.setattr(phoenix, "_pauses", {})
    monkeypatch.setattr(parser_control, "is_source_scheduled_enabled", lambda _: True)
    request = Mock(
        return_value={
            "status": 403,
            "error": "challenge_confirmed",
            "upstream_status": 403,
            "retry_after": 1800,
        }
    )
    monkeypatch.setattr(phoenix, "_exchange", request)
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())
    records = Mock()
    monkeypatch.setattr(metrics, "record_terminal_results", records)
    return request, records


@pytest.mark.parametrize("scheduled,code", [(True, 10), (False, 1)])
@pytest.mark.parametrize("kind", ["confirmed", "held", "limited", "service"])
def test_failed_attempt_does_not_change_served_rows_or_observation(
    local, capsys, scheduled, code, kind
):
    request, records = local
    failure = "access_blocked"
    if kind == "held":
        request.return_value = {
            "status": 429,
            "error": "paused",
            "pause_cause": "challenge_confirmed",
            "retry_after": 60,
        }
    if kind == "limited":
        request.return_value = {"status": 429, "error": "upstream", "retry_after": 60}
        failure = "rate_limited"
    if kind == "service":
        request.return_value = {"status": 503, "error": "upstream", "retry_after": 60}
        failure = "upstream_5xx"
    path = dataset_path(KEY)
    write_json(path, snapshot())
    before = path.read_bytes()
    assert cli.main([COMMAND] + (["--scheduled"] if scheduled else [])) == code
    result = json.loads(capsys.readouterr().out)
    status = load_status(KEY)
    request.assert_called_once()
    records.assert_called_once()
    seen = records.call_args.args[1][0]
    assert metrics.classify_terminal_status(seen) == "lkg_served"
    assert metrics.classify_failure_reason(seen) == failure
    assert path.read_bytes() == before
    assert not result["published"] and not result["ok"]
    assert result["archetypes"] == 0 and result["acquisition"]["pages_failed"] == 1
    assert (
        result["acquisition"]["pages_skipped"]
        == len(brawl.meta_slices()) + len(brawl.DECK_RANKS) - 1
    )
    for report in (result, status, seen):
        assert report["serving_cached_dataset"] is True and report["rows_total"] == 2
        assert report["fetched_at"] == OLD and report["failure_reason_code"] == failure
    assert (
        status["last_refresh_at"] != OLD
        and status["last_refresh_state"] == "fetch_error"
    )


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "invalid_json",
        "wrapped_empty",
        "wrong_source",
        "wrong_type",
        "wrong_period",
        "wrong_format",
        "wrong_rank",
        "failed",
        "future",
        "naive",
        "different_times",
        "no_base",
        "duplicate_base",
        "empty_rows",
        "malformed",
        "broken_games",
        "nameless",
    ],
)
def test_bad_cache_cannot_turn_a_failure_into_a_degraded_success(local, capsys, fault):
    request, records = local
    path = dataset_path(KEY)
    source = snapshot()
    data = source["data"]["structured"]
    row = data["meta"][0]
    if fault == "wrong_source":
        source["source_id"] = "another"
    if fault == "wrapped_empty":
        source["data"] = {}
    if fault == "wrong_type":
        data["type"] = "hsguru_meta_matrix"
    if fault == "failed":
        source["state"] = "fetch_error"
    if fault == "wrong_period":
        data["period"] = "past_30_days"
    if fault == "wrong_format":
        data["format_id"] = 2
    if fault == "wrong_rank":
        row["rank"] = "legend"
    if fault == "different_times":
        data["fetched_at"] = "2026-10-20T00:00:00+00:00"
    if fault == "future":
        source["fetched_at"] = data["fetched_at"] = (
            datetime.now(UTC) + timedelta(days=2)
        ).isoformat()
    if fault == "naive":
        source["fetched_at"] = data["fetched_at"] = OLD[:19]
    if fault == "no_base":
        row["key"] = "other"
    if fault == "duplicate_base":
        data["meta"].append(dict(row))
    if fault == "empty_rows":
        row["rows"] = []
    if fault == "malformed":
        data["meta"] = [1]
    if fault == "broken_games":
        row["rows"][0]["games"] = "many"
    if fault == "nameless":
        row["rows"][0]["archetype"] = " "
    if fault == "invalid_json":
        path.write_text("{", encoding="utf-8")
    elif fault != "none":
        write_json(path, source)
    before = path.read_bytes() if path.exists() else None
    assert cli.main([COMMAND, "--scheduled"]) == 1
    result = json.loads(capsys.readouterr().out)
    request.assert_called_once()
    seen = records.call_args.args[1][0]
    assert metrics.classify_terminal_status(seen) == "failed"
    for report in (result, load_status(KEY), seen):
        assert report["serving_cached_dataset"] is False
        assert report["fetched_at"] is None and report["rows_total"] == 0
        assert report["failure_reason_code"] == "access_blocked"
    assert (path.read_bytes() if path.exists() else None) == before


def test_manual_panel_sees_same_served_rows_as_scheduler(local):
    write_json(dataset_path(KEY), snapshot())
    result = asyncio.run(parser_control._run_pipeline_source(KEY))
    assert metrics.classify_failure_reason(result) == "access_blocked"
    assert metrics.classify_terminal_status(result) == "lkg_served"
    assert result["rows_total"] == 2 and result["fetched_at"] == OLD
