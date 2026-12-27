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


MATCHUPS = [
    SOURCE_BY_ID[key]
    for key in (
        "hsguru_matchups_legend",
        "hsguru_matchups_wild_legend",
        "hsguru_matchups_diamond_4to1",
    )
]


@pytest.fixture
def matchup_flow(local, monkeypatch):
    monkeypatch.setattr(
        fetcher,
        "_configured_parsesunix_mode",
        lambda key: "parsesunix" if "matchups" in key else "legacy",
    )
    monkeypatch.setattr(fetcher, "fetch_direct_enabled", lambda: False)
    start = AsyncMock(side_effect=AssertionError("unexpected browser startup"))
    session = Mock(side_effect=AssertionError("unexpected external browser"))
    delay = AsyncMock()
    monkeypatch.setattr(fetcher.PatchrightPool, "get", start)
    monkeypatch.setattr(fetcher, "FlareSolverrSession", session)
    monkeypatch.setattr(fetcher, "_browser_inter_source_delay", delay)
    yield delay
    start.assert_not_awaited()
    session.assert_not_called()
    local.legacy.assert_not_awaited()
    local.paid.assert_not_called()
    local.shadow.assert_not_awaited()
    local.store.assert_not_called()
    phoenix.provider_usage.record_call.assert_not_called()


@pytest.mark.parametrize(
    "cause,stop,failure",
    [
        ("challenge_confirmed", "phoenix_browser_access_pause", "access_blocked"),
        ("access_denied", "phoenix_browser_access_pause", "access_blocked"),
        ("unavailable", "phoenix_browser_service_pause", "upstream_5xx"),
        ("rate_limited", "phoenix_paused", "rate_limited"),
    ],
)
def test_matchup_batch_uses_shared_hold_before_allocating_clients(
    local, matchup_flow, cause, stop, failure
):
    local.exchange.return_value = {
        "version": 1,
        "status": 200,
        "retry_after": {"hsguru.com": 1300},
        "pause_cause": {"hsguru.com": cause},
    }
    results = _serial(MATCHUPS)
    assert [r["source_id"] for r in results] == [s.id for s in MATCHUPS]
    assert all(
        r["stop_reason"] == stop and r["failure_reason_code"] == failure
        for r in results
    )
    assert all(r.get("http_status") is None for r in results)
    local.exchange.assert_called_once_with({"health": True})
    matchup_flow.assert_not_awaited()
    assert local.save.call_count == 3


def test_matchups_and_meta_share_one_local_hold_with_unchanged_dates(
    local, matchup_flow, monkeypatch
):
    before = {
        "fetched_at": PRIOR,
        "backend": "parsesunix",
        "data": {"structured": {"type": "matchups", "rows": [{}]}},
    }
    monkeypatch.setattr(
        parser_control, "load_resolved_public_dataset", lambda _: before
    )
    monkeypatch.setattr(
        fetcher,
        "validate_existing_publication_for_serving",
        lambda *a, **kw: publish_gate.PublishGateResult(True, "", {}),
    )
    monkeypatch.setattr(fetcher, "quality_metrics", lambda *a: {})
    phoenix._remember_pause("hsguru.com", 400, "phoenix_browser_access_pause")
    results = _serial([META, *MATCHUPS, STREAM])
    assert len(results) == 5
    assert all(
        s["fetched_at"] == PRIOR and s["serving_cached_dataset"] for s in results
    )
    assert all(
        s["last_refresh_stop_reason"] == "phoenix_browser_access_pause" for s in results
    )
    assert all(s.get("last_refresh_http_status") is None for s in results)
    local.exchange.assert_not_called()
    matchup_flow.assert_not_awaited()


def test_single_matchup_checks_the_hold_outside_of_the_batch(local, matchup_flow):
    local.exchange.return_value = {
        "version": 1,
        "status": 200,
        "retry_after": {"hsguru.com": 90},
        "pause_cause": {"hsguru.com": "challenge_detected"},
    }
    status = _fetch(MATCHUPS[0])
    assert status["failure_reason_code"] == "access_blocked"
    assert status.get("http_status") is None
    local.exchange.assert_called_once_with({"health": True})


def test_matchup_with_no_hold_keeps_explicit_transport(local, monkeypatch):
    monkeypatch.setattr(fetcher, "_configured_parsesunix_mode", lambda _: "parsesunix")
    local.exchange.return_value = {
        "version": 1,
        "status": 200,
        "retry_after": {"hsreplay.net": 202},
        "pause_cause": {"hsreplay.net": "challenge_confirmed"},
    }
    local.legacy.side_effect = fetcher.ParsesUnixExecutionError("fixture")
    _fetch(MATCHUPS[0])
    local.exchange.assert_called_once_with({"health": True})
    local.legacy.assert_awaited_once()
    local.paid.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        {"status": 503},
        {"status": 200, "version": 2, "retry_after": {}},
        {"status": 200, "version": 1, "retry_after": "private text"},
        {"status": 200, "version": 1, "retry_after": {"hsguru.com": True}},
        {"status": 200, "version": 1, "retry_after": {"hsguru.com": 86401}},
        OSError("private text"),
    ],
)
def test_bad_health_does_not_send_requests_or_fake_a_site_denial(
    local, matchup_flow, bad
):
    if isinstance(bad, Exception):
        local.exchange.side_effect = bad
    else:
        local.exchange.return_value = bad
    result = _fetch(MATCHUPS[1])
    local.exchange.assert_called_once_with({"health": True})
    assert result["failure_reason_code"] in {"transport", "unavailable"}
    assert result.get("http_status") is None
    assert "private" not in repr(result)
    assert "access_denied" not in repr(result)


