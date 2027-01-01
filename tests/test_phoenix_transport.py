import asyncio
import sqlite3

import pytest

from app import (
    config,
    firecrawl_backend as cascade,
    hsguru_matchups,
    hsguru_mulligan_store,
    hsguru_streamers_store,
    hsreplay_card_choices_store,
    hsreplay_client,
    hsreplay_mulligan,
    hsreplay_mulligan_store,
    phoenix_transport as phoenix,
    run_recovery,
)
from app.sources import Source

HTML = "https://www.hsguru.com/meta"
JSON = "https://hsreplay.net/analytics/query/list_decks_by_win_rate_v2/"


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/phoenix-transport.sock")
    monkeypatch.setenv("HS_SCRAPE_DO_TOKEN", "test-fixture")
    monkeypatch.setattr(phoenix.provider_usage, "record_call", lambda *a, **kw: 7)
    monkeypatch.setattr(phoenix.provider_usage, "mark_rejected", lambda *a, **kw: None)


def test_no_provider_credentials_or_fallback_even_if_unavailable(monkeypatch):
    assert config.scrape_do_token() is None
    assert hsreplay_client._channel_urls(JSON) == [("phoenix", JSON)]
    monkeypatch.setattr(
        cascade, "_scrape_via_scrape_do", lambda *a, **kw: pytest.fail("paid request")
    )
    src = Source("fixture", HTML, "hsguru", "meta")
    with pytest.raises(phoenix.PhoenixError):
        cascade._scrape_sync(src)
    assert not phoenix.supports("https://hsreplay.net.other.test/query")
    assert not phoenix.supports("https://localhost/query")


def test_content_validation_and_telemetry_are_still_required(monkeypatch):
    attempts = []
    src = Source("fixture", HTML, "hsguru", "meta")

    def exchange(options):
        assert set(options) == {"url", "kind", "timeout_ms", "full_page"}
        return {
            "body": "<table><tr><td>confirmed</td></tr></table>",
            "url": HTML,
            "status": 200,
        }

    monkeypatch.setattr(phoenix, "_exchange", exchange)
    for accepted in (False, True):

        def read():
            return cascade._scrape_sync(
                src,
                headers={"X-Fixture": "unused"},
                formats=["html"],
                brightdata_accept_html=lambda content: "confirmed" in content,
                accept_result=lambda _: accepted,
                attempt_observer=lambda result, ok: attempts.append(
                    (result.backend, ok)
                ),
            )

        if accepted:
            assert read().request_credits == 0
        else:
            with pytest.raises(RuntimeError, match="validation"):
                read()
    assert attempts == [("phoenix", False), ("phoenix", True)]


@pytest.mark.parametrize(
    "reply",
    [
        {"status": 403, "error": "access_denied"},
        {"status": 200, "body": "partial", "url": "https://www.hsguru.com/"},
        {"status": 200, "body": "", "url": JSON},
    ],
)
def test_bad_pages_not_published(monkeypatch, reply):
    monkeypatch.setattr(phoenix, "_exchange", lambda *_: reply)
    with pytest.raises(phoenix.PhoenixError):
        phoenix.read(JSON, kind="json")


def test_replay_validates_and_caps_local_requests(monkeypatch):
    replies = iter([(202, "null"), (200, '{"series":{"data":[1]}}'), (204, "null")])

    def exchange(options):
        status, body = next(replies)
        return {"status": status, "body": body, "url": options["url"]}

    monkeypatch.setattr(phoenix, "_exchange", exchange)

    async def exercise():
        client = hsreplay_mulligan.ScrapeDoClient(credit_cap=3)
        results = [await client.fetch(JSON) for _ in range(4)]
        assert [x.outcome for x in results] == ["processing", "ok", "no_data", "budget"]
        assert client.requests == 3 and client.credits == 0

    asyncio.run(exercise())


def test_auth_stays_in_first_party_client(monkeypatch):
    monkeypatch.setattr(phoenix, "_exchange", lambda *_: pytest.fail("public worker"))

    async def local_fetch(url, **kwargs):
        import httpx

        return httpx.Response(200, json={"is_premium": False})

    monkeypatch.setattr(
        hsreplay_client, "_download_response_direct_unproxied", local_fetch
    )
    assert phoenix.requires_account(JSON + "?LeagueRankRange=LEGEND")
    assert not phoenix.requires_account(JSON + "?LeagueRankRange=BRONZE_THROUGH_GOLD")
    assert asyncio.run(
        phoenix.replay("https://hsreplay.net/api/v1/account/", "fixture")
    ).html


