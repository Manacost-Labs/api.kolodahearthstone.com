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
        return '{"is_premium":false}'

    monkeypatch.setattr(hsreplay_client, "_download_text_direct_unproxied", local_fetch)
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
