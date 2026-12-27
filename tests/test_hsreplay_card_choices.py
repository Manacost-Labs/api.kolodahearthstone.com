from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from app import card_choice_pools as pools
from app import hsreplay_card_choices as choices
from app import hsreplay_card_choices_store as store
from app.hsreplay_mulligan import ACCOUNT_API, FetchResult

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/hsreplay_card_choices"
# A trimmed HearthstoneJSON base (every Outcast card, Choose One, Adapt and
# Excavate samples) and the live Legend answer for Illidari Studies (2026-10-25).
CARD_FIXTURE = json.loads((FIXTURES / "cards.json").read_text())
ILLIDARI_LEGEND = json.loads((FIXTURES / "illidari_studies_legend.json").read_text())
# The saved response is stamped 16:59 UTC. The mock request must not precede it.
NOW = datetime(2026, 10, 25, 17, 0, tzinfo=UTC)
ILLIDARI = "CORE_YOP_001"
ILLIDARI_DBF = 97377
COSMIC_MANIFESTATIONS = 127159
BYGONE_ECHOES = 121060
STANDARD_OUTCAST = {
    "BE_264",
    "CATA_533",
    "CORE_BT_480",
    "CORE_BT_491",
    "CORE_BT_801",
    "DINO_136",
    "END_005",
    "JAIL_892",
    "TIME_021",
}


@pytest.fixture(scope="module")
def base() -> pools.CardBase:
    return pools.CardBase(
        CARD_FIXTURE["cards"],
        standard_sets=CARD_FIXTURE["standard_sets"],
        names_ru=CARD_FIXTURE["names_ru"],
    )


# --- card base -------------------------------------------------------------------


def test_choice_kinds_follow_mechanics(base) -> None:
    kinds = {
        card: pools.choice_kind(base.by_id[card])
        for card in (
            ILLIDARI,
            "CORE_AT_037",
            "Core_LOE_115",
            "UNG_001",
            "DEEP_033",
            "CORE_BT_801",
        )
    }
    assert kinds == {
        ILLIDARI: "discover",
        "CORE_AT_037": "choose_one",
        # Choose One between two Discovers: HSReplay tracks the Discover.
        "Core_LOE_115": "discover",
        "UNG_001": "adapt",
        "DEEP_033": "excavate",
        "CORE_BT_801": None,
    }
    standard = {row["card_id"]: row for row in pools.choice_cards(base, "standard")}
    assert ILLIDARI in standard and "UNG_001" not in standard
    assert standard[ILLIDARI]["has_hsreplay_stats"] is True
    assert standard["CORE_AT_037"]["has_hsreplay_stats"] is False


def test_illidari_studies_pool_matches_hsreplay_offers(base) -> None:
    pool = pools.card_pool(base, base.by_id[ILLIDARI], "standard")
    assert pool["resolved"] is True and pool["class_dependent"] is False
    assert {card["card_id"] for card in pool["cards"]} == STANDARD_OUTCAST
    offered = {row["dbf_id"] for row in ILLIDARI_LEGEND["series"]["data"]["ALL"]}
    assert {card["dbf_id"] for card in pool["cards"]} == offered - {None}
    wild = pools.card_pool(base, base.by_id[ILLIDARI], "wild")
    assert len(wild["cards"]) > len(pool["cards"])
    # Core reprints collapse onto one entry per name.
    names = [card["name"] for card in wild["cards"]]
    assert len(names) == len(set(names))


@pytest.mark.parametrize(
    ("clause", "expected"),
    [
        ("a minion that costs (5) or more", {"type": "MINION", "cost_min": 5}),
        (
            "a 1-Cost spell from any class",
            {"type": "SPELL", "cost": 1, "class_rule": "any"},
        ),
        (
            "a Choose One card from another class",
            {"keywords_any": ["CHOOSE_ONE"], "class_rule": "another"},
        ),
        (
            "a Hunter, Paladin, or Warrior card",
            {"classes": ["HUNTER", "PALADIN", "WARRIOR"]},
        ),
        (
            "a Legendary Beast",
            {"rarity": "LEGENDARY", "races_any": ["BEAST"], "type": "MINION"},
        ),
        ("a Fel spell", {"school": "FEL", "type": "SPELL"}),
        ("a Demon Hunter card", {"classes": ["DEMONHUNTER"]}),
    ],
)
def test_discover_rules(clause: str, expected: dict[str, Any]) -> None:
    rule = pools.parse_discover_rule(clause, source_classes=["MAGE"])
    assert rule["resolved"] is True, rule
    assert {key: rule.get(key) for key in expected} == expected


@pytest.mark.parametrize(
    ("clause", "reason"),
    [
        ("a card from your deck", "game_state"),
        ("a copy of a card in your opponent's hand", "game_state"),
        ("a Blood, Frost or Unholy card", "unparsed"),
    ],
)
def test_discover_rules_that_depend_on_the_game_are_not_guessed(clause, reason) -> None:
    rule = pools.parse_discover_rule(clause, source_classes=["MAGE"])
    assert rule["resolved"] is False and rule["reason"] == reason