@pytest.mark.parametrize(
    "store,init",
    [
        (hsguru_streamers_store, hsguru_streamers_store.ensure_hsguru_streamers_schema),
        (hsguru_mulligan_store, hsguru_mulligan_store.ensure_hsguru_mulligan_schema),
        (
            hsreplay_card_choices_store,
            hsreplay_card_choices_store.ensure_hsreplay_card_choices_schema,
        ),
        (
            hsreplay_mulligan_store,
            hsreplay_mulligan_store.ensure_hsreplay_mulligan_schema,
        ),
        (hsguru_matchups, hsguru_matchups.ensure_hsguru_matchups_schema),
    ],
)
def test_only_interrupted_ledger_rows_are_closed(store, init):
    with sqlite3.connect(":memory:") as conn:
        init(conn)
        for stamp, state in [
            ("00:00", "running"),
            ("01:00", "ok"),
            ("08:00", "running"),
        ]:
            conn.execute(
                f"insert into {store.RUNS}(started_at,state) values (?,?)",
                (f"2026-12-26T{stamp}:00Z", state),
            )
        now = "2026-12-26T09:00:00Z"
        if store is hsguru_matchups:
            assert run_recovery.reconcile(conn, store.RUNS, now) == 1
        else:
            store.start_run(conn, started_at=now)
        assert run_recovery.reconcile(conn, store.RUNS, now) == 0
        rows = conn.execute(
            f"select state,finished_at from {store.RUNS} order by id limit 3"
        ).fetchall()
        assert rows == [("timed_out", now), ("ok", None), ("running", None)]


def test_cutover_does_not_inherit_already_spent_paid_credits(monkeypatch):
    assert phoenix.request_budget(7, -3, 10) == 7
    assert phoenix.request_budget(7, -3, 2) == 2
    assert phoenix.request_budget(7, 0, 0) == 0
    monkeypatch.delenv("HS_PHOENIX_SOCKET")
    assert phoenix.request_budget(7, -3, 2) == 0


def test_catalog_no_retries_through_other_providers(monkeypatch):
    from app import hsguru_decks as catalog

    calls = []

    async def denied(source, **options):
        calls.append(source.url)
        raise phoenix.PhoenixError("denied", 403)

    monkeypatch.setattr(catalog, "scrape_source_with_options", denied)
    monkeypatch.setattr(
        catalog,
        "fetch_via_flaresolverr",
        lambda *a, **k: pytest.fail("unexpected request"),
    )
    src = Source("fixture", HTML, "hsguru", "decks")
    with pytest.raises(phoenix.PhoenixError):
        asyncio.run(
            catalog._fetch_catalog_page(
                src, max_age_ms=0, wait_ms=0, timeout_ms=5000, prefer_local_solver=True
            )
        )
    assert calls == [HTML]


def test_primary_sites_do_not_depend_on_an_optional_secondary_service():
    from app import fetch_routes

    source = Source("fixture", HTML, "hsguru", "meta")
    assert fetch_routes.source_can_run_without_residential_proxy(source)
    assert not fetch_routes.source_local_route_requires_flaresolverr(
        source, default_backends=["flaresolverr"]
    )


@pytest.mark.parametrize(
    "arg",
    [
        "PlayerInitiative=COIN",
        "player_initiative=FIRST",
        "LeagueRankRange=GOLD&LeagueRankRange=LEGEND",
        "league_rank_range=LEGEND",
    ],
)
def test_account_scoped_dimensions_never_enter_public_transport(arg):
    assert phoenix.requires_account(JSON + "?" + arg)


