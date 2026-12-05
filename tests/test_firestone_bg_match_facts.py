from __future__ import annotations

import base64
import json
import zlib
from datetime import datetime

from fastapi.testclient import TestClient

from app.firestone_bg_match_facts import (
    _parsed_patches,
    classify_final_board,
    enrich_library,
    _played_at,
    resolve_patch,
)
from app.firestone_bg_match_store import connect, save_match
from app.main import app

REVIEW = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
PATCHES = _parsed_patches({"patches": [
    {"number": 255130, "version": "37.0", "date": "2026-10-20T19:00:00+01:00", "hasNewBuildNumber": True},
    {"number": 256590, "version": "37.0.3", "date": "2026-11-17T19:00:00Z", "hasNewBuildNumber": False},
    {"number": 258741, "version": "37.2", "date": "2026-12-01T19:00:00Z", "hasNewBuildNumber": True},
]})
CARDS = {
    "BG_BEAST": {"name": "Зверь", "races": ["BEAST"]},
    "BG_DUAL": {"name": "Двойная раса", "races": ["BEAST", "UNDEAD"]},
    "BG_ALL": {"name": "Все типы", "race": "ALL"},
    "BG_NONE": {"name": "Существо без типа"},
}


def _minion(card: str, **tags) -> dict:
    return {"cardID": card, "tags": {"CARDTYPE": 4, "ZONE": 1, **tags}}


def _packed(board: list, turn: int = 12) -> dict:
    raw = json.dumps({"board": board, "turn": turn}).encode()
    return {"finalComp": base64.b64encode(zlib.compress(raw)).decode()}


def test_mixed_and_dual_tribes_are_counted_without_inflating_all_types():
    catalogue = _packed([
        _minion("BG_BEAST", ATK=6, HEALTH=5),
        _minion("BG_DUAL"),
        _minion("BG_ALL"),
        _minion("BG_NONE"),
        _minion("BG_UNKNOWN"),
        {"cardID": "IGNORED_HERO", "tags": {"CARDTYPE": 3, "ZONE": 1}},
    ])
    result = classify_final_board(catalogue, {}, CARDS)
    assert result["source"] == "firestone_final_comp"
    assert result["tribe_counts"] == {"ALL": 1, "BEAST": 2, "UNDEAD": 1}
    assert result["dominant_tribe"] is None
    assert result["unknown_card_ids"] == ["BG_UNKNOWN"]
    assert result["minions"][0]["attack"] == 6
    assert len(result["minions"]) == 5


def test_history_is_used_only_when_final_board_is_unavailable():
    history = {"boardHistory": [
        {"turn": 13, "board": [_minion("BG_ABERRATION", CARDRACE=126)]},
        {"turn": 2, "board": [_minion("BG_BEAST")]},
    ]}
    result = classify_final_board({"finalComp": "bad encoding"}, history, {})
    assert result["turn"] == 13
    assert result["source"] == "firestone_board_history"
    assert result["dominant_tribe"] == "ABERRATION"


def test_patch_uses_calendar_hotfixes_within_build_era():
    early = datetime.fromisoformat("2026-11-29T22:00:00Z")
    before_release = datetime.fromisoformat("2026-12-01T18:12:00Z")
    after = datetime.fromisoformat("2026-12-01T22:00:00Z")
    assert resolve_patch(255790, early, PATCHES) == ("37.0.3", "firestone_calendar")
    assert resolve_patch(255790, after, PATCHES) == ("37.0.3", "firestone_calendar")
    assert resolve_patch(258741, before_release, PATCHES) == ("37.2", "firestone_build")
    assert resolve_patch(300000, after, PATCHES) == (None, None)
    minute_before_midnight = datetime.fromisoformat("2026-12-04T22:59:00Z")
    midnight = datetime.fromisoformat("2026-12-04T23:00:00Z")
    assert _played_at(int(minute_before_midnight.timestamp() * 1000)).date().isoformat() == "2026-12-04"
    assert _played_at(int(midnight.timestamp() * 1000)).date().isoformat() == "2026-12-05"


def test_enrichment_upgrades_existing_match_once_and_is_queryable(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    monkeypatch.setattr("app.firestone_bg_match_facts.load_patch_calendar", lambda *a, **k: PATCHES)
    monkeypatch.setattr("app.firestone_bg_match_facts.load_build_cards", lambda *a: CARDS)
    date = datetime.fromisoformat("2026-12-04T23:15:00Z")
    save_match(
        {
            "review_id": REVIEW, "replay_key": "test/match.zip", "hero_card_id": "BG_HERO_05",
            "build": 258741, "played_at_ms": int(date.timestamp() * 1000),
            "duration_seconds": 900, "turns": 15, "rating": 6000,
            "catalogue": _packed([_minion("BG_BEAST"), _minion("BG_BEAST"), _minion("BG_DUAL")]),
        },
        {"boardHistory": [{"turn": 1}]}, None, now=10, retry_at=20,
    )
    with connect(write=True) as db:
        db.execute("DROP TABLE bg_match_facts")
    before = TestClient(app).get("/v1/battlegrounds/matches").json()["data"]
    assert before[0]["played_day"] is None

    assert enrich_library() == {"indexed_matches": 1, "matches_updated": 1}
    assert enrich_library() == {"indexed_matches": 1, "matches_updated": 0}
    with connect() as db:
        assert db.execute("SELECT revision FROM bg_matches").fetchone()[0] == 2

    client = TestClient(app)
    prefix = "/v1/battlegrounds/matches"
    found = client.get(prefix, params={"day": "2026-12-05", "patch": "37.2", "tribe": "undead"})
    assert found.status_code == 200 and found.json()["meta"]["count"] == 1
    assert client.get(prefix, params={"tribe": "DEMON"}).json()["meta"]["count"] == 0
    groups = client.get(prefix + "/groups").json()["data"]
    assert [(row["played_day"], row["patch"], row["dominant_tribe"], row["total"]) for row in groups] == [
        ("2026-12-05", "37.2", "BEAST", 1)
    ]
    match = client.get(f"{prefix}/{REVIEW}").json()["data"]
    assert match["final_board"]["tribe_counts"] == {"BEAST": 3, "UNDEAD": 1}
