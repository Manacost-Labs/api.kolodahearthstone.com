from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app import cli
from app.cli import _run_pipeline_command_with_telemetry
from app.parser_control import _run_pipeline_source
from app.reliability_telemetry import (
    build_reliability_report,
    classify_failure_reason,
    classify_terminal_status,
)


def test_pipeline_telemetry_normalizes_fresh_without_mutation() -> None:
    result: dict[str, object] = {"ok": True, "published": True, "rows": 12}

    with patch("app.reliability_telemetry.record_terminal_results") as record:
        returned = _run_pipeline_command_with_telemetry(
            "hsguru_fun_decks",
            lambda: result,
        )

    assert returned is result
    assert result == {"ok": True, "published": True, "rows": 12}
    run_id, statuses = record.call_args.args
    assert run_id.startswith("pipeline:hsguru_fun_decks:")
    assert statuses == [
        {
            "ok": True,
            "published": True,
            "rows": 12,
            "source_id": "hsguru_fun_decks",
            "state": "ok",
        }
    ]


def test_pipeline_telemetry_uses_a_unique_process_safe_run_id() -> None:
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        for _ in range(2):
            _run_pipeline_command_with_telemetry(
                "hsguru_meta_matrix",
                lambda: {"ok": True, "published": True, "state": "ok"},
            )

    run_ids = [call.args[0] for call in record.call_args_list]
    assert len(set(run_ids)) == 2
    assert all(len(run_id.rsplit(":", 1)[-1]) == 32 for run_id in run_ids)


def test_pipeline_telemetry_persists_exactly_one_logical_attempt(
    tmp_path: Path,
) -> None:
    path = tmp_path / "reliability.sqlite3"
    with patch(
        "app.reliability_telemetry.telemetry_db_path",
        return_value=path,
    ):
        _run_pipeline_command_with_telemetry(
            "hsguru_fun_decks",
            lambda: {"ok": True, "published": True},
        )
        report = build_reliability_report(path=path)

    day = report["windows"][0]
    assert day["total_attempts"] == 1
    assert day["eligible_attempts"] == 1
    assert day["counts"]["fresh_published"] == 1


def test_pipeline_telemetry_keeps_locked_runs_out_of_the_slo_denominator() -> None:
    result: dict[str, object] = {
        "ok": True,
        "published": False,
        "state": "locked",
        "skipped": True,
        "reason": "resource_locked",
    }

    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry(
            "hsreplay_archetypes",
            lambda: result,
        )

    status = record.call_args.args[1][0]
    assert classify_terminal_status(status) == "skipped"


@pytest.mark.parametrize(
    "result",
    [
        {"ok": True, "diagnostic": True, "state": "ok"},
        {"ok": True, "state": "diagnostic"},
        {"ok": False, "state": "diagnostic_failed"},
    ],
)
def test_pipeline_telemetry_keeps_reported_diagnostics_out_of_slo(
    result: dict[str, object],
) -> None:
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry(
            "hsreplay_archetypes",
            lambda: result,
        )

    status = record.call_args.args[1][0]
    assert status["state"] == "skipped"
    assert status["reason"] == "diagnostic_run"
    assert classify_terminal_status(status) == "skipped"


def test_pipeline_telemetry_keeps_debug_exception_out_of_slo() -> None:
    def fail() -> dict[str, object]:
        raise TimeoutError

    with (
        patch("app.reliability_telemetry.record_terminal_results") as record,
        pytest.raises(TimeoutError),
    ):
        _run_pipeline_command_with_telemetry(
            "hsreplay_battlegrounds_hero_details",
            fail,
            diagnostic=True,
        )

    status = record.call_args.args[1][0]
    assert status == {
        "source_id": "hsreplay_battlegrounds_hero_details",
        "state": "skipped",
        "skipped": True,
        "reason": "diagnostic_run",
    }


