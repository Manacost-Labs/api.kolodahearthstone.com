import asyncio
import gzip
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api_only_sources import blocks_browser_fallback
from app.dataset_regression import check_dataset_regression
from app.fetch_routes import source_can_run_without_residential_proxy
from app.fetcher import _fetch_hsreplay_api_source, _save_dataset_with_checks
from app.firestone_bg import fetch_firestone_bg_snapshot
from app.firestone_bg_sources import (
    FIRESTONE_BG_SLICES,
    STRUCTURED_TYPE,
    FirestoneBgSlice,
)
from app.main import app
from app.parser_control import filter_scheduled_source_ids
from app.publish_gate import validate_candidate_for_publish
from app.source_contracts import contract_quality_report
from app.source_tiers import SourceTier, tier_for
from app.sources import SOURCE_BY_ID
from app.structured_schema import StructuredSchemaError, validate_structured_schema


HERO = "firestone_bg_heroes_duos_mmr_10_last_patch"
MMR = "firestone_bg_mmr_duos_last_patch"
QUESTS = "firestone_bg_quests_mmr_10_last_patch"
FETCHED_AT = "2026-12-05T00:00:00+00:00"


def _snapshot(source_id, payload):
    spec = FIRESTONE_BG_SLICES[source_id]
    return {
        "type": STRUCTURED_TYPE,
        "source_id": source_id,
        "feed": spec.feed,
        "filters": spec.filters,
        "payload": payload,
    }


def test_firestone_bg_catalog_includes_all_slices_and_uses_existing_routes():
    assert len(FIRESTONE_BG_SLICES) == 103
    assert len({spec.url for spec in FIRESTONE_BG_SLICES.values()}) == 103
    legacy = FirestoneBgSlice("heroes", "solo", "past-three", 50)
    assert legacy.source_id == "firestone_bg_heroes_mmr_50"
    assert "/bgs/duo/hero-stats/mmr-10/last-patch/" in SOURCE_BY_ID[HERO].url
    for source_id in FIRESTONE_BG_SLICES:
        source = SOURCE_BY_ID[source_id]
        assert tier_for(source_id) == SourceTier.LIGHT_API
        assert blocks_browser_fallback(source_id)
        assert source_can_run_without_residential_proxy(source)


def test_disabled_firestone_bg_sources_make_no_request(monkeypatch):
    monkeypatch.delenv("HS_FIRESTONE_BG_AUTHORIZED", raising=False)
    fetch = AsyncMock()
    monkeypatch.setattr("app.firestone_bg._get_static_json", fetch)

    assert filter_scheduled_source_ids([MMR]) == []
    with pytest.raises(PermissionError):
        asyncio.run(fetch_firestone_bg_snapshot(SOURCE_BY_ID[MMR]))
    fetch.assert_not_awaited()


