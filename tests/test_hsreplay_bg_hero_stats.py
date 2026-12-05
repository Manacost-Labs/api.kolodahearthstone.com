from __future__ import annotations

import asyncio
import copy
import gzip
import json
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from app import hsreplay_bg_hero_details as hero_details
from app import hsreplay_bg_hero_stats as hs
from app.storage import load_dataset, load_status, save_dataset

FIXTURES = Path(__file__).resolve().parent / "fixtures/hsreplay_bg_hero_stats"
# Live answers of hsreplay.net /api/v1/battlegrounds/heroes/ on 2026-12-05.
TOP50_LAST7 = json.loads(
    gzip.decompress((FIXTURES / "top50_last7.json.gz").read_bytes())
)
ALL_LAST7 = json.loads(gzip.decompress((FIXTURES / "all_last7.json.gz").read_bytes()))
# A narrow slice: 19 heroes without placement statistics, 86 without composition.
TOP5_PATCH = json.loads(
    gzip.decompress((FIXTURES / "top5_current_patch.json.gz").read_bytes())
)
# HearthstoneJSON enUS/ruRU entries of six heroes, their hero powers and key minions.
CARDS = json.loads((FIXTURES / "cards.json").read_text(encoding="utf-8"))
# Composition ids and names of the stored hero detail bundle on 2026-12-05.
COMPOSITIONS = json.loads((FIXTURES / "compositions.json").read_text(encoding="utf-8"))

