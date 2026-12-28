"""An upstream refusal stops this scope and must never become an unknown failure."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_archetypes_db as reports
from app import phoenix_transport as phoenix
from app import reliability_telemetry, storage
from app.cli import _run_pipeline_command_with_telemetry


@pytest.fixture
def recorder(monkeypatch):
    record = Mock()
    monkeypatch.setattr(reliability_telemetry, "record_terminal_results", record)
    return record


@pytest.mark.parametrize(("cause", "expected", "code"), [
    (phoenix.PhoenixError("challenge_confirmed", 403), "access_blocked", 403),
    (phoenix.PhoenixError("access_denied", 403), "access_blocked", 403),
    (phoenix.PhoenixError("account_challenge_pause", 403), "access_blocked", None),
    (phoenix.PhoenixError("account_busy"), "unavailable", None),
    (phoenix.PhoenixError("rate_limited", 429), "rate_limited", 429),
    (phoenix.PhoenixError("upstream", 503), "upstream_5xx", 503),
    (TimeoutError(), "timeout", None),
    (RuntimeError("HTTP 403"), "unknown", None),
    (ValueError("not a protocol error"), "unknown", None),
])
@pytest.mark.parametrize("diagnostic", [False, True])
def test_one_exact_terminal_record_without_turning_a_hold_into_an_http_response(
    recorder, cause, expected, code, diagnostic,
):
    def fail():
        raise cause

    with pytest.raises(type(cause)) as got:
        _run_pipeline_command_with_telemetry(reports.SOURCE, fail, diagnostic=diagnostic)
    assert got.value is cause
    recorder.assert_called_once()
    [terminal] = recorder.call_args.args[1]
    if diagnostic:
        assert terminal["skipped"] and "failure_reason_code" not in terminal
        assert "http_status" not in terminal and "stop_reason" not in terminal
    else:
        assert terminal["failure_reason_code"] == expected
        assert terminal.get("http_status") == code
        assert terminal.get("stop_reason") == getattr(cause, "stop_reason", None)
        assert not terminal.get("published") and not terminal.get("serving_cached_dataset")


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(reports, "_archetypes_from_index",
                        lambda: [{"archetype_id": i} for i in range(1, 52)])
    monkeypatch.setattr(reports, "_card_indexes", lambda: ({}, {}))
    monkeypatch.setattr(reports, "_begin_run", lambda **_: 99)
    finish = Mock()
    monkeypatch.setattr(reports, "_finish_run", finish)
    monkeypatch.setattr(reports, "_archetype_name_map", AsyncMock(return_value={}))
    monkeypatch.setattr(reports, "store_archetype_snapshot", Mock(return_value=4))
    monkeypatch.setattr(reports, "_build_snapshot", Mock(return_value={"summary": {}, "raw_summary": {}}))
    monkeypatch.setattr(reports, "log_action", Mock())
    monkeypatch.setattr(storage, "load_dataset", lambda _: None)
    return finish


@pytest.mark.parametrize("incident", ["challenge_confirmed", "account_challenge_pause", "account_busy"])
@pytest.mark.parametrize("diagnostic", [True, False])
def test_first_common_stop_does_not_dispatch_other_common_reports_or_dictionary(
    monkeypatch, offline, incident, diagnostic,
):
    problem = phoenix.PhoenixError(incident, 403 if incident == "challenge_confirmed" else 0)
    fetch = AsyncMock(side_effect=problem)
    monkeypatch.setattr(reports, "fetch_hsreplay_json", fetch)
    with pytest.raises(phoenix.PhoenixError) as got:
        asyncio.run(reports._refresh_hsreplay_archetype_database_unlocked(limit=5 if diagnostic else None))
    assert got.value is problem
    assert [c.kwargs["source_id"] for c in fetch.await_args_list] == [reports.SOURCE + "_popularity"]
    reports._archetype_name_map.assert_not_awaited()
    reports.store_archetype_snapshot.assert_not_called()
    if diagnostic:
        offline.assert_not_called()
    else:
        offline.assert_called_once()
        opts = offline.call_args.kwargs
        assert opts["state"] == "failed" and opts["archetypes_ok"] == 0
        assert opts["error"] == problem.stop_reason and opts["stop_error"] is problem


@pytest.mark.parametrize("fail_at", [1, 2, 4, 5, 6, 9])
def test_stop_cannot_launch_another_logical_pair_or_publish_a_partial_run(offline, monkeypatch, fail_at):
    calls = []
    problem = phoenix.PhoenixError("challenge_confirmed", 403)

    async def fetch(url, *, source_id, cache_key):
        calls.append(source_id)
        if len(calls) == fail_at:
            raise problem
        return {}

    monkeypatch.setattr(reports, "fetch_hsreplay_json", fetch)
    with pytest.raises(phoenix.PhoenixError) as got:
        asyncio.run(reports._refresh_hsreplay_archetype_database_unlocked())
    assert got.value is problem and len(calls) == fail_at
    saved = max(fail_at - 4, 0) // 2
    assert reports.store_archetype_snapshot.call_count == saved
    offline.assert_called_once()
    assert offline.call_args.kwargs["archetypes_ok"] == saved
    assert offline.call_args.kwargs["state"] == ("partial" if saved else "failed")


def test_complete_run_still_has_the_three_common_and_two_personal_payloads(offline, monkeypatch):
    fetch = AsyncMock(return_value={})
    monkeypatch.setattr(reports, "fetch_hsreplay_json", fetch)
    result = asyncio.run(reports._refresh_hsreplay_archetype_database_unlocked())
    assert result["published"] and result["archetypes_ok"] == 51
    assert fetch.await_count == 105 and len({c.kwargs["source_id"] for c in fetch.await_args_list}) == 105
    reports._archetype_name_map.assert_awaited_once()
    offline.assert_called_once()


def test_individual_data_error_does_not_disable_remaining_archetypes(offline, monkeypatch):
    monkeypatch.setattr(reports, "fetch_hsreplay_json", AsyncMock(return_value={}))
    reports._build_snapshot.side_effect = [ValueError("missing row")] + [{"summary": {}, "raw_summary": {}}] * 50
    result = asyncio.run(reports._refresh_hsreplay_archetype_database_unlocked())
    assert not result["published"] and result["archetypes_ok"] == 50 and result["state"] == "partial"
    assert reports.store_archetype_snapshot.call_count == 50


@pytest.mark.parametrize("hold", [True, False])
def test_status_retains_actual_publication_and_distinct_attempt_clock(monkeypatch, hold):
    problem = (phoenix.PhoenixError("account_challenge_pause") if hold
               else phoenix.PhoenixError("challenge_confirmed", 403))
    published = "2026-12-21T02:21:08.438788+00:00"
    save = Mock()
    monkeypatch.setattr(storage, "load_dataset", lambda _: {"fetched_at": published})
    monkeypatch.setattr(storage, "save_status", save)
    reports._save_source_status(68, run_state="failed", archetypes_ok=0,
                                error=problem.stop_reason, stop_error=problem)
    status = save.call_args.args[1]
    assert status["fetched_at"] == published and status["last_refresh_at"] != published
    assert status["last_refresh_state"] != "ok"
    assert status["failure_reason_code"] == "access_blocked"
    assert status["last_refresh_stop_reason"] == problem.stop_reason
    assert status["last_refresh_http_status"] == (None if hold else 403)


@pytest.mark.parametrize("match", [True, False])
def test_success_does_not_timestamp_the_dataset_at_the_later_status_write(monkeypatch, match):
    published = "2026-12-21T02:21:08.438788+00:00"
    save = Mock()
    doc = {"fetched_at": published, "source_id": reports.SOURCE,
           "data": {"structured": {"latest_run": {"id": 66 if match else 65, "state": "ok"}}}}
    monkeypatch.setattr(storage, "load_dataset", lambda _: doc)
    monkeypatch.setattr(storage, "save_status", save)
    reports._save_source_status(66, run_state="ok", archetypes_ok=49, error=None)
    status = save.call_args.args[1]
    assert (status["fetched_at"] == published) is match
    assert not status["serving_cached_dataset"]
    assert status["last_refresh_state"] == "ok"


@pytest.mark.parametrize("old", [None, "2026-12-21T02:21:08.438788+00:00"])
@pytest.mark.parametrize("hold", [True, False])
def test_sqlite_and_telemetry_keep_denial_distinct_from_publication(
    tmp_path, monkeypatch, old, hold, recorder,
):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    reports.init_db()
    previous = {"source_id": reports.SOURCE, "fetched_at": old, "backend": "hsreplay_api"}
    if old:
        storage.save_dataset(reports.SOURCE, previous)
    fault = (phoenix.PhoenixError("account_challenge_pause") if hold
             else phoenix.PhoenixError("challenge_confirmed", 403))
    monkeypatch.setattr(reports, "_archetypes_from_index", lambda: [{"archetype_id": 41}])
    monkeypatch.setattr(reports, "fetch_hsreplay_json", AsyncMock(side_effect=fault))
    monkeypatch.setattr(reports, "_archetype_name_map", AsyncMock(side_effect=AssertionError))
    monkeypatch.setattr(reports, "_card_indexes", Mock(side_effect=AssertionError))
    with pytest.raises(phoenix.PhoenixError) as caught:
        _run_pipeline_command_with_telemetry(
            reports.SOURCE, lambda: asyncio.run(reports.refresh_hsreplay_archetype_database()),
        )
    assert caught.value is fault
    reports.fetch_hsreplay_json.assert_awaited_once()
    reports._archetype_name_map.assert_not_awaited()
    reports._card_indexes.assert_not_called()
    last = reports.latest_run()
    assert last["state"] == "failed" and last["completed_at"]
    assert last["archetypes_ok"] == 0 and last["error"] == fault.stop_reason
    # The previously served file does not convert an actual refusal into a new publication.
    assert storage.load_dataset(reports.SOURCE) == (previous if old else None)
    status = storage.load_status(reports.SOURCE)
    assert status["fetched_at"] == old
    assert status["last_refresh_at"] and status["last_refresh_at"] != old
    assert status["serving_cached_dataset"] is bool(old)
    assert status["failure_reason_code"] == "access_blocked"
    assert status["last_refresh_http_status"] == (None if hold else 403)
    recorder.assert_called_once()
    [terminal] = recorder.call_args.args[1]
    assert reliability_telemetry.classify_terminal_status(terminal) == "failed"
    assert reliability_telemetry.classify_failure_reason(terminal) == "access_blocked"
    assert terminal.get("http_status") == (None if hold else 403)


@pytest.mark.parametrize("stamp", [True, 123, "invalid", "2026-12-21", "9999-12-21T02:20:00Z"])
def test_untrusted_clocks_cannot_override_the_success_time(stamp):
    assert reports._publication_time(
        {"fetched_at": stamp, "source_id": reports.SOURCE,
         "data": {"structured": {"latest_run": {"id": 66, "state": "ok"}}}}, 66,
    ) is None