def test_choose_one_adapt_and_excavate_pools(base) -> None:
    roots = pools.card_pool(base, base.by_id["CORE_AT_037"], "standard")
    # The Core reprint finds the original's options (AT_037a/b).
    assert [card["card_id"] for card in roots["cards"]] == ["AT_037a", "AT_037b"]
    adapt = pools.card_pool(base, base.by_id["UNG_001"], "wild")
    assert len(adapt["cards"]) == 10
    excavate = pools.card_pool(base, base.by_id["DEEP_033"], "wild")
    assert [tier["tier"] for tier in excavate["tiers"]] == [1, 2, 3, 4]
    legendary = excavate["tiers"][3]["cards"]
    # Tier 4 is the Paladin's own treasure only.
    assert [card["card_class"] for card in legendary] == ["PALADIN"]
    tracking = pools.card_pool(base, base.by_id["CORE_DS1_184"], "standard")
    assert tracking["resolved"] is False and tracking["reason"] == "game_state"


# --- HSReplay answer -------------------------------------------------------------


def test_parse_drops_the_unnamed_row_and_sorts_by_popularity(base) -> None:
    rows, unidentified, as_of = choices.parse_choices_payload(
        ILLIDARI_LEGEND, cards_by_dbf=base.by_dbf
    )
    assert unidentified == 1 and len(rows) == 9
    assert as_of == ILLIDARI_LEGEND["as_of"]
    assert rows[0] == {
        "dbf_id": 118503,
        "card_id": "DINO_136",
        "popularity": 44.98,
        "win_rate": 45.26,
    }
    with pytest.raises(choices.PayloadRejected):
        choices.parse_choices_payload({"series": {"data": {}}})


def test_options_flag_thin_samples_and_undervalued_picks() -> None:
    rows, _, _ = choices.parse_choices_payload(ILLIDARI_LEGEND)
    options = [dict(row) for row in rows] + [
        {"dbf_id": 1, "popularity": 100.0, "win_rate": 0.0}
    ]
    choices._mark_options(options)
    undervalued = {row["dbf_id"] for row in options if row["undervalued"]}
    # Higher winrate than average, taken less often than the median option.
    assert undervalued == {COSMIC_MANIFESTATIONS, BYGONE_ECHOES}
    assert [row["dbf_id"] for row in options if row["low_sample"]] == [1]


# --- plan ------------------------------------------------------------------------


def _played(base: pools.CardBase) -> dict[str, dict[int, int]]:
    return {
        "standard": {ILLIDARI_DBF: 900, 113109: 500, 69591: 10},
        "wild": {41076: 50},
    }


def test_plan_takes_the_most_played_tracked_cards(base) -> None:
    settings = choices.Settings(standard_cards=1, wild_cards=1)
    planned = choices.plan_targets(base, settings, times_played=_played(base))
    assert [(t["format"], t["rank"], t["card_id"]) for t in planned] == [
        ("standard", "legend", ILLIDARI),
        ("standard", "bronze_gold", ILLIDARI),
        ("wild", "legend", "UNG_001"),
        ("wild", "bronze_gold", "UNG_001"),
    ]
    estimate = choices.estimate_plan(planned)
    assert estimate["requests_per_week_by_ttl"] == 4.0


def test_targets_are_due_weekly_and_once_after_a_patch() -> None:
    target = {"last_success_at": (NOW - timedelta(days=3)).isoformat()}
    assert choices.due_score(target, NOW) is None
    assert choices.due_score(target, NOW + timedelta(days=4, minutes=1)) is not None
    patch = NOW - timedelta(days=2)
    # Read before the patch settled: due again once.
    assert choices.due_score(target, NOW, patch) == 1e6
    fresh = {"last_success_at": NOW.isoformat()}
    assert choices.due_score(fresh, NOW + timedelta(hours=1), patch) is None
    assert choices.due_score({}, NOW) == float("inf")


# --- refresh ---------------------------------------------------------------------


@pytest.fixture()
def isolated(tmp_path, monkeypatch, base):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("app.card_choice_pools.load_card_base", lambda: base)
    monkeypatch.setattr(
        "app.hsreplay_client._hsreplay_cookie_header", lambda: "sessionid=s"
    )
    alerts: list[str] = []

    async def alert(source_id: str, state: str, detail: str, url: str) -> None:
        alerts.append(detail)

    monkeypatch.setattr("app.fetcher.send_telegram_alert", alert)
    return alerts


class FakeHsReplay:
    def __init__(
        self,
        *,
        answers: dict[tuple[int, str], FetchResult] | None = None,
        account: FetchResult | None = None,
    ) -> None:
        self.answers = answers or {}
        self.account = account or FetchResult(
            "ok", payload={"is_premium": True}, credits=1
        )
        self.calls: list[str] = []

    async def __call__(self, url: str) -> FetchResult:
        self.calls.append(url)
        if url == ACCOUNT_API:
            return self.account
        query = {key: value[0] for key, value in parse_qs(urlsplit(url).query).items()}
        key = (int(query["card_id"]), query["LeagueRankRange"])
        return self.answers.get(
            key, FetchResult("ok", payload=ILLIDARI_LEGEND, credits=1)
        )

    def choice_calls(self) -> list[str]:
        return [url for url in self.calls if url != ACCOUNT_API]


def _refresh(base, fake, *, now=NOW, settings=None, patch_at=None):
    return asyncio.run(
        choices.refresh_hsreplay_card_choices(
            settings=settings or choices.Settings(standard_cards=2, wild_cards=0),
            call_json=fake,
            now=now,
            base=base,
            times_played=_played(base),
            patch_at=patch_at,
        )
    )


def _rows(table: str) -> list[dict[str, Any]]:
    from app.db import get_db_connection

    conn = get_db_connection()
    try:
        return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")]
    finally:
        conn.close()


