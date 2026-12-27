"""An older snapshot and the latest attempt must not share HTTP provenance."""

import time
from unittest.mock import patch

import pytest

from app import refresh_log, reliability_telemetry


@pytest.mark.parametrize(
    "http, reason",
    [
        (403, "access_blocked"),
        (401, "authentication"),
        (429, "rate_limited"),
        (503, "upstream_5xx"),
    ],
)
def test_failure_reason_reads_the_latest_attempt(http, reason):
    status = {
        "state": "ok",
        "serving_cached_dataset": True,
        "http_status": 200,
        "backend": "previous",
        "last_refresh_state": "fetch_error",
        "last_refresh_http_status": http,
        "last_refresh_backend": "phoenix",
    }
    assert reliability_telemetry.classify_failure_reason(status) == reason


@pytest.mark.parametrize("latest", [403, None])
def test_source_trace_never_counts_a_previous_download_as_this_attempt(latest):
    cached = {
        "state": "ok",
        "backend": "scrape_do",
        "content_length": 1000000,
        "http_status": 200,
        "serving_cached_dataset": True,
        "final_url": "https://example.test/old",
        "last_refresh_state": "fetch_error",
        "last_refresh_backend": "phoenix",
        "last_refresh_http_status": latest,
    }
    with patch.object(refresh_log, "log_action") as log:
        refresh_log.complete_source_trace(
            "hsreplay_cards_legend_1d", cached, started_monotonic=time.monotonic()
        )
    logged = log.call_args.kwargs
    assert logged["backend"] == "phoenix"
    assert logged["http_status"] == latest
    assert logged["bytes_out"] is None
    assert logged["url"] is None
    assert logged["state"] == "ok"


@pytest.mark.parametrize("observed", [0, -1, True, 900])
def test_local_status_never_becomes_an_upstream_http_code(observed):
    from app.dataset_publication_store import _attach_served_snapshot

    result = {}
    _attach_served_snapshot(result, {}, {"http_status": observed})
    assert result["last_refresh_http_status"] is None


def test_rejected_quality_never_wins_if_diagnostics_fail():
    from app.dataset_publication_store import _attach_served_snapshot

    result = {
        "quality": {"cards": 1},
        "rows_total": 1,
        "error": "failed",
        "stop_reason": "blocked",
    }
    with patch(
        "app.scrapers.quality.quality_metrics", side_effect=ValueError("private")
    ):
        _attach_served_snapshot(result, {"data": {}, "http_status": 200}, dict(result))
    assert "private" not in repr(result)
    assert result["last_refresh_quality"] == {"cards": 1}
    assert result.get("quality") is None and result.get("rows_total") is None
    assert (
        result["http_status"] == 200 and result["cached_quality_error"] == "ValueError"
    )


def test_trace_keeps_fresh_download_unchanged():
    fresh = {
        "state": "ok",
        "backend": "phoenix",
        "content_length": 1123,
        "http_status": 200,
    }
    with patch.object(refresh_log, "log_action") as log:
        refresh_log.complete_source_trace(
            "hsreplay_cards_legend_1d", fresh, started_monotonic=time.monotonic()
        )
    assert log.call_args.kwargs["backend"] == "phoenix"
    assert (
        log.call_args.kwargs["http_status"] == 200
        and log.call_args.kwargs["bytes_out"] == 1123
    )
