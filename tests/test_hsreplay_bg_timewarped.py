from __future__ import annotations

import asyncio
import copy
import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from app import hsreplay_bg_timewarped as tw
from app.storage import load_dataset, load_status

FIXTURES = Path(__file__).resolve().parent / "fixtures/hsreplay_bg_timewarped"
# Live answers of hsreplay.net on 2026-12-05 (TOP_50_PERCENT, LAST_7_DAYS):
# the premium /api/v1/battlegrounds/timewarped/ and the free .../free/ endpoint.
PREMIUM = json.loads(
    gzip.decompress((FIXTURES / "premium_top50_last7.json.gz").read_bytes())
)
FREE = json.loads(gzip.decompress((FIXTURES / "free_top50_last7.json.gz").read_bytes()))
# HearthstoneJSON enUS/ruRU entries of three timewarped cards and their goldens.
CARDS = json.loads((FIXTURES / "cards.json").read_text(encoding="utf-8"))

BUSKER = 126235  # BG34_Giant_001, minor (tier 3) Pirate
MOLTEN_ROCK = 126285  # BG34_Giant_006, major (tier 5) Elemental
EVOLVING_TAVERN = 126154  # BG34_Treasure_900, minor spell
DEFAULT = tw.TimewarpedSlice(tw.DEFAULT_MMR, tw.DEFAULT_TIME_RANGE)


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    en = {card["dbfId"]: card for card in CARDS["enUS"]}
    ru = {card["id"]: card for card in CARDS["ruRU"]}
    monkeypatch.setattr(tw, "cards_by_dbfid", lambda: en)
    monkeypatch.setattr(
        tw, "cards_by_id", lambda locale="enUS": ru if locale == "ruRU" else {}
    )
    tw._DATASET_CACHE.update({"identity": None, "slices": {}})
    yield tmp_path
    tw._DATASET_CACHE.update({"identity": None, "slices": {}})


def _fetcher(
    *, premium: Any = PREMIUM, free: Any = FREE, calls: list[str] | None = None
):
    async def fetch(url: str, cache_key: str) -> Any:
        if calls is not None:
            calls.append(url)
        answer = free if "/timewarped/free/" in url else premium
        if isinstance(answer, BaseException):
            raise answer
        return copy.deepcopy(answer)

    return fetch


def _refresh(
    *, slices=(DEFAULT,), now: datetime | None = None, **kwargs
) -> dict[str, Any]:
    return asyncio.run(
        tw.refresh_bg_timewarped(slices=slices, fetch=_fetcher(**kwargs), now=now)
    )


def _row(rows: list[dict[str, Any]], dbf_id: int) -> dict[str, Any]:
    return next(row for row in rows if row["dbf_id"] == dbf_id)


# --- parsing and publication checks ---------------------------------------------


def test_live_premium_answer_parses_every_row() -> None:
    rows, bad = tw.parse_payload(PREMIUM)

    assert (len(rows), bad) == (203, 0)
    assert {row["tech_level"] for row in rows} == {3, 5}
    assert _row(rows, BUSKER) == {
        "dbf_id": BUSKER,
        "tech_level": 3,
        "games": 4137,
        "pick_rate": 23.03,
        "popularity": 0.27,
        "times_offered": 17956,
        "times_chosen": 4137,
        "avg_placement": 4.4295,
        "top1_rate": 14.26,
        "placement_distribution": [
            14.26,
            12.4,
            11.63,
            12.35,
            12.35,
            12.5,
            13.22,
            11.29,
        ],
        "confidence_interval": 0.07,
        "tier": "D",
    }
    assert tw.check_slice(rows, bad=bad, premium=True) == []


def test_free_answer_is_not_premium_but_publishes_as_free() -> None:
    rows, bad = tw.parse_payload(FREE)

    assert all(row["avg_placement"] is None and row["tier"] is None for row in rows)
    assert any(
        "premium placement" in reason
        for reason in tw.check_slice(rows, bad=bad, premium=True)
    )
    assert tw.check_slice(rows, bad=bad, premium=False) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"battlegrounds_tech_level": 4}, "unknown tech level"),
        ({"timewarped_dbf_id": True}, "not a count"),
        ({"pick_rate": 140.0}, "out of range"),
        ({"avg_final_placement": 0.5}, "out of range"),
        ({"final_placement_distribution": [50, 50, 50, 0, 0, 0, 0, 0]}, "sum to 100"),
        ({"final_placement_distribution": [100]}, "8 values"),
    ],
)
def test_row_contract_rejects_broken_values(change, message) -> None:
    item = {**PREMIUM["data"][0], **change}

    with pytest.raises(ValueError, match=message):
        tw.parse_row(item)