def test_choices_preserve_the_account_clock_across_local_holds(isolated, base, monkeypatch):
    from app import phoenix_account_pause

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    phoenix_account_pause.remember("account_challenge_pause", "2100")
    fake = FakeHsReplay()
    result = _refresh(base, fake)
    assert result["account_probe_skipped"] and ACCOUNT_API not in fake.calls
    assert result["premium_session"]["state"] == "unknown"
    assert result["premium_session"]["checked_at"] is None
    assert result["skipped_premium"] > 0 and result["attempted"] > 0
    assert all("BRONZE_THROUGH_GOLD" in url for url in fake.choice_calls())
    assert result["requests"] == len(fake.choice_calls()) and isolated == []
    assert json.loads(_rows(store.RUNS)[-1]["detail_json"])["account_probe_skipped"]


def test_refresh_stores_snapshots_only_on_change(isolated, base) -> None:
    fake = FakeHsReplay(
        answers={
            (113109, "BRONZE_THROUGH_GOLD"): FetchResult(
                "no_data", status=204, credits=1
            )
        }
    )
    result = _refresh(base, fake)
    assert result["state"] == "ok" and result["published"] is True
    assert result["attempted"] == 4 and result["no_data"] == 1
    assert result["scrape_do_credits"] == 5  # four targets plus the session probe
    assert all("GameType=RANKED_STANDARD" in url for url in fake.choice_calls())
    targets = {(row["card_id"], row["rank"]): row for row in _rows(store.TARGETS)}
    assert targets[("Core_LOE_115", "bronze_gold")]["state"] == "no_data"
    assert len(_rows(store.SNAPSHOTS)) == 4
    assert len(_rows(store.ROWS)) == 27

    # Nothing is due before the weekly TTL; an identical re-read adds no snapshot.
    assert _refresh(base, FakeHsReplay(), now=NOW + timedelta(days=1))["attempted"] == 0
    again = _refresh(base, fake, now=NOW + timedelta(days=8))
    assert again["unchanged"] == 4 and again["changed"] == 0
    assert len(_rows(store.SNAPSHOTS)) == 4


def test_refresh_respects_the_daily_credit_cap(isolated, base) -> None:
    settings = choices.Settings(
        standard_cards=2, wild_cards=0, scrape_do_daily_credits=3
    )
    result = _refresh(base, FakeHsReplay(), settings=settings)
    assert (
        result["scrape_do_credits"] == 3 and result["stop_reason"] == "scrape_do_budget"
    )
    later = _refresh(
        base, FakeHsReplay(), settings=settings, now=NOW + timedelta(hours=2)
    )
    assert later["scrape_do_credits"] == 0


def test_a_rejected_session_stops_the_run_and_alerts(isolated, base) -> None:
    fake = FakeHsReplay(account=FetchResult("denied", status=502))
    result = _refresh(base, fake)
    assert result["premium_session"]["state"] == "denied"
    assert result["stop_reason"] == "premium_session" and fake.choice_calls() == []
    assert result["state"] == "partial" and len(isolated) == 1


# --- read API --------------------------------------------------------------------


@pytest.fixture()
def client(isolated, base):
    _refresh(base, FakeHsReplay())
    from app.main import app

    return TestClient(app)


def test_card_choices_endpoint_contract(client) -> None:
    response = client.get("/v1/hsreplay/card-choices", params={"card": ILLIDARI})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["meta"]["source_id"] == "hsreplay_card_choices"
    assert body["meta"]["count"] == 9
    data = body["data"]
    assert data["format"] == "standard" and data["rank"] == "legend"
    assert data["card"]["kind"] == "discover" and data["card"]["name_ru"]
    assert data["stats"]["state"] == "ok" and data["stats"]["unidentified_rows"] == 1
    assert data["stats"]["source_url"] == "https://hsreplay.net/cards/97377/"
    first = data["options"][0]
    assert first["card_id"] == "DINO_136" and first["in_pool"] is True
    assert {"popularity", "win_rate", "low_sample", "undervalued", "name_ru"} <= set(
        first
    )
    assert data["pool"]["resolved"] is True and data["pool"]["total"] == 9
    assert all(card["has_stats"] for card in data["pool"]["cards"])
    assert {"format": "standard", "rank": "bronze_gold"} in data["available"]

    by_dbf = client.get("/v1/hsreplay/card-choices", params={"card": str(ILLIDARI_DBF)})
    assert by_dbf.json()["data"]["card"]["card_id"] == ILLIDARI


def test_untracked_and_unknown_cards(client) -> None:
    roots = client.get(
        "/v1/hsreplay/card-choices", params={"card": "CORE_AT_037"}
    ).json()
    assert roots["data"]["stats"]["state"] == "not_tracked"
    assert [card["has_stats"] for card in roots["data"]["pool"]["cards"]] == [
        False,
        False,
    ]
    wild = client.get(
        "/v1/hsreplay/card-choices", params={"card": ILLIDARI, "format": "wild"}
    ).json()["data"]
    assert wild["stats"]["state"] == "not_collected" and wild["options"] == []
    assert all(card["has_stats"] is False for card in wild["pool"]["cards"])
    excavate = client.get(
        "/v1/hsreplay/card-choices", params={"card": "DEEP_033"}
    ).json()
    assert (
        excavate["data"]["format"] == "wild"
        and len(excavate["data"]["pool"]["tiers"]) == 4
    )
    assert (
        client.get(
            "/v1/hsreplay/card-choices", params={"card": "CORE_BT_801"}
        ).status_code
        == 404
    )
    assert (
        client.get("/v1/hsreplay/card-choices", params={"card": "NOPE_1"}).status_code
        == 404
    )