def test_firestone_bg_gzip_flows_through_publication_and_api(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    payload = {
        "lastUpdateDate": "2026-12-04T22:15:00Z",
        "dataPoints": 250,
        "heroStats": [{
            "heroCardId": "BG37_HERO_301",
            "timePeriod": "last-patch",
            "mmrPercentile": 10,
            "dataPoints": 250,
            "totalOffered": 500,
            "totalPicked": 250,
            "averagePosition": 2.4,
            "combatWinrate": [{"turn": 5, "winrate": 0.6}],
            "tribeStats": [{"tribe": "BEAST", "dataPoints": 33}],
        }],
    }
    fetch = AsyncMock(return_value=httpx.Response(200, content=gzip.compress(json.dumps(payload).encode())))
    monkeypatch.setattr("app.firestone_bg._get_static_json", fetch)
    source = SOURCE_BY_ID[HERO]

    parsed = asyncio.run(_fetch_hsreplay_api_source(source))
    assert fetch.await_args.args == (source.url,)
    assert parsed["schema_validation"]["validated"]
    assert parsed["hsreplay_extracted"] is None
    assert validate_candidate_for_publish(source, parsed, backend="firestone_api").ok
    dataset = {"state": "ok", "fetched_at": FETCHED_AT, "final_url": source.url, "data": parsed}
    regressed, _, _ = _save_dataset_with_checks(source, dataset, fetched_at=FETCHED_AT)
    assert not regressed
    assert filter_scheduled_source_ids([HERO]) == [HERO]

    client = TestClient(app)
    response = client.get(f"/datasets/{HERO}")
    assert response.status_code == 200
    assert response.json()["data"]["structured"] == _snapshot(HERO, payload)

    monkeypatch.delenv("HS_FIRESTONE_BG_AUTHORIZED")
    assert client.get(f"/datasets/{HERO}?disabled=1").status_code == 404


def test_firestone_bg_preserves_quests_and_rewards_and_validates_empty_season():
    quest = {"questCardId": "BG_QUEST", "difficultyStats": [{"difficulty": 2}]}
    reward = {"rewardCardId": "BG_REWARD", "heroStats": [{"heroCardId": "BG_HERO"}]}
    snapshot = _snapshot(QUESTS, {"questStats": [quest], "rewardStats": [reward]})
    assert validate_structured_schema(snapshot)["validated"]
    assert contract_quality_report(QUESTS, snapshot)["rows_total"] == 2
    assert validate_structured_schema(_snapshot(QUESTS, {"questStats": [], "rewardStats": []}))
    bad = _snapshot(QUESTS, {"questStats": []})
    assert contract_quality_report(QUESTS, bad)["ok"] is False
    with pytest.raises(StructuredSchemaError, match="rewardStats"):
        validate_structured_schema(bad)


@pytest.mark.parametrize(
    "source_id,payload,message",
    [
        (MMR, [], "Empty"),
        (MMR, [{"percentile": True, "mmr": 4000}], "percentile"),
        (MMR, [{"percentile": 50, "mmr": -1}], "cutoff"),
        (MMR, [{"percentile": 50, "mmr": 6700}] * 2, "Duplicate"),
        (HERO, {"heroStats": [{"heroCardId": "BG_HERO", "mmrPercentile": 50}]}, "MMR"),
        (HERO, {"heroStats": [{"heroCardId": "BG_HERO", "timePeriod": "past-seven"}]}, "period"),
    ],
)
def test_firestone_bg_rejects_malformed_or_wrong_slice(source_id, payload, message):
    with pytest.raises(StructuredSchemaError, match=message):
        validate_structured_schema(_snapshot(source_id, payload))


def test_firestone_bg_regression_uses_provider_row_count():
    def dataset(rows):
        return {"structured": _snapshot(HERO, {"heroStats": [
            {"heroCardId": f"BG_HERO_{i}", "dataPoints": 42} for i in range(rows)
        ]})}

    regressed, _, info = check_dataset_regression(
        SOURCE_BY_ID[HERO], previous_data=dataset(30), new_data=dataset(2)
    )
    assert regressed
    assert (info["rows_before"], info["rows_after"]) == (30, 2)


@pytest.mark.parametrize(
    "source_id,payload,count",
    [
        ("firestone_bg_anomalies", [None, "BG_ANOMALY"], 1),
        ("firestone_bg_composition_strategies", [{"compId": ""}, {"compId": "demons"}], 1),
        ("firestone_bg_hero_strategies", {
            "heroes": [{"cardId": ""}, {"cardId": "BG_HERO"}],
            "curves": [{"id": "standard"}],
        }, 2),
        ("firestone_bg_trinket_strategies", [{"cardId": ""}, {"cardId": "BG_TRINKET"}], 1),
        ("firestone_bg_leaderboards_duos", {"leaderboards": [{"region": "CN", "entries": []}]}, 1),
    ],
)
def test_firestone_bg_accepts_provider_catalog_formats(source_id, payload, count):
    snapshot = _snapshot(source_id, payload)
    assert validate_structured_schema(snapshot)["validated"]
    assert contract_quality_report(source_id, snapshot)["rows_total"] == count
    assert snapshot["payload"] == payload