def test_unknown_tier_is_dropped_not_guessed() -> None:
    assert tw.parse_row({**PREMIUM["data"][0], "tier": "z"})["tier"] is None
    assert tw.parse_row({**PREMIUM["data"][0], "tier": "s"})["tier"] == "S"


def test_payload_without_data_list_is_a_contract_error() -> None:
    with pytest.raises(tw.PayloadRejected):
        tw.parse_payload({"detail": "Not found."})
    with pytest.raises(tw.PayloadRejected):
        tw.parse_payload("<html>")


def test_publication_checks_name_each_problem() -> None:
    rows, _ = tw.parse_payload(PREMIUM)
    minors = [row for row in rows if row["tech_level"] == 3]

    assert "no rows of tech level 5" in tw.check_slice(minors, bad=0, premium=True)
    assert "duplicate cards" in tw.check_slice(rows + rows[:1], bad=0, premium=True)
    assert any(
        "rows rejected" in reason
        for reason in tw.check_slice(rows, bad=20, premium=True)
    )
    assert any(
        "usable rows" in reason
        for reason in tw.check_slice(rows[:50], bad=0, premium=True)
    )
    assert any(
        "in the last snapshot" in reason
        for reason in tw.check_slice(
            rows[:110], bad=0, premium=True, previous_count=203
        )
    )


def test_cli_slices_are_validated() -> None:
    assert tw.slices_from_cli(None) == tw.DEFAULT_SLICES
    assert len(tw.DEFAULT_SLICES) == 8
    assert tw.slices_from_cli(["top_20_percent:current_battlegrounds_patch"]) == (
        tw.TimewarpedSlice("TOP_20_PERCENT", "CURRENT_BATTLEGROUNDS_PATCH"),
    )
    with pytest.raises(ValueError, match="Unsupported mmr"):
        tw.slices_from_cli(["TOP_1_PERCENT:LAST_7_DAYS"])
    with pytest.raises(ValueError, match="Unsupported period"):
        tw.slices_from_cli(["ALL:LAST_3_DAYS"])


# --- refresh ----------------------------------------------------------------------


def test_refresh_reads_each_slice_once_and_publishes_premium(isolated) -> None:
    calls: list[str] = []
    result = asyncio.run(tw.refresh_bg_timewarped(fetch=_fetcher(calls=calls)))

    assert result["ok"] and result["published"] and result["state"] == "ok"
    assert len(calls) == 8 and all("/timewarped/?" in url for url in calls)
    assert {
        (query["BattlegroundsMMRPercentile"][0], query["BattlegroundsTimeRange"][0])
        for query in (parse_qs(urlsplit(url).query) for url in calls)
    } == {(slice_.mmr, slice_.period) for slice_ in tw.DEFAULT_SLICES}
    structured = load_dataset(tw.SOURCE_ID)["data"]["structured"]
    assert structured["type"] == "bg_timewarped"
    assert len(structured["slices"]) == 8
    snapshot = structured["slices"]["TOP_50_PERCENT:LAST_7_DAYS"]
    assert (snapshot["stats_level"], snapshot["count"]) == ("premium", 203)
    status = load_status(tw.SOURCE_ID)
    assert status["state"] == "ok" and status["rows_total"] == 8 * 203


def test_failed_premium_read_keeps_the_last_good_premium_snapshot(isolated) -> None:
    first = _refresh()
    assert first["published"]
    before = load_dataset(tw.SOURCE_ID)
    calls: list[str] = []

    result = asyncio.run(
        tw.refresh_bg_timewarped(
            slices=(DEFAULT,),
            fetch=_fetcher(premium=RuntimeError("blocked"), calls=calls),
        )
    )

    assert not result["ok"] and not result["published"]
    assert result["slices"][0]["state"] == "kept_premium"
    assert result["serving_cached_dataset"] is True
    assert all("/free/" not in url for url in calls)
    assert load_dataset(tw.SOURCE_ID) == before
    status = load_status(tw.SOURCE_ID)
    assert status["state"] == "ok" and status["serving_cached_dataset"] is True
    assert status["last_refresh_state"] == "fetch_error"
    assert "RuntimeError: blocked" in status["last_refresh_error"]


def test_without_premium_the_free_endpoint_fills_a_cold_slice(isolated) -> None:
    result = _refresh(premium={"data": FREE["data"]})

    assert result["slices"][0]["state"] == "stored_free"
    assert result["slices"][0]["premium_state"] == "quality_rejected"
    snapshot = load_dataset(tw.SOURCE_ID)["data"]["structured"]["slices"][DEFAULT.key]
    assert snapshot["stats_level"] == "free"
    assert load_status(tw.SOURCE_ID)["state"] == "partial"


