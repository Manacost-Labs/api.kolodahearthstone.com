from __future__ import annotations

import asyncio
import gzip
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.fetcher import _fetch_hsreplay_api_source, _save_dataset_with_checks
from app.firestone_bg_match_store import queue_catalogue_matches
from app.firestone_bg_sources import (
    TIMEWARPED_CATALOG_ID,
    FirestoneBgSlice,
    snapshot_from_payload,
)
from app.main import app
from app.parser_control import filter_scheduled_source_ids
from app.sources import SOURCE_BY_ID
from app.storage import save_dataset

BASE = "/v1/battlegrounds/firestone"
FETCHED_AT = "2026-12-05T05:30:00Z"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    return TestClient(app)


def publish(spec, payload):
    source_id = spec.source_id
    save_dataset(
        source_id,
        {
            "state": "ok",
            "fetched_at": FETCHED_AT,
            "data": {"structured": snapshot_from_payload(source_id, payload)},
        },
    )


@pytest.mark.parametrize(
    ("feed", "spec", "payload", "item_id", "metric"),
    [
        (
            "trinkets",
            FirestoneBgSlice("trinkets", "solo", "last-patch"),
            {"trinketStats": [{"trinketCardId": "T", "pickRate": 0.25}]},
            "T",
            "pick_rate",
        ),
        (
            "quests",
            FirestoneBgSlice("quests", "solo", "last-patch", 100),
            {
                "questStats": [
                    {
                        "questCardId": "Q",
                        "averageTurnToComplete": 8.5,
                        "completionRate": 0.5,
                    }
                ],
                "rewardStats": [],
            },
            "Q",
            "average_turn_to_complete",
        ),
        (
            "rewards",
            FirestoneBgSlice("quests", "solo", "last-patch", 100),
            {
                "questStats": [],
                "rewardStats": [
                    {"rewardCardId": "R", "heroStats": [{"dataPoints": 100}]}
                ],
            },
            "R",
            "hero_stats",
        ),
        (
            "mmr",
            FirestoneBgSlice("mmr", "solo", "last-patch"),
            [{"percentile": 10, "mmr": 7000}],
            "10",
            "mmr",
        ),
        ("anomalies", FirestoneBgSlice("anomalies"), [None, "A"], "A", None),
        (
            "leaderboards",
            FirestoneBgSlice("leaderboards", "solo"),
            {
                "leaderboards": [
                    {
                        "region": "EU",
                        "entries": [{"rank": 1, "rating": 12000, "accountId": 2}],
                    }
                ]
            },
            "EU",
            "entries",
        ),
        (
            "perfect-games",
            FirestoneBgSlice("perfect_games"),
            [{"reviewId": "public-game", "replayKey": "unnecessary.zip"}],
            "public-game",
            "watch_url",
        ),
        (
            "composition-strategies",
            FirestoneBgSlice("composition_strategies"),
            [{"compId": " ", "name": "template"}, {"compId": "C", "tips": ["example"]}],
            "C",
            "tips",
        ),
        (
            "hero-strategies",
            FirestoneBgSlice("hero_strategies"),
            {"heroes": [{"cardId": "H", "tips": ["example"]}], "curves": []},
            "H",
            "tips",
        ),
        (
            "hero-curves",
            FirestoneBgSlice("hero_strategies"),
            {
                "heroes": [],
                "curves": [{"id": "standard", "steps": [{"turn": 2, "actions": []}]}],
            },
            "standard",
            "steps",
        ),
        (
            "trinket-strategies",
            FirestoneBgSlice("trinket_strategies"),
            [{"cardId": "T", "tips": ["example"]}],
            "T",
            "tips",
        ),
    ],
)
def test_firestone_source_collections(client, feed, spec, payload, item_id, metric):
    publish(spec, payload)

    response = client.get(f"{BASE}/{feed}?limit=1")
    assert response.status_code == 200
    result = response.json()
    assert [row["id"] for row in result["data"]] == [item_id]
    assert result["meta"]["source_id"] == spec.source_id
    assert result["meta"]["count"] == 1
    assert not client.get(f"{BASE}/{feed}?offset=1").json()["data"]

    response = client.get(f"{BASE}/{feed}/{item_id}")
    assert response.status_code == 200
    detail = response.json()["data"]
    assert detail["id"] == item_id
    if metric:
        assert metric in detail["metrics"]
    if feed == "leaderboards":
        assert detail["metrics"]["entries"] == [{"rank": 1, "rating": 12000}]
        later = client.get(f"{BASE}/leaderboards/EU?entry_limit=1&entry_offset=1")
        assert later.json()["data"]["metrics"]["entries"] == []
        assert later.json()["data"]["metrics"]["entry_count"] == 1
    if feed == "perfect-games":
        assert "replay_key" not in detail["metrics"]