def test_card_list_and_coverage(client) -> None:
    cards = client.get(
        "/v1/hsreplay/card-choices/cards", params={"format": "standard"}
    ).json()
    row = next(item for item in cards["data"] if item["card_id"] == ILLIDARI)
    assert {item["rank"] for item in row["collected"]} == {"legend", "bronze_gold"}
    coverage = client.get("/v1/hsreplay/card-choices/coverage").json()["data"]
    assert coverage["last_run"]["attempted"] == 4


def test_graphql_uses_the_same_assembler(monkeypatch, client, base) -> None:
    from app.db import get_db_connection

    conn = get_db_connection()
    try:
        stored = choices._load_stored(conn, ILLIDARI, "standard", "legend")
    finally:
        conn.close()

    class Fake:
        async def hsreplay_card_choices(self, **selector: Any) -> dict[str, Any]:
            assert selector == {
                "card_id": ILLIDARI,
                "format_name": "standard",
                "rank": "legend",
            }
            return stored

    monkeypatch.setattr("app.graphql_api.router.get_graphql_repository", lambda: Fake())
    response = client.post(
        "/v1/",
        json={"query": f'{{ hsreplayCardChoices(card: "{ILLIDARI}") }}'},
        follow_redirects=True,
    )
    assert response.status_code == 200, response.text
    graph = response.json()["data"]["hsreplayCardChoices"]
    rest = client.get("/v1/hsreplay/card-choices", params={"card": ILLIDARI}).json()[
        "data"
    ]
    assert graph["options"] == rest["options"] and graph["pool"] == rest["pool"]
    missing = client.post(
        "/v1/",
        json={"query": '{ hsreplayCardChoices(card: "CORE_BT_801") }'},
        follow_redirects=True,
    )
    assert missing.json()["data"]["hsreplayCardChoices"] is None
    bad = client.post(
        "/v1/",
        json={"query": f'{{ hsreplayCardChoices(card: "{ILLIDARI}", rank: "top") }}'},
        follow_redirects=True,
    )
    assert bad.json()["errors"][0]["extensions"]["code"] == "VALIDATION_ERROR"


def test_freshness_stays_at_last_success_when_not_due_or_out_of_budget(
    isolated, base
) -> None:
    from app.storage import load_dataset, load_status

    settings = choices.Settings(
        standard_cards=2, wild_cards=0, scrape_do_daily_credits=3
    )
    assert _refresh(base, FakeHsReplay(), settings=settings)["published"]
    original = load_dataset("hsreplay_card_choices")
    later = NOW + timedelta(hours=2)
    result = _refresh(base, FakeHsReplay(), settings=settings, now=later)
    assert not result["published"] and result["state"] == "partial"
    assert load_dataset("hsreplay_card_choices") == original
    status = load_status("hsreplay_card_choices")
    assert (
        status["serving_cached_dataset"]
        and status["last_refresh_at"] == later.isoformat()
    )
    assert result["fetched_at"] == status["fetched_at"] == original["fetched_at"]


def test_no_empty_publication_when_every_unavailable_target_requires_membership(
    isolated, base
) -> None:
    from app.storage import load_dataset, load_status

    fake = FakeHsReplay(account=FetchResult("denied", status=403))
    settings = choices.Settings(standard_cards=2, wild_cards=0, ranks=("legend",))
    result = _refresh(base, fake, settings=settings)
    assert not result["published"] and result["state"] == "partial"
    assert not load_dataset("hsreplay_card_choices")
    assert not load_status("hsreplay_card_choices").get("fetched_at")


@pytest.mark.parametrize(
    "account", [FetchResult("denied", status=403), FetchResult("error")]
)
def test_phoenix_can_publish_public_choices_without_a_membership(
    isolated, base, monkeypatch, account
):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    fake = FakeHsReplay(account=account)
    result = _refresh(base, fake)
    assert result["published"] and result["state"] == "partial"
    assert result["stop_reason"] == "premium_session" and result["attempted"] == 2
    assert len(fake.choice_calls()) == 2
    assert all("BRONZE_THROUGH_GOLD" in url for url in fake.choice_calls())
    assert result["targets_due_after_run"] == 2
    assert result["skipped_premium"] == 2


def test_an_older_source_date_cannot_replace_choices(isolated, base, monkeypatch):
    assert _refresh(base, FakeHsReplay())["published"]
    previous = {r["id"]: r["last_success_at"] for r in _rows(store.TARGETS)}
    monkeypatch.setitem(ILLIDARI_LEGEND, "as_of", "2021-01-01T00:00:00Z")
    result = _refresh(base, FakeHsReplay(), now=NOW + timedelta(days=15))
    assert result["failed"] and not result["published"]
    assert {r["id"]: r["last_success_at"] for r in _rows(store.TARGETS)} == previous