def test_an_old_premium_snapshot_gives_way_to_a_fresh_free_read(isolated) -> None:
    old = datetime.now(UTC) - timedelta(hours=tw.PREMIUM_KEEP_HOURS + 1)
    _refresh(now=old)

    result = _refresh(premium=RuntimeError("premium lost"))

    assert result["slices"][0]["state"] == "stored_free"
    snapshot = load_dataset(tw.SOURCE_ID)["data"]["structured"]["slices"][DEFAULT.key]
    assert snapshot["stats_level"] == "free"


def test_a_shrunken_answer_is_rejected_and_the_old_one_stays(isolated) -> None:
    _refresh()
    shrunken = {"data": PREMIUM["data"][:110]}

    result = _refresh(premium=shrunken, free=RuntimeError("unused"))

    assert result["slices"][0]["state"] == "kept_premium"
    assert "in the last snapshot" in result["slices"][0]["premium_error"]
    snapshot = load_dataset(tw.SOURCE_ID)["data"]["structured"]["slices"][DEFAULT.key]
    assert snapshot["count"] == 203


def test_every_failure_without_a_snapshot_is_a_fetch_error(isolated) -> None:
    result = _refresh(premium=RuntimeError("down"), free=RuntimeError("down"))

    assert result["state"] == "fetch_error" and not result["published"]
    assert load_dataset(tw.SOURCE_ID) is None
    assert load_status(tw.SOURCE_ID)["state"] == "fetch_error"


# --- read API -------------------------------------------------------------------------


@pytest.fixture()
def client(isolated):
    _refresh(slices=tw.DEFAULT_SLICES)
    from app.main import app

    return TestClient(app)


def test_list_returns_the_whole_slice_best_first(client) -> None:
    response = client.get("/v1/battlegrounds/timewarped")

    assert response.status_code == 200
    body = response.json()
    meta = body["meta"]
    assert meta["source_id"] == tw.SOURCE_ID
    assert (meta["mmr"], meta["period"], meta["stats_level"]) == (
        "TOP_50_PERCENT",
        "LAST_7_DAYS",
        "premium",
    )
    assert (meta["count"], meta["limit"], meta["offset"], meta["stale"]) == (
        203,
        300,
        0,
        False,
    )
    rows = body["data"]
    assert len(rows) == 203
    placements = [row["avg_placement"] for row in rows]
    assert placements == sorted(placements)
    assert _row(rows, BUSKER) == {
        "dbf_id": BUSKER,
        "card_id": "BG34_Giant_001",
        "name": "Timewarped Busker",
        "name_ru": next(
            card["name"] for card in CARDS["ruRU"] if card["dbfId"] == BUSKER
        ),
        "text_ru": next(
            card["text"] for card in CARDS["ruRU"] if card["dbfId"] == BUSKER
        ),
        "card_type": "minion",
        "timewarp": "minor",
        "tavern_tier": 3,
        "chronum_cost": 1,
        "minion_types": ["PIRATE"],
        "mechanics": ["BATTLECRY", "DEATHRATTLE"],
        "golden_dbf_id": 127346,
        "golden_card_id": "BG34_Giant_001_G",
        "tier": "D",
        "avg_placement": 4.4295,
        "top1_rate": 14.26,
        "pick_rate": 23.03,
        "popularity": 0.27,
        "games": 4137,
        "times_offered": 17956,
        "times_chosen": 4137,
        "placement_distribution": [
            14.26,
            12.4,
            11.63,
            12.35,
            12.35,
            12.5,
            13.22,
            11.29,
        ],
        "confidence_interval": 0.07,
    }
    spell = _row(rows, EVOLVING_TAVERN)
    assert (spell["card_type"], spell["minion_types"], spell["golden_dbf_id"]) == (
        "spell",
        [],
        None,
    )
    unknown = next(
        row
        for row in rows
        if row["dbf_id"] not in {BUSKER, MOLTEN_ROCK, EVOLVING_TAVERN}
    )
    assert unknown["name"] is None and unknown["timewarp"] in {"minor", "major"}
    assert (unknown["mechanics"], unknown["text_ru"]) == ([], None)


