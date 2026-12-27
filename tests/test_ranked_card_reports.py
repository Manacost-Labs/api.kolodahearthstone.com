"""Preserve original snapshots while serving the requested card ordering."""

import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_cards_api as cards
from app import hsreplay_client, phoenix_transport
from app.hsreplay_card_periods import HSREPLAY_CARD_PERIOD_SOURCE_IDS
from app.main import public_dataset_payload
from app.sources import SOURCE_BY_ID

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


@pytest.mark.parametrize(
    "scope", [{}, {"ALL": []}, {"ALL": None}, {"ALL": [{}]}, {"ALL": "unknown"}]
)
def test_class_relative_numbers_cannot_replace_the_overall_scope(scope):
    by_class = [{"dbf_id": 69545, "included_popularity": 95.0, "included_winrate": 9.2}]
    payload = {"series": {"data": {"DRUID": by_class, **scope}}}
    assert cards._flatten_api_rows(payload) == []
    assert (
        cards.parse_cards_from_api_payloads([(URL, payload)], sort_mode="popularity")
        == []
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"GameType": "RANKED_WILD"},
        {"TimeRange": "LAST_7_DAYS"},
        {"LeagueRankRange": "GOLD"},
        {"LeagueRankRange": None},
        {"GameType": ["RANKED_STANDARD"]},
        [],
        None,
    ],
)
def test_wrong_rank_or_period_stops_before_normalization(bad, monkeypatch):
    from app.hsreplay_card_periods import fetch_hsreplay_card_period_json

    payload = {
        "series": {
            "metadata": {"selected_params": bad},
            "data": {
                "ALL": [
                    {"dbf_id": n, "included_popularity": 90.0} for n in range(1, 51)
                ]
            },
        }
    }
    remote = AsyncMock(return_value=payload)
    normalization = Mock(
        return_value=[row(n, "20.00%", "55.00%") for n in range(1, 51)]
    )
    replacement = AsyncMock(spec=fetch_hsreplay_card_period_json)
    monkeypatch.setattr(phoenix_transport, "supports", lambda _: True)
    monkeypatch.setattr(hsreplay_client, "fetch_hsreplay_json", remote)
    monkeypatch.setattr(cards, "parse_cards_from_api_payloads", normalization)
    monkeypatch.setattr(
        "app.hsreplay_card_periods.fetch_hsreplay_card_period_json", replacement
    )
    with pytest.raises(cards.RankedPayloadRejected) as exc:
        asyncio.run(cards.fetch_hsreplay_ranked_cards(SOURCE_BY_ID[LEGEND]))
    assert exc.value.failure_reason_code == "contract"
    assert exc.value.skip_browser_fallback
    normalization.assert_not_called()
    remote.assert_awaited_once()
    replacement.assert_not_awaited()


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"selected_params": {}},
        {
            "selected_params": {
                "GameType": "RANKED_STANDARD",
                "LeagueRankRange": "GOLD",
                "TimeRange": "LAST_14_DAYS",
            }
        },
    ],
)
def test_exact_or_omitted_filter_echo_remains_compatible(metadata, monkeypatch):
    payload = {
        "series": {
            "metadata": metadata,
            "data": {
                "ALL": [
                    {"dbf_id": n, "included_popularity": n, "included_winrate": 100 - n}
                    for n in range(1, 51)
                ]
            },
        }
    }
    monkeypatch.setattr(
        hsreplay_client, "fetch_hsreplay_json", AsyncMock(return_value=payload)
    )
    monkeypatch.setattr(
        cards, "_card_entry_from_dbf_id", lambda n, **_: {"dbfId": n, "id": str(n)}
    )
    for name, first in ((WINRATE, 1), (POPULARITY, 50)):
        result = asyncio.run(cards.fetch_hsreplay_ranked_cards(SOURCE_BY_ID[name]))
        assert result["cards"][0]["dbfId"] == first
        assert result["rank_range"] == "GOLD" and result["time_range"] == "LAST_14_DAYS"
        assert result["row_retrieval"]["normalized_rows"] == 50


@pytest.mark.parametrize("name", ["series", "data", "rows"])
def test_scoped_section_cannot_fall_through_to_another_array(name):
    sample = [{"dbf_id": 69545, "included_popularity": 77.0}]
    section = {"ALL": [], "DEMON_HUNTER": sample}
    payload = {
        name: {"data": section} if name == "series" else section,
        "results": sample,
    }
    assert cards._flatten_api_rows(payload) == []


@pytest.mark.parametrize("source_id", RANKED)
def test_all_valid_dimension_pairs_and_partial_echoes_are_accepted(source_id):
    from urllib.parse import parse_qs, urlsplit

    query = cards._analytics_card_list_url(SOURCE_BY_ID[source_id])
    echo = {k: values[0] for k, values in parse_qs(urlsplit(query).query).items()}
    assert len(echo) == 3
    for accepted in (echo, {"GameType": echo["GameType"]}, {"Region": "ALL"}, {}):
        cards._check_ranked_scope(
            {"series": {"metadata": {"selected_params": accepted}}}, query
        )
    for wrong in ("GameType", "TimeRange", "LeagueRankRange", "Region"):
        incorrect = {**echo, wrong: "untrusted"}
        with pytest.raises(cards.RankedPayloadRejected, match="different filter"):
            cards._check_ranked_scope(
                {"series": {"metadata": {"selected_params": incorrect}}}, query
            )