def test_solo_duos_and_mmr_dimensions_are_not_fallbacks(client):
    for mode, value in (("solo", 3.2), ("duos", 5.1)):
        publish(
            FirestoneBgSlice("heroes", mode, "last-patch", 10),
            {
                "lastUpdateDate": "2026-12-05T02:00:00Z",
                "heroStats": [
                    {
                        "heroCardId": "H",
                        "averagePosition": value,
                        "dataPoints": 250,
                        "tribeStats": [
                            {"tribe": 14, "averagePositionWithoutTribe": 4.1}
                        ],
                    }
                ],
            },
        )

    for mode, value in (("solo", 3.2), ("duos", 5.1)):
        response = client.get(f"{BASE}/heroes/H?mode={mode}&mmr=10")
        assert response.status_code == 200
        data = response.json()
        assert data["meta"]["mode"] == mode
        assert data["meta"]["mmr_percentile"] == 10
        assert data["meta"]["updated_at"] == "2026-12-05T02:00:00Z"
        assert data["data"]["average_placement"] == value
        assert (
            data["data"]["metrics"]["tribe_stats"][0]["average_position_without_tribe"]
            == 4.1
        )
    assert client.get(f"{BASE}/heroes/H?mode=duos&mmr=25").status_code == 404
    assert client.get(f"{BASE}/heroes?mmr=11").status_code == 422
    assert client.get(f"{BASE}/cards?mode=duos").status_code == 422
    assert client.get(f"{BASE}/heroes?turn=6").status_code == 422
    assert client.get(f"{BASE}/heroes/H?mmr=10&entry_limit=1").status_code == 422
    assert client.get(f"{BASE}/anomalies?period=last-patch").status_code == 422


def test_cards_and_timewarped_cards_share_the_same_turn_slice(client):
    rows = [
        {
            "cardId": "BG37_170",
            "totalPlayed": 200,
            "averagePlacement": 3.9,
            "turnStats": [
                {
                    "turn": 6,
                    "totalPlayed": 125,
                    "averagePlacement": 4.2,
                    "totalOther": 400,
                    "averagePlacementOther": 4.5,
                },
                {"turn": 9, "totalPlayed": 70, "averagePlacement": 3.6},
            ],
        },
        {
            "cardId": "BG34_Giant_decoy",
            "totalPlayed": 30,
            "turnStats": [{"turn": 6, "totalPlayed": 10}],
        },
        {
            "cardId": "ordinary",
            "totalPlayed": 600,
            "turnStats": [{"turn": 9, "totalPlayed": 50}],
        },
    ]
    publish(FirestoneBgSlice("cards", "solo", "last-patch", 25), {"cardStats": rows})
    assert client.get(f"{BASE}/timewarped-cards?mmr=25").status_code == 404
    publish(
        FirestoneBgSlice("timewarped_catalog"), [{"cardId": "BG37_170", "techLevel": 3}]
    )

    regular = client.get(f"{BASE}/cards?mmr=25&turn=6&limit=1").json()
    assert regular["meta"]["count"] == 2
    first = regular["data"][0]
    assert first["sample_size"] == 125
    assert first["average_placement"] == 4.2
    assert first["metrics"] == {
        "turn": 6,
        "total_other": 400,
        "average_placement_other": 4.5,
    }
    filtered = client.get(f"{BASE}/timewarped-cards?mmr=25&turn=6").json()
    assert filtered["meta"]["count"] == 1
    assert filtered["meta"]["reference_source_id"] == TIMEWARPED_CATALOG_ID
    assert filtered["data"][0]["id"] == "BG37_170"
    assert filtered["data"][0]["metrics"]["card"]["tech_level"] == 3

    detail = client.get(f"{BASE}/timewarped-cards/BG37_170?mmr=25").json()
    assert [row["turn"] for row in detail["data"]["metrics"]["turn_stats"]] == [6, 9]
    assert (
        client.get(f"{BASE}/timewarped-cards/BG34_Giant_decoy?mmr=25").status_code
        == 404
    )
    assert client.get(f"{BASE}/cards/BG37_170?mmr=25&turn=8").status_code == 404