@pytest.mark.parametrize("status", [403, 429])
def test_choice_refusal_stops_at_one_target_without_false_premium_label(
    isolated, base, monkeypatch, status
):
    from app import phoenix_transport as phoenix
    from app.storage import load_status

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    calls = []

    async def offline(url, *args, **kwargs):
        calls.append(url)
        if url == ACCOUNT_API:
            raise phoenix.PhoenixError("account_http", 403)
        raise phoenix.PhoenixError("upstream", status)

    monkeypatch.setattr(phoenix, "replay", offline)
    result = _refresh(base, None)
    assert result["requests"] == len(calls) == 2 and result["attempted"] == 1
    assert "BRONZE_THROUGH_GOLD" in calls[1]
    expected = "phoenix_access_denied" if status == 403 else "phoenix_rate_limited"
    assert (
        result["stop_reason"]
        == load_status(choices.SOURCE_ID)["stop_reason"]
        == expected
    )
    assert result["premium_session"]["state"] == "denied"
    assert not result["published"] and not result["ok"]
    rows = _rows(store.TARGETS)
    assert not any(row["state"] == "premium_denied" for row in rows)


@pytest.mark.parametrize(
    "change",
    [
        "empty-list",
        "unnamed-only",
        "missing-id",
        "unnamed-twice",
        "not-an-object",
        "duplicate",
        "boolean",
        "negative",
        "fractional",
        "overflow",
        "missing-metric",
        "no-win-rate",
        "nan",
        "too-high",
        "negative-rate",
        "invalid-as-of",
        "missing-as-of",
        "other-card",
        "other-rank",
        "other-format",
        "bad-metadata",
    ],
)
def test_invalid_choice_input_cannot_replace_visible_choices(
    isolated, base, monkeypatch, change
):
    from copy import deepcopy

    from app.storage import load_dataset

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = choices.Settings(standard_cards=1, wild_cards=0, ranks=("bronze_gold",))
    assert _refresh(base, FakeHsReplay(), settings=settings)["published"]
    before = load_dataset(choices.SOURCE_ID)
    initial = _rows(store.TARGETS)[0]
    published = _rows(store.SNAPSHOTS)
    payload = deepcopy(ILLIDARI_LEGEND)
    items = payload["series"]["data"]["ALL"]
    row = next(item for item in items if item["dbf_id"])
    if change == "empty-list":
        items.clear()
    elif change == "unnamed-only":
        items[:] = [item for item in items if item["dbf_id"] is None]
    elif change == "missing-id":
        del row["dbf_id"]
    elif change == "unnamed-twice":
        items.append({"dbf_id": None})
    elif change == "not-an-object":
        items.append("bad")
    elif change == "duplicate":
        items.append({**row, "dbf_id": str(row["dbf_id"])})
    elif change in ("boolean", "negative", "fractional", "overflow"):
        row["dbf_id"] = {
            "boolean": True,
            "negative": -7,
            "fractional": 14.1,
            "overflow": 2**50,
        }[change]
    elif change == "missing-metric":
        del row["popularity"]
    elif change == "no-win-rate":
        row["win_rate"] = None
    elif change == "nan":
        row["win_rate"] = "NaN"
    elif change == "too-high":
        row["popularity"] = 101
    elif change == "negative-rate":
        row["win_rate"] = -0.5
    elif change == "invalid-as-of":
        payload["as_of"] = "yesterday"
    elif change == "missing-as-of":
        del payload["as_of"]
    elif change == "bad-metadata":
        payload["series"]["metadata"] = {"selected_params": "bad"}
    else:
        selected = {
            "card_id": initial["dbf_id"],
            "LeagueRankRange": "BRONZE_THROUGH_GOLD",
            "GameType": "RANKED_STANDARD",
        }
        field = {
            "other-card": "card_id",
            "other-rank": "LeagueRankRange",
            "other-format": "GameType",
        }[change]
        selected[field] = "incorrect"
        payload["series"]["metadata"] = {"selected_params": selected}
    fake = FakeHsReplay(
        answers={
            (initial["dbf_id"], "BRONZE_THROUGH_GOLD"): FetchResult(
                "ok", payload=payload
            )
        }
    )
    result = _refresh(base, fake, settings=settings, now=NOW + timedelta(days=8))
    assert result["failed"] == 1 and not result["published"] and not result["no_data"]
    assert _rows(store.SNAPSHOTS) == published
    target = _rows(store.TARGETS)[0]
    assert target["latest_snapshot_id"] == initial["latest_snapshot_id"]
    assert target["last_success_at"] == initial["last_success_at"]
    assert load_dataset(choices.SOURCE_ID) == before


@pytest.mark.parametrize("outcome", ["answer", "no_data"])
def test_valid_choices_keep_exact_ids_and_explicit_empty_responses(
    isolated, base, monkeypatch, outcome
):
    from copy import deepcopy

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = choices.Settings(standard_cards=1, wild_cards=0, ranks=("bronze_gold",))
    target = choices.plan_targets(base, settings, times_played=_played(base))[0]
    payload = deepcopy(ILLIDARI_LEGEND)
    row = next(i for i in payload["series"]["data"]["ALL"] if i["dbf_id"])
    row.update(dbf_id=str(row["dbf_id"]), win_rate=100, popularity=0)
    payload["series"]["metadata"] = {
        "selected_params": {
            "card_id": str(target["dbf_id"]),
            "LeagueRankRange": "BRONZE_THROUGH_GOLD",
            "GameType": "RANKED_STANDARD",
        }
    }
    answer = (
        FetchResult("ok", payload=payload)
        if outcome == "answer"
        else FetchResult("no_data", status=204)
    )
    fake = FakeHsReplay(answers={(target["dbf_id"], "BRONZE_THROUGH_GOLD"): answer})
    result = _refresh(base, fake, settings=settings)
    assert result["published"] and result["changed"] == 1
    assert _rows(store.SNAPSHOTS)[0]["rows_total"] == (9 if outcome == "answer" else 0)
    assert result["no_data"] == int(outcome == "no_data")