@pytest.mark.parametrize(
    ("payload", "reason", "stop"),
    [
        (
            {"status": 403, "error": "upstream"},
            "access_denied",
            "phoenix_access_denied",
        ),
        ({"status": 429, "error": "paused"}, "paused", "phoenix_paused"),
        ({"status": 429, "error": "daily_limit"}, "daily_limit", "phoenix_daily_limit"),
        (
            {"status": 502, "error": "browser_error"},
            "browser_error",
            "phoenix_browser_error",
        ),
        ({"status": 504, "error": "timeout"}, "timeout", None),
        ({"status": 500, "error": "private text"}, "upstream", None),
    ],
)
def test_transport_reasons_distinguish_local_refusals(
    monkeypatch, payload, reason, stop
):
    events = []
    monkeypatch.setattr(phoenix, "_exchange", lambda *_: payload)
    monkeypatch.setattr(
        phoenix.provider_usage, "record_call", lambda *a, **kw: events.append(kw)
    )
    with pytest.raises(phoenix.PhoenixError) as caught:
        phoenix.read(HTML, kind="html")
    assert caught.value.reason == reason
    assert caught.value.stop_reason == stop
    assert "private text" not in str(caught.value)
    assert events[0]["reason"] == reason


@pytest.mark.parametrize(
    ("status", "outcome"),
    [(202, "processing"), (204, "no_data"), (403, "denied"), (401, "denied")],
)
def test_first_party_status_survives_transport(monkeypatch, status, outcome):
    import httpx

    async def direct(url, **kwargs):
        response = httpx.Response(status, request=httpx.Request("GET", url))
        response.raise_for_status()
        return response

    monkeypatch.setattr(hsreplay_client, "_download_response_direct_unproxied", direct)
    monkeypatch.setattr(phoenix, "_exchange", lambda *_: pytest.fail("public worker"))
    client = hsreplay_mulligan.ScrapeDoClient(credit_cap=1)
    result = asyncio.run(client.fetch(JSON + "?LeagueRankRange=LEGEND"))
    assert (result.outcome, result.status, result.credits) == (outcome, status, 0)


def test_wild_deck_pool_is_account_scoped_but_public_assemble_is_not():
    from app.hsreplay_assemble import query_url

    assert phoenix.requires_account(
        hsreplay_mulligan.deck_list_url("wild", "bronze_gold")
    )
    assert not phoenix.requires_account(
        hsreplay_mulligan.deck_list_url("standard", "bronze_gold")
    )
    assert not phoenix.requires_account(query_url("wild"))


def test_verified_opponent_breakdowns_stay_with_the_first_party_client(monkeypatch):
    import httpx

    called = []

    async def direct(url, **kwargs):
        called.append(True)
        return httpx.Response(200, json={"ALL": {}, "MAGE": {}})

    monkeypatch.setattr(hsreplay_client, "_download_response_direct_unproxied", direct)
    monkeypatch.setattr(phoenix, "_exchange", lambda *_: pytest.fail("public worker"))
    url = hsreplay_mulligan.mulligan_api_url(
        {
            "deck_id": "sample",
            "format": "standard",
            "rank": "bronze_gold",
            "initiative": "all",
            "period": "current_patch",
        }
    )
    client = hsreplay_mulligan.ScrapeDoClient(
        credit_cap=1, include_opponent_groups=True
    )
    result = asyncio.run(client.fetch(url))
    assert result.outcome == "ok" and "MAGE" in result.payload and called == [True]


def test_replay_rendered_documents_use_the_configured_transport(monkeypatch):
    address = "https://hsreplay.net/battlegrounds/minions/"
    source_html = "<html><h1>Cards</h1><p>" + ("minions " * 750) + "</p></html>"
    calls = []

    def fixture(options):
        calls.append(options["kind"])
        return {"body": source_html, "url": address, "status": 200}

    monkeypatch.setattr(phoenix, "_exchange", fixture)
    html, label = asyncio.run(
        hsreplay_client.fetch_hsreplay_html(address, source_id="fixture")
    )
    markdown, text_label = asyncio.run(
        hsreplay_client.fetch_hsreplay_markdown(address, source_id="fixture")
    )
    assert label == text_label == "hsreplay_phoenix" and calls == ["html", "html"]
    assert html == source_html and "# Cards" in markdown and "<html>" not in markdown
    monkeypatch.setattr(
        phoenix,
        "_exchange",
        lambda *_: {"body": "empty", "url": address, "status": 200},
    )
    with pytest.raises(phoenix.PhoenixError, match="invalid_document"):
        asyncio.run(hsreplay_client.fetch_hsreplay_html(address, source_id="fixture"))


