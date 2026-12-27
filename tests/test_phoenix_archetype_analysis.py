"""One refusal stops the two related pages and leaves the published dataset intact."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsguru_archetype_analysis as analysis
from app import phoenix_transport as phoenix
from tests.test_hsguru_archetype_contract import CHECKED_AT as OBSERVED
from tests.test_hsguru_archetype_contract import _structured

TASKS = [{"archetype": f"Fixture {i}", "format": "standard"} for i in range(12)]


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    monkeypatch.setattr(analysis, "save_dataset", Mock())
    monkeypatch.setattr(analysis, "save_status", Mock())
    monkeypatch.setattr(analysis, "_firecrawl_headers", lambda: {})
    monkeypatch.setattr(analysis, "fetch_via_flaresolverr", AsyncMock(side_effect=RuntimeError("extra call")))


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize(
    "reason,code,expected,failure,retry",
    [("access_denied", 403, "phoenix_access_denied", "access_blocked", False),
     ("challenge_confirmed", 200, "phoenix_challenge_confirmed", "access_blocked", False),
     ("paused", 429, "phoenix_paused", "rate_limited", False),
     ("overloaded", 503, "phoenix_overloaded", "unavailable", True),
     ("FileNotFoundError", 0, "phoenix_FileNotFoundError", "transport", True)],
)
def test_one_stop_for_whole_batch(local, monkeypatch, cached, reason, code, expected, failure, retry):
    old = (
        {"source_id": analysis.SOURCE_ID, "state": "ok", "fetched_at": OBSERVED,
         "data": {"structured": _structured()}}
        if cached else None
    )
    load = Mock(return_value=old)
    monkeypatch.setattr(analysis, "load_dataset", load)
    fetch = AsyncMock(side_effect=phoenix.PhoenixError(reason, code))
    monkeypatch.setattr(analysis, "scrape_source_with_options", fetch)
    result = asyncio.run(analysis.refresh_hsguru_archetype_analysis(archetypes=TASKS, concurrency=9))
    analysis.fetch_via_flaresolverr.assert_not_awaited()
    fetch.assert_awaited_once()
    load.assert_called_once_with(analysis.SOURCE_ID)
    analysis.save_dataset.assert_not_called()
    status = analysis.save_status.call_args.args[1]
    assert status["last_refresh_at"] and status["last_refresh_at"] != OBSERVED
    observed = None if reason in {"paused", "overloaded"} else code or None
    assert status["http_status"] == observed
    for record in (result, status):
        assert record["fetched_at"] == (OBSERVED if cached else None)
        assert record["published"] is False
        assert record["serving_cached_dataset"] is cached
        assert record["provider_circuit_open"] is True
        assert record["provider_failures_this_run"] == (0 if reason in {"paused", "overloaded"} else 1)
        assert record["targets_remaining"] == len(TASKS)
        assert record["backend"] == "phoenix"
        assert record["provider_circuit_reason"] == record["stop_reason"] == expected
        assert record["failure_reason_code"] == failure
        assert record["retryable"] is retry
        assert record["scrape_do_credits_used"] == 0


def test_invalid_page_is_not_retried_on_another_channel(local, monkeypatch):
    monkeypatch.setattr(analysis, "scrape_source_with_options", AsyncMock(side_effect=RuntimeError("invalid")))
    url = analysis.analysis_urls("Mage", "standard")["matchups"]
    with pytest.raises(RuntimeError, match="invalid"):
        asyncio.run(analysis._fetch_html(url))
    analysis.fetch_via_flaresolverr.assert_not_awaited()


def _recovery_fixture(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 12, 27, 12, 45, 28, tzinfo=UTC)
    targets = TASKS[:4]
    prior = {
        "state": "in_progress",
        "schema_version": analysis.CHECKPOINT_SCHEMA_VERSION,
        "rank": "legend", "period": "past_week",
        "started_at": (now - timedelta(hours=10)).isoformat(),
        "saved_at": (now - timedelta(hours=1)).isoformat(),
        "target_signature": analysis._target_signature(targets),
        "targets_total": len(targets), "targets": targets,
        "completed": [], "acquisitions": [],
        "provider_failures_total": 10,
        "rows": [{**targets[0], "state": "partial", "matchups_state": "transport_error"}],
    }
    monkeypatch.setattr(analysis, "_utc_now", lambda: now)
    monkeypatch.setattr(analysis, "load_baseline", Mock(return_value=prior))
    monkeypatch.setattr(analysis, "save_baseline", Mock())
    monkeypatch.setattr(analysis, "_active_archetypes", Mock(return_value=targets))
    return prior


@pytest.mark.parametrize(
    "reason,code,expected,failures",
    [
        ("access_denied", 403, "phoenix_access_denied", 1),
        ("challenge_confirmed", 200, "phoenix_challenge_confirmed", 1),
        ("upstream", 429, "phoenix_rate_limited", 1),
        ("upstream", 503, "phoenix_upstream_unavailable", 1),
        ("paused", 429, "phoenix_browser_access_pause", 0),
        ("daily_limit", 429, "phoenix_daily_limit", 0),
        ("overloaded", 503, "phoenix_overloaded", 0),
        ("health_unavailable", 0, "phoenix_health_unavailable", 0),
    ],
)
def test_checkpoint_recovery_preserves_idle_state_and_counts_actual_failures(
    local, monkeypatch, reason, code, expected, failures
):
    prior = _recovery_fixture(monkeypatch)
    fetch = AsyncMock(side_effect=phoenix.PhoenixError(
        reason, code, pause_reason="phoenix_browser_access_pause"
    ))
    result = asyncio.run(analysis.refresh_hsguru_archetype_analysis(
        checkpoint_recovery=True, recovery_provider_failure_budget=1, fetch_html=fetch,
    ))
    fetch.assert_awaited_once()
    analysis.save_dataset.assert_not_called()
    if failures:
        saved = analysis.save_baseline.call_args.args[2]
        assert saved["saved_at"] != prior["saved_at"]
        assert saved["provider_failures_total"] == 10 + failures
    else:
        analysis.save_baseline.assert_not_called()
    for item in (result, analysis.save_status.call_args.args[1]):
        assert item["stop_reason"] == expected
        assert item["provider_circuit_open"] is True
        assert item["provider_failures_total"] == 10 + failures
        assert item["provider_failures_this_run"] == failures
        assert item["http_status"] == (code if failures else None)
        assert item["published"] is False
        assert item["targets_completed"] == 0
        assert item["targets_remaining"] == 4


def test_hold_after_first_page_preserves_the_new_acquisition(local, monkeypatch):
    from tests.test_hsguru_archetype_analysis import MATCHUPS_HTML

    _recovery_fixture(monkeypatch)
    fetch = AsyncMock(side_effect=[
        (MATCHUPS_HTML, {"backend": "phoenix", "request_credits": 0}),
        phoenix.PhoenixError("paused", 429),
    ])
    result = asyncio.run(analysis.refresh_hsguru_archetype_analysis(
        checkpoint_recovery=True, fetch_html=fetch,
    ))
    assert fetch.await_count == 2
    assert result["provider_failures_this_run"] == 0
    assert result["targets_completed"] == 0
    assert result["published"] is False
    saved = analysis.save_baseline.call_args.args[2]
    assert len(saved["acquisitions"]) == 1
    assert saved["acquisitions"][0]["kind"] == "matchups"
    assert saved["rows"][0]["matchups_state"] == "complete"
    assert saved["provider_failures_total"] == 10
    analysis.save_dataset.assert_not_called()


def test_hold_at_start_of_new_job_still_establishes_a_recoverable_plan(local, monkeypatch):
    _recovery_fixture(monkeypatch)
    analysis.load_baseline.return_value = None
    fetch = AsyncMock(side_effect=phoenix.PhoenixError("daily_limit"))
    result = asyncio.run(analysis.refresh_hsguru_archetype_analysis(fetch_html=fetch))
    fetch.assert_awaited_once()
    analysis.save_dataset.assert_not_called()
    analysis.save_baseline.assert_called_once()
    saved = analysis.save_baseline.call_args.args[2]
    assert saved["completed"] == []
    assert saved["rows"] == []
    assert analysis._validated_checkpoint_targets(saved) == TASKS[:4]
    assert result["provider_failures_total"] == 0
    assert result["published"] is False


@pytest.mark.parametrize("changed", [False, True])
def test_save_keeps_partial_unattempted_targets_in_the_current_matrix(local, monkeypatch, changed):
    prior = _recovery_fixture(monkeypatch)
    saved_row = {**TASKS[3], "state": "partial", "matchups_state": "complete",
                 "class_matchups": [{"games": 100}], "card_stats_state": "transport_error"}
    prior["rows"].append(saved_row)
    if changed:
        # Keep the fourth target, retire the first and add one new target.
        analysis._active_archetypes.return_value = TASKS[1:5]
        fetch = AsyncMock(side_effect=phoenix.PhoenixError("paused"))
    else:
        fetch = AsyncMock(side_effect=phoenix.PhoenixError("access_denied", 403))
    result = asyncio.run(analysis.refresh_hsguru_archetype_analysis(
        checkpoint_recovery=True, fetch_html=fetch,
    ))
    assert result["published"] is False
    assert result["targets_completed"] == 0
    assert result["targets_remaining"] == 4
    saved = analysis.save_baseline.call_args.args[2]
    assert saved["completed"] == []
    assert saved_row in saved["rows"]
    assert saved["targets"] == (TASKS[1:5] if changed else TASKS[:4])
    if changed:
        assert saved["rows"] == [saved_row]
        assert saved["provider_failures_total"] == 10
    else:
        assert saved["provider_failures_total"] == 11
    analysis.save_dataset.assert_not_called()