def test_phoenix_does_not_probe_account_for_fresh_or_only_public_targets(
    isolated, base, monkeypatch
):
    from app.storage import load_status

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = choices.Settings(standard_cards=1, wild_cards=1, ranks=("bronze_gold",))
    fake = FakeHsReplay(account=FetchResult("denied", status=403))
    first = _refresh(base, fake, settings=settings)
    assert first["ok"] and first["published"]
    assert fake.calls == fake.choice_calls() and len(fake.calls) == 2
    idle = _refresh(base, fake, settings=settings, now=NOW + timedelta(days=1))
    assert idle["ok"] and not idle["published"] and idle["requests"] == 0
    assert len(fake.calls) == 2 and not isolated
    assert idle["fetched_at"] == first["fetched_at"]
    assert not load_status(choices.SOURCE_ID).get("failure_reason_code")
    assert idle["premium_session"]["checked_at"] is None


@pytest.mark.parametrize(
    ("offset", "deadline", "expected"),
    [
        (1.2, 1200, True),
        (10.3, 1200, True),
        (60, 1200, True),
        (61, 1200, False),
        (10, 5, False),
        (65, 120, False),
    ],
)
def test_one_clock_recheck_catches_weekly_expiry_without_reading_early(
    isolated, base, monkeypatch, offset, deadline, expected
):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = choices.Settings(
        standard_cards=2, wild_cards=0, deadline_seconds=deadline
    )
    first = _refresh(base, FakeHsReplay(), settings=settings)
    assert first["published"]
    expires = NOW + timedelta(hours=choices.TTL_HOURS)
    clock = [expires - timedelta(seconds=offset)]
    monkeypatch.setattr(choices, "_now", lambda: clock[0])
    sleeps = []

    async def advance(wait):
        assert 0 < wait <= 60
        clock[0] += timedelta(seconds=wait)
        sleeps.append(wait)

    monkeypatch.setattr(choices.asyncio, "sleep", advance)
    fake = FakeHsReplay(account=FetchResult("denied", status=403))

    async def read(url):
        assert clock[0] >= expires, "must not prefetch before TTL"
        return await fake(url)

    result = _refresh(base, read, settings=settings, now=None)
    if expected:
        assert sleeps == [offset]
        assert result["skipped_premium"] == 2 and result["attempted"] == 2
        assert result["published"] and result["targets_due_after_run"] == 2
        assert len(fake.calls) == 3 and fake.calls[0] == ACCOUNT_API
        for row in _rows(store.TARGETS):
            assert (
                row["last_success_at"]
                == (expires if row["rank"] == "bronze_gold" else NOW).isoformat()
            )
    else:
        assert not sleeps and not fake.calls
        assert result["ok"] and result["requests"] == result["targets_due"] == 0


def test_recheck_respects_backoff_clock_and_frozen_time(isolated, base, monkeypatch):
    from app.db import get_db_connection

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    assert _refresh(base, FakeHsReplay())["published"]
    early = NOW + timedelta(weeks=1, seconds=-4)
    monkeypatch.setattr(choices, "_now", lambda: early)

    async def forbidden(*a, **k):
        pytest.fail("no wait and no transport expected")

    monkeypatch.setattr(choices.asyncio, "sleep", forbidden)
    assert _refresh(base, forbidden, now=early)["targets_due"] == 0
    conn = get_db_connection()
    try:
        with conn:
            conn.execute(
                f"update {store.TARGETS} set next_attempt_after=?",
                ((early + timedelta(hours=6)).isoformat(),),
            )
    finally:
        conn.close()
    assert _refresh(base, forbidden, now=None)["targets_due"] == 0


def test_clock_recheck_uses_one_wait_and_skips_blocked_rows(
    isolated, base, monkeypatch
):
    from app.db import get_db_connection

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    assert _refresh(base, FakeHsReplay())["published"]
    start = NOW + timedelta(weeks=1)
    clock = [start]
    monkeypatch.setattr(choices, "_now", lambda: clock[0])
    waits = []

    async def advance(delay):
        waits.append(delay)
        clock[0] += timedelta(seconds=delay)

    monkeypatch.setattr(choices.asyncio, "sleep", advance)
    conn = get_db_connection()
    try:
        with conn:
            conn.execute(
                f"update {store.TARGETS} set last_success_at=? where rank='legend'",
                ((NOW - timedelta(seconds=5)).isoformat(),),
            )
            conn.execute(
                f"update {store.TARGETS} set last_success_at=? where rank='bronze_gold'",
                ((NOW + timedelta(seconds=10)).isoformat(),),
            )
            conn.execute(
                f"update {store.TARGETS} set next_attempt_after=? where rank='bronze_gold' and dbf_id=?",
                ((start + timedelta(hours=1)).isoformat(), ILLIDARI_DBF),
            )
    finally:
        conn.close()
    fake = FakeHsReplay(account=FetchResult("denied", status=403))
    result = _refresh(base, fake, now=None)
    assert waits == [10] and result["targets_due"] == 3
    assert result["attempted"] == 1 and result["skipped_premium"] == 2
    assert len(fake.calls) == 2 and "card_id=113109" in fake.calls[-1]