def test_queue_respects_the_single_tab_and_keeps_legacy_limits(monkeypatch):
    from app.hsguru_pages import PageReader

    assert phoenix.job_concurrency(40) == 1
    assert PageReader("fixture", concurrency=5).concurrency == 1
    assert (
        phoenix.page_limit(5, 0) == 0
        and phoenix.page_limit(5, None) == 5
        and phoenix.page_limit(5, 2) == 2
    )
    monkeypatch.delenv("HS_PHOENIX_SOCKET")
    assert phoenix.job_concurrency(40) == 40
    assert PageReader("fixture", concurrency=5).concurrency == 5


def test_a_failed_tab_stops_a_parallel_schedule_after_its_first_denial(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    attempts = []

    async def refused(url):
        attempts.append(True)
        await asyncio.sleep(0)
        raise phoenix.PhoenixError("access_denied", 403)

    result = asyncio.run(
        hsguru_matchups.refresh_hsguru_matchups(
            settings=hsguru_matchups.Settings(concurrency=5), fetch_page=refused
        )
    )
    assert result["stop_reason"] == "phoenix_access_denied"
    assert attempts == [True]


def test_skip_pending_pages_after_domain_refusal():
    from app.hsguru_pages import PageReader

    sent = []

    async def refused(url, validate, render):
        sent.append(url)
        raise phoenix.PhoenixError("access_denied", 403)

    reader = PageReader("sample", fetcher=refused)
    urls = [HTML + f"?page={n}" for n in range(10)]
    assert asyncio.run(reader.read_many(urls, bool)) == dict.fromkeys(urls)
    assert sent == urls[:1]
    summary = reader.summary()
    assert summary["pages_failed"] == 1 and summary["pages_skipped"] == 9
    assert summary["stop_reason"] == "phoenix_access_denied"


@pytest.mark.parametrize(
    "reason,status,pause,expected",
    [
        ("access_denied", 403, "phoenix_paused", "phoenix_access_denied"),
        ("paused", 0, "phoenix_browser_access_pause", "phoenix_browser_access_pause"),
        ("paused", 0, "phoenix_browser_service_pause", "phoenix_browser_service_pause"),
    ],
)
def test_skip_pending_streamer_reads_after_domain_refusal(
    monkeypatch, reason, status, pause, expected
):
    from app.hsguru_streamers import ScrapeDoFetcher
    from concurrent.futures import ThreadPoolExecutor

    sent = []

    def denied(*args, **kwargs):
        sent.append(True)
        raise phoenix.PhoenixError(reason, status, pause_reason=pause)

    monkeypatch.setattr(cascade, "_scrape_sync", denied)

    async def concurrent_reads():
        with ThreadPoolExecutor(max_workers=1) as pool:
            fetch = ScrapeDoFetcher(pool, asyncio.Semaphore(1))
            return await asyncio.gather(
                fetch(HTML, "decks"), fetch(HTML, "live"), return_exceptions=True
            )

    results = asyncio.run(concurrent_reads())
    assert [r.stop_reason for r in results] == [expected] * 2
    assert [r.status_code for r in results] == [status, 0]
    assert sent == [True]


@pytest.mark.parametrize(
    "status,reason,code,kind,retry",
    [
        (429, "upstream", "phoenix_rate_limited", "rate_limited", False),
        (503, "upstream", "phoenix_upstream_unavailable", "upstream_5xx", True),
        (503, "overloaded", "phoenix_overloaded", "unavailable", True),
        (403, "account_http", "phoenix_access_denied", "access_blocked", False),
    ],
)
def test_direct_and_batched_refusals_have_the_same_reason(
    status, reason, code, kind, retry
):
    fault = phoenix.PhoenixError(reason, status)
    assert fault.stop_reason == code
    assert phoenix.batch_stop(fault) == phoenix.BatchStop(code, kind, retry)
    assert phoenix.stop_fields(code) == {
        "stop_reason": code,
        "failure_reason_code": kind,
    }


def test_persist_only_known_stop_labels():
    assert phoenix.stop_fields("phoenix_user_supplied") == {}
    assert phoenix.stop_fields(None) == {}
    assert phoenix.stop_fields("premium_session") == {"stop_reason": "premium_session"}
    assert phoenix.stop_fields("phoenix_request_limit") == {
        "stop_reason": "phoenix_request_limit",
        "failure_reason_code": "rate_limited",
    }
