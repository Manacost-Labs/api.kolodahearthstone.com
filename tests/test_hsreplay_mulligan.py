from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from app import hsreplay_mulligan as mulligan
from app import hsreplay_mulligan_store as store
from app.hsreplay_mulligan import FetchResult, Settings

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/hsreplay_mulligan"
# Later than all source times in the trimmed live responses.
NOW = datetime(2026, 10, 25, 13, 0, tzinfo=UTC)
# Trimmed live answers (2026-10-25): COIN/Legend with premium (ALL, MAGE,
# PRIEST groups) and the free Bronze-Gold ALL answer; a Wild deck list.
COIN_LEGEND = json.loads((FIXTURES / "coin_legend.json").read_text())
FREE_ALL = json.loads((FIXTURES / "all_bronze_gold.json").read_text())
DECK_LIST = json.loads((FIXTURES / "deck_list.json").read_text())
DECK = "X3na9THamcly1Gu7wvEG1e"
FIRST_DBF = COIN_LEGEND["ALL"]["cards_by_dbf_id"][0]["dbf_id"]
ONE_DECK = Settings(
    standard_popular_decks=1,
    standard_winrate_decks=0,
    wild_popular_decks=0,
    wild_winrate_decks=0,
    scrape_do_run_credits=500,
    scrape_do_daily_credits=1000,
)


# --- parsing ---------------------------------------------------------------------


def test_parse_keeps_every_opponent_group_and_the_fallback_scope() -> None:
    groups = mulligan.parse_mulligan_payload(
        COIN_LEGEND, cards_by_dbf={FIRST_DBF: {"id": "TLC_100", "name": "Some Card"}}
    )
    assert [group["opponent_class"] for group in groups] == ["ALL", "MAGE", "PRIEST"]
    overall = groups[0]
    assert overall["games"] == 1904 and overall["base_winrate"] == 44.64
    assert overall["scope"] == "deck" and overall["deck_games"] == 1904
    # Too few deck games against Mage: HSReplay answered with the archetype.
    assert groups[1]["scope"] == "archetype" and groups[1]["archetype_games"] == 18646
    first = overall["cards"][0]
    assert first == {
        "dbf_id": FIRST_DBF,
        "card_id": "TLC_100",
        "card_name": "Some Card",
        "keep_percentage": 100.0,
        "opening_hand_winrate": 42.0,
        "winrate_when_drawn": 38.46,
        "winrate_when_played": 39.0,
        "avg_turns_in_hand": 1.66,
        "avg_turn_played_on": 4.29,
    }
    assert len(overall["cards"]) == 17


def test_parse_rejects_answers_without_the_all_group() -> None:
    with pytest.raises(mulligan.PayloadRejected):
        mulligan.parse_mulligan_payload({"detail": "Not found."})
    with pytest.raises(mulligan.PayloadRejected):
        mulligan.parse_mulligan_payload({"ALL": {"cards_by_dbf_id": []}})


def test_content_hash_ignores_recomputed_as_of_and_card_names() -> None:
    groups = mulligan.parse_mulligan_payload(COIN_LEGEND)
    again = mulligan.parse_mulligan_payload(
        COIN_LEGEND, cards_by_dbf={FIRST_DBF: {"id": "X", "name": "Renamed"}}
    )
    for group in again:
        group["as_of"] = "2026-10-26T00:00:00Z"
    assert mulligan.content_hash(groups) == mulligan.content_hash(again)
    again[0]["cards"][0]["keep_percentage"] = 99.0
    assert mulligan.content_hash(groups) != mulligan.content_hash(again)


def test_deck_pool_takes_most_played_then_best_winrate() -> None:
    settings = Settings(
        wild_popular_decks=5, wild_winrate_decks=1, winrate_min_games=1000
    )
    decks, as_of = mulligan.select_decks(
        DECK_LIST, format_name="wild", settings=settings, archetype_names={}
    )
    assert as_of == DECK_LIST["as_of"]
    assert [deck["pick_reason"] for deck in decks] == ["popular"] * 5 + ["winrate"]
    assert decks[0]["deck_id"] == DECK and decks[0]["total_games"] == 10268
    # The best winrate outside the top five by games (66.39 % over 4,484 games).
    assert decks[5]["deck_id"] == "zwTGrKfknP4P3y1JkrlIkd"
    assert decks[0]["archetype_name"] == "Other Paladin"
    assert [deck["position"] for deck in decks] == list(range(6))


def test_plan_has_every_initiative_and_period_and_marks_the_free_slice() -> None:
    planned = mulligan.plan_targets(
        [
            {"deck_id": DECK, "format": "standard", "rank": "bronze_gold"},
            {"deck_id": DECK, "format": "wild", "rank": "legend"},
        ]
    )
    assert len(planned) == 18
    free = [t for t in planned if not t["premium"]]
    assert {(t["rank"], t["initiative"]) for t in free} == {("bronze_gold", "all")}
    assert len(free) == 3
    assert {t["tier"] for t in planned if t["format"] == "wild"} == {3}
    url = mulligan.mulligan_api_url(free[0])
    assert parse_qs(urlsplit(url).query) == {
        "shortid": [DECK],
        "game_type_filter": ["RANKED_STANDARD"],
        "league_rank_range": ["BRONZE_THROUGH_GOLD"],
        "player_initiative": ["ALL"],
        "time_range": [mulligan.PERIODS[free[0]["period"]]],
    }


def test_default_plan_fits_the_daily_scrape_do_budget() -> None:
    settings = Settings()
    pool = [
        {
            "deck_id": f"deck{format_name}{rank}{index:04d}",
            "format": format_name,
            "rank": rank,
        }
        for format_name in mulligan.FORMATS
        for rank in mulligan.RANKS
        for index in range(
            settings.standard_popular_decks + settings.standard_winrate_decks
            if format_name == "standard"
            else settings.wild_popular_decks + settings.wild_winrate_decks
        )
    ]
    estimate = mulligan.estimate_plan(pool)
    runs_per_day = 8  # one session probe per run
    per_day = (
        estimate["mulligan_requests_per_day_by_ttl"]
        + estimate["deck_list_requests_per_day"]
        + runs_per_day
    )
    assert estimate["targets"] == 72 * 9
    assert 120 <= per_day <= settings.scrape_do_daily_credits


def test_settings_cap_concurrency_at_five(monkeypatch) -> None:
    monkeypatch.setenv("HS_HSREPLAY_MULLIGAN_CONCURRENCY", "40")
    assert Settings.from_env().concurrency == 5


# --- Scrape.do classification ------------------------------------------------------


class _Scrape:
    def __init__(self, html: str, status: int = 200, cost: int = 1) -> None:
        self.html = html
        self.status_code = status
        self.request_cost = cost


def _empty_body(backend: Any, status: int) -> Exception:
    return backend.ScrapeDoContentError(
        "Scrape.do returned an empty body",
        scrape=backend.ScrapeDoScrape(
            html="",
            status_code=status,
            final_url="https://hsreplay.net/",
            request_cost=1,
            credits_remaining=None,
            super_proxy=False,
        ),
    )


@pytest.mark.parametrize(
    ("raised", "outcome", "credits"),
    [
        ("rotation", "denied", 0),
        ("forbidden", "denied", 0),
        ("bad_request", "unsupported", 0),
        ("account", "account", 0),
        ("no_content", "no_data", 1),
        # 2026-10-25 live: a cold CURRENT_PATCH query answers 202 with no body.
        ("processing_empty", "processing", 1),
        ("empty_ok", "error", 1),
        ("transient", "error", 0),
    ],
)
def test_scrape_do_errors_are_classified(monkeypatch, raised, outcome, credits) -> None:
    from app import scrape_do_backend as backend

    errors = {
        "rotation": backend.ScrapeDoTransientError(
            'Scrape.do HTTP 502: {"StatusCode":502,"ErrorType":"ROTATION_FAILED"}',
            status_code=502,
        ),
        "forbidden": backend.ScrapeDoRequestError("HTTP 403", status_code=403),
        "bad_request": backend.ScrapeDoRequestError("HTTP 400", status_code=400),
        "account": backend.ScrapeDoAccountError("HTTP 401", status_code=401),
        "no_content": _empty_body(backend, 204),
        "transient": backend.ScrapeDoTransientError("HTTP 429", status_code=429),
        "processing_empty": _empty_body(backend, 202),
        "empty_ok": _empty_body(backend, 200),
    }

    async def scrape(url: str, **kwargs: Any):
        raise errors[raised]

    monkeypatch.setattr(backend, "scrape_url", scrape)
    client = mulligan.ScrapeDoClient(credit_cap=5)
    result = asyncio.run(client.fetch(mulligan.ACCOUNT_API))
    assert (result.outcome, result.credits) == (outcome, credits)
    assert client.credits == credits and client.requests == 1


def test_scrape_do_call_sends_the_session_cookie_and_spots_processing(
    monkeypatch,
) -> None:
    from app import hsreplay_client
    from app import scrape_do_backend as backend

    seen: dict[str, Any] = {}
    bodies = iter(
        [
            _Scrape('{"msg": "Query is processing. Try again later."}', status=202),
            _Scrape(json.dumps(FREE_ALL)),
        ]
    )

    async def scrape(url: str, **kwargs: Any):
        seen.update(kwargs)
        return next(bodies)

    monkeypatch.setattr(backend, "scrape_url", scrape)
    monkeypatch.setattr(
        hsreplay_client, "_hsreplay_cookie_header", lambda: "sessionid=s"
    )
    client = mulligan.ScrapeDoClient(credit_cap=5)
    first = asyncio.run(client.fetch("https://hsreplay.net/api/v1/mulligan/?shortid=x"))
    second = asyncio.run(
        client.fetch("https://hsreplay.net/api/v1/mulligan/?shortid=x")
    )
    assert first.outcome == "processing" and second.outcome == "ok"
    assert second.payload["ALL"]["num_games"] == FREE_ALL["ALL"]["num_games"]
    assert seen["render"] is False and seen["headers"]["Cookie"] == "sessionid=s"
    assert client.credits == 2


def test_client_never_exceeds_concurrency_or_credit_cap() -> None:
    state = {"now": 0, "max": 0}

    async def call(url: str) -> FetchResult:
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        await asyncio.sleep(0.01)
        state["now"] -= 1
        return FetchResult("ok", payload={}, credits=1)

    async def run() -> list[FetchResult]:
        client = mulligan.ScrapeDoClient(credit_cap=7, concurrency=3, call=call)
        return await asyncio.gather(*(client.fetch(f"u{i}") for i in range(12)))

    results = asyncio.run(run())
    assert state["max"] == 3
    assert sum(result.outcome == "ok" for result in results) == 7
    assert sum(result.outcome == "budget" for result in results) == 5