@pytest.mark.parametrize(
    "change",
    [
        "future", "naive", "date_only", "extreme_offset", "other_card_root",
        "other_format_root_meta", "other_region_series", "other_rank_alias",
        "bad_root_params", "bad_series_params", "bad_metadata", "duplicate_card_alias",
    ],
)
def test_phoenix_bad_choices_cannot_move_a_good_snapshot(
    isolated, base, monkeypatch, change,
):
    from copy import deepcopy

    from app.storage import load_dataset

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = choices.Settings(standard_cards=1, wild_cards=0, ranks=("bronze_gold",))
    assert _refresh(base, FakeHsReplay(), settings=settings)["published"]
    original = _rows(store.TARGETS)[0]
    dataset = load_dataset(choices.SOURCE_ID)
    snapshots = _rows(store.SNAPSHOTS)
    payload = deepcopy(ILLIDARI_LEGEND)
    next_read = NOW + timedelta(days=8)
    payload["as_of"] = next_read.isoformat()
    payload["series"]["data"]["ALL"][0]["win_rate"] = 61.5
    if change == "future":
        payload["as_of"] = (next_read + timedelta(microseconds=1)).isoformat()
    elif change == "naive":
        payload["as_of"] = next_read.replace(tzinfo=None).isoformat()
    elif change == "date_only":
        payload["as_of"] = next_read.date().isoformat()
    elif change == "extreme_offset":
        payload["as_of"] = "9999-12-31T23:59:59-05:00"
    elif change == "other_card_root":
        payload["selected_params"] = {"card_id": original["dbf_id"] + 1}
    elif change == "other_format_root_meta":
        payload["metadata"] = {"selected_params": {"game_type": "RANKED_WILD"}}
    elif change == "other_region_series":
        payload["series"]["selected_params"] = {"region": "EU"}
    elif change == "other_rank_alias":
        payload["series"]["metadata"] = {"selected_params": {"league_rank_range": "LEGEND"}}
    elif change == "bad_metadata":
        payload["metadata"] = []
    elif change == "bad_root_params":
        payload["selected_params"] = []
    elif change == "bad_series_params":
        payload["series"]["selected_params"] = None
    elif change == "duplicate_card_alias":
        payload["series"]["metadata"] = {
            "selected_params": {"card_id": original["dbf_id"], "cardId": 2}
        }
    fake = FakeHsReplay(answers={
        (original["dbf_id"], "BRONZE_THROUGH_GOLD"): FetchResult("ok", payload=payload)
    })
    result = _refresh(base, fake, settings=settings, now=next_read)
    assert result["failed"] == result["requests"] == 1
    assert not result["published"] and not result["no_data"]
    assert _rows(store.SNAPSHOTS) == snapshots
    target = _rows(store.TARGETS)[0]
    for key in ("last_success_at", "latest_snapshot_id", "last_changed_at"):
        assert target[key] == original[key]
    assert load_dataset(choices.SOURCE_ID) == dataset


def test_phoenix_choices_accept_a_source_clock_between_start_and_receipt(
    isolated, base, monkeypatch,
):
    from copy import deepcopy

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = choices.Settings(standard_cards=1, wild_cards=0, ranks=("bronze_gold",))
    clock = [NOW]
    monkeypatch.setattr(choices, "_now", lambda: clock[0])
    payload = deepcopy(ILLIDARI_LEGEND)

    async def read(url):
        assert url.startswith(choices.CHOICES_API)
        clock[0] += timedelta(seconds=2)
        payload["as_of"] = clock[0].astimezone(UTC).isoformat()
        payload["selected_params"] = {"cardId": ILLIDARI_DBF, "region": "ALL"}
        payload["series"]["metadata"] = {
            "selected_params": {"GameType": "RANKED_STANDARD", "LeagueRankRange": "BRONZE_THROUGH_GOLD"}
        }
        return FetchResult("ok", payload=payload)

    result = _refresh(base, read, settings=settings, now=None)
    assert result["published"] and result["changed"] == 1
    assert _rows(store.TARGETS)[0]["last_success_at"] == clock[0].isoformat()
    assert _rows(store.SNAPSHOTS)[0]["fetched_at"] == clock[0].isoformat()


def test_choice_clock_cannot_look_fresh_in_the_future_or_stall_a_weekly_job():
    target = {"last_success_at": (NOW + timedelta(seconds=10)).isoformat()}
    assert choices._target_stale(target, NOW)
    assert choices.due_score(target, NOW) is not None
    target["next_attempt_after"] = (NOW + timedelta(seconds=60)).isoformat()
    assert choices.due_score(target, NOW) is None
    target["last_success_at"] = (NOW - timedelta(hours=2 * choices.TTL_HOURS)).isoformat()
    assert not choices._target_stale(target, NOW)
    assert choices._target_stale(target, NOW + timedelta(seconds=1))


