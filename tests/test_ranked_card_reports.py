"""Preserve original snapshots while serving the requested card ordering."""

from copy import deepcopy

import pytest

from app import hsreplay_cards_api as cards
from app.hsreplay_card_periods import HSREPLAY_CARD_PERIOD_SOURCE_IDS
from app.main import public_dataset_payload

POPULARITY = "hsreplay_cards_legend_included_popularity"
WINRATE = "hsreplay_cards_legend_included_winrate"
LEGEND = "hsreplay_cards_legend_1d"
RANKED = (POPULARITY, WINRATE, *HSREPLAY_CARD_PERIOD_SOURCE_IDS)
URL = "https://hsreplay.net/analytics/query/card_list/"


def row(dbf, popularity, winrate):
    return {"dbfId": dbf, "deck_popularity": popularity, "deck_winrate": winrate}


@pytest.mark.parametrize("source_id", RANKED)
def test_current_and_historical_reports_have_stable_numeric_order(source_id):
    original = [
        row(1, None, "49.93%"),
        row(2, "10.10%", "1.1%"),
        row(3, "9,9%", "99.9%"),
        row(4, "0%", "100%"),
        row(5, 10.1, "99.9%"),
        row(6, "NaN%", None),
        row(7, True, "-1%"),
        row(8, "inf", "102%"),
    ]
    structured = {"type": "card_stats", "cards": original, "other": "retained"}
    saved = {
        "source_id": source_id,
        "fetched_at": "2026-03-04T00:01:02Z",
        "data": {"structured": structured, "hsreplay_extracted": deepcopy(structured)},
    }
    prior = deepcopy(saved)
    body = public_dataset_payload(source_id, saved)
    expected = (
        [4, 3, 5, 1, 2, 6, 7, 8] if source_id == WINRATE else [2, 5, 3, 4, 1, 6, 7, 8]
    )
    for key in ("structured", "hsreplay_extracted"):
        actual = body["data"][key]
        assert [x["dbfId"] for x in actual["cards"]] == expected
        assert actual["other"] == "retained"
    assert body["fetched_at"] == prior["fetched_at"]
    assert saved == prior


@pytest.mark.parametrize(
    "source_id", ["unrelated", "hsreplay_mulligan", "hsreplay_arena_cards_advanced"]
)
def test_other_datasets_and_fields_are_unchanged(source_id):
    cards_in = [row(3, "1%", None), row(2, "50%", None)]
    payload = {"data": {"structured": {"type": "card_stats", "cards": cards_in}}}
    assert public_dataset_payload(source_id, payload)["data"] == payload["data"]


def test_order_after_merging_metric_columns(monkeypatch):
    monkeypatch.setattr(
        cards, "_card_entry_from_dbf_id", lambda n, **_: {"dbfId": n, "id": str(n)}
    )
    one = {
        "series": {
            "data": {
                "ALL": [
                    {"dbf_id": 1, "included_popularity": 2.1},
                    {"dbf_id": 2, "included_popularity": 14.1},
                ]
            }
        }
    }
    two = {
        "series": {
            "data": {
                "ALL": [
                    {"dbf_id": 1, "included_winrate": 86.7},
                    {"dbf_id": 2, "included_winrate": 50.1},
                ]
            }
        }
    }
    original = deepcopy([one, two])
    by_rate = cards.parse_cards_from_api_payloads(
        [(URL, one), (URL, two)], sort_mode="winrate"
    )
    by_pop = cards.parse_cards_from_api_payloads(
        [(URL, one), (URL, two)], sort_mode="popularity"
    )
    assert [c["dbfId"] for c in by_rate] == [1, 2]
    assert by_pop == by_rate[::-1]
    assert by_pop[0]["deck_winrate"] == "50.10%"
    assert original == [one, two]