def test_filters_sorting_and_paging(client) -> None:
    major = client.get(
        "/v1/battlegrounds/timewarped", params={"timewarp": "major"}
    ).json()
    assert major["meta"]["count"] == len(major["data"]) > 0
    assert {row["timewarp"] for row in major["data"]} == {"major"}
    assert {row["tavern_tier"] for row in major["data"] if row["card_id"]} == {5}

    spells = client.get(
        "/v1/battlegrounds/timewarped", params={"card_type": "spell"}
    ).json()
    assert [row["dbf_id"] for row in spells["data"]] == [EVOLVING_TAVERN]

    picks = client.get(
        "/v1/battlegrounds/timewarped", params={"sort": "pick_rate"}
    ).json()["data"]
    assert [row["pick_rate"] for row in picks] == sorted(
        (row["pick_rate"] for row in picks), reverse=True
    )

    tiers = client.get("/v1/battlegrounds/timewarped", params={"sort": "tier"}).json()[
        "data"
    ]
    assert tiers[0]["tier"] == "S" and tiers[-1]["tier"] in {"F", None}

    page = client.get(
        "/v1/battlegrounds/timewarped",
        params={
            "mmr": "all",
            "period": "CURRENT_BATTLEGROUNDS_PATCH",
            "limit": 10,
            "offset": 200,
        },
    ).json()
    assert (page["meta"]["mmr"], page["meta"]["count"], len(page["data"])) == (
        "ALL",
        203,
        3,
    )


@pytest.mark.parametrize(
    "params",
    [
        {"mmr": "TOP_1_PERCENT"},
        {"period": "LAST_3_DAYS"},
        {"sort": "name"},
        {"timewarp": "huge"},
        {"card_type": "hero"},
        {"limit": 501},
    ],
)
def test_unsupported_filters_are_422(client, params) -> None:
    assert client.get("/v1/battlegrounds/timewarped", params=params).status_code == 422


def test_a_slice_that_was_never_collected_is_503(isolated) -> None:
    from app.main import app

    response = TestClient(app).get("/v1/battlegrounds/timewarped")

    assert response.status_code == 503
    assert "not collected yet" in response.json()["detail"]


def test_slices_endpoint_lists_every_stored_slice(client) -> None:
    body = client.get("/v1/battlegrounds/timewarped/slices").json()

    assert body["meta"]["count"] == 8 and body["meta"]["stale"] is False
    assert body["data"][0] == {
        "mmr": "ALL",
        "period": "LAST_7_DAYS",
        "stats_level": "premium",
        "fetched_at": body["data"][0]["fetched_at"],
        "count": 203,
        "stale": False,
    }


def test_cache_revision_changes_when_a_slice_turns_stale(client) -> None:
    fresh = tw.cache_revision()
    later = datetime.now(UTC) + timedelta(hours=tw.STALE_HOURS + 1)

    assert tw.cache_revision(later) != fresh
    assert tw.cache_revision() == fresh
    first = client.get("/v1/battlegrounds/timewarped")
    etag = first.headers.get("etag")
    assert etag
    assert (
        client.get(
            "/v1/battlegrounds/timewarped", headers={"If-None-Match": etag}
        ).status_code
        == 304
    )


def test_without_the_card_base_the_statistics_stay_but_are_not_cached(
    client, monkeypatch
) -> None:
    def unavailable():
        raise OSError("HearthstoneJSON unavailable")

    monkeypatch.setattr(tw, "cards_by_dbfid", unavailable)

    response = client.get("/v1/battlegrounds/timewarped", params={"limit": 1})

    assert response.status_code == 200
    row = response.json()["data"][0]
    assert (row["name"], row["mechanics"], row["text_ru"]) == (None, [], None)
    assert response.headers["cache-control"] == "no-store"
    assert "etag" not in response.headers


def test_mechanics_join_mechanics_and_referenced_tags_without_duplicates(
    client, monkeypatch
) -> None:
    en = {card["dbfId"]: dict(card) for card in CARDS["enUS"]}
    en[BUSKER]["mechanics"] = ["DEATHRATTLE", "BATTLECRY", "DEATHRATTLE"]
    en[BUSKER]["referencedTags"] = ["TAUNT", "BATTLECRY", None]
    en[MOLTEN_ROCK]["mechanics"] = "TRIGGER_VISUAL"  # not a list: ignored
    monkeypatch.setattr(tw, "cards_by_dbfid", lambda: en)

    rows = client.get("/v1/battlegrounds/timewarped").json()["data"]

    assert _row(rows, BUSKER)["mechanics"] == ["BATTLECRY", "DEATHRATTLE", "TAUNT"]
    assert _row(rows, MOLTEN_ROCK)["mechanics"] == []
    spell = _row(rows, EVOLVING_TAVERN)
    assert spell["mechanics"] == []
    assert spell["text_ru"].startswith("Вы получаете «Эволюцию таверны»")


def test_russian_text_is_null_without_the_localized_card_base(
    client, monkeypatch
) -> None:
    def unavailable(locale="enUS"):
        raise OSError("ruRU unavailable")

    monkeypatch.setattr(tw, "cards_by_id", unavailable)

    response = client.get("/v1/battlegrounds/timewarped")
    busker = _row(response.json()["data"], BUSKER)

    assert (busker["name_ru"], busker["text_ru"]) == (None, None)
    assert busker["mechanics"] == ["BATTLECRY", "DEATHRATTLE"]
    assert "etag" not in response.headers