def test_health_unavailable_is_a_local_failure_not_an_http_result(local):
    local.exchange.side_effect = TimeoutError()
    held = phoenix.shared_public_hold(MATCHUPS[0].fetch_url)
    assert held.local_hold and not held.status_code
    assert held.stop_reason == "phoenix_health_unavailable"
    assert phoenix.batch_stop(held).failure == "unavailable"
    assert phoenix.known_public_hold(MATCHUPS[0].fetch_url) is None


def test_expired_site_hold_rechecks_health_and_never_uses_another_hosts_delay(
    local, monkeypatch
):
    ticks = [1.0]
    monkeypatch.setattr(phoenix, "monotonic", lambda: ticks[0])
    url = MATCHUPS[0].fetch_url
    local.exchange.side_effect = [
        {
            "version": 1,
            "status": 200,
            "retry_after": {"hsguru.com": 11},
            "pause_cause": {"hsguru.com": "access_denied"},
        },
        {"version": 1, "status": 200, "retry_after": {"hsreplay.net": 300}},
    ]
    error = phoenix.shared_public_hold(url)
    assert error.local_hold and error.delay == 11
    assert phoenix.known_public_hold("https://hsreplay.net/arena/") is None
    ticks[0] += 10.1
    assert phoenix.known_public_hold("https://hsguru.com/meta").delay == 1
    ticks[0] += 1
    assert phoenix.shared_public_hold(url) is None
    assert local.exchange.call_count == 2


def test_disabled_phoenix_does_not_change_the_selected_transport(local, monkeypatch):
    monkeypatch.delenv("HS_PHOENIX_SOCKET")
    monkeypatch.setattr(fetcher, "_configured_parsesunix_mode", lambda _: "parsesunix")
    local.legacy.side_effect = fetcher.ParsesUnixExecutionError("fixture")
    _fetch(MATCHUPS[0])
    local.legacy.assert_awaited_once()
    local.exchange.assert_not_called()


def test_explicit_browser_sources_still_keep_delay_across_sites(local, monkeypatch):
    foreign = SOURCE_BY_ID["heartharena_tierlist"]
    phoenix._remember_pause("hsguru.com", 91, "phoenix_browser_access_pause")
    delay = AsyncMock()
    monkeypatch.setattr(fetcher, "_browser_inter_source_delay", delay)
    monkeypatch.setattr(
        fetcher, "fetch_source", AsyncMock(return_value={"state": "ok"})
    )
    _serial([MATCHUPS[0], foreign], pool=False, resolver=False)
    delay.assert_awaited_once()
    local.exchange.assert_not_called()


@pytest.mark.parametrize(
    ("result", "expected", "failure"),
    [
        (
            {
                "status": 200,
                "version": 1,
                "retry_after": {},
                "limit": 20,
                "requests": {"hsguru.com": 20},
            },
            "phoenix_daily_limit",
            "rate_limited",
        ),
        ({"status": 503}, "phoenix_health_unavailable", "unavailable"),
        (TimeoutError(), "phoenix_health_unavailable", "unavailable"),
    ],
)
def test_local_health_failure_survives_preparation_without_a_second_probe(
    local, matchup_flow, result, expected, failure
):
    local.exchange.side_effect = [
        result,
        {"status": 200, "version": 1, "retry_after": {}},
    ]
    (status,) = _serial([MATCHUPS[0]])
    assert status["stop_reason"] == expected
    assert status["failure_reason_code"] == failure
    assert status.get("http_status") is None
    local.exchange.assert_called_once_with({"health": True})


def test_socket_hold_is_scoped_to_its_path_and_only_known_public_hosts(
    local, monkeypatch
):
    phoenix._remember_pause("hsguru.com", 45, "phoenix_browser_access_pause")
    assert phoenix.known_public_hold(MATCHUPS[0].fetch_url)
    assert phoenix.known_public_hold("https://example.com/") is None
    assert phoenix.shared_public_hold("https://example.com/") is None
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/tmp/other-socket")
    assert phoenix.known_public_hold(MATCHUPS[0].fetch_url) is None
    local.exchange.assert_not_called()


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("observed", [False, True])
def test_arena_public_scope_is_recorded_only_for_real_200(
    local, monkeypatch, cached, observed
):
    from app import hsreplay_legendaries_api as legend, hsreplay_package_access as access

    source = SOURCE_BY_ID[access.SOURCE]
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
    failure = legend.ArenaPackageRejected(public_partial=True, call_id=175)
    job = AsyncMock(side_effect=failure)
    verify = Mock(return_value=observed)
    monkeypatch.setattr(legend, "fetch_legendary_groups", job)
    monkeypatch.setattr(access, "open_observed", verify)
    result = _fetch(source)
    _exclusive_failure(local)
    job.assert_awaited_once()
    prefix = "last_refresh_" if cached else ""
    verify.assert_called_once_with(result["last_refresh_at" if cached else "fetched_at"], 175)
    assert result[prefix + "state"] == "quality_error"
    assert result[prefix + "stop_reason"] == (access.PUBLIC_GAP if observed else "phoenix_content_validation")
    assert result[prefix + "failure_reason_code"] == "contract"
    assert result.get(prefix + "http_status") == (200 if observed else None)
    if cached:
        assert result["fetched_at"] == PRIOR and result["serving_cached_dataset"]
    else:
        assert not result.get("serving_cached_dataset")
    assert "usage_call_id" not in repr(result)
    monkeypatch.setattr(access, "load_status", lambda name: result)
    from datetime import UTC, datetime
    assert access._needs_classes(datetime.now(UTC)) is observed
