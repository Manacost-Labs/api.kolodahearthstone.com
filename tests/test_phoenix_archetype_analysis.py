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
        assert record["provider_failures_this_run"] == 1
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
