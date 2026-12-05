from __future__ import annotations

import asyncio
import copy
import gzip
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from hearthstone.deckstrings import write_deckstring
from hearthstone.enums import FormatType

from app.config import source_operationally_enabled
from app.dataset_regression import check_dataset_regression
from app.fetcher import _fetch_hsreplay_api_source
from app.firestone_constructed import fetch_firestone_constructed
from app.main import app
from app.parser_control import filter_scheduled_source_ids
from app.publish_gate import validate_candidate_for_publish
from app.sources import SOURCE_BY_ID

SOURCE_IDS = ["firestone_standard", "firestone_wild"]
VALIDATION_TIME = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)


def _provider_snapshot(game_format: str, *, size: int = 20) -> dict[str, dict]:
    meta = {
        "format": game_format,
        "rankBracket": "legend",
        "timePeriod": "last-patch",
        "lastUpdated": VALIDATION_TIME.isoformat(),
        "dataPoints": 2500,
    }
    deck_format = FormatType.FT_STANDARD if game_format == "standard" else FormatType.FT_WILD
    decks, archetypes = [], []
    for index in range(size):
        metrics = {"totalGames": 100, "totalWins": 51, "winrate": 0.51, "format": game_format}
        decks.append({
            **metrics,
            "archetypeId": index + 1,
            "archetypeName": f"Mage archetype {index}",
            "playerClass": "mage",
            "decklist": write_deckstring([(3000 + index, 2)], [637], deck_format),
            "archetypeCoreCards": ["CS2_029"],
            "rankBracket": "legend",
            "timePeriod": "last-patch",
        })
        archetypes.append({
            **metrics,
            "id": index + 1,
            "name": f"Mage archetype {index}",
            "heroCardClass": "mage",
            "coreCards": ["CS2_029"],
        })
    decks[0]["archetypeCoreCards"] = []
    archetypes[0]["coreCards"] = []
    return {
        "decks": {**meta, "deckStats": decks},
        "archetypes": {**meta, "archetypeStats": archetypes},
    }


@pytest.mark.parametrize(
    ("source_id", "game_format"),
    [("firestone_standard", "standard"), ("firestone_wild", "wild")],
)
def test_constructed_fetch_quality_and_publication(monkeypatch, source_id, game_format):
    monkeypatch.setenv(f"HS_{source_id.upper()}_AUTHORIZED", "true")
    monkeypatch.setattr("app.deck_decode.cards_by_dbfid", lambda: {})
    monkeypatch.setattr("app.source_validators._validation_now_utc", lambda: VALIDATION_TIME)
    monkeypatch.setattr("app.dataset_regression.policy_for", lambda source_id: None)
    snapshot = _provider_snapshot(game_format)
    root = "https://static.zerotoheroes.com/api/constructed/stats"
    expected_urls = {
        f"{root}/{collection}/{game_format}/legend/last-patch/overview-from-hourly.gz.json": payload
        for collection, payload in snapshot.items()
    }

    async def get(url, *, headers, source_id):
        return httpx.Response(200, content=gzip.compress(json.dumps(expected_urls[url]).encode()))

    fetch = AsyncMock(side_effect=get)
    monkeypatch.setattr("app.firestone_constructed._get_static_json", fetch)
    source = SOURCE_BY_ID[source_id]
    parsed = asyncio.run(_fetch_hsreplay_api_source(source))
    assert {call.args[0] for call in fetch.await_args_list} == expected_urls.keys()
    assert all(call.kwargs["source_id"] == source_id for call in fetch.await_args_list)
    assert parsed["_backend"] == "firestone_api"
    result = validate_candidate_for_publish(source, parsed, backend="firestone_api")
    assert result.ok, result.reason
    structured = parsed["structured"]
    assert structured["type"] == source_id and structured["format"] == game_format
    assert structured["total_decks"] == structured["total_archetypes"] == 20
    assert structured["decks"][0]["winrate"] == 0.51
    for collection in ("decks", "archetypes"):
        assert structured[collection][0]["field_availability"]["core_cards"] == {
            "available": False,
            "reason": "upstream_explicit_empty_core_cards",
        }

    missing_core = copy.deepcopy(parsed)
    for row in missing_core["structured"]["archetypes"]:
        row["core_cards"] = []
        row["field_availability"]["core_cards"] = {
            "available": False,
            "reason": "upstream_explicit_empty_core_cards",
        }
    decision = validate_candidate_for_publish(source, missing_core, backend="firestone_api")
    assert not decision.ok
    assert "core-card coverage" in decision.reason

    other_format = "wild" if game_format == "standard" else "standard"
    wrong_format = copy.deepcopy(parsed)
    wrong_format["structured"]["metadata"]["archetypes"]["format"] = other_format
    assert not validate_candidate_for_publish(source, wrong_format, backend="firestone_api").ok
    stale = copy.deepcopy(parsed)
    stale["structured"]["metadata"]["decks"]["last_updated"] = (
        VALIDATION_TIME - timedelta(hours=37)
    ).isoformat()
    assert not validate_candidate_for_publish(source, stale, backend="firestone_api").ok

    smaller = copy.deepcopy(structured)
    smaller["archetypes"] = smaller["archetypes"][:5]
    smaller["total_archetypes"] = len(smaller["archetypes"])
    regressed, message, _ = check_dataset_regression(
        source, previous_data={"structured": structured}, new_data={"structured": smaller}
    )
    assert regressed and "archetypes count dropped" in message

    cached = {"source_id": source_id, "fetched_at": snapshot["decks"]["lastUpdated"],
              "data": {"structured": structured}}
    with (
        patch("app.main.load_dataset", return_value=cached),
        patch("app.public_cache.load_dataset", return_value=cached),
    ):
        client = TestClient(app)
        response = client.get(f"/datasets/{source_id}?constructed=enabled")
        assert response.status_code == 200
        assert response.json()["source_id"] == source_id
        monkeypatch.delenv(f"HS_{source_id.upper()}_AUTHORIZED")
        assert client.get(f"/datasets/{source_id}?constructed=disabled").status_code == 404


def test_standard_flag_does_not_authorize_wild(monkeypatch):
    monkeypatch.setenv("HS_FIRESTONE_STANDARD_AUTHORIZED", "true")
    monkeypatch.delenv("HS_FIRESTONE_WILD_AUTHORIZED", raising=False)
    assert source_operationally_enabled("firestone_standard")
    assert filter_scheduled_source_ids(SOURCE_IDS) == ["firestone_standard"]
    fetch = AsyncMock()
    monkeypatch.setattr("app.firestone_constructed._get_static_json", fetch)
    with pytest.raises(PermissionError, match="HS_FIRESTONE_WILD_AUTHORIZED"):
        asyncio.run(fetch_firestone_constructed(SOURCE_BY_ID["firestone_wild"]))
    fetch.assert_not_awaited()
    monkeypatch.setenv("HS_FIRESTONE_WILD_AUTHORIZED", "true")
    monkeypatch.delenv("HS_FIRESTONE_STANDARD_AUTHORIZED")
    assert filter_scheduled_source_ids(SOURCE_IDS) == ["firestone_wild"]