def test_timewarped_reference_is_collected_and_published_by_existing_pipeline(
    client, monkeypatch
):
    fetch = AsyncMock(
        return_value=httpx.Response(
            200,
            content=gzip.compress(
                json.dumps(
                    [
                        {
                            "id": "BG37_170",
                            "dbfId": 135007,
                            "mechanics": ["BACON_TIMEWARPED"],
                            "techLevel": 3,
                        },
                        {"id": "BG34_Giant_decoy", "mechanics": ["BATTLECRY"]},
                    ]
                ).encode()
            ),
        )
    )
    monkeypatch.setattr("app.firestone_bg._get_static_json", fetch)
    source = SOURCE_BY_ID[TIMEWARPED_CATALOG_ID]
    parsed = asyncio.run(_fetch_hsreplay_api_source(source))
    fetch.assert_awaited_once()
    assert fetch.await_args.args == (
        "https://static.zerotoheroes.com/data/cards/cards_enUS.gz.json",
    )
    assert filter_scheduled_source_ids([source.id]) == [source.id]
    dataset = {
        "state": "ok",
        "fetched_at": FETCHED_AT,
        "final_url": source.url,
        "data": parsed,
    }
    regressed, _, _ = _save_dataset_with_checks(source, dataset, fetched_at=FETCHED_AT)
    assert not regressed
    response = client.get(f"{BASE}/timewarped-catalog")
    assert response.status_code == 200
    assert response.json()["data"] == [
        {"id": "BG37_170", "metrics": {"dbf_id": 135007, "tech_level": 3}},
    ]
    monkeypatch.delenv("HS_FIRESTONE_BG_AUTHORIZED")
    assert client.get(f"{BASE}/timewarped-catalog").status_code == 404


def test_empty_event_slice_is_valid_and_composition_examples_are_separate(client):
    publish(
        FirestoneBgSlice("quests", "solo", "last-patch", 100),
        {"questStats": [], "rewardStats": []},
    )
    assert client.get(f"{BASE}/quests").json()["data"] == []

    publish(
        FirestoneBgSlice("compositions", "solo", "last-patch"),
        {
            "compStats": [
                {
                    "archetype": "elemental_bonus_keyword",
                    "dataPoints": 200,
                    "averagePlacement": 3.7,
                    "placementDistribution": [{"rank": 1, "totalMatches": 500}],
                    "averagePlacementAtMmr": [
                        {"mmr": 10, "dataPoints": 30, "placement": 4.1}
                    ],
                    "placementDistributionAtMmr": [
                        {
                            "mmr": 10,
                            "placementDistribution": [{"rank": 1, "totalMatches": 30}],
                        }
                    ],
                    "heroStats": [
                        {
                            "heroCardId": "H",
                            "finalBoards": [
                                {
                                    "mmr": 7622,
                                    "finalComp": {
                                        "turn": 13,
                                        "board": [{"cardID": "M", "id": 48}],
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    )
    summary = client.get(f"{BASE}/compositions?mmr=10").json()["data"][0]
    assert summary == {
        "id": "elemental_bonus_keyword",
        "sample_size": 30,
        "average_placement": 4.1,
        "metrics": {},
    }
    detail = client.get(f"{BASE}/compositions/elemental_bonus_keyword?mmr=10").json()[
        "data"
    ]
    assert detail["metrics"]["example_boards"][0]["board"] == [{"card_id": "M"}]
    assert detail["metrics"]["hero_stats_all_mmr"][0]["hero_card_id"] == "H"
    assert detail["metrics"]["placement_distribution"] == [
        {"rank": 1, "total_matches": 30}
    ]
    absent = client.get(f"{BASE}/compositions/elemental_bonus_keyword?mmr=1").json()[
        "data"
    ]
    assert "average_placement" not in absent and "sample_size" not in absent
    assert "placement_distribution" not in absent["metrics"]


def test_match_archetype_filter_does_not_expose_player_history(client):
    def match(review_id, catalogue):
        return {
            "review_id": review_id,
            "replay_key": "",
            "hero_card_id": "H",
            "build": 1,
            "played_at_ms": 1531123200000,
            "duration_seconds": None,
            "turns": 10,
            "rating": None,
            "catalogue": catalogue,
        }

    queue_catalogue_matches(
        [
            match("aaa", {"bgsCompArchetype": "elemental", "archetype": "wrong"}),
            match("bbb", {"archetype": "elemental"}),
            match("ccc", {"archetype": "elemental", "historyOnly": True}),
            match("ddd", {"archetype": "dragon"}),
        ],
        now=1,
    )
    response = client.get("/v1/battlegrounds/matches?archetype=elemental")
    assert response.status_code == 200
    assert {row["review_id"] for row in response.json()["data"]} == {"aaa", "bbb"}
    assert client.get("/v1/battlegrounds/matches?archetype=wrong").json()["data"] == []
