"""An unavailable transport must stop one matrix refresh, including queued retries."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsguru_meta_matrix as matrix
from app import phoenix_transport as phoenix
from app.firecrawl_backend import FirecrawlScrape
from app.storage import load_baseline, load_status


CACHED_AT = "2026-11-14T04:05:01+00:00"


@pytest.fixture
def isolated_matrix(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "not-a-live-socket"))
    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "true")
    monkeypatch.setattr(
        matrix, "resolve_current_hsguru_period", lambda _: "patch_37.2.2"
    )
    monkeypatch.setattr(
        matrix, "resolve_current_patch_period", lambda _: "patch_37.2.2"
    )
    monkeypatch.setattr(matrix, "enrich_current_rows_with_cached_decks", Mock())
    monkeypatch.setattr(matrix, "_record_current_history", Mock())
    monkeypatch.setattr(
        matrix,
        "load_dataset",
        lambda _: {
            "fetched_at": CACHED_AT,
            "data": {"structured": {"slices": [{"key": "old"}]}},
        },
    )
    monkeypatch.setattr(matrix, "save_dataset", Mock())
    monkeypatch.setattr(matrix, "hsguru_firecrawl_headers", lambda: {})
    monkeypatch.setattr(
        matrix,
        "scrape_source_with_options",
        AsyncMock(side_effect=AssertionError("unexpected scrape")),
    )
    yield
    matrix.save_dataset.assert_not_called()
    matrix._record_current_history.assert_not_called()


def discover():
    return AsyncMock(
        return_value=("patch_37.2.2", {"selected_patch_period": "patch_37.2.2"})
    )


def assert_preserved(result, reason, failure):
    assert not result["ok"] and not result["published"] and not result["complete"]
    assert result["serving_cached_dataset"] and not result["timed_out"]
    assert result["stop_reason"] == reason
    assert result["failure_reason_code"] == failure
    assert not result["fresh_base_slices"]
    assert len(result["errors"]) == 1
    status = load_status(matrix.SOURCE_ID)
    assert status["fetched_at"] == result["fetched_at"] == CACHED_AT
    assert status["last_refresh_at"] != CACHED_AT
    assert status["last_refresh_state"] == result["state"] == "fetch_error"
    assert status["effective_state"] == "ok_cached"
    assert status["stop_reason"] == result["stop_reason"]
    assert not status["fresh_candidate_published"] and not status["published"]


@pytest.mark.parametrize("scheduled", [False, True])
def test_stop_during_discovery_never_starts_matrix_or_replaces_checkpoint(
    isolated_matrix, scheduled
):
    matrix.save_baseline(
        matrix.SOURCE_ID, matrix.CHECKPOINT_LABEL, {"marker": "prior-progress"}
    )
    matrix.scrape_source_with_options.side_effect = phoenix.PhoenixError("paused", 429)
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            concurrency=5,
            attempts=1,
            scheduled=scheduled,
        )
    )
    assert matrix.scrape_source_with_options.await_count == 1
    assert_preserved(result, "phoenix_paused", "rate_limited")
    assert result["retryable"] is False
    assert load_baseline(matrix.SOURCE_ID, matrix.CHECKPOINT_LABEL) == {
        "marker": "prior-progress"
    }


@pytest.mark.parametrize(
    ("cause", "code", "reason", "failure", "retry"),
    [
        ("access_denied", 403, "phoenix_access_denied", "access_blocked", False),
        ("daily_limit", 429, "phoenix_daily_limit", "rate_limited", False),
        ("paused", 429, "phoenix_paused", "rate_limited", False),
        ("upstream", 429, "phoenix_rate_limited", "rate_limited", False),
        ("overloaded", 503, "phoenix_overloaded", "unavailable", True),
        ("FileNotFoundError", 0, "phoenix_FileNotFoundError", "transport", True),
    ],
)
def test_stop_on_first_refusal_during_matrix(
    isolated_matrix, cause, code, reason, failure, retry
):
    calls = []

    async def scrape(spec):
        calls.append(spec.key)
        await asyncio.sleep(0)
        raise phoenix.PhoenixError(cause, code)

    current = AsyncMock()
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            scheduled=False,
            concurrency=5,
            attempts=3,
            discover_patch=discover(),
            scrape=scrape,
            scrape_current=current,
        )
    )
    assert len(calls) == 1
    current.assert_not_awaited()
    assert_preserved(result, reason, failure)
    assert result["retryable"] is retry
    progress = result["job_run"]["progress"]
    assert progress["total_slices"] >= 400
    assert progress["failed_slices"] == progress["started_slices"] == 1
    assert progress["skipped_slices"] == progress["total_slices"] - 1


def test_first_refusal_in_current_catalog_stops_second_format(
    isolated_matrix, monkeypatch
):
    monkeypatch.setattr(matrix, "iter_slice_specs", lambda *_: ())
    current = AsyncMock(side_effect=phoenix.PhoenixError("access_denied", 403))
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            scheduled=False,
            concurrency=5,
            attempts=3,
            discover_patch=discover(),
            scrape_current=current,
        )
    )
    current.assert_awaited_once()
    assert_preserved(result, "phoenix_access_denied", "access_blocked")


def test_dont_discard_already_completed_slices_on_terminal_failure(
    isolated_matrix, monkeypatch
):
    good = FirecrawlScrape(
        html="matrix",
        markdown="",
        screenshot=None,
        metadata={"backend": "phoenix"},
        status_code=200,
        final_url="https://www.hsguru.com/meta",
    )
    monkeypatch.setattr(
        matrix,
        "parse_meta_table",
        lambda _: Mock(
            rows=[{"games": 200, "archetype": "Quest Mage"}],
            duplicate_groups=[],
            duplicate_rows_merged=0,
        ),
    )
    monkeypatch.setattr(matrix, "_critical_slice_regression", lambda **_: None)
    scrape = AsyncMock(side_effect=[good, phoenix.PhoenixError("paused", 429)])
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            scheduled=True,
            concurrency=5,
            attempts=3,
            discover_patch=discover(),
            scrape=scrape,
        )
    )
    assert_preserved(result, "phoenix_paused", "rate_limited")
    assert scrape.await_count == 2
    checkpoint = load_baseline(matrix.SOURCE_ID, matrix.CHECKPOINT_LABEL)
    assert (
        checkpoint["state"] == "in_progress" and len(checkpoint["matrix_slices"]) == 1
    )
    assert (
        checkpoint["matrix_slices"][0]["key"] == scrape.await_args_list[0].args[0].key
    )


def test_scheduled_cli_with_cached_refusal_degrades_without_immediate_retry(
    isolated_matrix,
    monkeypatch,
    capsys,
):
    import json
    from app import cli, parser_control, reliability_telemetry

    monkeypatch.setattr(parser_control, "is_source_scheduled_enabled", lambda _: True)
    telemetry = Mock()
    monkeypatch.setattr(reliability_telemetry, "record_terminal_results", telemetry)
    matrix.scrape_source_with_options.side_effect = phoenix.PhoenixError(
        "access_denied", 403
    )
    code = cli.main(["refresh-hsguru-meta-matrix", "--scheduled", "--concurrency", "5"])
    result = json.loads(capsys.readouterr().out)
    assert code == 10
    assert not result["retryable"] and result["state"] == "fetch_error"
    assert_preserved(result, "phoenix_access_denied", "access_blocked")
    matrix.scrape_source_with_options.assert_awaited_once()
    telemetry.assert_called_once()


def test_no_prior_data_never_produces_a_synthetic_observation(
    isolated_matrix, monkeypatch
):
    monkeypatch.setattr(matrix, "load_dataset", lambda _: None)
    matrix.scrape_source_with_options.side_effect = phoenix.PhoenixError("paused", 429)
    result = asyncio.run(matrix.refresh_hsguru_meta_matrix(scheduled=True))
    assert not result["serving_cached_dataset"] and result["fetched_at"] is None
    status = load_status(matrix.SOURCE_ID)
    assert status["state"] == "fetch_error" and status["fetched_at"] is None
    assert not status["fresh_candidate_published"]
    matrix.scrape_source_with_options.assert_awaited_once()


def test_cancellation_keeps_progress_without_starting_another_slice(isolated_matrix):
    scrape = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            matrix.refresh_hsguru_meta_matrix(
                scheduled=True,
                concurrency=5,
                attempts=3,
                scrape=scrape,
                discover_patch=discover(),
            )
        )
    scrape.assert_awaited_once()
    checkpoint = load_baseline(matrix.SOURCE_ID, matrix.CHECKPOINT_LABEL)
    assert checkpoint["state"] == "in_progress"
    assert not checkpoint["matrix_slices"]


def test_nonterminal_parse_error_is_not_a_host_stop(isolated_matrix, monkeypatch):
    specs = matrix.iter_slice_specs(("past_week",))[:3]
    monkeypatch.setattr(matrix, "iter_slice_specs", lambda *_: specs)
    scrape = AsyncMock(
        side_effect=[RuntimeError("parse issue"), phoenix.PhoenixError("paused", 429)]
    )
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            scheduled=False,
            concurrency=5,
            attempts=1,
            scrape=scrape,
            discover_patch=discover(),
        )
    )
    assert scrape.await_count == 2
    assert result["job_run"]["progress"]["failed_slices"] == 2
    assert_preserved(result, "phoenix_paused", "rate_limited")