DREST = 134502  # BG36_HERO_000, best composition 56 (Aberrations), tier S
HOGGARR = 101130  # BG26_HERO_101, best composition 36 (Pirates)
LOH = 122925  # BG33_HERO_001, best composition 2 (Murlocs)
RAYNOR = 118509  # BG31_HERO_801, no statistics in TOP_5 / current patch
KNOWN_HEROES = {DREST, HOGGARR, LOH, RAYNOR, 101345, 105314}
DEFAULT = hs.HeroStatsSlice(hs.DEFAULT_MMR, hs.DEFAULT_TIME_RANGE)
TOP5 = hs.HeroStatsSlice("TOP_5_PERCENT", "CURRENT_BATTLEGROUNDS_PATCH")
ALL7 = hs.HeroStatsSlice("ALL", "LAST_7_DAYS")
REAL_ANSWERS = {DEFAULT.key: TOP50_LAST7, ALL7.key: ALL_LAST7, TOP5.key: TOP5_PATCH}
URL = "/v1/battlegrounds/heroes/stats"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Every upstream answer comes from a fixture: no socket may connect."""

    def refuse(*args, **kwargs):
        raise AssertionError("network access in a test")

    async def refuse_fetch(*args, **kwargs):
        raise AssertionError("HSReplay request in a test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr("app.hsreplay_client.fetch_hsreplay_json", refuse_fetch)


def _cards() -> tuple[dict[int, dict[str, Any]], dict[str, dict[str, Any]]]:
    en = {card["dbfId"]: card for card in CARDS["enUS"]}
    ru = {card["id"]: card for card in CARDS["ruRU"]}
    return en, ru


def _save_hero_detail_bundle() -> None:
    """The bundle behind /v1/battlegrounds/heroes/compositions (two heroes)."""

    half = len(COMPOSITIONS) // 2
    details = {
        str(dbf_id): {
            "hero": {"dbfId": dbf_id, "id": card_id, "hero": name},
            "compositions": [
                {
                    "composition_id": comp["composition_id"],
                    "name": comp["name"],
                    "num_games": 100,
                    "avg_placement": 4.0,
                    "placement_distribution": [],
                }
                for comp in comps
            ],
        }
        for dbf_id, card_id, name, comps in (
            (DREST, "BG36_HERO_000", "Drest'agath", COMPOSITIONS[:half]),
            # Repeats one composition: the first name wins.
            (HOGGARR, "BG26_HERO_101", "Cap'n Hoggarr", COMPOSITIONS[half - 1 :]),
        )
    }
    save_dataset(
        hero_details.SOURCE_ID,
        {
            "state": "ok",
            "fetched_at": "2026-12-03T03:35:02+00:00",
            "data": {
                "structured": {
                    "type": "bg_hero_details",
                    "fetched_at": "2026-12-03T03:35:02+00:00",
                    "filters": {"mmr_percentile": "TOP_50_PERCENT"},
                    "heroes": [],
                    "details": details,
                }
            },
        },
    )


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    en, ru = _cards()
    monkeypatch.setattr(hs, "cards_by_dbfid", lambda: en)
    monkeypatch.setattr(
        hs, "cards_by_id", lambda locale="enUS": ru if locale == "ruRU" else {}
    )
    # The composition catalog never reaches the real card base either.
    monkeypatch.setattr(hero_details, "cards_by_dbfid", lambda: en)
    hs._DATASET_CACHE.update({"identity": None, "slices": {}})
    hero_details._hero_compositions_cache.clear()
    _save_hero_detail_bundle()
    yield tmp_path
    hs._DATASET_CACHE.update({"identity": None, "slices": {}})
    hero_details._hero_compositions_cache.clear()


def _slice_answer(key: str) -> dict[str, Any]:
    """The live answer of a slice, or a Top-50% variant: MMR slices never match."""

    if key in REAL_ANSWERS:
        return REAL_ANSWERS[key]
    salt = [slice_.key for slice_ in hs.DEFAULT_SLICES].index(key) + 1
    return {
        "data": [
            {**row, "pick_rate": round(min(100.0, row["pick_rate"] + salt / 100), 2)}
            for row in TOP50_LAST7["data"]
        ]
    }


def _fetcher(
    *,
    answers: dict[str, Any] | None = None,
    default: Any = None,
    calls: list[str] | None = None,
):
    async def fetch(url: str, cache_key: str) -> Any:
        if calls is not None:
            calls.append(url)
        query = parse_qs(urlsplit(url).query)
        key = (
            f"{query['BattlegroundsMMRPercentile'][0]}:"
            f"{query['BattlegroundsTimeRange'][0]}"
        )
        if answers and key in answers:
            answer = answers[key]
        elif default is not None:
            answer = default
        else:
            answer = _slice_answer(key)
        if isinstance(answer, BaseException):
            raise answer
        return copy.deepcopy(answer)

    return fetch


def _refresh(
    *, slices=(DEFAULT,), now: datetime | None = None, **kwargs
) -> dict[str, Any]:
    return asyncio.run(
        hs.refresh_bg_hero_stats(slices=slices, fetch=_fetcher(**kwargs), now=now)
    )


def _row(rows: list[dict[str, Any]], dbf_id: int) -> dict[str, Any]:
    return next(row for row in rows if row["dbf_id"] == dbf_id)


def _raw(payload: dict[str, Any], dbf_id: int) -> dict[str, Any]:
    return next(row for row in payload["data"] if row["hero_dbf_id"] == dbf_id)


# --- parsing and publication checks ---------------------------------------------


def test_live_answer_parses_every_row() -> None:
    rows, bad = hs.parse_payload(TOP50_LAST7)

    assert (len(rows), bad) == (118, 0)
    assert _row(rows, HOGGARR) == {
        "dbf_id": HOGGARR,
        "pick_rate": 33.18,
        "armor": 14,
        "avg_placement": 4.457,
        "adjusted_avg_placement": None,
        "anomaly_adjusted": False,
        "placement_distribution": [
            13.36,
            11.79,
            12.22,
            12.59,
            13.11,
            13.27,
            12.72,
            10.95,
        ],
        "tier": "D",
        "best_composition_id": 36,
        "key_minion_dbf_ids": [132926, 122517, 132763],
    }
    assert hs.check_slice(rows, bad=bad) == []


def test_narrow_slice_keeps_heroes_without_statistics() -> None:
    rows, bad = hs.parse_payload(TOP5_PATCH)

    assert (len(rows), bad) == (118, 0)
    unrated = [row for row in rows if row["avg_placement"] is None]
    assert len(unrated) == 19
    assert all(
        row["placement_distribution"] is None and row["tier"] is None for row in unrated
    )
    raynor = _row(rows, RAYNOR)
    assert (raynor["best_composition_id"], raynor["key_minion_dbf_ids"]) == (None, [])
    assert hs.check_slice(rows, bad=bad) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"hero_dbf_id": True}, "not a count"),
        ({"hero_dbf_id": 0}, "not positive"),
        ({"pick_rate": 140.0}, "out of range"),
        ({"pick_rate": None}, "not a number"),
        ({"avg_final_placement": 0.5}, "out of range"),
        ({"adjusted_avg_final_placement": 9.1}, "out of range"),
        ({"armor": -1}, "not a count"),
        ({"best_composition": "Pirates"}, "not a count"),
        ({"final_placement_distribution": [50, 50, 50, 0, 0, 0, 0, 0]}, "sum to 100"),
        ({"final_placement_distribution": [12.5] * 7}, "8 values"),
    ],
)
def test_row_contract_rejects_broken_values(change, message) -> None:
    item = {**_raw(TOP50_LAST7, HOGGARR), **change}

    with pytest.raises((TypeError, ValueError), match=message):
        hs.parse_row(item)


def test_distribution_sum_is_accepted_between_95_and_105() -> None:
    item = _raw(TOP50_LAST7, HOGGARR)
    near = [13.0] * 8  # 104
    far = [11.75] * 8  # 94

    assert (
        hs.parse_row({**item, "final_placement_distribution": near})[
            "placement_distribution"
        ]
        == near
    )
    with pytest.raises(ValueError, match="sum to 100"):
        hs.parse_row({**item, "final_placement_distribution": far})


@pytest.mark.parametrize(
    ("value", "tier"),
    [
        ("s", "S"),
        ("D", "D"),
        ("f", "F"),
        ("1", "S"),
        (7, "F"),
        ("e", None),
        ("z", None),
        (None, None),
        (True, None),
    ],
)
def test_tier_is_upper_case_and_unknown_values_are_null(value, tier) -> None:
    assert (
        hs.parse_row({**_raw(TOP50_LAST7, HOGGARR), "tier_v2": value})["tier"] == tier
    )


def test_key_minions_keep_upstream_order_and_drop_garbage() -> None:
    item = _raw(TOP50_LAST7, HOGGARR)

    assert hs.parse_row({**item, "key_minions_top3": [3, "x", 2, 3, True, -1, 1, 9]})[
        "key_minion_dbf_ids"
    ] == [3, 2, 1]
    assert hs.parse_row({**item, "key_minions_top3": None})["key_minion_dbf_ids"] == []


def test_payload_without_data_list_is_a_contract_error() -> None:
    with pytest.raises(hs.PayloadRejected):
        hs.parse_payload({"detail": "Not found."})
    with pytest.raises(hs.PayloadRejected):
        hs.parse_payload("<html>")


def test_publication_checks_name_each_problem() -> None:
    rows, _ = hs.parse_payload(TOP50_LAST7)

    assert any("usable rows" in reason for reason in hs.check_slice(rows[:59], bad=0))
    assert hs.check_slice(rows[:60], bad=0) == []
    assert any("rows rejected" in reason for reason in hs.check_slice(rows, bad=7))
    assert hs.check_slice(rows, bad=6) == []  # 6 of 124 is within 5 %
    assert "duplicate heroes" in hs.check_slice(rows + rows[:1], bad=0)
    unrated = [{**row, "avg_placement": None} for row in rows[:90]] + rows[90:]
    assert any(
        "carry placement statistics" in reason
        for reason in hs.check_slice(unrated, bad=0)
    )
    assert any(
        "in the last snapshot" in reason
        for reason in hs.check_slice(rows[:70], bad=0, previous_count=118)
    )


def test_cli_slices_are_validated() -> None:
    assert hs.slices_from_cli(None) == hs.DEFAULT_SLICES
    assert len(hs.DEFAULT_SLICES) == 8
    assert {slice_.mmr for slice_ in hs.DEFAULT_SLICES} == {
        "ALL",
        "TOP_50_PERCENT",
        "TOP_20_PERCENT",
        "TOP_5_PERCENT",
    }
    assert hs.slices_from_cli(["top_5_percent:current_battlegrounds_patch"]) == (TOP5,)
    with pytest.raises(ValueError, match="Unsupported mmr"):
        hs.slices_from_cli(["TOP_1_PERCENT:LAST_7_DAYS"])
    with pytest.raises(ValueError, match="Unsupported period"):
        hs.slices_from_cli(["ALL:LAST_3_DAYS"])


# --- refresh ----------------------------------------------------------------------


def test_refresh_reads_each_slice_once_and_publishes(isolated) -> None:
    calls: list[str] = []
    result = asyncio.run(hs.refresh_bg_hero_stats(fetch=_fetcher(calls=calls)))

    assert result["ok"] and result["published"] and result["state"] == "ok"
    assert len(calls) == 8
    assert all(url.startswith(hs.API_URL + "?") for url in calls)
    queries = [parse_qs(urlsplit(url).query) for url in calls]
    assert all(query["format"] == ["json"] for query in queries)
    assert {
        (query["BattlegroundsMMRPercentile"][0], query["BattlegroundsTimeRange"][0])
        for query in queries
    } == {(slice_.mmr, slice_.period) for slice_ in hs.DEFAULT_SLICES}
    structured = load_dataset(hs.SOURCE_ID)["data"]["structured"]
    assert structured["type"] == "bg_hero_stats"
    assert len(structured["slices"]) == 8
    snapshot = structured["slices"]["TOP_50_PERCENT:LAST_7_DAYS"]
    assert (snapshot["stats_level"], snapshot["count"]) == ("premium", 118)
    status = load_status(hs.SOURCE_ID)
    assert status["state"] == "ok" and status["rows_total"] == 8 * 118


def test_failed_read_keeps_the_last_good_snapshot(isolated) -> None:
    assert _refresh()["published"]
    before = load_dataset(hs.SOURCE_ID)

    result = _refresh(default=RuntimeError("blocked"))

    assert not result["ok"] and not result["published"]
    assert result["slices"][0]["state"] == "fetch_error"
    assert result["serving_cached_dataset"] is True
    assert load_dataset(hs.SOURCE_ID) == before
    status = load_status(hs.SOURCE_ID)
    assert status["state"] == "ok" and status["serving_cached_dataset"] is True
    assert status["last_refresh_state"] == "fetch_error"
    assert "RuntimeError: blocked" in status["last_refresh_error"]


def test_a_shrunken_answer_is_rejected_and_the_old_one_stays(isolated) -> None:
    _refresh()

    result = _refresh(default={"data": TOP50_LAST7["data"][:65]})

    assert result["slices"][0]["state"] == "quality_rejected"
    assert "in the last snapshot" in result["slices"][0]["error"]
    snapshot = load_dataset(hs.SOURCE_ID)["data"]["structured"]["slices"][DEFAULT.key]
    assert snapshot["count"] == 118


def test_one_failing_slice_does_not_block_the_others(isolated) -> None:
    result = _refresh(
        slices=(DEFAULT, TOP5),
        answers={TOP5.key: {"detail": "Authentication credentials were not provided."}},
    )

    assert result["published_slices"] == [DEFAULT.key]
    assert [row["state"] for row in result["slices"]] == ["stored", "schema_rejected"]
    assert result["state"] == "partial"
    slices = load_dataset(hs.SOURCE_ID)["data"]["structured"]["slices"]
    assert set(slices) == {DEFAULT.key}
    assert load_status(hs.SOURCE_ID)["state"] == "partial"


def test_a_failure_is_never_stored_as_data(isolated) -> None:
    result = _refresh(default={"data": [{"hero_dbf_id": "broken"}] * 80})

    assert result["state"] == "fetch_error" and not result["published"]
    assert result["slices"][0]["state"] == "quality_rejected"
    assert load_dataset(hs.SOURCE_ID) is None
    assert load_status(hs.SOURCE_ID)["state"] == "fetch_error"


def test_the_live_all_players_slice_differs_from_top_50() -> None:
    all_rows, all_bad = hs.parse_payload(ALL_LAST7)
    top50_rows, _ = hs.parse_payload(TOP50_LAST7)

    assert (len(all_rows), all_bad) == (118, 0)
    assert hs.content_hash(all_rows) != hs.content_hash(top50_rows)
    assert _row(all_rows, HOGGARR)["avg_placement"] == 4.402
    assert hs.check_slice(all_rows, bad=0) == []


def test_one_answer_for_every_mmr_is_not_published(isolated) -> None:
    # A lapsed premium session that HSReplay answers with its default list.
    result = _refresh(slices=hs.DEFAULT_SLICES, default=TOP50_LAST7)

    assert not result["published"] and result["state"] == "fetch_error"
    assert {row["state"] for row in result["slices"]} == {"quality_rejected"}
    assert all(
        "premium session may have lapsed" in row["error"] for row in result["slices"]
    )
    assert load_dataset(hs.SOURCE_ID) is None
    status = load_status(hs.SOURCE_ID)
    assert status["state"] == "fetch_error"
    assert "identical to the" in status["last_refresh_error"]


def test_only_the_identical_mmr_pair_is_rejected(isolated) -> None:
    result = _refresh(
        slices=(DEFAULT, ALL7, TOP5),
        answers={ALL7.key: TOP50_LAST7},
    )

    states = {f"{row['mmr']}:{row['period']}": row for row in result["slices"]}
    assert {key: row["state"] for key, row in states.items()} == {
        DEFAULT.key: "quality_rejected",
        ALL7.key: "quality_rejected",
        TOP5.key: "stored",
    }
    assert states[DEFAULT.key]["error"].startswith(
        "identical to the ALL slice of LAST_7_DAYS"
    )
    assert states[ALL7.key]["error"].startswith(
        "identical to the TOP_50_PERCENT slice of LAST_7_DAYS"
    )
    assert result["published_slices"] == [TOP5.key]
    assert result["state"] == "partial"


def test_a_slice_identical_to_another_stored_mmr_is_rejected(isolated) -> None:
    _refresh()  # the live TOP_50_PERCENT / LAST_7_DAYS answer
    before = load_dataset(hs.SOURCE_ID)

    result = _refresh(slices=(ALL7,), answers={ALL7.key: TOP50_LAST7})

    assert result["slices"][0]["state"] == "quality_rejected"
    assert "TOP_50_PERCENT" in result["slices"][0]["error"]
    assert load_dataset(hs.SOURCE_ID) == before


def test_rereading_an_unchanged_slice_still_publishes(isolated) -> None:
    _refresh()

    result = _refresh()

    assert result["published"]
    assert (result["slices"][0]["state"], result["slices"][0]["changed"]) == (
        "stored",
        False,
    )


def test_identical_mmr_slices_compare_only_other_mmrs_of_one_period() -> None:
    patch = hs.HeroStatsSlice("ALL", "CURRENT_BATTLEGROUNDS_PATCH")
    stored_top50 = {
        DEFAULT.key: {
            "mmr": "TOP_50_PERCENT",
            "period": "LAST_7_DAYS",
            "content_hash": "h1",
        }
    }

    # The same numbers in two periods of one MMR are not suspicious.
    assert (
        hs.identical_mmr_slices({ALL7.key: (ALL7, "h1"), patch.key: (patch, "h1")}, {})
        == {}
    )
    assert hs.identical_mmr_slices(
        {ALL7.key: (ALL7, "h1"), DEFAULT.key: (DEFAULT, "h1")}, {}
    ) == {ALL7.key: "TOP_50_PERCENT", DEFAULT.key: "ALL"}
    # A slice compared with its own stored snapshot is an unchanged re-read.
    assert hs.identical_mmr_slices({DEFAULT.key: (DEFAULT, "h1")}, stored_top50) == {}
    # A stored MMR read again in this run counts with its new content only.
    assert (
        hs.identical_mmr_slices(
            {ALL7.key: (ALL7, "h1"), DEFAULT.key: (DEFAULT, "h2")}, stored_top50
        )
        == {}
    )
    assert hs.identical_mmr_slices({ALL7.key: (ALL7, "h1")}, stored_top50) == {
        ALL7.key: "TOP_50_PERCENT"
    }


# --- read API -------------------------------------------------------------------------


@pytest.fixture()
def client(isolated):
    _refresh(slices=hs.DEFAULT_SLICES)
    from app.main import app

    return TestClient(app)


def test_hero_rows_follow_the_public_contract(client) -> None:
    response = client.get(URL)

    assert response.status_code == 200
    body = response.json()
    meta = body["meta"]
    assert meta["source_id"] == "hsreplay_battlegrounds_hero_stats"
    assert (meta["mmr"], meta["period"], meta["stats_level"]) == (
        "TOP_50_PERCENT",
        "LAST_7_DAYS",
        "premium",
    )
    assert (meta["count"], meta["limit"], meta["offset"], meta["stale"]) == (
        118,
        300,
        0,
        False,
    )
    assert datetime.fromisoformat(meta["fetched_at"]).tzinfo is not None
    rows = body["data"]
    assert len(rows) == 118
    assert rows[0] == {
        "hero_id": "BG36_HERO_000",
        "dbf_id": DREST,
        "name_en": "Drest'agath",
        "name_ru": "Дест'агат",
        "tier": "S",
        "avg_placement": 3.576,
        "adjusted_avg_placement": None,
        "anomaly_adjusted": False,
        "top1_rate": 20.52,
        "top4_rate": 68.32,
        "pick_rate": 44.42,
        "armor": 12,
        "placement_distribution": [20.52, 18.93, 16.06, 12.81, 9.7, 8.77, 7.03, 6.2],
        "hero_power": {
            "id": "BG36_HERO_000p",
            "dbf_id": 134503,
            "name_ru": "Инкубация",
            "text_ru": "Вы сбрасываете карту и получаете случайную аберрацию.",
            "cost": 1,
        },
        "key_minions": [
            {
                "id": "BG37_514_G",
                "dbf_id": 135986,
                "name_en": "Ominous Ooze",
                "name_ru": "Зловещий слизнюк",
                "tech_level": 5,
                "races": ["ABERRATION"],
            },
            {
                "id": "BG37_521_G",
                "dbf_id": 136345,
                "name_en": "Sickly Ooze",
                "name_ru": "Больной слизнюк",
                "tech_level": 3,
                "races": ["ABERRATION"],
            },
            {
                "id": "BG37_512_G",
                "dbf_id": 135982,
                "name_en": "Faceless Necromancer",
                "name_ru": "Безликий некромант",
                "tech_level": 3,
                "races": ["ABERRATION"],
            },
        ],
        "best_composition": {
            "id": 56,
            "name_en": "Aberrations",
            "name_ru": None,
            # The catalog has no tribe for "Aberrations": the name gives it.
            "tribes": ["ABERRATION"],
            "tribes_source": "name",
        },
    }
    assert _row(rows, HOGGARR)["best_composition"] == {
        "id": 36,
        "name_en": "Pirates",
        "name_ru": "Пираты",
        "tribes": ["PIRATE"],
        "tribes_source": "catalog",
    }
    assert _row(rows, LOH)["best_composition"] == {
        "id": 2,
        "name_en": "Murlocs",
        "name_ru": "Мурлоки",
        "tribes": ["MURLOC"],
        "tribes_source": "catalog",
    }


def test_top_rates_come_from_the_placement_distribution(client) -> None:
    rows = client.get(URL).json()["data"]

    for row in rows:
        distribution = row["placement_distribution"]
        assert len(distribution) == 8
        assert row["top1_rate"] == round(distribution[0], 2)
        assert row["top4_rate"] == round(sum(distribution[:4]), 2)
        assert row["tier"] in hs.TIERS
        assert 1 <= row["avg_placement"] <= 8
        assert len(row["key_minions"]) <= 3


def test_a_hero_missing_from_the_card_base_keeps_its_statistics(client) -> None:
    rows = client.get(URL).json()["data"]
    unknown = next(row for row in rows if row["dbf_id"] not in KNOWN_HEROES)

    assert (unknown["hero_id"], unknown["name_en"], unknown["name_ru"]) == (
        None,
        None,
        None,
    )
    assert unknown["hero_power"] is None
    assert unknown["avg_placement"] is not None and unknown["tier"] in hs.TIERS
    # Key minions without a card are skipped, the composition is still named.
    raw = _raw(TOP50_LAST7, unknown["dbf_id"])
    assert len(unknown["key_minions"]) <= len(raw["key_minions_top3"])
    assert unknown["best_composition"]["id"] == raw["best_composition"]


def test_russian_names_fall_back_to_english_without_the_localized_base(
    client, monkeypatch
) -> None:
    def unavailable(locale="enUS"):
        raise OSError("ruRU unavailable")

    monkeypatch.setattr(hs, "cards_by_id", unavailable)

    response = client.get(URL)
    drest = _row(response.json()["data"], DREST)

    assert (drest["name_en"], drest["name_ru"]) == ("Drest'agath", "Drest'agath")
    assert drest["hero_power"]["name_ru"] == "Incubate"
    assert drest["hero_power"]["text_ru"] is None
    assert drest["key_minions"][0]["name_ru"] == "Ominous Ooze"
    assert response.headers["cache-control"] == "no-store"
    assert "etag" not in response.headers


def test_unrated_heroes_have_null_statistics_and_sort_last(client) -> None:
    body = client.get(
        URL, params={"mmr": "top_5_percent", "period": "current_battlegrounds_patch"}
    ).json()

    assert (body["meta"]["mmr"], body["meta"]["period"], body["meta"]["count"]) == (
        "TOP_5_PERCENT",
        "CURRENT_BATTLEGROUNDS_PATCH",
        118,
    )
    rows = body["data"]
    assert all(row["avg_placement"] is None for row in rows[-19:])
    assert all(row["avg_placement"] is not None for row in rows[:-19])
    raynor = _row(rows, RAYNOR)
    assert raynor == {
        **raynor,
        "hero_id": "BG31_HERO_801",
        "name_ru": "Джим Рейнор",
        "tier": None,
        "avg_placement": None,
        "top1_rate": None,
        "top4_rate": None,
        "placement_distribution": None,
        "key_minions": [],
        "best_composition": None,
        "pick_rate": 12.41,
        "armor": 16,
    }
    assert raynor["hero_power"]["id"] == "BG31_HERO_801p"


@pytest.mark.parametrize(
    ("sort", "field", "descending"),
    [
        ("pick_rate", "pick_rate", True),
        ("top1_rate", "top1_rate", True),
        ("top4_rate", "top4_rate", True),
        ("armor", "armor", True),
        ("avg_placement", "avg_placement", False),
    ],
)
def test_sorting(client, sort, field, descending) -> None:
    rows = client.get(URL, params={"sort": sort}).json()["data"]
    values = [row[field] for row in rows]

    assert values == sorted(values, reverse=descending)


def test_tier_sort_puts_s_first_and_unrated_last(client) -> None:
    rows = client.get(
        URL,
        params={
            "sort": "tier",
            "mmr": "TOP_5_PERCENT",
            "period": "CURRENT_BATTLEGROUNDS_PATCH",
        },
    ).json()["data"]
    order = {tier: index for index, tier in enumerate(hs.TIERS)}
    ranks = [order.get(row["tier"], len(hs.TIERS)) for row in rows]

    assert rows[0]["tier"] == "S" and rows[-1]["tier"] is None
    assert ranks == sorted(ranks)


def test_limit_offset_and_count(client) -> None:
    full = client.get(URL).json()["data"]
    page = client.get(URL, params={"limit": 10, "offset": 110}).json()

    assert (page["meta"]["count"], page["meta"]["limit"], page["meta"]["offset"]) == (
        118,
        10,
        110,
    )
    assert [row["dbf_id"] for row in page["data"]] == [
        row["dbf_id"] for row in full[110:]
    ]
    assert client.get(URL, params={"offset": 500}).json()["data"] == []
    all_players = client.get(URL, params={"mmr": "ALL", "limit": 500}).json()
    assert (all_players["meta"]["mmr"], len(all_players["data"])) == ("ALL", 118)


@pytest.mark.parametrize(
    "params",
    [
        {"mmr": "TOP_1_PERCENT"},
        {"mmr": "LEGEND"},
        {"period": "LAST_3_DAYS"},
        {"sort": "name"},
        {"sort": "games"},
        {"limit": 501},
        {"limit": 0},
        {"offset": -1},
    ],
)
def test_unsupported_values_are_422(client, params) -> None:
    assert client.get(URL, params=params).status_code == 422


def test_a_slice_that_was_never_collected_is_503(isolated) -> None:
    from app.main import app

    _refresh(slices=(DEFAULT,))
    client = TestClient(app)

    response = client.get(URL, params={"mmr": "ALL"})
    assert response.status_code == 503
    assert "not collected yet" in response.json()["detail"]
    assert client.get(URL).status_code == 200


def test_nothing_collected_is_503(isolated) -> None:
    from app.main import app

    response = TestClient(app).get(URL)

    assert response.status_code == 503


def test_slices_endpoint_lists_every_stored_slice(client) -> None:
    body = client.get(f"{URL}/slices").json()

    assert body["meta"]["count"] == 8 and body["meta"]["stale"] is False
    assert body["meta"]["source_id"] == hs.SOURCE_ID
    assert body["data"][0] == {
        "mmr": "ALL",
        "period": "LAST_7_DAYS",
        "stats_level": "premium",
        "fetched_at": body["data"][0]["fetched_at"],
        "count": 118,
        "stale": False,
    }
    assert [(row["mmr"], row["period"]) for row in body["data"]] == [
        (slice_.mmr, slice_.period) for slice_ in hs.DEFAULT_SLICES
    ]


def test_an_old_snapshot_is_served_as_stale(isolated) -> None:
    from app.main import app

    _refresh(now=datetime.now(UTC) - timedelta(hours=hs.STALE_HOURS + 1))
    client = TestClient(app)

    assert client.get(URL).json()["meta"]["stale"] is True
    slices = client.get(f"{URL}/slices").json()
    assert slices["meta"]["stale"] is True and slices["data"][0]["stale"] is True

    _refresh()
    assert client.get(URL).json()["meta"]["stale"] is False


def test_cache_revision_changes_when_a_slice_turns_stale(client) -> None:
    fresh = hs.cache_revision()
    later = datetime.now(UTC) + timedelta(hours=hs.STALE_HOURS + 1)

    assert hs.cache_revision(later) != fresh
    assert hs.cache_revision() == fresh
    first = client.get(URL)
    etag = first.headers.get("etag")
    assert etag
    assert client.get(URL, headers={"If-None-Match": etag}).status_code == 304


def test_without_the_card_base_the_statistics_stay_but_are_not_cached(
    client, monkeypatch
) -> None:
    def unavailable():
        raise OSError("HearthstoneJSON unavailable")

    monkeypatch.setattr(hs, "cards_by_dbfid", unavailable)

    response = client.get(URL, params={"limit": 1})

    assert response.status_code == 200
    row = response.json()["data"][0]
    assert (row["hero_id"], row["name_en"], row["hero_power"], row["key_minions"]) == (
        None,
        None,
        None,
        [],
    )
    assert row["avg_placement"] == 3.576
    assert response.headers["cache-control"] == "no-store"
    assert "etag" not in response.headers


def test_a_corrupt_stored_slice_is_a_server_error_not_a_422(
    client, monkeypatch
) -> None:
    from app.main import app

    def corrupt(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ValueError("could not convert string to float: 'x'")

    monkeypatch.setattr(hs, "public_row", corrupt)

    response = TestClient(app, raise_server_exceptions=False).get(URL)

    assert response.status_code == 500


# --- composition catalog --------------------------------------------------------------


def test_every_catalog_composition_gets_names_and_tribes(isolated) -> None:
    catalog, complete = hs._composition_catalog()

    assert complete
    # Tribes exactly as the catalog behind /heroes/compositions gives them.
    assert {comp_id: entry["tribes"] for comp_id, entry in catalog.items()} == {
        2: ["MURLOC"],
        3: ["BEAST"],
        8: ["MECHANICAL"],
        9: ["DEMON"],
        20: ["DRAGON"],
        36: ["PIRATE"],
        39: ["ELEMENTAL"],
        41: ["QUILBOAR"],
        47: ["UNDEAD"],
        56: [],
    }
    assert catalog[8] == {
        "name": "Механизмы",
        "name_en": "Mechs",
        "name_ru": "Механизмы",
        "tribes": ["MECHANICAL"],
    }
    resolved = {
        comp_id: hs.resolve_tribes(entry, key_minions=[])
        for comp_id, entry in catalog.items()
    }
    assert resolved[56] == (["ABERRATION"], "name")
    assert all(
        source == "catalog" and len(tribes) == 1
        for comp_id, (tribes, source) in resolved.items()
        if comp_id != 56
    )


def test_tribes_are_normalized_to_hearthstonejson_race_keys() -> None:
    assert hs.normalize_tribes(["MECH", "beast", "Mechs", "TOTEM", None, "BEAST"]) == [
        "MECHANICAL",
        "BEAST",
    ]
    assert hs.normalize_tribes("PIRATE") == []
    assert hs.composition_names("Composition 12") == (None, None)
    assert hs.composition_names("Нага") == ("Naga", "Нага")
    assert hs.composition_names("Beasts") == ("Beasts", "Звери")
    assert hs.composition_names("Аберрации") == (None, "Аберрации")


@pytest.mark.parametrize(
    ("name", "tribe"),
    [
        ("Aberrations", "ABERRATION"),
        ("Аберрации", "ABERRATION"),
        ("Beasts", "BEAST"),
        ("Звери", "BEAST"),
        ("Demons", "DEMON"),
        ("Демоны", "DEMON"),
        ("Dragons", "DRAGON"),
        ("Драконы", "DRAGON"),
        ("Elementals", "ELEMENTAL"),
        ("Элементали", "ELEMENTAL"),
        ("Mechs", "MECHANICAL"),
        ("Механизмы", "MECHANICAL"),
        ("Murlocs", "MURLOC"),
        ("Мурлоки", "MURLOC"),
        ("Naga", "NAGA"),
        ("Наги", "NAGA"),
        ("Нага", "NAGA"),
        ("Pirates", "PIRATE"),
        (" пираты ", "PIRATE"),
        ("Quilboar", "QUILBOAR"),
        ("Свинобразы", "QUILBOAR"),
        ("Свинобраз", "QUILBOAR"),
        ("Undead", "UNDEAD"),
        ("Нежить", "UNDEAD"),
        ("Menagerie", None),
        (None, None),
    ],
)
def test_composition_names_map_onto_tribes(name, tribe) -> None:
    assert hs.tribe_for_name(name) == tribe
    tribes, source = hs.resolve_tribes({"name": name, "tribes": []}, key_minions=[])
    assert (tribes, source) == (([tribe], "name") if tribe else ([], None))


def _minion(*races: str) -> dict[str, Any]:
    return {"id": "BG_X", "dbf_id": 1, "races": list(races)}


def test_majority_race_of_key_minions() -> None:
    assert hs.majority_race(
        [_minion("PIRATE"), _minion("PIRATE"), _minion("BEAST")]
    ) == ("PIRATE")
    # An amalgam (ALL) and unknown races do not vote; a dual-type minion votes twice.
    assert (
        hs.majority_race([_minion("ALL"), _minion("DRAENEI"), _minion("NAGA")])
        == "NAGA"
    )
    assert hs.majority_race([_minion("BEAST", "DRAGON"), _minion("DRAGON")]) == "DRAGON"
    assert hs.majority_race([_minion("BEAST"), _minion("DRAGON")]) is None
    assert hs.majority_race([_minion("ALL")]) is None
    assert hs.majority_race([]) is None


def test_tribe_sources_are_tried_in_order() -> None:
    pirates = [_minion("PIRATE")] * 3

    assert hs.resolve_tribes({"name": "Звери", "tribes": ["MECH"]}, pirates) == (
        ["MECHANICAL"],
        "catalog",
    )
    assert hs.resolve_tribes({"name": "Звери", "tribes": []}, pirates) == (
        ["BEAST"],
        "name",
    )
    assert hs.resolve_tribes({"name": "Menagerie", "tribes": []}, pirates) == (
        ["PIRATE"],
        "key_minions",
    )
    assert hs.resolve_tribes({}, pirates) == (["PIRATE"], "key_minions")
    assert hs.resolve_tribes({}, []) == ([], None)


def test_real_key_minions_agree_with_catalog_tribes(client) -> None:
    rows = client.get(URL).json()["data"]
    checked = 0
    for row in rows:
        best = row["best_composition"]
        if best and best["tribes_source"] == "catalog" and len(row["key_minions"]) == 3:
            assert hs.majority_race(row["key_minions"]) == best["tribes"][0]
            checked += 1

    assert checked >= 2  # Cap'n Hoggarr (Pirates) and Loh (Murlocs) in the fixture


def test_a_placeholder_catalog_name_keeps_its_tribes(isolated, monkeypatch) -> None:
    def catalog() -> dict[str, Any]:
        return {
            "heroes": [
                {
                    "compositions": [
                        {
                            "composition_id": 77,
                            "name": "Composition 77",
                            "tribes": ["BEAST"],
                        },
                        {
                            "composition_id": 78,
                            "name": "Composition 78",
                            "tribes": ["mech"],
                        },
                    ]
                },
                # A later real name fills the names; the first tribes stay.
                {
                    "compositions": [
                        {"composition_id": 77, "name": "Звери", "tribes": []}
                    ]
                },
            ]
        }

    monkeypatch.setattr(hero_details, "list_bg_hero_compositions", catalog)

    entries, complete = hs._composition_catalog()

    assert complete
    assert entries[77] == {
        "name": "Звери",
        "name_en": "Beasts",
        "name_ru": "Звери",
        "tribes": ["BEAST"],
    }
    assert entries[78] == {
        "name": None,
        "name_en": None,
        "name_ru": None,
        "tribes": ["MECHANICAL"],
    }
    pirates = [_minion("PIRATE")] * 3
    assert hs.resolve_tribes(entries[78], pirates) == (["MECHANICAL"], "catalog")
    # The reviewer's case: a placeholder name with tribes beats key minions.
    monkeypatch.setattr(
        hero_details,
        "list_bg_hero_compositions",
        lambda: {
            "heroes": [
                {
                    "compositions": [
                        {
                            "composition_id": 77,
                            "name": "Composition 77",
                            "tribes": ["BEAST"],
                        }
                    ]
                }
            ]
        },
    )
    only_placeholder, _ = hs._composition_catalog()
    assert hs.resolve_tribes(only_placeholder[77], pirates) == (["BEAST"], "catalog")


def test_a_placeholder_entry_with_tribes_reaches_the_response(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(
        hero_details,
        "list_bg_hero_compositions",
        lambda: {
            "heroes": [
                {
                    "compositions": [
                        {
                            "composition_id": 36,
                            "name": "Composition 36",
                            "tribes": ["BEAST"],
                        }
                    ]
                }
            ]
        },
    )

    rows = client.get(URL).json()["data"]

    # Cap'n Hoggarr's key minions are Pirates, but the catalog tribe wins.
    assert _row(rows, HOGGARR)["best_composition"] == {
        "id": 36,
        "name_en": None,
        "name_ru": None,
        "tribes": ["BEAST"],
        "tribes_source": "catalog",
    }


def test_catalog_tribes_win_and_mech_becomes_mechanical(client, monkeypatch) -> None:
    def catalog() -> dict[str, Any]:
        return {
            "heroes": [
                {
                    "compositions": [
                        {"composition_id": 36, "name": "Пираты", "tribes": ["MECH"]},
                        {"composition_id": 56, "name": "Composition 56", "tribes": []},
                    ]
                }
            ]
        }

    monkeypatch.setattr(hero_details, "list_bg_hero_compositions", catalog)

    rows = client.get(URL).json()["data"]

    assert _row(rows, HOGGARR)["best_composition"]["tribes"] == ["MECHANICAL"]
    assert _row(rows, HOGGARR)["best_composition"]["tribes_source"] == "catalog"
    # A placeholder name is not a catalog entry: the key minions name the tribe.
    assert _row(rows, DREST)["best_composition"] == {
        "id": 56,
        "name_en": None,
        "name_ru": None,
        "tribes": ["ABERRATION"],
        "tribes_source": "key_minions",
    }


def test_without_a_composition_catalog_tribes_come_from_key_minions(client) -> None:
    from app.storage import dataset_path

    dataset_path(hero_details.SOURCE_ID).unlink()
    hero_details._hero_compositions_cache.clear()

    response = client.get(URL)

    assert response.status_code == 200
    rows = response.json()["data"]
    assert _row(rows, HOGGARR)["best_composition"] == {
        "id": 36,
        "name_en": None,
        "name_ru": None,
        "tribes": ["PIRATE"],
        "tribes_source": "key_minions",
    }
    # Without a catalog entry or known key minions no tribe is guessed.
    unknown = next(
        row for row in rows if row["best_composition"] and not row["key_minions"]
    )
    assert unknown["best_composition"]["tribes"] == []
    assert unknown["best_composition"]["tribes_source"] is None


def test_a_broken_composition_catalog_is_not_cached(client, monkeypatch) -> None:
    def broken() -> dict[str, Any]:
        raise ValueError("corrupt bundle")

    monkeypatch.setattr(hero_details, "list_bg_hero_compositions", broken)

    response = client.get(URL)

    assert response.status_code == 200
    best = _row(response.json()["data"], HOGGARR)["best_composition"]
    assert (best["name_en"], best["tribes"], best["tribes_source"]) == (
        None,
        ["PIRATE"],
        "key_minions",
    )
    assert "etag" not in response.headers


# --- wiring ------------------------------------------------------------------------------


def test_new_routes_do_not_shadow_the_existing_hero_routes() -> None:
    from app.main import app

    paths = app.openapi()["paths"]

    assert paths[URL]["get"]["summary"].startswith(
        "HSReplay statistics of Battlegrounds solo heroes"
    )
    assert "Stored MMR/period slices" in paths[f"{URL}/slices"]["get"]["summary"]
    assert paths["/v1/battlegrounds/heroes/compositions"]["get"]["summary"] == (
        "Composition statistics of every Battlegrounds hero in one response"
    )
    assert "mode" in {
        param["name"]
        for param in paths["/v1/battlegrounds/heroes"]["get"]["parameters"]
    }


def test_pipeline_is_registered_with_its_six_hour_timer() -> None:
    from app.parser_control_registry import SOURCE_LABELS_RU, section_for_source
    from app.parser_control_schedule import _SCHEDULES
    from app.sources import SOURCE_BY_ID

    source = SOURCE_BY_ID[hs.SOURCE_ID]
    assert (source.kind, source.stale_hours, source.category) == (
        "pipeline",
        hs.STALE_HOURS,
        "battlegrounds",
    )
    assert hs.SOURCE_ID in SOURCE_LABELS_RU
    assert section_for_source(hs.SOURCE_ID).id == "battlegrounds-heroes"
    spec = next(spec for spec in _SCHEDULES if spec.id == "refresh-bg-hero-stats")
    assert spec.source_ids == frozenset({hs.SOURCE_ID})
    assert [moment.strftime("%H:%M") for moment in spec.local_times] == [
        "03:25",
        "09:25",
        "15:25",
        "21:25",
    ]
    root = Path(__file__).resolve().parent.parent / "systemd"
    timer = (root / "hs-data-api-docker-refresh-bg-hero-stats.timer").read_text()
    service = (root / "hs-data-api-docker-refresh-bg-hero-stats.service").read_text()
    assert "OnCalendar=*-*-* 03/6:25:00 Europe/Warsaw" in timer
    assert spec.on_calendar == ("*-*-* 03/6:25:00 Europe/Warsaw",)
    assert spec.systemd_unit == "hs-data-api-docker-refresh-bg-hero-stats.timer"
    assert (
        "app.cli refresh-bg-hero-stats --scheduled --schedule-id refresh-bg-hero-stats"
        in service
    )


def test_cli_parses_the_refresh_command() -> None:
    from app.cli import parse_args

    args = parse_args(
        ["refresh-bg-hero-stats", "--slice", "ALL:LAST_7_DAYS", "--scheduled"]
    )

    assert (args.command, args.slice, args.scheduled) == (
        "refresh-bg-hero-stats",
        ["ALL:LAST_7_DAYS"],
        True,
    )
