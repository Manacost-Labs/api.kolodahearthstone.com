"""Known units, requested population and identity of the daily BG solo list."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_bg_heroes as daily
from app.sources import SOURCE_BY_ID

SOURCE = SOURCE_BY_ID["hsreplay_battlegrounds_heroes"]
PERCENTAGES = [0.5, 1, 25, 20, 15, 15, 13.5, 10]


def raw(index):
    return {
        "hero_dbf_id": index + 100,
        "avg_final_placement": 4.1,
        "pick_rate": 4.5,
        "tier_v2": "A",
        "final_placement_distribution": PERCENTAGES[:],
    }


@pytest.mark.parametrize("factor", [1, 0.01])
def test_one_unit_per_distribution_including_rare_placements(factor):
    row = raw(0)
    row["final_placement_distribution"] = [value * factor for value in PERCENTAGES]
    data = daily.parse_hsreplay_bg_hero_stats_text(json.dumps({"data": [row]}))
    assert data[100]["placement_distribution"] == [f"{value:.2f}%" for value in PERCENTAGES]


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    payload = {"data": [raw(i) for i in range(35)]}
    fetch = AsyncMock(return_value=payload)
    monkeypatch.setattr(daily, "fetch_hsreplay_json", fetch)
    labels = Mock(return_value={})
    monkeypatch.setattr(daily, "_ru_cards_by_dbf", labels)
    monkeypatch.setattr(daily, "cards_by_dbfid", labels)
    return payload, fetch, labels


@pytest.mark.parametrize("damage", [
    "duplicate", "not_positive", "alias", "missing", "row_type", "wrong_mmr", "wrong_mode",
    "wrong_time", "bad_distribution", "non_finite", "coverage", "pick", "avg", "negative", "bool",
])
def test_damaged_daily_index_cannot_replace_the_better_copy(prepared, damage):
    payload, fetch, labels = prepared
    row = payload["data"][0]
    if damage == "duplicate":
        row["hero_dbf_id"] = 101
    elif damage == "not_positive":
        row["hero_dbf_id"] = 0
    elif damage == "alias":
        row["hero_dbf_id"] = True
    elif damage == "missing":
        del row["hero_dbf_id"]
    elif damage == "row_type":
        payload["data"][0] = []
    elif damage == "wrong_mmr":
        payload["metadata"] = {"params": {"mmr_percentile": "TOP_1_PERCENT"}}
    elif damage == "wrong_mode":
        payload["mode"] = "duos"
    elif damage == "wrong_time":
        payload["filters"] = {"time_range": "LAST_7_DAYS"}
    elif damage == "bad_distribution":
        row["final_placement_distribution"] = [12.5] * 7
    elif damage == "non_finite":
        row["final_placement_distribution"][0] = float("nan")
    elif damage == "coverage":
        row["final_placement_distribution"] = [2.0] * 8
    elif damage == "pick":
        row["pick_rate"] = 101
    elif damage == "avg":
        row["avg_final_placement"] = 10
    elif damage == "negative":
        row["final_placement_distribution"][0] = -0.5
    elif damage == "bool":
        row["pick_rate"] = False
    with pytest.raises(ValueError):
        asyncio.run(daily.fetch_hsreplay_battlegrounds_heroes(SOURCE))
    fetch.assert_awaited_once()
    labels.assert_not_called()


def test_daily_index_allows_a_hero_without_placement_history(prepared):
    payload, fetch, _ = prepared
    payload["data"][3]["final_placement_distribution"] = []
    payload["data"][3]["avg_final_placement"] = None
    data = asyncio.run(daily.fetch_hsreplay_battlegrounds_heroes(SOURCE))
    fetch.assert_awaited_once()
    assert len(data["heroes"]) == 35
    assert data["heroes"][0]["placement_distribution"][0] == "0.50%"