def test_bg_hero_limit_cli_marks_run_as_diagnostic(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result: dict[str, object] = {
        "ok": False,
        "published": False,
        "state": "partial",
    }
    with (
        patch(
            "app.hsreplay_bg_hero_details.refresh_bg_hero_details",
            new=AsyncMock(return_value=result),
        ),
        patch("app.reliability_telemetry.record_terminal_results") as record,
    ):
        exit_code = cli.main(["refresh-bg-hero-details", "--limit", "1"])

    assert exit_code == 1
    assert json.loads(capsys.readouterr().out) == result
    status = record.call_args.args[1][0]
    assert status["state"] == "skipped"
    assert status["reason"] == "diagnostic_run"
    assert classify_terminal_status(status) == "skipped"


def test_scheduled_bg_minion_database_records_fresh_pipeline_telemetry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result: dict[str, object] = {
        "ok": True,
        "published": True,
        "state": "ok",
        "minions_total": 120,
        "minions_ok": 120,
        "export_path": "/tmp/bg-minions.json",
    }
    with (
        patch(
            "app.parser_control.is_source_scheduled_enabled",
            return_value=True,
        ),
        patch(
            "app.hsreplay_bg_minions_db.refresh_bg_minion_database_sync",
            return_value=result,
        ),
        patch("app.reliability_telemetry.record_terminal_results") as record,
    ):
        exit_code = cli.main(["refresh-bg-minions-db", "--scheduled"])

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == result
    run_id, statuses = record.call_args.args
    assert run_id.startswith("pipeline:hsreplay_battlegrounds_minions:")
    assert statuses == [{**result, "source_id": "hsreplay_battlegrounds_minions"}]
    assert classify_terminal_status(statuses[0]) == "fresh_published"


def test_scheduled_bg_minion_database_records_failed_pipeline_telemetry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result: dict[str, object] = {
        "ok": False,
        "published": False,
        "state": "partial",
        "minions_total": 120,
        "minions_ok": 80,
        "quality_errors": ["incomplete snapshot"],
        "export_path": "/tmp/bg-minions.json",
    }
    with (
        patch(
            "app.parser_control.is_source_scheduled_enabled",
            return_value=True,
        ),
        patch(
            "app.hsreplay_bg_minions_db.refresh_bg_minion_database_sync",
            return_value=result,
        ),
        patch("app.reliability_telemetry.record_terminal_results") as record,
    ):
        exit_code = cli.main(["refresh-bg-minions-db", "--scheduled"])

    assert exit_code == 1
    assert json.loads(capsys.readouterr().out) == result
    status = record.call_args.args[1][0]
    assert status == {**result, "source_id": "hsreplay_battlegrounds_minions"}
    assert classify_terminal_status(status) == "failed"


def test_scheduled_bg_minion_database_records_timeout_before_reraising() -> None:
    with (
        patch(
            "app.parser_control.is_source_scheduled_enabled",
            return_value=True,
        ),
        patch(
            "app.hsreplay_bg_minions_db.refresh_bg_minion_database_sync",
            side_effect=TimeoutError("upstream timed out"),
        ),
        patch("app.reliability_telemetry.record_terminal_results") as record,
        pytest.raises(TimeoutError, match="upstream timed out"),
    ):
        cli.main(["refresh-bg-minions-db", "--scheduled"])

    status = record.call_args.args[1][0]
    assert status == {
        "source_id": "hsreplay_battlegrounds_minions",
        "state": "timed_out",
        "failure_reason_code": "timeout",
    }
    assert classify_terminal_status(status) == "timed_out"
    assert classify_failure_reason(status) == "timeout"


def test_disabled_scheduled_bg_minion_database_records_skipped_pipeline_telemetry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with (
        patch(
            "app.parser_control.is_source_scheduled_enabled",
            return_value=False,
        ),
        patch(
            "app.hsreplay_bg_minions_db.refresh_bg_minion_database_sync",
        ) as refresh,
        patch("app.reliability_telemetry.record_terminal_results") as record,
    ):
        exit_code = cli.main(["refresh-bg-minions-db", "--scheduled"])

    payload = {
        "ok": True,
        "skipped": True,
        "reason": "section_disabled",
        "source_id": "hsreplay_battlegrounds_minions",
    }
    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == payload
    refresh.assert_not_called()
    assert record.call_args.args[1] == [payload]
    assert classify_terminal_status(payload) == "skipped"


def test_manual_bg_minion_database_keeps_cli_semantics_without_telemetry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result: dict[str, object] = {
        "ok": False,
        "published": False,
        "state": "partial",
        "quality_errors": ["incomplete snapshot"],
    }
    with (
        patch(
            "app.hsreplay_bg_minions_db.refresh_bg_minion_database_sync",
            return_value=result,
        ),
        patch("app.reliability_telemetry.record_terminal_results") as record,
    ):
        exit_code = cli.main(["refresh-bg-minions-db"])

    assert exit_code == 1
    assert json.loads(capsys.readouterr().out) == result
    record.assert_not_called()


def test_pipeline_telemetry_failure_cannot_change_the_command_result() -> None:
    result: dict[str, object] = {"ok": True, "published": True, "state": "ok"}

    with patch(
        "app.reliability_telemetry.record_terminal_results",
        side_effect=OSError("telemetry unavailable"),
    ):
        returned = _run_pipeline_command_with_telemetry(
            "hsreplay_battlegrounds_hero_details",
            lambda: result,
        )

    assert returned is result


def test_pipeline_exception_is_recorded_and_then_re_raised() -> None:
    def fail() -> dict[str, object]:
        raise RuntimeError("Firecrawl response did not include screenshot")

    with (
        patch("app.reliability_telemetry.record_terminal_results") as record,
        pytest.raises(RuntimeError, match="did not include screenshot"),
    ):
        _run_pipeline_command_with_telemetry(
            "hsreplay_battlegrounds_compositions_screenshot",
            fail,
        )

    status = record.call_args.args[1][0]
    assert status == {
        "source_id": "hsreplay_battlegrounds_compositions_screenshot",
        "state": "quality_error",
        "failure_reason_code": "contract",
    }
    assert classify_terminal_status(status) == "failed"


@pytest.mark.parametrize("reason", ["upstream_5xx", "timeout", "contract"])
def test_dedicated_pipeline_preserves_explicit_bounded_failure_reason(
    reason: str,
) -> None:
    result: dict[str, object] = {
        "ok": False,
        "state": "fetch_error",
        "failure_reason_code": reason,
    }

    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry("hsguru_fun_decks", lambda: result)

    status = record.call_args.args[1][0]
    assert status["failure_reason_code"] == reason
    assert classify_failure_reason(status) == reason


def test_dedicated_pipeline_forwards_logical_refresh_window() -> None:
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry(
            "hsguru_fun_decks",
            lambda: {"ok": True, "published": True},
            refresh_window_id="hsguru-fun-decks:2026-08-11",
        )

    assert record.call_args.kwargs == {
        "refresh_window_id": "hsguru-fun-decks:2026-08-11"
    }


@pytest.mark.parametrize(
    ("result", "outcome"),
    [
        (
            {
                "ok": True,
                "image_path": "/tmp/capture.txt",
                "image_bytes": 100,
            },
            "failed",
        ),
        (
            {
                "ok": True,
                "image_path": "/tmp/capture.png",
                "image_bytes": 100,
                "image_mime": "image/png",
            },
            "fresh_published",
        ),
    ],
)
def test_screenshot_is_fresh_only_after_validated_image_capture(
    result: dict[str, object],
    outcome: str,
) -> None:
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry(
            "hsreplay_battlegrounds_compositions_screenshot",
            lambda: result,
        )

    status = record.call_args.args[1][0]
    assert classify_terminal_status(status) == outcome


def test_parser_control_runs_hsguru_archetype_analysis_pipeline() -> None:
    refresh = AsyncMock(return_value={"ok": True, "state": "ok", "archetypes": 42})
    with patch(
        "app.hsguru_archetype_analysis.refresh_hsguru_archetype_analysis",
        new=refresh,
    ):
        result = asyncio.run(_run_pipeline_source("hsguru_archetype_analysis"))

    assert result["state"] == "ok"
    assert result["rows_total"] == 42


def test_parser_control_runs_bg_compositions_screenshot_pipeline() -> None:
    capture = AsyncMock(
        return_value={
            "ok": True,
            "image_path": "/tmp/capture.png",
            "image_bytes": 100,
            "image_mime": "image/png",
        }
    )
    with patch(
        "app.hsreplay_bg_screenshots.capture_compositions_screenshot",
        new=capture,
    ):
        result = asyncio.run(
            _run_pipeline_source("hsreplay_battlegrounds_compositions_screenshot")
        )

    assert result["state"] == "ok"


@pytest.mark.parametrize(
    "source,refresh_name,reason,code",
    [
        (
            "hsguru_brawl",
            "app.hsguru_brawl.refresh_hsguru_brawl",
            "phoenix_paused",
            "rate_limited",
        ),
        (
            "hsguru_mulligan",
            "app.hsguru_mulligan.refresh_hsguru_mulligan",
            "phoenix_daily_limit",
            "rate_limited",
        ),
        (
            "hsreplay_mulligan",
            "app.hsreplay_mulligan.refresh_hsreplay_mulligan",
            "card_index_unavailable",
            "unavailable",
        ),
        (
            "hsreplay_card_choices",
            "app.hsreplay_card_choices.refresh_hsreplay_card_choices",
            "phoenix_access_denied",
            "access_blocked",
        ),
        (
            "hsreplay_assemble",
            "app.hsreplay_assemble.refresh_hsreplay_assemble",
            "phoenix_upstream_unavailable",
            "upstream_5xx",
        ),
    ],
)
def test_phoenix_cli_and_panel_preserve_typed_stops_and_null_observation(
    source, refresh_name, reason, code
):
    result = {
        "source_id": source,
        "state": "fetch_error",
        "ok": False,
        "published": False,
        "stop_reason": reason,
        "fetched_at": None,
    }
    original = result.copy()
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        assert _run_pipeline_command_with_telemetry(source, lambda: result) is result
        observed = record.call_args.args[1][0]
    with patch(refresh_name, new=AsyncMock(return_value=result)):
        panel = asyncio.run(_run_pipeline_source(source))
    assert result == original
    assert panel.get("fetched_at") is None
    for status in (observed, panel):
        assert status["stop_reason"] == reason
        assert classify_failure_reason(status) == code
        assert classify_terminal_status(status) == "failed"


@pytest.mark.parametrize(
    "source", ["hsreplay_assemble", "hsreplay_mulligan", "hsreplay_card_choices"]
)
def test_phoenix_checks_with_nothing_due_are_not_publications(source):
    raw = {
        "source_id": source,
        "state": "ok",
        "ok": True,
        "published": False,
        "attempted": 0,
        "targets_due": 0,
        "targets": 3,
        "targets_with_data": 3,
        "formats": {"standard": "fresh", "wild": "fresh"},
        "fetched_at": "2026-03-04T06:00:00Z",
        "serving_cached_dataset": source != "hsreplay_assemble",
    }
    original = raw.copy()
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry(source, lambda: raw)
        observed = record.call_args.args[1][0]
    with patch(f"app.{source}.refresh_{source}", new=AsyncMock(return_value=raw)):
        panel = asyncio.run(_run_pipeline_source(source))
    assert raw == original
    for status in (observed, panel):
        assert status["fetched_at"] == raw["fetched_at"]
        assert classify_terminal_status(status) == "skipped"
        assert status["reason"] == "nothing_due"
        assert classify_failure_reason(status) == "none"


@pytest.mark.parametrize(
    "source", ["hsreplay_mulligan", "hsreplay_card_choices", "hsreplay_assemble"]
)
@pytest.mark.parametrize("cached,expected", [(True, 10), (False, 1)])
def test_phoenix_scheduled_unpublished_run_reports_reusable_cache_only_when_present(
    monkeypatch, tmp_path, source, cached, expected
):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    result = {
        "source_id": source,
        "ok": False,
        "state": "fetch_error",
        "published": False,
        "serving_cached_dataset": cached,
        "fetched_at": "2026-03-04T06:00:00Z" if cached else None,
        "stop_reason": "phoenix_paused",
        "attempted": 1,
    }
    with (
        patch("app.reliability_telemetry.record_terminal_results") as record,
        patch(f"app.{source}.refresh_{source}", new=AsyncMock(return_value=result)),
        patch("app.parser_control.is_source_scheduled_enabled", return_value=True),
    ):
        exit_code = cli.main(["refresh-" + source.replace("_", "-"), "--scheduled"])
    assert exit_code == expected
    terminal = record.call_args.args[1][0]
    assert classify_terminal_status(terminal) == ("lkg_served" if cached else "failed")
    assert classify_failure_reason(terminal) == "rate_limited"


@pytest.mark.parametrize("source", ["hsreplay_mulligan", "hsreplay_card_choices"])
def test_phoenix_scheduled_check_with_nothing_due_is_a_successful_skip(
    monkeypatch, tmp_path, source
):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    result = {
        "source_id": source,
        "ok": True,
        "state": "ok",
        "published": False,
        "serving_cached_dataset": True,
        "fetched_at": "2026-03-04T06:00:00Z",
        "attempted": 0,
        "targets_due": 0,
        "targets": 3,
        "targets_with_data": 3,
    }
    with (
        patch("app.reliability_telemetry.record_terminal_results") as record,
        patch(f"app.{source}.refresh_{source}", new=AsyncMock(return_value=result)),
        patch("app.parser_control.is_source_scheduled_enabled", return_value=True),
    ):
        exit_code = cli.main(["refresh-" + source.replace("_", "-"), "--scheduled"])
    assert exit_code == 0
    assert classify_terminal_status(record.call_args.args[1][0]) == "skipped"


@pytest.mark.parametrize(
    "flag",
    [
        {"stop_reason": "phoenix_paused"},
        {"failed": 1},
        {"targets_due": 1},
        {"attempted": 1},
        {"targets_with_data": 2},
        {"fetched_at": None},
        {"targets": 0, "targets_with_data": 0},
    ],
)
def test_phoenix_missing_or_deferred_slices_are_never_skipped_as_current(flag):
    result = {
        "source_id": "hsreplay_mulligan",
        "ok": True,
        "state": "ok",
        "published": False,
        "serving_cached_dataset": True,
        "fetched_at": "2026-03-04T06:00:00Z",
        "attempted": 0,
        "targets_due": 0,
        "targets": 3,
        "targets_with_data": 3,
        **flag,
    }
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry("hsreplay_mulligan", lambda: result)
    assert classify_terminal_status(record.call_args.args[1][0]) == "lkg_served"


def test_phoenix_unknown_reason_does_not_expose_unstructured_text_to_panel():
    source = "hsreplay_mulligan"
    raw = {
        "source_id": source,
        "state": "fetch_error",
        "ok": False,
        "published": False,
        "stop_reason": "unknown message",
        "fetched_at": None,
    }
    with patch(f"app.{source}.refresh_{source}", new=AsyncMock(return_value=raw)):
        panel = asyncio.run(_run_pipeline_source(source))
    assert "unknown message" not in repr(panel)
    assert panel.get("fetched_at") is None


def _assemble_idle_result():
    return {
        "source_id": "hsreplay_assemble",
        "state": "ok",
        "ok": True,
        "attempted": 0,
        "requests": 0,
        "failures": [],
        "published": False,
        "published_formats": [],
        "fetched_at": "2026-03-04T06:00:00Z",
        "formats": {"standard": "fresh", "wild": "fresh"},
        "serving_cached_dataset": False,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"attempted": False},
        {"attempted": 0.0},
        {"attempted": 1},
        {"requests": 1},
        {"published_formats": ["standard"]},
        {"fetched_at": 1},
        {"fetched_at": "not a time"},
        {"fetched_at": "2026-03-04T00:00:00"},
        {"fetched_at": "9999-12-01T00:00:00Z"},
        {"formats": {}},
        {"formats": {"standard": "fresh", "classic": "fresh"}},
        {"formats": {"wild": "processing"}},
        {"failures": ["bad"]},
        {"failure_reason_code": "contract"},
        {"stop_reason": "phoenix_paused"},
        {"stop_reason": "phoenix_browser_access_pause"},
    ],
)
def test_invalid_assemble_skip_is_neither_a_publication_nor_a_successful_exit(change):
    source = "hsreplay_assemble"
    raw = {**_assemble_idle_result(), **change}
    original = raw.copy()
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry(source, lambda: raw)
        observed = record.call_args.args[1][0]
    with patch(
        "app.hsreplay_assemble.refresh_hsreplay_assemble",
        new=AsyncMock(return_value=raw),
    ):
        panel = asyncio.run(_run_pipeline_source(source))
    assert raw == original
    assert cli._hsreplay_refresh_exit(source, raw, scheduled=True) == 1
    for status in observed, panel:
        assert classify_terminal_status(status) == "failed"
        expected = {
            "phoenix_paused": "rate_limited",
            "phoenix_browser_access_pause": "access_blocked",
        }.get(change.get("stop_reason"), "contract")
        assert classify_failure_reason(status) == expected