# --- refresh -----------------------------------------------------------------------


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        "app.cards_index.cards_by_dbfid",
        lambda: {FIRST_DBF: {"id": "TLC_100", "name": "Some Card"}},
    )
    monkeypatch.setattr(
        "app.hsreplay_client._hsreplay_cookie_header", lambda: "sessionid=s"
    )
    alerts: list[tuple[str, str]] = []

    async def alert(source_id: str, state: str, detail: str, url: str) -> None:
        alerts.append((state, detail))

    monkeypatch.setattr("app.fetcher.send_telegram_alert", alert)
    return alerts


class FakeHsReplay:
    """Routes HSReplay URLs to canned answers and records every call."""

    def __init__(
        self,
        *,
        account: FetchResult | None = None,
        premium: FetchResult | None = None,
        overrides: dict[tuple[str, str, str], list[FetchResult]] | None = None,
    ) -> None:
        self.account = account or FetchResult(
            "ok", payload={"is_premium": True}, credits=1
        )
        self.premium = premium or FetchResult("ok", payload=COIN_LEGEND, credits=1)
        self.overrides = overrides or {}
        self.calls: list[str] = []

    async def __call__(self, url: str) -> FetchResult:
        self.calls.append(url)
        if url == mulligan.ACCOUNT_API:
            return self.account
        if url.startswith(mulligan.DECK_LIST_API):
            return FetchResult("ok", payload=DECK_LIST, credits=1)
        query = {key: value[0] for key, value in parse_qs(urlsplit(url).query).items()}
        key = (
            query["league_rank_range"],
            query["player_initiative"],
            query["time_range"],
        )
        if self.overrides.get(key):
            result = self.overrides[key].pop(0)
        elif key[:2] == ("BRONZE_THROUGH_GOLD", "ALL"):
            result = FetchResult("ok", payload=FREE_ALL, credits=1)
        else:
            result = self.premium
        # These two reusable bodies represent many requests. Echo the actual
        # test query on them only, leaving explicit negative cases untouched.
        if result.payload is COIN_LEGEND or result.payload is FREE_ALL:
            selected = {
                **result.payload["metadata"]["selected_params"],
                "LeagueRankRange": key[0],
                "PlayerInitiative": key[1],
                "TimeRange": key[2],
                "GameType": query["game_type_filter"],
                "shortid": query["shortid"],
            }
            meta = {**result.payload["metadata"], "selected_params": selected}
            return replace(result, payload={**result.payload, "metadata": meta})
        return result

    def mulligan_calls(self) -> list[str]:
        return [url for url in self.calls if url.startswith(mulligan.MULLIGAN_API)]


def _refresh(fake: FakeHsReplay, *, settings: Settings = ONE_DECK, now=NOW, **kwargs):
    return asyncio.run(
        mulligan.refresh_hsreplay_mulligan(
            settings=settings, call_json=fake, now=now, **kwargs
        )
    )


def _rows(table: str) -> list[dict[str, Any]]:
    from app.db import get_db_connection

    conn = get_db_connection()
    try:
        return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]
    finally:
        conn.close()


def test_refresh_collects_every_slice_with_premium_breakdown(isolated) -> None:
    fake = FakeHsReplay(
        overrides={
            ("DIAMOND", "COIN", "CURRENT_EXPANSION"): [
                FetchResult("no_data", credits=1)
            ],
            ("LEGEND", "FIRST", "CURRENT_PATCH"): [
                FetchResult("processing", status=202, credits=1)
            ],
        }
    )
    result = _refresh(fake)

    assert result["state"] == "ok" and result["published"], result
    assert result["premium_session"]["state"] == "ok"
    # Wild pools are empty in this configuration; four Standard ranks x one deck.
    assert result["decks"] == 4 and result["targets"] == 36
    assert result["attempted"] == 36 and result["failed"] == 0
    assert result["no_data"] == 1 and result["changed"] == 34
    # A query HSReplay is still computing (202) is deferred, not a failure.
    assert result["processing"] == 1
    # 1 probe + 8 deck lists + 36 slices; no same-run re-poll.
    assert result["requests"] == len(fake.calls) == 45
    assert result["scrape_do_credits"] == 45
    snapshots = _rows(store.SNAPSHOTS)
    assert len(snapshots) == 34
    groups = _rows(store.GROUPS)
    assert {row["opponent_class"] for row in groups} == {"ALL", "MAGE", "PRIEST"}
    run = _rows(store.RUNS)[-1]
    assert run["premium_state"] == "ok" and run["scrape_do_credits"] == 45
    deferred = [row for row in _rows(store.TARGETS) if row["state"] == "processing"]
    # Retried after an hour, then 2, 4 ... 24 hours while it keeps answering 202.
    assert len(deferred) == 1 and deferred[0]["consecutive_failures"] == 1
    assert deferred[0]["next_attempt_after"] == (NOW + timedelta(hours=1)).isoformat()

    # After the longest TTL (expansion window, tier 2: 14 days) every slice is
    # due again; identical answers add no snapshot.
    again = _refresh(FakeHsReplay(), now=NOW + timedelta(days=15))
    # The 204 slice and the computed 202 slice have data now.
    assert again["unchanged"] == 34 and again["changed"] == 2
    assert len(_rows(store.SNAPSHOTS)) == 36


def test_daily_cap_counts_earlier_runs_of_the_same_utc_day(isolated) -> None:
    capped = Settings(**{**ONE_DECK.__dict__, "scrape_do_daily_credits": 20})
    first = _refresh(FakeHsReplay(), settings=capped)
    assert (
        first["scrape_do_credits"] == 20 and first["stop_reason"] == "scrape_do_budget"
    )
    assert first["targets_due_after_run"] == 36 - 11
    second = _refresh(FakeHsReplay(), settings=capped, now=NOW + timedelta(hours=3))
    assert second["requests"] == 0 and second["stop_reason"] == "scrape_do_budget"
    tomorrow = _refresh(FakeHsReplay(), settings=capped, now=NOW + timedelta(days=1))
    assert tomorrow["scrape_do_credits"] == 20


def test_rejected_session_skips_premium_alerts_and_answers_explicitly(isolated) -> None:
    fake = FakeHsReplay(account=FetchResult("denied", status=502))
    result = _refresh(fake)

    assert result["premium_session"]["state"] == "denied"
    assert result["state"] == "partial" and result["published"]
    # Only Standard Bronze-Gold is listed and only its ALL slices are read.
    assert result["decks"] == 1 and result["skipped_premium"] == 6
    assert len(fake.mulligan_calls()) == 3
    assert all("player_initiative=ALL" in url for url in fake.mulligan_calls())
    assert [state for state, _ in isolated] == [mulligan.PREMIUM_ALERT_STATE]

    from app.storage import load_status

    status = load_status(mulligan.SOURCE_ID)
    assert status["state"] == "partial"
    assert "PREMIUM SESSION DENIED" in status["detail"]
    assert status["premium_session"]["state"] == "denied"

    from app.main import app

    client = TestClient(app)
    premium = client.get(
        "/v1/hsreplay/mulligan",
        params={"deck": DECK, "rank": "bronze_gold", "initiative": "coin"},
    )
    assert premium.status_code == 503, premium.text
    assert premium.json()["detail"]["premium_session"]["state"] == "denied"
    free = client.get(
        "/v1/hsreplay/mulligan", params={"deck": DECK, "rank": "bronze_gold"}
    )
    assert free.status_code == 200, free.text
    assert free.json()["data"]["premium_session"]["state"] == "denied"
    # The free answer has no class split: say why instead of an empty list.
    split = client.get(
        "/v1/hsreplay/mulligan",
        params={"deck": DECK, "rank": "bronze_gold", "opponent_class": "MAGE"},
    )
    assert split.status_code == 503 and "premium" in split.text
    coverage = client.get("/v1/hsreplay/mulligan/coverage").json()["data"]
    assert coverage["premium_session"]["state"] == "denied"


def test_an_inconclusive_probe_keeps_a_rejected_session(isolated) -> None:
    _refresh(FakeHsReplay(account=FetchResult("denied", status=502)))
    # Next run: the probe cannot decide (transport error); premium stays skipped.
    fake = FakeHsReplay(account=FetchResult("error", detail="http_429"))
    result = _refresh(fake, now=NOW + timedelta(days=3))
    assert result["premium_session"]["state"] == "denied"
    assert "kept: session probe inconclusive" in result["premium_session"]["detail"]
    assert all("player_initiative=ALL" in url for url in fake.mulligan_calls())
    # A conclusive probe restores premium collection.
    restored = _refresh(FakeHsReplay(), now=NOW + timedelta(days=6))
    assert restored["premium_session"]["state"] == "ok"
    assert restored["skipped_premium"] == 0 and restored["decks"] == 4


def test_premium_refusals_mid_run_trip_the_session_status(isolated) -> None:
    fake = FakeHsReplay(premium=FetchResult("denied", status=502))
    result = _refresh(
        fake, settings=Settings(**{**ONE_DECK.__dict__, "concurrency": 1})
    )

    assert result["premium_session"]["state"] == "denied"
    assert result["state"] == "partial"
    assert result["outcomes"]["denied"] == mulligan.PREMIUM_DENIAL_THRESHOLD
    assert result["skipped_premium"] == 33 - mulligan.PREMIUM_DENIAL_THRESHOLD
    assert len(isolated) == 1 and "refused 3 premium" in isolated[0][1]
    denied = [row for row in _rows(store.TARGETS) if row["state"] == "premium_denied"]
    # A refused session is not the slice's fault: no failure backoff growth.
    assert denied and all(row["consecutive_failures"] == 0 for row in denied)


# --- read API ------------------------------------------------------------------------


@pytest.fixture()
def client(isolated):
    _refresh(
        FakeHsReplay(
            overrides={
                ("LEGEND", "FIRST", "CURRENT_PATCH"): [
                    FetchResult("processing", status=202, credits=1)
                ]
            }
        )
    )
    from app.main import app

    return TestClient(app)


