"""Exercise the actual refresh lifecycle with local responses and no provider I/O."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import fetcher, firecrawl_backend, parser_control, publish_gate
from app import phoenix_transport as phoenix
from app.sources import SOURCE_BY_ID

STREAM = SOURCE_BY_ID["hsguru_streamer_decks_legend_1000"]
META = SOURCE_BY_ID["hsguru_meta_standard_legend"]
HEROES = SOURCE_BY_ID["hsreplay_battlegrounds_heroes"]
PRIOR = "2026-11-10T00:00:00+00:00"


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "test.sock"))
    monkeypatch.setattr(fetcher, "firecrawl_primary_source_ids", lambda: {STREAM.id})
    monkeypatch.setattr(
        fetcher, "firecrawl_fallback_source_ids", lambda: {HEROES.id, META.id}
    )
    monkeypatch.setattr(fetcher, "_configured_parsesunix_mode", lambda _: "legacy")
    monkeypatch.setattr(fetcher, "is_direct_only_candidate_confirmation", lambda: False)
    monkeypatch.setattr(fetcher, "load_status", lambda _: None)
    monkeypatch.setattr(parser_control, "load_resolved_public_dataset", lambda _: None)
    monkeypatch.setattr(fetcher, "log_action", Mock())
    monkeypatch.setattr(fetcher, "ai_review_mode", lambda: "off")
    monkeypatch.setattr(
        fetcher,
        "_review_candidate_with_ai",
        AsyncMock(return_value=(None, False, None)),
    )
    monkeypatch.setattr(
        fetcher, "_diagnose_candidate_with_ai", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(fetcher, "send_telegram_alert", AsyncMock())
    exchange = Mock(return_value={"status": 429, "error": "paused"})
    save = Mock()
    monkeypatch.setattr(phoenix, "_exchange", exchange)
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock(return_value=4))
    monkeypatch.setattr(phoenix.provider_usage, "mark_rejected", Mock())
    monkeypatch.setattr(fetcher, "save_status", save)
    store = Mock(return_value=(False, None, {}))
    monkeypatch.setattr(fetcher, "_save_dataset_with_checks", store)
    legacy = AsyncMock(side_effect=AssertionError("legacy browser must not run"))
    monkeypatch.setattr(fetcher, "_fetch_generic_html", legacy)
    shadow = AsyncMock(side_effect=AssertionError("shadow request must not run"))
    monkeypatch.setattr(fetcher, "fetch_with_parsesunix", shadow)
    paid = Mock(side_effect=AssertionError("no billable requests"))
    monkeypatch.setattr(firecrawl_backend, "_scrape_via_scrape_do", paid)
    return SimpleNamespace(
        exchange=exchange,
        save=save,
        store=store,
        legacy=legacy,
        shadow=shadow,
        paid=paid,
    )


def _fetch(source=STREAM):
    return asyncio.run(fetcher.fetch_source(None, source))


def _exclusive_failure(local):
    local.store.assert_not_called()
    local.paid.assert_not_called()
    local.shadow.assert_not_awaited()
    local.legacy.assert_not_awaited()
    local.save.assert_called_once()


@pytest.mark.parametrize(
    ("response", "stop", "failure"),
    [
        ({"status": 429, "error": "paused"}, "phoenix_paused", "rate_limited"),
        ({"status": 429, "error": "paused", "pause_cause": "challenge_confirmed"},
         "phoenix_browser_access_pause", "access_blocked"),
        ({"status": 429, "error": "paused", "pause_cause": "unavailable"},
         "phoenix_browser_service_pause", "upstream_5xx"),
        (
            {"status": 429, "error": "daily_limit"},
            "phoenix_daily_limit",
            "rate_limited",
        ),
        ({"status": 429}, "phoenix_rate_limited", "rate_limited"),
        ({"status": 403}, "phoenix_access_denied", "access_blocked"),
        ({"status": 401}, "phoenix_access_denied", "access_blocked"),
        ({"status": 503, "error": "overloaded"}, "phoenix_overloaded", "unavailable"),
        ({"status": 502}, "phoenix_upstream", "upstream_5xx"),
        ({"status": 418, "error": "private text"}, "phoenix_upstream", "upstream_4xx"),
    ],
)
def test_primary_refusal_is_terminal(local, response, stop, failure):
    local.exchange.return_value = response
    status = _fetch()
    local.exchange.assert_called_once()
    _exclusive_failure(local)
    assert status["state"] == "fetch_error"
    if response.get("error") in ("paused", "daily_limit", "overloaded"):
        assert status.get("http_status") is None
    else:
        assert status["http_status"] == response["status"]
    assert status["backend"] == status["transport_backend"] == "phoenix"
    assert status["used_residential_proxy"] is False
    assert status["failure_reason_code"] == failure
    assert status["stop_reason"] == stop
    assert "private text" not in repr(status)


@pytest.mark.parametrize("source", [STREAM, META])
@pytest.mark.parametrize("mode", ["legacy", "shadow"])
def test_public_page_keeps_one_route(source, mode, local, monkeypatch):
    monkeypatch.setattr(fetcher, "_configured_parsesunix_mode", lambda _: mode)
    status = _fetch(source)
    local.exchange.assert_called_once()
    _exclusive_failure(local)
    assert status["stop_reason"] == "phoenix_paused"


@pytest.mark.parametrize(
    "bad_clock", [None, "", "garbage", "2999-01-01T00:00:00+00:00", "2026-01-01"]
)
def test_cache_never_inherits_a_failed_attempt_time(local, monkeypatch, bad_clock):
    publication = {
        "backend": "hsreplay_cards_api",
        "http_status": 200,
        "fetched_at": bad_clock,
        "data": {"structured": {"type": "streamer_decks", "rows": [{}]}},
    }
    monkeypatch.setattr(
        parser_control, "load_resolved_public_dataset", lambda _: publication
    )
    monkeypatch.setattr(
        fetcher,
        "validate_existing_publication_for_serving",
        lambda *a, **kw: publish_gate.PublishGateResult(True, "", {}),
    )
    monkeypatch.setattr(fetcher, "quality_metrics", lambda *a: {})
    status = _fetch()
    assert status.get("serving_cached_dataset") is True
    assert status["fetched_at"] is None and status["last_refresh_at"]
    assert status["last_refresh_http_status"] is None
    assert status["last_refresh_backend"] == "phoenix"
    assert status["http_status"] == 200
    _exclusive_failure(local)


def test_recovery_keeps_publication_and_distinct_attempt_time(local, monkeypatch):
    publication = {
        "backend": "scrape_do",
        "fetched_at": PRIOR,
        "http_status": 200,
        "data": {"structured": {"type": "streamer_decks", "rows": [{}]}},
    }
    monkeypatch.setattr(
        parser_control, "load_resolved_public_dataset", lambda _: publication
    )
    monkeypatch.setattr(
        fetcher,
        "validate_existing_publication_for_serving",
        lambda *a, **kw: publish_gate.PublishGateResult(True, "", {}),
    )
    monkeypatch.setattr(fetcher, "quality_metrics", lambda *a: {})
    status = _fetch()
    local.exchange.assert_called_once()
    _exclusive_failure(local)
    assert status["serving_cached_dataset"] and not status["fresh_candidate_published"]
    assert status["state"] == "ok" and status["last_refresh_state"] == "fetch_error"
    assert status["fetched_at"] == PRIOR and status["last_refresh_at"] != PRIOR
    assert (
        status["backend"] == "scrape_do" and status["last_refresh_backend"] == "phoenix"
    )
    assert status["http_status"] == 200 and status.get("last_refresh_http_status") is None
    assert status["last_refresh_stop_reason"] == "phoenix_paused"
    assert status["failure_reason_code"] == "rate_limited"


def test_missing_socket_does_not_open_any_other_route(local):
    local.exchange.side_effect = FileNotFoundError("unnecessary detail")
    status = _fetch()
    _exclusive_failure(local)
    local.exchange.assert_called_once()
    assert status["stop_reason"] == "phoenix_FileNotFoundError"
    assert status["failure_reason_code"] == "transport"
    assert "unnecessary detail" not in repr(status)


def test_failed_validation_preserves_quality_error_and_usage(local):
    local.exchange.return_value = {
        "status": 200,
        "body": "bad",
        "url": STREAM.fetch_url,
    }
    status = _fetch()
    _exclusive_failure(local)
    local.exchange.assert_called_once()
    phoenix.provider_usage.mark_rejected.assert_called_once_with(4)
    assert status["state"] == "quality_error"
    assert status["http_status"] == 200
    assert status["failure_reason_code"] == "contract"
    assert status["stop_reason"] == "phoenix_content_validation"


def test_unexpected_error_does_not_leak_details_or_fall_back(local, monkeypatch):
    monkeypatch.setattr(
        firecrawl_backend,
        "scrape_source",
        AsyncMock(side_effect=RuntimeError("private text")),
    )
    status = _fetch()
    _exclusive_failure(local)
    assert status["stop_reason"] == "phoenix_internal_error"
    assert "private text" not in repr(status)


@pytest.mark.parametrize(
    "status_code, expected", [(403, "access_blocked"), (429, "rate_limited")]
)
def test_api_route_preserves_phoenix_refusal(local, monkeypatch, status_code, expected):
    api = AsyncMock(side_effect=phoenix.PhoenixError("upstream", status_code))
    monkeypatch.setattr(fetcher, "_fetch_hsreplay_api_source", api)
    status = _fetch(HEROES)
    api.assert_awaited_once()
    local.exchange.assert_not_called()
    _exclusive_failure(local)
    assert status["failure_reason_code"] == expected
    assert status["http_status"] == status_code
    assert status["backend"] == "phoenix"


def test_phoenix_html_is_not_structured_api_data(local, monkeypatch):
    from app.scrapers import quality

    monkeypatch.setattr(quality, "validate_parsed_data", lambda *a: (True, "ok"))
    for name in ("phoenix", " Phoenix "):
        result = publish_gate.validate_candidate_for_publish(HEROES, {}, backend=name)
        assert not result.ok and not result.extra["backend_allowed"]
    assert publish_gate.validate_candidate_for_publish(STREAM, {}, backend="phoenix").ok
    assert publish_gate.validate_candidate_for_publish(
        HEROES, {}, backend="hsreplay_api"
    ).ok
    assert fetcher._sanitize_transport_backend("phoenix") == "phoenix"


def test_disabled_socket_keeps_existing_chain(local, monkeypatch):
    monkeypatch.delenv("HS_PHOENIX_SOCKET")
    monkeypatch.setattr(
        firecrawl_backend,
        "scrape_source",
        AsyncMock(side_effect=RuntimeError("fixture")),
    )
    result = asyncio.run(
        fetcher._try_firecrawl_html(STREAM, fetched_at=PRIOR, reason="primary")
    )
    assert result is None
    local.exchange.assert_not_called()
    local.save.assert_not_called()


def test_direct_only_confirmation_never_uses_phoenix(local, monkeypatch):
    monkeypatch.setattr(fetcher, "is_direct_only_candidate_confirmation", lambda: True)
    result = asyncio.run(
        fetcher._try_firecrawl_html(STREAM, fetched_at=PRIOR, reason="primary")
    )
    assert result is None
    local.exchange.assert_not_called()


@pytest.mark.parametrize(
    "filename, fresh",
    [
        ("streamer_decks_norender.html", True),
        ("streamer_decks_empty.html", False),
    ],
)
def test_actual_streamer_parser_through_refresh(local, filename, fresh):
    from pathlib import Path

    path = Path(__file__).parent / "fixtures" / "hsguru_streamers" / filename
    local.exchange.return_value = {
        "status": 200,
        "body": path.read_text(),
        "url": STREAM.fetch_url,
    }
    status = _fetch()
    local.exchange.assert_called_once()
    local.save.assert_called_once()
    local.legacy.assert_not_awaited()
    local.paid.assert_not_called()
    assert status["backend"] == "phoenix"
    assert status["scrape_do_credits_used"] == 0
    assert status["firecrawl_credits_used"] == 0
    if fresh:
        assert status["state"] == "ok"
        local.store.assert_called_once()
        data = local.store.call_args.args[1]
        assert len(data["data"]["structured"]["rows"]) == 4
        assert data["backend"] == "phoenix"
    else:
        assert status["state"] == "quality_error"
        assert status["empty_window_verified"] is True
        local.store.assert_not_called()


def test_explicit_transport_selection_does_not_change(local, monkeypatch):
    local.legacy.side_effect = fetcher.ParsesUnixExecutionError("fixture")
    monkeypatch.setattr(fetcher, "_configured_parsesunix_mode", lambda _: "parsesunix")
    _fetch(META)
    local.legacy.assert_awaited_once()
    local.exchange.assert_not_called()


def _serial(sources, *, pool=True, resolver=True):
    return asyncio.run(
        fetcher._run_browser_phase(
            sources,
            phase="browser_protected",
            client=None,
            proxy_info={},
            use_flaresolverr=resolver,
            use_patchright=pool,
            apply_delay=True,
        )
    )


@pytest.mark.parametrize("source", [STREAM, META])
@pytest.mark.parametrize("pool,resolver", [(True, False), (False, True), (True, True)])
def test_phoenix_can_run_without_unrelated_browser_services(
    local, monkeypatch, source, pool, resolver
):
    start = AsyncMock(side_effect=OSError("other browser unavailable"))
    session = Mock(side_effect=OSError("other service unavailable"))
    delay = AsyncMock()
    monkeypatch.setattr(fetcher.PatchrightPool, "get", start)
    monkeypatch.setattr(fetcher, "fetch_direct_enabled", lambda: False)
    monkeypatch.setattr(fetcher, "FlareSolverrSession", session)
    monkeypatch.setattr(fetcher, "_browser_inter_source_delay", delay)
    results = _serial([source], pool=pool, resolver=resolver)
    assert [r["stop_reason"] for r in results] == ["phoenix_paused"]
    start.assert_not_awaited()
    session.assert_not_called()
    delay.assert_not_awaited()
    local.exchange.assert_called_once()
    _exclusive_failure(local)


def test_one_missing_browser_does_not_block_independent_sources(local, monkeypatch):
    other = SOURCE_BY_ID["heartharena_tierlist"]
    start = AsyncMock(side_effect=OSError("fixture: browser unavailable"))
    delay = AsyncMock()
    monkeypatch.setattr(fetcher.PatchrightPool, "get", start)
    monkeypatch.setattr(fetcher, "_browser_inter_source_delay", delay)
    results = _serial([other, STREAM], resolver=False)
    assert [r["state"] for r in results] == ["fetch_error", "fetch_error"]
    assert results[1]["stop_reason"] == "phoenix_paused"
    local.exchange.assert_called_once()
    start.assert_awaited_once()
    delay.assert_awaited_once()


def test_preserve_browser_pool_reuse_and_spacing_for_other_sources(local, monkeypatch):
    other = SOURCE_BY_ID["heartharena_tierlist"]
    start = AsyncMock()
    delay = AsyncMock()
    monkeypatch.setattr(fetcher.PatchrightPool, "get", start)
    monkeypatch.setattr(fetcher, "_browser_inter_source_delay", delay)
    monkeypatch.setattr(
        fetcher,
        "fetch_source",
        AsyncMock(return_value={"source_id": other.id, "state": "ok"}),
    )
    results = _serial([other, other], resolver=False)
    assert len(results) == 2
    start.assert_awaited_once()
    delay.assert_awaited_once()
    local.exchange.assert_not_called()


@pytest.mark.parametrize("cached", [False, True])
def test_unexpected_rank_never_replaces_public_report(cached, local, monkeypatch):
    from app import hsreplay_client

    source = SOURCE_BY_ID["hsreplay_cards_legend_included_popularity"]
    if cached:
        publication = {
            "source_id": source.id,
            "fetched_at": PRIOR,
            "backend": "hsreplay_cards_api",
            "data": {"structured": {"type": "card_stats", "cards": [{}]}},
        }
        monkeypatch.setattr(
            parser_control, "load_resolved_public_dataset", lambda _: publication
        )
        monkeypatch.setattr(
            fetcher,
            "validate_existing_publication_for_serving",
            lambda *a, **kw: publish_gate.PublishGateResult(True, "", {}),
        )
        monkeypatch.setattr(fetcher, "quality_metrics", lambda *a: {})
    payload = {
        "series": {
            "metadata": {"selected_params": {"LeagueRankRange": "unexpected value"}},
            "data": {"ALL": [{"dbf_id": 69545, "included_popularity": 2.5}]},
        }
    }
    remote = AsyncMock(return_value=payload)
    monkeypatch.setattr(hsreplay_client, "fetch_hsreplay_json", remote)
    status = _fetch(source)
    remote.assert_awaited_once()
    _exclusive_failure(local)
    assert status["failure_reason_code"] == "contract"
    prefix = "last_refresh_" if cached else ""
    assert status[prefix + "state"] == "quality_error"
    assert status[prefix + "backend"] == "hsreplay_cards_api"
    assert status.get(prefix + "http_status") is None
    assert "unexpected value" not in repr(status)
    assert "vicious" not in repr(status)
    assert "phoenix_access_denied" not in repr(status)
    if cached:
        assert status["serving_cached_dataset"] and status["fetched_at"] == PRIOR
        assert status["last_refresh_failure_reason_code"] == "contract"
    else:
        assert not status.get("serving_cached_dataset")


@pytest.mark.parametrize("cached", [False, True])
def test_incomplete_arena_packages_do_not_erase_the_full_prior_snapshot(
    cached, local, monkeypatch
):
    from app import hsreplay_legendaries_api as legends

    source = SOURCE_BY_ID["hsreplay_arena_legendaries"]
    if cached:
        publication = {
            "source_id": source.id,
            "fetched_at": PRIOR,
            "backend": "hsreplay_api",
            "data": {"structured": {"type": "arena_legendary_groups", "groups": [{}] * 127}},
        }
        monkeypatch.setattr(parser_control, "load_resolved_public_dataset", lambda _: publication)
        monkeypatch.setattr(
            fetcher, "validate_existing_publication_for_serving",
            lambda *a, **kw: publish_gate.PublishGateResult(True, "", {}),
        )
        monkeypatch.setattr(fetcher, "quality_metrics", lambda *a: {})
    remote = AsyncMock(return_value={"data": {"ALL": [{"private": "do not log"}]}})
    monkeypatch.setattr(legends, "fetch_hsreplay_json", remote)
    html = AsyncMock(side_effect=AssertionError("unexpected fallback"))
    monkeypatch.setattr(legends, "fetch_legendary_groups_via_firecrawl", html)
    status = _fetch(source)
    html.assert_not_awaited()
    remote.assert_awaited_once_with(legends.LEGENDARIES_API_URL_FREE, source_id=source.id)
    _exclusive_failure(local)
    prefix = "last_refresh_" if cached else ""
    assert status[prefix + "state"] == "quality_error"
    assert status[prefix + "backend"] == "phoenix"
    assert status[prefix + "failure_reason_code"] == "contract"
    assert "vicious" not in repr(status) and "do not log" not in repr(status)
    assert "phoenix_access_denied" not in repr(status)
    if cached:
        assert status["serving_cached_dataset"] and status["fetched_at"] == PRIOR
    else:
        assert not status.get("serving_cached_dataset")


def test_public_package_processing_preserves_the_pending_state_without_html(
    local, monkeypatch
):
    from app import hsreplay_legendaries_api as legends

    source = SOURCE_BY_ID["hsreplay_arena_legendaries"]
    remote = AsyncMock(side_effect=legends.HsReplayQueryProcessingError("private"))
    monkeypatch.setattr(legends, "fetch_hsreplay_json", remote)
    html = AsyncMock(side_effect=AssertionError("unexpected fallback"))
    monkeypatch.setattr(legends, "fetch_legendary_groups_via_firecrawl", html)
    status = _fetch(source)
    html.assert_not_awaited()
    remote.assert_awaited_once()
    _exclusive_failure(local)
    assert status["state"] == "fetch_error"
    assert status["upstream_state"] == "upstream_processing"
    assert status["failure_reason_code"] == "unavailable"
    assert status.get("http_status") is None
    assert "private" not in repr(status)