@pytest.mark.parametrize("reason", ["paused", "overloaded", "daily_limit", "batch_paused"])
def test_deferred_public_choice_is_not_a_failed_upstream_request(
    isolated, base, monkeypatch, reason,
):
    from app.storage import load_dataset

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = choices.Settings(standard_cards=2, wild_cards=0, ranks=("bronze_gold",))
    assert _refresh(base, FakeHsReplay(), settings=settings)["published"]
    original = _rows(store.TARGETS)
    dataset = load_dataset(choices.SOURCE_ID)
    called = []

    async def hold(url, *args, **kwargs):
        called.append(url)
        assert url.startswith(choices.CHOICES_API)
        raise choices.phoenix.PhoenixError(reason, 429)

    monkeypatch.setattr(choices.phoenix, "replay", hold)
    result = _refresh(base, None, settings=settings, now=NOW + timedelta(days=8))
    assert len(called) == 1
    assert result["requests"] == result["attempted"] == result["failed"] == 0
    assert result["targets_due_after_run"] == result["targets_due"] == 2
    assert not result["published"] and not result["ok"] and result["stop_reason"]
    assert result["outcomes"] == {} and result["account_probe_skipped"]
    for row, prior in zip(_rows(store.TARGETS), original, strict=True):
        for key in ("state", "last_attempt_at", "last_success_at", "latest_snapshot_id",
                    "last_error", "consecutive_failures", "next_attempt_after"):
            assert row[key] == prior[key]
    assert load_dataset(choices.SOURCE_ID) == dataset
    assert isolated == []


@pytest.mark.parametrize("remove_first", [False, True])
def test_unidentified_choice_count_is_a_published_number(
    isolated, base, monkeypatch, remove_first,
):
    from copy import deepcopy

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    settings = choices.Settings(standard_cards=1, wild_cards=0, ranks=("bronze_gold",))
    expected = [int(not remove_first), int(remove_first), int(remove_first)]
    for index, count in enumerate(expected):
        payload = deepcopy(ILLIDARI_LEGEND)
        if not count:
            rows = payload["series"]["data"]["ALL"]
            rows[:] = [row for row in rows if row["dbf_id"] is not None]
        fake = FakeHsReplay(answers={
            (ILLIDARI_DBF, "BRONZE_THROUGH_GOLD"): FetchResult("ok", payload=payload)
        })
        result = _refresh(base, fake, settings=settings, now=NOW + timedelta(days=index * 8))
        assert result["changed"] == int(index < 2)
        assert result["unchanged"] == int(index == 2)
        stats = choices.get_card_choices(ILLIDARI, rank="bronze_gold", base=base)["stats"]
        assert stats["unidentified_rows"] == count and stats["options_total"] == 9
    snapshots = _rows(store.SNAPSHOTS)
    assert [row["unidentified_rows"] for row in snapshots] == expected[:2]
    assert snapshots[0]["content_hash"] == snapshots[1]["content_hash"]
    assert _rows(store.TARGETS)[0]["latest_snapshot_id"] == snapshots[1]["id"]


def test_choices_conditional_read_follows_the_age_of_this_slice(client, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    clock = [NOW]
    monkeypatch.setattr(choices, "_now", lambda: clock[0])
    path = "/v1/hsreplay/card-choices"
    params = {"card": ILLIDARI}
    first = client.get(path, params=params)
    assert first.status_code == 200 and not first.json()["meta"]["stale"]
    old = first.headers["etag"]
    conditional = {"If-None-Match": "W/" + old}
    same = client.get(path, params=params, headers=conditional)
    assert same.status_code == 304 and not same.content
    clock[0] += timedelta(days=99)
    later = client.get(path, params=params, headers=conditional)
    assert later.status_code == 200 and later.headers["etag"] != old
    assert later.json()["meta"]["stale"] and later.json()["data"]["stats"]["stale"]
    assert first.json()["meta"]["fetched_at"] == later.json()["meta"]["fetched_at"]
    assert first.headers["cache-control"] == later.headers["cache-control"] == "no-cache"
    recent = client.head(path, params=params, headers=conditional)
    assert recent.status_code == 200 and recent.headers["etag"] == later.headers["etag"]
    latest = client.head(path, params=params, headers={"If-None-Match": later.headers["etag"]})
    assert latest.status_code == 304 and not recent.content and not latest.content
    assert latest.headers["cache-control"] == "no-cache"


def test_choice_reports_describe_a_real_access_block_and_a_subsequent_hold(
    isolated, base, monkeypatch,
):
    from app import phoenix_account_pause
    from app.storage import load_status

    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")

    async def alert(source_id, state, detail, url):
        isolated.append(state)

    monkeypatch.setattr("app.fetcher.send_telegram_alert", alert)
    fake = FakeHsReplay(account=FetchResult("denied", status=403, stop_reason="phoenix_challenge_confirmed"))
    result = _refresh(base, fake)
    assert isolated == ["premium_access_blocked"]
    assert result["premium_session"]["failure_reason_code"] == "access_blocked"
    posted = load_status(choices.SOURCE_ID)
    assert "PREMIUM SESSION DENIED" not in posted["detail"]
    assert "login" not in posted["detail"]
    previous = choices.premium_session_from_run(choices._read(store.latest_finished_run))
    assert previous["http_status"] == 403
    phoenix_account_pause.remember("account_challenge_pause", "2600")
    next_ = _refresh(base, fake, now=NOW + timedelta(days=9))
    assert next_["account_probe_skipped"] is True
    assert isolated == ["premium_access_blocked"]
    current = choices.premium_session_from_run(choices._read(store.latest_finished_run))
    assert current["checked_at"] == previous["checked_at"]
    assert current["local_hold"] is True and current.get("http_status") is None
    assert current["failure_reason_code"] == "access_blocked"
    assert "PREMIUM SESSION DENIED" not in load_status(choices.SOURCE_ID)["detail"]