def test_mulligan_endpoint_contract(client) -> None:
    response = client.get(
        "/v1/hsreplay/mulligan",
        params={
            "deck": DECK,
            "format": "standard",
            "rank": "legend",
            "initiative": "coin",
            "period": "last_30_days",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (
        body["meta"]["source_id"] == "hsreplay_mulligan" and body["meta"]["count"] == 17
    )
    data = body["data"]
    assert data["source"] == "hsreplay" and data["premium"] is True
    assert data["games"] == 1904 and data["scope"] == "deck"
    assert data["opponent_classes"] == ["any", "MAGE", "PRIEST"]
    assert data["deck"]["player_class"] == "PALADIN"
    assert data["deck"]["archetype_name"] == "Other Paladin"
    first = data["rows"][0]
    assert first["card_name"] == "Some Card" and first["dbf_id"] == FIRST_DBF
    assert first["opening_hand_impact"] == round(42.0 - 44.64, 2)
    assert "position" not in first and "opponent_class" not in first
    assert data["source_url"].startswith(f"https://hsreplay.net/decks/{DECK}/#")
    assert data["premium_session"]["state"] == "ok"

    mage = client.get(
        "/v1/hsreplay/mulligan",
        params={
            "deck": DECK,
            "rank": "legend",
            "initiative": "coin",
            "opponent_class": "MAGE",
        },
    ).json()["data"]
    assert mage["scope"] == "archetype" and mage["games"] == 18646
    missing = client.get(
        "/v1/hsreplay/mulligan",
        params={"deck": DECK, "rank": "legend", "opponent_class": "ROGUE"},
    )
    assert missing.status_code == 404
    unknown = client.get("/v1/hsreplay/mulligan", params={"deck": "Nope12345678"})
    assert unknown.status_code == 404 and "/v1/hsreplay/mulligan/decks" in unknown.text
    computing = client.get(
        "/v1/hsreplay/mulligan",
        params={"deck": DECK, "initiative": "first", "period": "current_patch"},
    )
    assert computing.status_code == 404 and "still computing" in computing.text
    invalid = client.get("/v1/hsreplay/mulligan", params={"deck": DECK, "rank": "top"})
    assert invalid.status_code == 422


def test_decks_slices_history_and_coverage(client) -> None:
    decks = client.get(
        "/v1/hsreplay/mulligan/decks", params={"format": "standard"}
    ).json()
    assert decks["meta"]["count"] == 4
    assert {row["rank"] for row in decks["data"]} == set(mulligan.RANKS)
    # Each row carries the deck as [dbf id, count] pairs, the same cards the
    # slice answer stores as a JSON string in data.deck.deck_list.
    slice_deck = client.get(
        "/v1/hsreplay/mulligan", params={"deck": DECK, "rank": "bronze_gold"}
    ).json()["data"]["deck"]
    expected = json.loads(slice_deck["deck_list"])
    assert expected and all(len(pair) == 2 for pair in expected)
    for row in decks["data"]:
        assert row["deck_list"] == expected
    # Legend has one slice HSReplay is still computing.
    assert {row["rank"]: row["slices_with_data"] for row in decks["data"]} == {
        "legend": 8,
        "diamond_4to1": 9,
        "diamond": 9,
        "bronze_gold": 9,
    }

    slices = client.get("/v1/hsreplay/mulligan/slices", params={"deck": DECK}).json()
    assert slices["meta"]["count"] == 36
    assert sum(not row["premium"] for row in slices["data"]) == 3

    history = client.get(
        "/v1/hsreplay/mulligan/history",
        params={"deck": DECK, "rank": "legend", "card": str(FIRST_DBF)},
    ).json()["data"]
    assert len(history["points"]) == 1
    assert history["points"][0]["card"]["keep_percentage"] == 100.0

    coverage = client.get("/v1/hsreplay/mulligan/coverage")
    assert coverage.status_code == 200
    assert "no-store" in coverage.headers.get("cache-control", "")
    report = coverage.json()["data"]
    assert report["runs"][0]["requests"] == 45
    assert report["settings"]["concurrency"] == 5


def test_graphql_uses_the_same_resolver(monkeypatch, client) -> None:
    from app.db import get_db_connection

    selector = mulligan.Selector(
        deck_id=DECK,
        format_name=None,
        rank="legend",
        initiative="coin",
        period="last_30_days",
    )
    conn = get_db_connection()
    try:
        found = mulligan._load_slice(conn, selector)
    finally:
        conn.close()

    class Fake:
        async def hsreplay_mulligan(self, **selector: Any) -> dict[str, Any]:
            assert selector["initiative"] == "coin"
            return found

    monkeypatch.setattr("app.graphql_api.router.get_graphql_repository", lambda: Fake())
    response = client.post(
        "/v1/",
        json={
            "query": f'{{ hsreplayMulligan(deck: "{DECK}", rank: "legend", '
            'initiative: "coin") }'
        },
        follow_redirects=True,
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["hsreplayMulligan"] == mulligan.get_mulligan(
        selector
    )

    bad = client.post(
        "/v1/",
        json={"query": f'{{ hsreplayMulligan(deck: "{DECK}", rank: "top") }}'},
        follow_redirects=True,
    )
    assert bad.json()["errors"][0]["extensions"]["code"] == "VALIDATION_ERROR"


def test_graphql_reports_a_rejected_premium_session(monkeypatch, client) -> None:
    found = {
        "premium_session": {
            "state": "denied",
            "checked_at": NOW.isoformat(),
            "detail": "x",
        },
        "target": {
            "deck_id": DECK,
            "format": "standard",
            "rank": "legend",
            "initiative": "coin",
            "period": "last_30_days",
            "premium": 1,
            "state": "premium_denied",
        },
        "snapshot": None,
    }

    class Fake:
        async def hsreplay_mulligan(self, **selector: Any) -> dict[str, Any]:
            return found

    monkeypatch.setattr("app.graphql_api.router.get_graphql_repository", lambda: Fake())
    response = client.post(
        "/v1/",
        json={"query": f'{{ hsreplayMulligan(deck: "{DECK}", initiative: "coin") }}'},
        follow_redirects=True,
    )
    error = response.json()["errors"][0]
    assert error["extensions"]["code"] == "PREMIUM_SESSION_UNAVAILABLE"
    assert error["extensions"]["premiumSession"]["state"] == "denied"

    for fields, outcome in (
        ({"http_status": 403}, "blocked"),
        ({"local_hold": True, "http_status": None}, "paused"),
    ):
        view = mulligan.premium_session_from_run({
            "detail": {"premium": {"state": "denied", "failure_reason_code": "access_blocked", **fields}},
        })
        found["premium_session"] = view
        response = client.post(
            "/v1/",
            json={"query": f'{{ hsreplayMulligan(deck: "{DECK}", initiative: "coin") }}'},
            follow_redirects=True,
        )
        error = response.json()["errors"][0]
        assert error["extensions"]["premiumSession"] == view
        assert outcome in error["message"]


# --- PostgreSQL mirror and timer contracts ---------------------------------------------


def test_postgres_migration_mirrors_sqlite_columns_and_types() -> None:
    sql = (ROOT / "platform/sql/019_hsreplay_mulligan.sql").read_text()
    conn = sqlite3.connect(":memory:")
    store.ensure_hsreplay_mulligan_schema(conn)
    expected_type = {"INTEGER": "bigint", "REAL": "real", "TEXT": "text"}
    for table in store.TABLES:
        block = re.search(
            rf"CREATE TABLE IF NOT EXISTS analytics\.{table} \((.*?)\n\);",
            sql,
            re.DOTALL,
        )
        assert block, table
        pg_columns = [
            line.strip().rstrip(",").split()[:2]
            for line in block.group(1).strip().splitlines()
        ]
        sqlite_columns = [
            (row[1], row[2]) for row in conn.execute(f"PRAGMA table_info({table})")
        ]
        assert [name for name, _ in pg_columns] == [
            name for name, _ in sqlite_columns
        ], table
        for (name, pg_type), (_name, sqlite_type) in zip(
            pg_columns, sqlite_columns, strict=True
        ):
            assert pg_type == (
                "jsonb" if name.endswith("_json") else expected_type[sqlite_type]
            ), (table, name)
        assert "id bigint PRIMARY KEY" in block.group(1)


def test_analytics_delta_contract_lists_every_table() -> None:
    stage = (ROOT / "platform/scripts/stage-analytics.py").read_text()
    merge = (ROOT / "platform/scripts/merge-analytics.sql").read_text()
    shadow = (ROOT / "platform/tests/incremental-shadow.test.py").read_text()
    for table in store.TABLES:
        assert f"'{table}'" in stage and f"'{table}'" in merge
        assert f'"{table}"' in shadow
        # Pool and targets update in place and snapshots age out: never append-only.
        assert f"'{table}'" not in stage.split("APPEND_ONLY")[1].split(")")[0]


def test_systemd_timer_matches_the_schedule_inventory() -> None:
    from app.parser_control_schedule import _SCHEDULES

    spec = next(spec for spec in _SCHEDULES if spec.id == "refresh-hsreplay-mulligan")
    timer = (ROOT / "systemd" / spec.systemd_unit).read_text()
    service = (
        ROOT / "systemd" / spec.systemd_unit.replace(".timer", ".service")
    ).read_text()
    assert all(f"OnCalendar={value}" in timer for value in spec.on_calendar)
    assert len(spec.local_times) == 8
    assert (
        "refresh-hsreplay-mulligan --scheduled --schedule-id refresh-hsreplay-mulligan"
        in service
    )


def test_no_fresh_timestamp_without_a_completed_slice(isolated) -> None:
    from app.storage import load_dataset, load_status

    capped = Settings(**{**ONE_DECK.__dict__, "scrape_do_daily_credits": 20})
    run = _refresh(FakeHsReplay(), settings=capped)
    assert run["published"]
    original = load_dataset("hsreplay_mulligan")
    late = NOW + timedelta(hours=3)
    second = _refresh(FakeHsReplay(), settings=capped, now=late)
    assert not second["published"] and second["state"] == "partial"
    assert load_dataset("hsreplay_mulligan") == original
    status = load_status("hsreplay_mulligan")
    assert (
        status["serving_cached_dataset"]
        and status["last_refresh_at"] == late.isoformat()
    )
    assert second["fetched_at"] == status["fetched_at"] == original["fetched_at"]


def test_phoenix_never_replaces_class_groups_with_anonymous_totals(
    isolated, monkeypatch
):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    full = FakeHsReplay(
        overrides={
            ("BRONZE_THROUGH_GOLD", "ALL", "CURRENT_PATCH"): [
                FetchResult("ok", payload=COIN_LEGEND)
            ]
        }
    )
    first = _refresh(full)
    assert first["published"]

    def current_free():
        return next(
            r
            for r in _rows(store.TARGETS)
            if r["rank"] == "bronze_gold"
            and r["initiative"] == "all"
            and r["period"] == "current_patch"
        )

    original = current_free()
    assert (
        len(
            [
                r
                for r in _rows(store.GROUPS)
                if r["snapshot_id"] == original["latest_snapshot_id"]
            ]
        )
        > 1
    )
    limited = FakeHsReplay(account=FetchResult("error"))
    later = _refresh(limited, now=NOW + timedelta(days=14))
    assert later["skipped_premium"] >= 34 and later["state"] == "partial"
    assert current_free()["latest_snapshot_id"] == original["latest_snapshot_id"]
    assert current_free()["last_success_at"] == original["last_success_at"]
    assert all("LEGEND" not in url and "DIAMOND" not in url for url in limited.calls)


def test_phoenix_rejects_lost_opponent_splits_even_after_successful_probe(
    isolated, monkeypatch
):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    first = _refresh(FakeHsReplay())
    assert first["published"]
    old = {
        r["id"]: r["latest_snapshot_id"] for r in _rows(store.TARGETS) if r["premium"]
    }
    result = _refresh(
        FakeHsReplay(premium=FetchResult("ok", payload=FREE_ALL)),
        now=NOW + timedelta(days=15),
    )
    assert result["failed"] > 0
    assert {
        r["id"]: r["latest_snapshot_id"] for r in _rows(store.TARGETS) if r["premium"]
    } == old


def test_an_older_source_date_cannot_replace_groups_or_pools(isolated, monkeypatch):
    assert _refresh(FakeHsReplay())["published"]
    before = _rows(store.DECKS)
    previous = {r["id"]: r["last_success_at"] for r in _rows(store.TARGETS)}
    for payload in (FREE_ALL, COIN_LEGEND):
        monkeypatch.setitem(payload["ALL"], "as_of", "2021-01-01T00:00:00Z")
    monkeypatch.setitem(DECK_LIST, "as_of", "2021-01-01T00:00:00Z")
    result = _refresh(FakeHsReplay(), now=NOW + timedelta(days=15))
    assert _rows(store.DECKS) == before
    assert result["failed"] and not result["published"]
    assert {r["id"]: r["last_success_at"] for r in _rows(store.TARGETS)} == previous


def test_204_preserves_history_without_serving_old_groups_as_a_fresh_slice(isolated):
    assert _refresh(FakeHsReplay())["published"]
    row = next(r for r in _rows(store.TARGETS) if r["premium"])
    previous = row["latest_snapshot_id"]
    assert previous is not None
    empty = FetchResult("no_data", status=204)
    result = _refresh(FakeHsReplay(premium=empty), now=NOW + timedelta(days=2))
    assert result["no_data"]
    targets = [r for r in _rows(store.TARGETS) if r["state"] == "no_data"]
    assert targets and all(t["latest_snapshot_id"] is None for t in targets)
    assert any(r["id"] == previous for r in _rows(store.SNAPSHOTS))


def test_phoenix_deck_pool_pause_stops_without_reading_old_targets(
    isolated, monkeypatch
):
    from app import phoenix_transport as phoenix
    from app.storage import load_dataset, load_status

    prior = _refresh(FakeHsReplay())
    published = load_dataset(mulligan.SOURCE_ID)
    assert prior["published"]
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    calls = []

    async def offline(url, *args, **kwargs):
        calls.append(url)
        if url == mulligan.ACCOUNT_API:
            return phoenix.Page('{"is_premium": true}', 200, url)
        raise phoenix.PhoenixError("paused", 429)

    monkeypatch.setattr(phoenix, "replay", offline)
    result = _refresh(None, now=NOW + timedelta(days=3))
    # The account check reached its endpoint. The deferred pool read did not.
    assert len(calls) == 2 and result["requests"] == 1 and result["attempted"] == 0
    assert calls[1].startswith(mulligan.DECK_LIST_API)
    assert not result["deck_pools"]["failed"] and result["deck_pools"]["skipped"]
    assert not result["published"] and not result["ok"]
    assert (
        result["stop_reason"]
        == load_status(mulligan.SOURCE_ID)["stop_reason"]
        == "phoenix_paused"
    )
    assert load_dataset(mulligan.SOURCE_ID) == published


def test_phoenix_mulligan_refusal_stops_at_first_target(isolated, monkeypatch):
    from app import phoenix_transport as phoenix
    from app.storage import load_status

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    calls = []

    async def offline(url, *args, **kwargs):
        import json

        calls.append(url)
        if url == mulligan.ACCOUNT_API:
            raise phoenix.PhoenixError("account_http", 403)
        if url.startswith(mulligan.DECK_LIST_API):
            return phoenix.Page(json.dumps(DECK_LIST), 200, url)
        raise phoenix.PhoenixError("upstream", 429)

    monkeypatch.setattr(phoenix, "replay", offline)
    result = _refresh(None)
    assert result["requests"] == len(calls) == 3 and result["attempted"] == 1
    assert (
        result["stop_reason"]
        == load_status(mulligan.SOURCE_ID)["stop_reason"]
        == "phoenix_rate_limited"
    )
    assert not result["published"] and not result["ok"]


@pytest.mark.parametrize(
    "enabled_wild,expected_state,expected_deck_calls",
    [(False, "ok", 4), (True, "partial", 8)],
)
def test_phoenix_skips_disabled_formats_but_reports_a_failed_enabled_pool(
    isolated, monkeypatch, enabled_wild, expected_state, expected_deck_calls
):
    from dataclasses import replace
    from app.storage import load_status

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = replace(ONE_DECK, wild_popular_decks=int(enabled_wild))

    class WildUnavailable(FakeHsReplay):
        async def __call__(self, url):
            if url.startswith(mulligan.DECK_LIST_API) and "WILD" in url.upper():
                self.calls.append(url)
                return FetchResult("error")
            return await super().__call__(url)

    fake = WildUnavailable()
    result = _refresh(fake, settings=settings)
    assert result["state"] == expected_state
    assert result["published"] and result["changed"] == 36
    assert result["attempted"] == 36
    assert load_status(mulligan.SOURCE_ID)["last_refresh_state"] == expected_state
    assert (
        sum(url.startswith(mulligan.DECK_LIST_API) for url in fake.calls)
        == expected_deck_calls
    )
    assert len(result["deck_pools"]["failed"]) == (4 if enabled_wild else 0)
    assert len(result["deck_pools"]["skipped"]) == (0 if enabled_wild else 4)


@pytest.mark.parametrize(
    "stage", ["pool", "slice", "no_data", "processing", "budget", "fresh"]
)
def test_card_index_is_not_needed_without_a_new_payload(isolated, monkeypatch, stage):
    from app.storage import load_status
    from unittest.mock import Mock

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    if stage == "fresh":
        assert _refresh(FakeHsReplay())["published"]
    resolver = Mock(side_effect=RuntimeError("index was called before usable data"))
    monkeypatch.setattr(mulligan.cards_index, "cards_by_dbfid", resolver)

    async def offline(url):
        if url == mulligan.ACCOUNT_API:
            return FetchResult("ok", payload={"is_premium": True})
        if url.startswith(mulligan.DECK_LIST_API) and stage != "pool":
            return FetchResult("ok", payload=DECK_LIST)
        if stage in {"processing", "no_data"}:
            return FetchResult(stage, status=202 if stage == "processing" else 204)
        return FetchResult("error", status=429, stop_reason="phoenix_paused")

    result = _refresh(offline, max_requests=0 if stage == "budget" else 90)
    resolver.assert_not_called()
    # HTTP 204 confirms an empty result. It updates the catalog but serves no cards.
    assert result["published"] is (stage == "no_data")
    if stage == "no_data":
        targets = _rows(store.TARGETS)
        assert len(targets) == 36
        assert all(t["state"] == "no_data" and not t["latest_snapshot_id"] for t in targets)
    assert _rows(store.RUNS)[-1]["finished_at"]
    if stage in {"pool", "slice"}:
        assert result["stop_reason"] == "phoenix_paused"
        assert load_status(mulligan.SOURCE_ID)["failure_reason_code"] == "rate_limited"
        assert result["requests"] == (2 if stage == "pool" else 6)
    if stage == "fresh":
        assert result["attempted"] == 0
    if stage in {"no_data", "processing"}:
        assert result[stage] == 36


@pytest.mark.parametrize("via_phoenix", [True, False])
def test_unavailable_card_index_retains_publication_and_finalizes_run(
    isolated, monkeypatch, via_phoenix
):
    from app.storage import load_dataset, load_status
    from unittest.mock import Mock

    if via_phoenix:
        monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    else:
        monkeypatch.delenv("HS_PHOENIX_SOCKET", raising=False)
    assert _refresh(FakeHsReplay())["published"]
    old_data = load_dataset(mulligan.SOURCE_ID)
    old_ids = {row["id"]: row["latest_snapshot_id"] for row in _rows(store.TARGETS)}
    index = Mock(side_effect=OSError("test detail must stay private"))
    monkeypatch.setattr(mulligan.cards_index, "cards_by_dbfid", index)
    result = _refresh(FakeHsReplay(), now=NOW + timedelta(days=15))
    index.assert_called_once_with()
    assert (
        not result["published"]
        and not result["ok"]
        and result["serving_cached_dataset"]
    )
    assert result["failed"] == result["attempted"] >= 1
    assert result["stop_reason"] == "card_index_unavailable"
    assert result["fetched_at"] == old_data["fetched_at"]
    assert load_dataset(mulligan.SOURCE_ID) == old_data
    status = load_status(mulligan.SOURCE_ID)
    latest = _rows(store.RUNS)[-1]
    assert (
        latest["finished_at"]
        and latest["stop_reason"] == status["stop_reason"] == "card_index_unavailable"
    )
    assert status["failure_reason_code"] == "unavailable"
    assert "test detail" not in repr((result, latest, status, _rows(store.TARGETS)))
    assert old_ids == {
        row["id"]: row["latest_snapshot_id"] for row in _rows(store.TARGETS)
    }


def test_mulligan_uses_one_card_index_across_concurrent_targets(isolated, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.delenv("HS_PHOENIX_SOCKET", raising=False)
    index = Mock(return_value={FIRST_DBF: {"id": "TLC_100", "name": "Some Card"}})
    monkeypatch.setattr(mulligan.cards_index, "cards_by_dbfid", index)
    result = _refresh(FakeHsReplay())
    assert result["state"] == "ok" and result["changed"] == 36
    index.assert_called_once_with()

def _public_guide(*, enemy="any", period="current_patch"):
    return mulligan.Selector(
        deck_id=DECK,
        format_name="standard",
        rank="bronze_gold",
        initiative="all",
        period=period,
        opponent_class=enemy,
    )


def _rich_bronze_gold():
    return FakeHsReplay(
        overrides={
            ("BRONZE_THROUGH_GOLD", "ALL", period): [
                FetchResult("ok", payload=COIN_LEGEND)
            ]
            for period in mulligan.PERIODS.values()
        }
    )


def _public_result(*, when="2026-11-06T01:00:00Z", games=421):
    group = dict(FREE_ALL["ALL"], as_of=when, num_games=games)
    return FetchResult("ok", payload={"ALL": group})


def _only_public(result):
    return FakeHsReplay(
        account=FetchResult("denied", status=403, stop_reason="phoenix_access_denied"),
        overrides={
            ("BRONZE_THROUGH_GOLD", "ALL", period): [result]
            for period in mulligan.PERIODS.values()
        },
    )


def _full_state():
    return {
        r["id"]: (
            r["latest_snapshot_id"],
            r["last_success_at"],
            r["last_changed_at"],
            r["last_attempt_at"],
            r["state"],
            r["last_error"],
            r["next_attempt_after"],
        )
        for r in _rows(store.TARGETS)
    }


@pytest.fixture
def public_baseline(isolated, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    assert _refresh(_rich_bronze_gold())["published"]
    assert mulligan.get_mulligan(_public_guide(enemy="MAGE"))["rows"]
    return _full_state()


@pytest.mark.parametrize("with_classes", [False, True])
def test_public_only_refresh_is_bounded_and_never_uses_an_account(
    isolated, monkeypatch, with_classes,
):
    from app.storage import load_status

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    previous = _refresh(_rich_bronze_gold() if with_classes else FakeHsReplay())
    snapshot = _rows(store.TARGETS)
    strict = _only_public(_public_result())
    monkeypatch.setattr(mulligan, "probe_premium", lambda *_: pytest.fail("account probe"))
    monkeypatch.setattr(mulligan, "_refresh_deck_pools", lambda *_: pytest.fail("deck index"))
    monkeypatch.setattr(store, "sync_targets", lambda *_: pytest.fail("replace active targets"))
    monkeypatch.setattr(store, "prune", lambda *a, **k: pytest.fail("prune history"))
    result = _refresh(strict, now=NOW + timedelta(days=14), public_only=True, max_requests=3)
    assert set(strict.calls) == set(strict.mulligan_calls())
    assert result["account_probe_skipped"] and result["public_only"]
    assert result["requests"] == len(strict.calls) == 3 and isolated == []
    assert all(not mulligan.phoenix.requires_account(url) for url in strict.calls)
    assert result["premium_session"]["checked_at"] == previous["premium_session"]["checked_at"]
    assert result["state"] == "partial" and result["stop_reason"] is None
    assert "last_refresh_failure_class" not in load_status(mulligan.SOURCE_ID)
    assert not result["scrape_do_credits"] and result["skipped_premium"] == 33 + 3 * with_classes
    assert result["public_aggregates"]["changed"] == 3 * with_classes
    assert result["attempted"] == 3 * (not with_classes)
    for old, new in zip(snapshot, _rows(store.TARGETS), strict=True):
        if with_classes or old["premium"]:
            assert old == new
    strict.calls.clear()
    result = _refresh(strict, now=NOW + timedelta(days=14, minutes=1), public_only=True, max_requests=3)
    assert not strict.calls and result["requests"] == 0
    assert result["public_aggregates"]["attempted"] == 0 and not result["published"]


@pytest.mark.parametrize("enabled,limit", [(False, 3), (True, None), (True, 0), (True, -1)])
def test_public_only_requires_phoenix_and_positive_limit(isolated, monkeypatch, enabled, limit):
    monkeypatch.setattr(mulligan.phoenix, "enabled", lambda: enabled)
    fake = FakeHsReplay()
    with pytest.raises(ValueError, match="public"):
        _refresh(fake, public_only=True, max_requests=limit)
    assert not fake.calls


def test_public_only_honors_stops_and_limits(isolated, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    _refresh(_rich_bronze_gold())
    fake = _only_public(_public_result())
    result = _refresh(fake, now=NOW + timedelta(days=14), public_only=True, max_requests=1)
    assert result["requests"] == len(fake.calls) == 1
    assert result["public_aggregates"]["changed"] == 1
    denied = _only_public(FetchResult(
        "denied", status=403, stop_reason="phoenix_access_denied",
    ))
    result = _refresh(denied, now=NOW + timedelta(days=14, minutes=1), public_only=True, max_requests=3)
    assert result["requests"] == len(denied.calls) == 1
    assert result["stop_reason"] == "phoenix_access_denied"


@pytest.mark.parametrize("extra", [[], ["--scheduled", "--max-requests", "3"], ["--max-requests", "0"]])
def test_public_only_cli_rejects_an_invalid_scope(isolated, monkeypatch, extra):
    from app import cli

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    monkeypatch.setattr(cli, "load_env_file", lambda: None)
    monkeypatch.setattr(cli, "_run_pipeline_command_with_telemetry", lambda *_: pytest.fail("ran"))
    assert cli.main(["refresh-hsreplay-mulligan", "--public-only", *extra]) == 1


def test_public_only_cli_always_marks_the_run_as_diagnostic(isolated, monkeypatch):
    from app import cli

    async def refresh(**kwargs):
        assert kwargs == {"public_only": True, "max_requests": 3}
        return {"published": True, "state": "partial", "ok": False}

    def pipeline(source_id, command, **kwargs):
        assert kwargs["diagnostic"] and source_id == mulligan.SOURCE_ID
        return command()

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    monkeypatch.setattr(cli, "load_env_file", lambda: None)
    monkeypatch.setattr(cli, "_run_pipeline_command_with_telemetry", pipeline)
    monkeypatch.setattr(mulligan, "refresh_hsreplay_mulligan", refresh)
    assert cli.main(["refresh-hsreplay-mulligan", "--public-only", "--max-requests", "3"]) == 10


def test_mulligan_skips_an_account_on_hold_and_keeps_its_previous_check(
    isolated, monkeypatch,
):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    verified = _refresh(_rich_bronze_gold())
    seen = verified["premium_session"]["checked_at"]
    assert seen and not verified["account_probe_skipped"]
    mulligan.phoenix.account_pause.remember("account_challenge_pause", "2600")
    public = _only_public(_public_result())
    result = _refresh(public, now=NOW + timedelta(days=14))
    assert result["account_probe_skipped"] and mulligan.ACCOUNT_API not in public.calls
    assert result["premium_session"]["state"] == "unknown"
    assert result["premium_session"]["checked_at"] == seen
    assert result["requests"] == 4 and len(public.mulligan_calls()) == 3
    assert result["public_aggregates"]["changed"] == 3
    assert result["skipped_premium"] == 36 and result["attempted"] == 0
    assert mulligan.premium_status()["checked_at"] == seen and isolated == []


def _stagger_public_targets(start, *, delay=20, backoff=False):
    """Put two successful targets just after the refresh's initial cutoff."""
    from app.db import get_db_connection

    db = get_db_connection()
    try:
        for t in store.active_targets(db):
            if t["premium"] or t["period"] == "current_patch":
                continue
            ttl = timedelta(hours=mulligan.ttl_hours(t))
            success = start + timedelta(seconds=delay) - ttl
            db.execute(
                f"UPDATE {store.TARGETS} SET last_success_at=?,next_attempt_after=? WHERE id=?",
                (success.isoformat(), (start + timedelta(seconds=1)).isoformat() if backoff else None,
                 t["id"]),
            )
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize("with_classes", [False, True])
@pytest.mark.parametrize(
    "elapsed,cap,backoff,expected",
    [(18, None, False, 1), (20, None, False, 3), (81, None, False, 3),
     (81, 3, False, 1), (81, 4, False, 2), (81, None, True, 1)],
)
def test_one_final_pass_over_public_ttls(
    isolated, monkeypatch, with_classes, elapsed, cap, backoff, expected,
):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    assert _refresh(_rich_bronze_gold() if with_classes else FakeHsReplay())["published"]
    start = NOW + timedelta(days=14)
    _stagger_public_targets(start, backoff=backoff)
    prior = _full_state()
    public = _only_public(_public_result())
    clock = [start]
    monkeypatch.setattr(mulligan, "_now", lambda: clock[0])

    async def advancing(url):
        response = await public(url)
        if url.startswith(mulligan.MULLIGAN_API):
            clock[0] += timedelta(seconds=elapsed)
        return response

    result = _refresh(advancing, now=None, max_requests=cap)
    calls = public.mulligan_calls()
    assert len(calls) == len(set(calls)) == expected
    assert all(not mulligan.phoenix.requires_account(url) for url in calls)
    assert public.calls.count(mulligan.ACCOUNT_API) == 1
    assert result["requests"] == expected + 2
    assert result["attempted"] == (0 if with_classes else expected)
    assert result["public_aggregates"]["attempted"] == (expected if with_classes else 0)
    if with_classes:
        assert _full_state() == prior
    assert result["targets_due_after_run"] >= 0


def test_a_denied_public_request_cannot_trigger_a_second_pass(public_baseline, monkeypatch):
    start = NOW + timedelta(days=14)
    _stagger_public_targets(start)
    before = _full_state()
    clock = [start]
    public = _only_public(FetchResult("denied", status=403, stop_reason="phoenix_access_denied"))
    monkeypatch.setattr(mulligan, "_now", lambda: clock[0])

    async def advancing(url):
        response = await public(url)
        if url.startswith(mulligan.MULLIGAN_API):
            clock[0] += timedelta(seconds=81)
        return response

    assert _refresh(advancing, now=None)["stop_reason"] == "phoenix_access_denied"
    assert len(public.mulligan_calls()) == 1 and _full_state() == before


def test_already_due_parent_can_cross_the_separate_public_ttl(public_baseline, monkeypatch):
    prior = NOW + timedelta(days=14)
    assert _refresh(_only_public(_public_result()), now=prior)["public_aggregates"]["changed"] == 3
    clock = [prior + timedelta(hours=144) - timedelta(seconds=10)]
    monkeypatch.setattr(mulligan, "_now", lambda: clock[0])
    public = _only_public(_public_result(when="2026-11-08T01:00:00Z"))

    async def advancing(url):
        result = await public(url)
        if url.startswith(mulligan.MULLIGAN_API):
            clock[0] += timedelta(seconds=20)
        return result

    report = _refresh(advancing, now=None)
    assert len(public.mulligan_calls()) == 2
    assert report["public_aggregates"]["attempted"] == 2
    assert report["skipped_premium"] == 36
    assert report["targets_due"] == 36 and _full_state() == public_baseline


def test_public_guide_can_update_all_without_replacing_matchups(public_baseline):
    from app.storage import load_dataset

    original = load_dataset(mulligan.SOURCE_ID)
    earlier = mulligan.get_mulligan(_public_guide(enemy="MAGE"))
    clock = NOW + timedelta(days=14)
    public = _only_public(_public_result())
    later = _refresh(public, now=clock)
    assert later["skipped_premium"] == 36 and later["state"] == "partial"
    assert later["attempted"] == 0 and not later["published"]
    assert len(public.mulligan_calls()) == 3
    assert all(
        parse_qs(urlsplit(url).query)["league_rank_range"] == ["BRONZE_THROUGH_GOLD"]
        and parse_qs(urlsplit(url).query)["player_initiative"] == ["ALL"]
        for url in public.mulligan_calls()
    )
    assert later["public_aggregates"]["changed"] == 3
    assert later["public_aggregates"]["attempted"] == 3
    assert later["targets_due_after_run"] == 36
    assert later["fetched_at"] == original["fetched_at"]
    assert load_dataset(mulligan.SOURCE_ID) == original
    assert _full_state() == public_baseline
    current = mulligan.get_mulligan(_public_guide())
    detail = mulligan.get_mulligan(_public_guide(enemy="MAGE"))
    assert current["checked_at"] == clock.isoformat()
    assert current["opponent_classes"] == ["any"]
    assert current["breakdown_checked_at"] == earlier["checked_at"]
    assert current["scope_of_refresh"] == "public_aggregate"
    assert current["as_of"] == "2026-11-06T01:00:00Z" and current["rows"]
    assert detail["snapshot_id"] == earlier["snapshot_id"] != current["snapshot_id"]
    assert detail["checked_at"] == earlier["checked_at"]
    assert detail["rows"] == earlier["rows"]
    assert detail["premium_session"]["state"] != "ok"
    assert "scope_of_refresh" not in detail
    assert current["premium_session"]["state"] != "ok"


@pytest.mark.parametrize(
    "bad",
    [
        FetchResult("error", detail="not_json"),
        FetchResult("ok", payload=FREE_ALL),
        FetchResult("ok", payload={"ALL": {}}),
        FetchResult("ok", payload={"ALL": dict(FREE_ALL["ALL"], as_of=None)}),
        FetchResult(
            "ok",
            payload={
                "ALL": dict(FREE_ALL["ALL"], as_of="2026-11-06T02:00:00Z"),
                "MAGE": COIN_LEGEND["MAGE"],
            },
        ),
        FetchResult("processing", status=202),
        FetchResult("no_data", status=204),
    ],
)
def test_unusable_public_answer_preserves_every_previous_observation(
    public_baseline, bad
):
    _refresh(_only_public(_public_result()), now=NOW + timedelta(days=14))
    prior = mulligan.get_mulligan(_public_guide())
    fake = _only_public(bad)
    result = _refresh(fake, now=NOW + timedelta(days=29))
    assert len(fake.mulligan_calls()) == 3
    assert result["public_aggregates"]["changed"] == 0
    assert result["public_aggregates"]["unchanged"] == 0
    assert result["public_aggregates"]["attempted"] == 3
    current = mulligan.get_mulligan(_public_guide())
    assert current["snapshot_id"] == prior["snapshot_id"]
    assert current["checked_at"] == prior["checked_at"]
    assert current["rows"] == prior["rows"]
    assert _full_state() == public_baseline


def test_public_guide_has_an_independent_ttl_and_deduplicates_content(public_baseline):
    later = NOW + timedelta(days=14)
    _refresh(_only_public(_public_result()), now=later)
    original = mulligan.get_mulligan(_public_guide())
    idle = _only_public(_public_result())
    _refresh(idle, now=later + timedelta(hours=4))
    assert not idle.mulligan_calls()
    check = _refresh(_only_public(_public_result()), now=later + timedelta(days=15))
    assert check["public_aggregates"]["unchanged"] == 3
    latest = mulligan.get_mulligan(_public_guide())
    assert original["snapshot_id"] == latest["snapshot_id"]
    assert original["changed_at"] == latest["changed_at"]
    assert latest["checked_at"] == (later + timedelta(days=15)).isoformat()
    assert _full_state() == public_baseline


def test_public_error_stops_every_remaining_public_call(public_baseline):
    public = _only_public(
        FetchResult("denied", status=403, stop_reason="phoenix_challenge_confirmed")
    )
    result = _refresh(public, now=NOW + timedelta(days=14))
    assert len(public.mulligan_calls()) == 1
    assert result["stop_reason"] == "phoenix_challenge_confirmed"
    assert result["public_aggregates"]["attempted"] == 1
    assert result["public_aggregates"]["failed"] == 1
    assert _full_state() == public_baseline
    assert len(_rows(store.SNAPSHOTS)) == 36


def test_public_budget_and_deadline_do_not_promote_a_supplement(public_baseline):
    # One permission check, one public deck list, one summary.
    public = _only_public(_public_result())
    result = _refresh(public, now=NOW + timedelta(days=14), max_requests=3)
    assert len(public.mulligan_calls()) == 1
    assert result["requests"] == 3
    assert result["public_aggregates"]["changed"] == 1
    assert result["targets_due_after_run"] == 36 and not result["published"]
    assert _full_state() == public_baseline


def test_recovery_replaces_the_public_read_with_a_full_observation(public_baseline):
    _refresh(_only_public(_public_result()), now=NOW + timedelta(days=14))
    public_id = mulligan.get_mulligan(_public_guide())["snapshot_id"]
    recovered = _rich_bronze_gold()
    for results in recovered.overrides.values():
        results[0] = FetchResult(
            "ok",
            payload={
                k: dict(v, as_of="2026-11-23T12:00:00Z")
                for k, v in COIN_LEGEND.items() if k != "metadata"
            },
        )
    result = _refresh(recovered, now=NOW + timedelta(days=31))
    assert result["premium_session"]["state"] == "ok"
    current = mulligan.get_mulligan(_public_guide())
    assert current["snapshot_id"] != public_id
    history = mulligan.get_history(_public_guide(), card=None, limit=1)
    assert history["points"][0]["snapshot_id"] == current["snapshot_id"]
    assert current["checked_at"] == (NOW + timedelta(days=31)).isoformat()
    assert "MAGE" in current["opponent_classes"]
    assert "scope_of_refresh" not in current


def test_history_does_not_count_public_samples_for_one_class(public_baseline):
    _refresh(_only_public(_public_result()), now=NOW + timedelta(days=14))
    general = mulligan.get_history(_public_guide(), card=str(FIRST_DBF), limit=1)
    target = _public_guide(enemy="MAGE")
    special = mulligan.get_history(target, card=str(FIRST_DBF), limit=1)
    assert general["checked_at"] == (NOW + timedelta(days=14)).isoformat()
    assert general["points"][0]["backend"] == "phoenix_public"
    assert special["checked_at"] == NOW.isoformat()
    assert special["points"][0]["backend"] != "phoenix_public"
    assert (
        special["points"][0]["snapshot_id"]
        == mulligan.get_mulligan(target)["snapshot_id"]
    )


def _postgres_read_like_sqlite(selector):
    """Run the actual PG reader against bound fixture queries, without a network."""
    from app.db import get_db_connection
    from app.graphql_api.repository import PostgresGraphQLRepository

    db = get_db_connection()

    class FixtureRepo(PostgresGraphQLRepository):
        def __init__(self):
            pass

        async def _fetch_one(self, sql, bindings):
            rows = await self._fetch_all(sql, bindings)
            return rows[0] if rows else None

        async def _fetch_all(self, sql, bindings):
            sql = re.sub(r"%\((\w+)\)s", r":\1", sql.replace("::text", ""))
            return [
                dict(row) for row in db.execute(sql.replace("analytics.", ""), bindings)
            ]

    try:
        found = asyncio.run(FixtureRepo().hsreplay_mulligan(**vars(selector)))
        return mulligan.resolve_slice(found, selector)
    finally:
        db.close()


@pytest.mark.parametrize("opponent", ["any", "MAGE", "PRIEST"])
def test_public_access_selects_same_snapshot_on_sqlite_and_pg(
    public_baseline, opponent
):
    _refresh(_only_public(_public_result()), now=NOW + timedelta(days=14))
    request = _public_guide(enemy=opponent)
    assert _postgres_read_like_sqlite(request) == mulligan.get_mulligan(request)


@pytest.mark.parametrize(
    "corrupt",
    [
        "other_target",
        "foreign_basis",
        "missing_snapshot",
        "missing_rows",
        "uncommitted",
        "missing_group",
    ],
)
def test_public_reference_never_resurrects_bad_or_incomplete_rows(
    public_baseline, corrupt
):
    from app.db import get_db_connection

    selector = _public_guide()
    full = mulligan.get_mulligan(selector)
    _refresh(_only_public(_public_result()), now=NOW + timedelta(days=14))
    key = mulligan.get_mulligan(selector)["snapshot_id"]
    assert full["snapshot_id"] != key
    conn = get_db_connection()
    try:
        with conn:
            run = store.latest_finished_run(conn)
            maps = run["detail"]["public_observations"]
            item = next(k for k in maps.values() if k["snapshot_id"] == key)
            if corrupt == "other_target":
                item["snapshot_id"] = next(
                    k["snapshot_id"] for k in maps.values() if k != item
                )
            elif corrupt == "foreign_basis":
                item["basis_id"] = 100000
            elif corrupt == "missing_snapshot":
                item["snapshot_id"] = 100000
            elif corrupt == "uncommitted":
                item["checked_at"] = (NOW + timedelta(days=50)).isoformat()
            elif corrupt == "missing_rows":
                conn.execute(
                    f"DELETE FROM {store.CARDS} WHERE snapshot_id=? AND position=0",
                    (key,),
                )
            elif corrupt == "missing_group":
                conn.execute(f"DELETE FROM {store.GROUPS} WHERE snapshot_id=?", (key,))
            conn.execute(
                f"UPDATE {store.RUNS} SET detail_json=? WHERE id=?",
                (json.dumps(run["detail"]), run["id"]),
            )
    finally:
        conn.close()
    for lookup in (mulligan.get_mulligan, _postgres_read_like_sqlite):
        result = lookup(selector)
        assert result["rows"] == full["rows"]
        assert result["snapshot_id"] == full["snapshot_id"]
        assert result["checked_at"] == full["checked_at"]


def test_new_source_time_does_not_change_metrics_or_fake_a_new_snapshot(
    public_baseline,
):
    selector = _public_guide()
    _refresh(_only_public(_public_result()), now=NOW + timedelta(days=14))
    initial = mulligan.get_mulligan(selector)
    new_time = "2026-11-18T01:00:00Z"
    result = _refresh(
        _only_public(_public_result(when=new_time)), now=NOW + timedelta(days=29)
    )
    assert result["public_aggregates"]["unchanged"] == 3
    for lookup in (mulligan.get_mulligan, _postgres_read_like_sqlite):
        current = lookup(selector)
        assert current["checked_at"] != initial["checked_at"]
        assert current["snapshot_id"] == initial["snapshot_id"]
        assert current["changed_at"] == initial["changed_at"]
        assert current["as_of"] == new_time
    older = _only_public(_public_result(when="2026-11-17T00:00:00Z"))
    _refresh(older, now=NOW + timedelta(days=42))
    assert mulligan.get_mulligan(selector)["as_of"] == new_time


def test_no_public_reads_after_a_refused_main_slice(public_baseline):
    refused = FakeHsReplay(
        premium=FetchResult(
            "denied", status=403, stop_reason="phoenix_challenge_confirmed"
        )
    )
    result = _refresh(refused, now=NOW + timedelta(days=14))
    assert result["stop_reason"] == "phoenix_challenge_confirmed"
    assert result["public_aggregates"]["attempted"] == 0
    assert len(refused.mulligan_calls()) == 1


def test_public_supplement_never_uses_an_account_on_an_explicit_deadline(
    public_baseline,
):
    public = _only_public(_public_result())
    settings = Settings(**{**vars(ONE_DECK), "deadline_seconds": 0})
    result = _refresh(public, now=NOW + timedelta(days=14), settings=settings)
    assert result["stop_reason"] == "deadline"
    assert not public.mulligan_calls() and _full_state() == public_baseline


def test_retention_keeps_the_latest_public_sample_and_drops_superseded_ones(
    public_baseline,
):
    settings = Settings(**{**vars(ONE_DECK), "snapshot_days": 1})
    _refresh(
        _only_public(_public_result()), now=NOW + timedelta(days=14), settings=settings
    )
    old = mulligan.get_mulligan(_public_guide())
    _refresh(
        _only_public(_public_result()), now=NOW + timedelta(days=16), settings=settings
    )
    current = mulligan.get_mulligan(_public_guide())
    assert old["snapshot_id"] == current["snapshot_id"]
    assert current["scope_of_refresh"] == "public_aggregate"
    later = _only_public(_public_result(when="2026-11-16T00:00:00Z", games=1234))
    _refresh(later, now=NOW + timedelta(days=29), settings=settings)
    snapshots = {r["id"] for r in _rows(store.SNAPSHOTS)}
    assert old["snapshot_id"] not in snapshots
    assert mulligan.get_mulligan(_public_guide())["snapshot_id"] in snapshots
    assert all(v[0] in snapshots for v in public_baseline.values())


def test_public_guide_retry_honours_processing_time_without_touching_primary(
    public_baseline,
):
    first = _only_public(FetchResult("processing", status=202))
    _refresh(first, now=NOW + timedelta(days=14))
    second = _only_public(_public_result())
    _refresh(second, now=NOW + timedelta(days=14, minutes=5))
    assert not second.mulligan_calls()
    third = _only_public(_public_result())
    _refresh(third, now=NOW + timedelta(days=14, hours=3))
    assert len(third.mulligan_calls()) == 3
    assert _full_state() == public_baseline


def _public_metadata(**params):
    result = _public_result()
    return FetchResult(
        "ok",
        payload={
            "ALL": result.payload["ALL"],
            "metadata": {
                **FREE_ALL["metadata"],
                "selected_params": {
                    **FREE_ALL["metadata"]["selected_params"],
                    **params,
                },
            },
        },
    )


def test_public_envelope_accepts_only_the_matching_period(public_baseline):
    result = _refresh(_only_public(_public_metadata()), now=NOW + timedelta(days=14))
    counts = result["public_aggregates"]
    assert (counts["changed"], counts["failed"]) == (1, 2)
    assert (
        mulligan.get_mulligan(_public_guide())["scope_of_refresh"] == "public_aggregate"
    )
    for period in ("current_expansion", "last_30_days"):
        assert not mulligan.get_mulligan(_public_guide(period=period)).get(
            "scope_of_refresh"
        )
    assert _full_state() == public_baseline


def test_public_selected_filters_and_card_integrity(public_baseline):
    fake = _only_public(_public_metadata(shortid=DECK))
    for period in mulligan.PERIODS.values():
        fake.overrides[("BRONZE_THROUGH_GOLD", "ALL", period)] = [
            _public_metadata(shortid=DECK, TimeRange=period)
        ]
    result = _refresh(fake, now=NOW + timedelta(days=14))
    assert result["public_aggregates"]["changed"] == 3
    assert _full_state() == public_baseline


@pytest.mark.parametrize(
    "params",
    [
        {"GameType": "RANKED_WILD"},
        {"LeagueRankRange": "LEGEND"},
        {"PlayerInitiative": "FIRST"},
        {"Region": "EU"},
        {"shortid": "DifferentShortId"},
        {"deck_id": "DifferentShortId"},
        {"TimeRange": None},
    ],
)
def test_public_selected_params_must_match_the_actual_query(public_baseline, params):
    run = _refresh(
        _only_public(_public_metadata(**params)), now=NOW + timedelta(days=14)
    )
    assert run["public_aggregates"]["failed"] == 3
    assert _full_state() == public_baseline


@pytest.mark.parametrize(
    "extra",
    [
        {"dbf_id": 0},
        None,
        {"dbf_id": 1.5},
        {"dbf_id": True},
        FREE_ALL["ALL"]["cards_by_dbf_id"][0],
    ],
)
def test_corrupt_rows_cannot_advance_public_freshness(public_baseline, extra):
    result = _public_result()
    group = result.payload["ALL"]
    group["cards_by_dbf_id"] = [*group["cards_by_dbf_id"], extra]
    run = _refresh(_only_public(result), now=NOW + timedelta(days=14))
    assert run["public_aggregates"]["failed"] == 3
    assert _full_state() == public_baseline


@pytest.fixture
def primary_guide(isolated, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    assert _refresh(FakeHsReplay())["published"]
    assert mulligan.get_mulligan(_public_guide())["rows"]
    return _full_state()


@pytest.mark.parametrize(
    "change",
    [
        {"LeagueRankRange": "LEGEND"},
        {"GameType": "RANKED_WILD"},
        {"PlayerInitiative": "FIRST"},
        {"shortid": "NotOurDeck"},
        {"league_rank_range": "LEGEND"},  # Conflicting spelling.
        {"Region": "EU"},
        {"deck_id": "0"},
        {"deck_id": True},
        {"deck_id": 10**80},
    ],
)
def test_primary_refuses_mismatched_filters(primary_guide, change):
    result = _public_metadata(**change)
    _assert_primary_rejected(primary_guide, result)


def _assert_primary_rejected(baseline, result):
    old = _rows(store.SNAPSHOTS)
    run = _refresh(
        _only_public(result),
        now=NOW + timedelta(days=14),
        public_only=True,
        max_requests=3,
    )
    assert run["failed"] == run["attempted"] == 3
    assert run["outcomes"] == {"contract": 3}
    assert not run["published"] and run["scrape_do_credits"] == 0
    assert _rows(store.SNAPSHOTS) == old
    assert {k: v[:3] for k, v in _full_state().items()} == {
        k: v[:3] for k, v in baseline.items()
    }


@pytest.mark.parametrize(
    "key,value",
    [
        ("as_of", "2126-11-06T01:00:00Z"),
        ("as_of", "2026-11-06T01:00:00"),
        ("as_of", "2026-02-31T23:59:59Z"),
        ("as_of", None),
        ("num_games", 22.8),
        ("num_games", -2),
        ("num_games", 2**65),
        ("num_games", float("inf")),
        ("base_winrate", -0.5),
        ("metadata", {"class_games": True}),
        ("query_score_scope", ["deck"]),
    ],
)
def test_primary_refuses_damaged_group(primary_guide, key, value):
    result = _public_result()
    result.payload["ALL"][key] = value
    _assert_primary_rejected(primary_guide, result)


@pytest.mark.parametrize(
    "key,value",
    [
        ("dbf_id", "74"),
        ("dbf_id", True),
        ("dbf_id", -1),
        ("dbf_id", 1.5),
        ("dbf_id", 2**65),
        ("keep_percentage", float("nan")),
        ("winrate_when_played", 101),
        ("opening_hand_winrate", "NaN"),
        ("avg_turns_in_hand", -1),
    ],
)
def test_primary_refuses_damaged_card(primary_guide, key, value):
    from copy import deepcopy

    result = deepcopy(_public_result())
    result.payload["ALL"]["cards_by_dbf_id"][0][key] = value
    _assert_primary_rejected(primary_guide, result)


@pytest.mark.parametrize(
    "defect",
    [
        "metadata",
        "null_group",
        "unknown",
        "extra",
        "type",
        "empty",
        "truncated",
        "duplicate",
        "missing_field",
    ],
)
def test_primary_refuses_damaged_report(primary_guide, defect):
    from copy import deepcopy

    result = deepcopy(_public_result())
    p = result.payload
    cards = p["ALL"]["cards_by_dbf_id"]
    if defect == "metadata":
        p["metadata"] = {"selected_params": []}
    elif defect == "null_group":
        p["MAGE"] = None
    elif defect == "unknown":
        p["UNLISTED"] = p["ALL"]
    elif defect == "extra":
        p["MAGE"] = p["ALL"]
    elif defect == "type":
        cards.append(False)
    elif defect == "empty":
        cards.append({})
    elif defect == "truncated":
        cards.pop()
    elif defect == "duplicate":
        cards.append(cards[0].copy())
    else:
        del cards[0]["keep_percentage"]
    _assert_primary_rejected(primary_guide, result)


@pytest.mark.parametrize("kind", ["bad_metadata", "rate", "big_id", "truncated_cards"])
def test_supplement_never_accepts_invalid_numbers_or_a_truncated_list(
    public_baseline, kind
):
    from copy import deepcopy

    result = deepcopy(_public_result())
    group = result.payload["ALL"]
    if kind == "bad_metadata":
        group["metadata"]["archetype_winrate"] = -0.5
    elif kind == "big_id":
        group["num_games"] = 2**73
    elif kind == "truncated_cards":
        group["cards_by_dbf_id"].pop()
    else:
        group["cards_by_dbf_id"][2]["opening_hand_winrate"] = float("inf")
    old = _rows(store.SNAPSHOTS)
    run = _refresh(_only_public(result), now=NOW + timedelta(days=14))
    assert run["public_aggregates"]["failed"] == 3
    assert _full_state() == public_baseline
    assert _rows(store.SNAPSHOTS) == old


@pytest.mark.parametrize(
    "defect", ["bad_date", "wrong_cards", "corrupt", "missing_class", "stale"]
)
def test_failed_account_group_cannot_displace_the_other_classes(
    public_baseline, defect
):
    from copy import deepcopy

    fake = _rich_bronze_gold()
    for queue in fake.overrides.values():
        raw = deepcopy(COIN_LEGEND)
        del raw["metadata"]
        mage = raw["MAGE"]
        if defect == "bad_date":
            mage["as_of"] = "2127-03-01T10:00:00Z"
        elif defect == "stale":
            mage["as_of"] = "2021-03-01T10:00:00Z"
        elif defect == "wrong_cards":
            mage["cards_by_dbf_id"][0]["dbf_id"] = 777000
        elif defect == "corrupt":
            raw["MAGE"] = False
        else:
            del raw["MAGE"]
            del raw["PRIEST"]
        queue[0] = FetchResult("ok", status=200, payload=raw)
    before = mulligan.get_mulligan(_public_guide(enemy="MAGE"))
    run = _refresh(fake, now=NOW + timedelta(days=14))
    assert run["failed"] == 3
    assert run["outcomes"]["contract"] == 3
    now = mulligan.get_mulligan(_public_guide(enemy="MAGE"))
    assert now["rows"] == before["rows"]
    assert now["snapshot_id"] == before["snapshot_id"]
    assert now["checked_at"] == before["checked_at"]


def test_accepted_primary_has_a_current_clock_and_unchanged_nullable_statistics(
    primary_guide,
):
    from copy import deepcopy

    fake = _only_public(_public_result())
    for period in mulligan.PERIODS.values():
        result = deepcopy(_public_metadata(shortid=DECK, TimeRange=period))
        group = result.payload["ALL"]
        group["cards_by_dbf_id"][0].update(keep_percentage=None, winrate_when_played=0)
        group["metadata"]["deck_games"] = 2**63 - 1
        fake.overrides[("BRONZE_THROUGH_GOLD", "ALL", period)] = [result]
    run = _refresh(fake, now=NOW + timedelta(days=14), public_only=True, max_requests=3)
    assert run["attempted"] == run["changed"] == 3
    assert run["outcomes"] == {"ok": 3}
    assert _rows(store.GROUPS)[-1]["deck_games"] == 2**63 - 1
    current = mulligan.get_mulligan(_public_guide())
    assert current["checked_at"] == (NOW + timedelta(days=14)).isoformat()
    first = next(x for x in current["rows"] if x["dbf_id"] == FIRST_DBF)
    assert first["keep_percentage"] is None
    assert first["winrate_when_played"] == 0


def test_response_time_prevents_misclassifying_an_answer_computed_in_flight(
    primary_guide, monkeypatch
):
    now = NOW + timedelta(days=14)
    clock = [now]
    monkeypatch.setattr(mulligan, "_now", lambda: clock[0])

    class Delayed:
        async def __call__(self, url):
            assert url.startswith(mulligan.MULLIGAN_API)
            stamp = (clock[0] + timedelta(seconds=2)).isoformat()
            clock[0] += timedelta(seconds=3)
            return _public_result(when=stamp)

    run = _refresh(Delayed(), now=None, public_only=True, max_requests=3)
    assert run["changed"] == run["attempted"] == 3
    view = mulligan.get_mulligan(_public_guide())
    assert (
        now
        < datetime.fromisoformat(view["as_of"])
        <= datetime.fromisoformat(view["checked_at"])
        <= clock[0]
    )


@pytest.mark.parametrize("classification", ["processing", "no_data"])
def test_known_non_payload_states_do_not_enter_group_validation(
    primary_guide, monkeypatch, classification
):
    from app import hsreplay_mulligan_validation as validation

    monkeypatch.setattr(
        validation, "checked_groups", lambda *a, **k: pytest.fail("validation")
    )
    status = 202 if classification == "processing" else 204
    run = _refresh(
        _only_public(FetchResult(classification, status=status)),
        now=NOW + timedelta(days=14),
        public_only=True,
        max_requests=3,
    )
    assert run[classification] == run["attempted"] == 3
    assert run["outcomes"] == {classification: 3}
    assert run["failed"] == 0


@pytest.mark.parametrize("with_classes", [False, True])
@pytest.mark.parametrize("reason", ["paused", "overloaded", "daily_limit", "batch_paused"])
def test_deferred_public_mulligan_skips_without_attempt_or_backoff(
    isolated, monkeypatch, reason, with_classes,
):
    from app.storage import load_dataset

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    assert _refresh(_rich_bronze_gold() if with_classes else FakeHsReplay())["published"]
    # Include existing public-only entries so that an extra retry clock would be observable.
    first = _only_public(_public_result())
    result = _refresh(first, now=NOW + timedelta(days=14), public_only=True, max_requests=3)
    assert result["requests"] == 3
    previous = _full_state()
    dataset = load_dataset(mulligan.SOURCE_ID)
    before = json.loads(_rows(store.RUNS)[-1]["detail_json"])["public_observations"]
    assert len(before) == 3 * with_classes
    attempts = []

    async def hold(url, *args, **kwargs):
        attempts.append(url)
        assert url.startswith(mulligan.MULLIGAN_API)
        raise mulligan.phoenix.PhoenixError(reason, 429)

    monkeypatch.setattr(mulligan.phoenix, "replay", hold)
    result = _refresh(None, now=NOW + timedelta(days=28), public_only=True, max_requests=3)
    assert len(attempts) == 1
    assert result["requests"] == result["attempted"] == result["failed"] == 0
    assert not result["published"] and not result["ok"] and result["stop_reason"]
    assert result["public_aggregates"]["attempted"] == result["public_aggregates"]["failed"] == 0
    assert result["targets_due_after_run"] == result["targets_due"]
    assert _full_state() == previous and load_dataset(mulligan.SOURCE_ID) == dataset
    assert json.loads(_rows(store.RUNS)[-1]["detail_json"])["public_observations"] == before
    assert isolated == []


def test_mulligan_conditional_read_follows_the_age_of_this_slice(client, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    clock = [NOW]
    monkeypatch.setattr(mulligan, "_now", lambda: clock[0])
    path = "/v1/hsreplay/mulligan"
    params = {
        "deck": DECK, "format": "standard", "rank": "legend", "initiative": "coin",
        "period": "last_30_days",
    }
    first = client.get(path, params=params)
    assert first.status_code == 200 and not first.json()["meta"]["stale"]
    old = first.headers["etag"]
    conditional = {"If-None-Match": "W/" + old}
    same = client.get(path, params=params, headers=conditional)
    assert same.status_code == 304 and not same.content
    clock[0] += timedelta(days=99)
    later = client.get(path, params=params, headers=conditional)
    assert later.status_code == 200 and later.headers["etag"] != old
    assert later.json()["meta"]["stale"] and later.json()["data"]["stale"]
    assert first.json()["meta"]["fetched_at"] == later.json()["meta"]["fetched_at"]
    assert first.headers["cache-control"] == later.headers["cache-control"] == "no-cache"
    recent = client.head(path, params=params, headers=conditional)
    assert recent.status_code == 200 and recent.headers["etag"] == later.headers["etag"]
    latest = client.head(path, params=params, headers={"If-None-Match": later.headers["etag"]})
    assert latest.status_code == 304 and not recent.content and not latest.content
    assert latest.headers["cache-control"] == "no-cache"


def test_future_mulligan_checks_are_stale_and_respect_an_existing_backoff():
    target = {
        "period": "last_30_days", "active": True, "tier": 1,
        "last_success_at": (NOW + timedelta(seconds=1)).isoformat(),
    }
    assert mulligan.target_is_stale(target, NOW)
    assert mulligan.due_score(target, NOW) is not None
    target["next_attempt_after"] = (NOW + timedelta(days=1)).isoformat()
    assert mulligan.due_score(target, NOW) is None
    hours = mulligan.ttl_hours(target) * 2
    target["last_success_at"] = (NOW - timedelta(hours=hours)).isoformat()
    assert not mulligan.target_is_stale(target, NOW)
    assert mulligan.target_is_stale(target, NOW + timedelta(seconds=1))


@pytest.mark.parametrize(
    "status,kind,label", [(403, "access_blocked", "premium_access_blocked"),
                            (401, "authentication", mulligan.PREMIUM_ALERT_STATE)],
)
def test_observed_denial_in_mulligan_coverage_and_alerts(isolated, monkeypatch, status, kind, label):
    from app.storage import load_status

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    result = _refresh(FakeHsReplay(account=FetchResult(
        "denied", status=status, stop_reason="phoenix_access_denied",
    )))
    assert result["account_probe_skipped"] is False
    assert [state for state, _ in isolated] == [label]
    view = mulligan.premium_status()
    assert view["http_status"] == status and view["failure_reason_code"] == kind
    assert view["checked_at"] == result["premium_session"]["checked_at"]
    stored = load_status(mulligan.SOURCE_ID)
    if status == 403:
        assert "PREMIUM SESSION DENIED" not in stored["detail"]
        assert "login" not in stored["detail"]
    from app.main import app

    client = TestClient(app)
    premium = client.get(
        "/v1/hsreplay/mulligan",
        params={"deck": DECK, "rank": "bronze_gold", "initiative": "coin"},
    )
    assert premium.status_code == 503
    assert premium.json()["detail"]["premium_session"] == view
    if status == 403:
        assert "session is not working" not in premium.text
    for path, query in (("coverage", {}), ("", {"deck": DECK, "rank": "bronze_gold"})):
        url = "/v1/hsreplay/mulligan" + ("/" + path if path else "")
        response = client.get(url, params=query)
        assert response.status_code == 200 and response.json()["data"]["premium_session"] == view
    later = _refresh(FakeHsReplay(account=FetchResult(
        "error", status=429, stop_reason="phoenix_rate_limited",
    )), now=NOW + timedelta(days=1))
    assert later["premium_session"]["retained_denial"]
    assert [state for state, _ in isolated] == [label]
    assert mulligan.premium_status()["http_status"] == 429