def test_idle_ttl_check_records_no_failure_without_changing_schedule_eligibility(
    tmp_path,
):
    import sqlite3

    from app import reliability_telemetry as metrics

    path = tmp_path / "terminal.db"
    raw = _assemble_idle_result()
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry("hsreplay_assemble", lambda: raw)
    observed = record.call_args.args[1][0]
    assert classify_terminal_status(observed) == "skipped"
    assert classify_failure_reason(observed) == "none"
    assert metrics.classify_independently_ineligible_reason(observed) == ""
    metrics.record_terminal_results("ttl-no-op", [observed], path=path)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute(
            "SELECT outcome,reason_code,independently_ineligible_reason FROM source_attempts"
        ).fetchall() == [("skipped", "none", "")]
    finally:
        conn.close()
    assert (
        classify_failure_reason({**observed, "failure_reason_code": "transport"})
        == "transport"
    )
    assert classify_failure_reason({**observed, "state": "locked"}) != "none"


@pytest.mark.parametrize(
    "change",
    [
        {"targets_due": False},
        {"targets_due": 0.0},
        {"targets_with_data": True},
        {"processing": 1},
        {"failure_reason_code": "contract"},
        {"public_aggregates": {"attempted": 1}},
        {"public_aggregates": {"failed": 1}},
        {"premium_session": {"state": "denied"}},
    ],
)
def test_invalid_mulligan_skip_keeps_the_cache_diagnosis(change):
    source = "hsreplay_mulligan"
    raw = {
        "source_id": source,
        "ok": True,
        "state": "ok",
        "published": False,
        "serving_cached_dataset": True,
        "fetched_at": "2026-03-04T06:00:00Z",
        "attempted": 0,
        "targets_due": 0,
        "targets": 1,
        "targets_with_data": 1,
        **change,
    }
    with patch("app.reliability_telemetry.record_terminal_results") as record:
        _run_pipeline_command_with_telemetry(source, lambda: raw)
    assert classify_terminal_status(record.call_args.args[1][0]) == "lkg_served"
    assert cli._hsreplay_refresh_exit(source, raw, scheduled=True) == 10
