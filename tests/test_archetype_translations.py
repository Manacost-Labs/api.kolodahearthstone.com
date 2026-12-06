"""Behavior tests for unified archetype translations at /translate/archetype."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app import archetype_coverage, archetype_translations
from app.archetype_labels import (
    archetype_class,
    archetype_identity,
    auto_archetype_label,
    find_duplicate_archetype_labels,
)
from app.balance_radar.names import site_labels
from app.main import app


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from app import archetype_auto, manacost_corpus

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_API_KEY", "test-admin-secret-key-1234567890")
    archetype_translations.invalidate_translations_cache()
    with archetype_coverage._OBSERVED_CACHE_LOCK:
        archetype_coverage._FILE_PARSE_CACHE.clear()
    with archetype_coverage._PARSES_DB_LOCK:
        archetype_coverage._PARSES_DB_CACHE = None
    with manacost_corpus._CORPUS_LOCK:
        manacost_corpus._LOADED_CORPUS.clear()
    archetype_auto.default_card_resolver().reset()
    yield tmp_path
    archetype_translations.invalidate_translations_cache()
    archetype_auto.default_card_resolver().reset()


@pytest.fixture
def client(isolated_env: Path) -> TestClient:
    return TestClient(app)


ADMIN_HEADERS = {
    "Authorization": "Bearer test-admin-secret-key-1234567890",
    "X-Actor-Name": "Owner%20Admin",
}


def test_archetype_identity_and_auto_label_parity() -> None:
    assert archetype_identity("C'Thun DH") == archetype_identity("C’Thun Demon Hunter")
    assert archetype_identity("Blood Herald DK") == archetype_identity(
        "Herald Blood Death Knight"
    )
    assert archetype_class("Dragon Warrior") == "warrior"
    assert archetype_class("Egglock") == "warlock"
    assert archetype_class("End of Turnadin") == "paladin"
    assert archetype_class("Broxigar DH") == "demonhunter"

    auto = auto_archetype_label("XL Dragon Warrior")
    assert auto is not None
    assert auto.label == "Ренатал Воин на драконах"
    assert auto.unknown == ()

    auto_dh = auto_archetype_label("Demon DH")
    assert auto_dh is not None
    assert auto_dh.label == "Демонический Охотник на демонов"

    dups = find_duplicate_archetype_labels(
        [
            {"name_en": "C'Thun DH", "name_ru": "К'тун Охотник на демонов"},
            {"name_en": "C'Thun Demon Hunter", "name_ru": "К'тун Охотник на демонов"},
            {"name_en": "Dragon Warrior", "name_ru": "Контроль Воин"},
            {"name_en": "Taunt Warrior", "name_ru": "Контроль Воин"},
        ]
    )
    assert dups == [
        {
            "name_ru": "Контроль Воин",
            "names_en": ["Dragon Warrior", "Taunt Warrior"],
        }
    ]


def test_public_translate_single_batch_dictionary_and_etag(client: TestClient) -> None:
    # Seed via admin API
    created = client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"name_en": "Control Warrior", "name_ru": "Контроль Воин"},
    )
    assert created.status_code == 201
    row = created.json()["item"]
    assert row["name_en"] == "Control Warrior"
    assert row["name_ru"] == "Контроль Воин"
    assert row["updated_by"] == "Owner Admin (legacy-bootstrap)"
    assert row["class_key"] == "warrior"

    # Public single lookup (exact manual)
    res = client.get("/translate/archetype", params={"name": "control warrior"})
    assert res.status_code == 200
    body = res.json()
    assert body["success"] is True
    assert body["translated"] == "Контроль Воин"
    assert body["match"] == "exact"
    assert body["source"] == "manual"
    assert "ETag" in res.headers

    # Public dictionary & list strip admin-only updated_by
    pub_list = client.get("/translate/archetype")
    assert pub_list.status_code == 200
    assert "updated_by" not in pub_list.json()["items"][0]

    # Public lookup hitting built-in fallback
    fb = client.get("/translate/archetype", params={"name": "Dragon Warrior"})
    assert fb.status_code == 200
    assert fb.json()["translated"] == "Воин на драконах"
    assert fb.json()["source"] == "fallback"

    # Public lookup hitting partial match (longest contained key)
    partial = client.get("/translate/archetype", params={"name": "Mystery Control Warrior"})
    assert partial.status_code == 200
    assert partial.json()["translated"] == "Контроль Воин (Mystery)"
    assert partial.json()["match"] == "partial"
    assert partial.json()["borrowed_from"] == "Control Warrior"

    # Public batch translate with disambiguation (shorter "Taunt Warrior" keeps base label)
    client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"name_en": "Taunt Warrior", "name_ru": "Контроль Воин"},
    )
    batch = client.post(
        "/translate/archetype/batch",
        json={"names": ["Control Warrior", "Taunt Warrior"], "disambiguate": True},
    )
    assert batch.status_code == 200
    items = batch.json()["items"]
    assert len(items) == 2
    assert items[0]["translated"] == "Контроль Воин (Control Warrior)"
    assert items[1]["translated"] == "Контроль Воин"

    # Dictionary endpoint + ETag 304
    dict_res = client.get("/translate/archetype/dictionary")
    assert dict_res.status_code == 200
    etag = dict_res.headers["ETag"]
    assert dict_res.json()["count"] == 2
    assert "control warrior" in dict_res.json()["layered_map"]

    not_mod = client.get(
        "/translate/archetype/dictionary", headers={"If-None-Match": etag}
    )
    assert not_mod.status_code == 304


def test_admin_auth_crud_and_delete_undo(client: TestClient) -> None:
    # Unauthenticated writes are rejected
    assert (
        client.post(
            "/translate/archetype/items",
            json={"name_en": "Test Mage", "name_ru": "Тест Маг"},
        ).status_code
        == 401
    )
    assert client.get("/translate/archetype/coverage").status_code == 401

    # Validation errors
    bad = client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"name_en": "Только Кириллица", "name_ru": "Тест"},
    )
    assert bad.status_code == 422

    # Create, duplicate name_en -> 409, allow duplicate name_ru
    c1 = client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"nameEn": "C'Thun DH", "nameRu": "К'тун Охотник на демонов"},
    )
    assert c1.status_code == 201
    item_id = c1.json()["item"]["id"]

    dup_en = client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"nameEn": "c'thun dh", "nameRu": "Другой"},
    )
    assert dup_en.status_code == 409

    same_ru = client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"nameEn": "C'Thun Demon Hunter", "nameRu": "К'тун Охотник на демонов"},
    )
    assert same_ru.status_code == 201

    # Update
    upd = client.patch(
        f"/translate/archetype/items/{item_id}",
        headers=ADMIN_HEADERS,
        json={"nameRu": "К'Тун ДХ"},
    )
    assert upd.status_code == 200
    assert upd.json()["item"]["name_ru"] == "К'Тун ДХ"

    # Delete and undo deletion
    deleted = client.delete(
        f"/translate/archetype/items/{item_id}", headers=ADMIN_HEADERS
    )
    assert deleted.status_code == 200
    del_batch_id = deleted.json()["batch_id"]

    after_del = client.get("/translate/archetype", params={"search": "C'Thun DH"})
    assert after_del.json()["total"] == 0

    undone = client.post(
        f"/translate/archetype/undo/{del_batch_id}", headers=ADMIN_HEADERS
    )
    assert undone.status_code == 200
    assert undone.json()["restored"] == 1

    restored_list = client.get("/translate/archetype", params={"search": "C'Thun DH"})
    assert restored_list.json()["total"] == 1
    assert restored_list.json()["items"][0]["name_ru"] == "К'Тун ДХ"

    # Cannot undo twice
    assert (
        client.post(
            f"/translate/archetype/undo/{del_batch_id}", headers=ADMIN_HEADERS
        ).status_code
        == 409
    )


def test_bulk_replace_dry_run_apply_subset_regex_and_undo(client: TestClient) -> None:
    # Seed 4 rows via bulk-upsert
    upsert = client.post(
        "/translate/archetype/bulk-upsert",
        headers=ADMIN_HEADERS,
        json={
            "items": [
                {"name_en": "Blood DK", "name_ru": "Рыцарь Смерти Крови"},
                {"name_en": "Frost DK", "name_ru": "Рыцарь Смерти Льда"},
                {"name_en": "Unholy DK", "name_ru": "Рыцарь Смерти Нечестивости"},
                {"name_en": "Dragon Warrior", "name_ru": "Воин на драконах"},
            ]
        },
    )
    assert upsert.status_code == 200
    assert upsert.json()["created"] == 4
    rows = {r["name_en"]: r["id"] for r in upsert.json()["items"]}

    # Dry run bulk replace: Рыцарь Смерти -> Рыцарь смерти (case-sensitive)
    preview = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={
            "find": "Рыцарь Смерти",
            "replace": "Рыцарь смерти",
            "match_case": True,
            "dry_run": True,
        },
    )
    assert preview.status_code == 200
    assert preview.json()["matched"] == 3
    assert preview.json()["applied"] == 0
    assert preview.json()["batch_id"] is None

    # Apply to a subset of 2 IDs only
    subset_ids = [rows["Blood DK"], rows["Frost DK"]]
    applied = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={
            "find": "Рыцарь Смерти",
            "replace": "Рыцарь смерти",
            "match_case": True,
            "ids": subset_ids,
            "dry_run": False,
        },
    )
    assert applied.status_code == 200
    assert applied.json()["applied"] == 2
    batch_id = applied.json()["batch_id"]
    assert batch_id

    # Verify DB state
    listing = client.get("/translate/archetype", params={"class_key": "deathknight"})
    by_en = {r["name_en"]: r["name_ru"] for r in listing.json()["items"]}
    assert by_en["Blood DK"] == "Рыцарь смерти Крови"
    assert by_en["Frost DK"] == "Рыцарь смерти Льда"
    assert by_en["Unholy DK"] == "Рыцарь Смерти Нечестивости"

    # History contains the bulk_replace batch
    hist = client.get("/translate/archetype/history", headers=ADMIN_HEADERS)
    assert hist.status_code == 200
    assert hist.json()["items"][0]["batch_id"] == batch_id
    assert hist.json()["items"][0]["action"] == "bulk_replace"
    assert hist.json()["items"][0]["count"] == 2
    assert hist.json()["items"][0]["can_undo"] is True

    # Undo bulk replace
    undone = client.post(
        f"/translate/archetype/undo/{batch_id}", headers=ADMIN_HEADERS
    )
    assert undone.status_code == 200
    assert undone.json()["restored"] == 2

    listing_after = client.get("/translate/archetype", params={"class_key": "deathknight"})
    by_en_after = {r["name_en"]: r["name_ru"] for r in listing_after.json()["items"]}
    assert by_en_after["Blood DK"] == "Рыцарь Смерти Крови"
    assert by_en_after["Frost DK"] == "Рыцарь Смерти Льда"

    # Invalid regex returns 422 cleanly
    bad_re = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={"find": "[unclosed", "replace": "x", "use_regex": True, "dry_run": True},
    )
    assert bad_re.status_code == 422


def test_coverage_deck_code_migration_and_balance_radar(
    client: TestClient, isolated_env: Path
) -> None:
    datasets_dir = isolated_env / "datasets"
    datasets_dir.mkdir(parents=True, exist_ok=True)
    valid_code = "AAECAQcG69YHstgHq+AH3fEHj/cHw4sIDOPmBqWFB8eHB+iHB5XCB5vCB5zCB6ngB/vgB5L3B5v3B4f8BwAA"

    # Write minimal local HSGuru datasets
    (datasets_dir / "hsguru_meta_standard_legend.json").write_text(
        json.dumps(
            {
                "data": {
                    "tables": [
                        {
                            "headers": ["Archetype", "Winrate"],
                            "rows": [
                                ["Control Warrior", "55.1"],
                                ["Mystery Control Warrior", "51.0"],
                                ["Brand New Shaman", "49.5"],
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (datasets_dir / "hsguru_deck_catalog_standard_all.json").write_text(
        json.dumps(
            {
                "data": [
                    {
                        "archetype": "Brand New Shaman",
                        "deck_code": valid_code,
                        "win_rate": 52.3,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # Create a legacy HearthPulse SQLite and import it
    hp_sqlite = isolated_env / "legacy_users.sqlite"
    conn = sqlite3.connect(str(hp_sqlite))
    conn.executescript(
        """
        CREATE TABLE archetype_translations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            blizzcore_id INTEGER UNIQUE,
            name_en TEXT NOT NULL,
            name_en_key TEXT NOT NULL UNIQUE,
            name_ru TEXT NOT NULL,
            name_ru_key TEXT NOT NULL,
            source TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            synced_at TEXT,
            updated_by TEXT
        );
        CREATE TABLE archetype_deck_codes (
            name_en_key TEXT PRIMARY KEY,
            name_en TEXT NOT NULL,
            deck_code TEXT NOT NULL,
            format TEXT,
            rank_key TEXT,
            source TEXT,
            updated_at TEXT NOT NULL
        );
        INSERT INTO archetype_translations VALUES (
            1, 10, 'Control Warrior', 'control warrior', 'Контроль Воин', 'контроль воин',
            'manual', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z', NULL, 'owner'
        );
        INSERT INTO archetype_deck_codes VALUES (
            'control warrior', 'Control Warrior',
            'AAECAQcG69YHstgHq+AH3fEHj/cHw4sIDOPmBqWFB8eHB+iHB5XCB5vCB5zCB6ngB/vgB5L3B5v3B4f8BwAA',
            'standard', 'legend', 'hsguru', '2026-12-01T00:00:00Z'
        );
        """
    )
    conn.commit()
    conn.close()

    migrated = archetype_translations.import_from_hearthpulse_sqlite(hp_sqlite)
    assert migrated["imported"] == 1
    assert migrated["deck_codes_imported"] == 1

    # Balance Radar site_labels picks up live translations immediately
    assert site_labels().get("control warrior") == "Контроль Воин"

    # Coverage endpoint detects 1 exact, 1 partial, 1 missing with catalog deck code
    cov = client.get("/translate/archetype/coverage", headers=ADMIN_HEADERS)
    assert cov.status_code == 200
    cov_data = cov.json()
    assert cov_data["totalObserved"] == 3
    assert cov_data["exact"] == 1
    assert cov_data["missing"] == 1
    assert len(cov_data["partial"]) == 1
    assert cov_data["partial"][0]["nameEn"] == "Mystery Control Warrior"
    assert cov_data["partial"][0]["borrowedFrom"] == "Control Warrior"
    assert cov_data["items"][0]["nameEn"] == "Brand New Shaman"
    assert cov_data["items"][0]["deckCode"] == valid_code

    # Deck code endpoint returns catalog deck instantly without upstream fetch
    dc = client.get(
        "/translate/archetype/deck-code",
        headers=ADMIN_HEADERS,
        params={"name": "Brand New Shaman", "allow_upstream": "false"},
    )
    assert dc.status_code == 200
    assert dc.json()["deckCode"] == valid_code

    # Deck code upstream fallback (mocked at external boundary)
    mock_rows = [{"deck_code": valid_code}]
    with patch(
        "app.hsguru_decks.exact_hsguru_decks", new=AsyncMock(return_value=mock_rows)
    ):
        dc_up = client.get(
            "/translate/archetype/deck-code",
            headers=ADMIN_HEADERS,
            params={"name": "Unknown Archetype Mage"},
        )
        assert dc_up.status_code == 200
        assert dc_up.json()["deckCode"] == valid_code
        assert dc_up.json()["source"] == "hsguru"


def test_review_regressions_etag_redos_validation_limits_and_shifting_keys(
    client: TestClient, isolated_env: Path
) -> None:
    from app.api_token_limits import _protected_surface

    # 1. Protected surface includes admin /translate/archetype endpoints
    assert _protected_surface("/translate/archetype/items") is True
    assert _protected_surface("/translate/archetype/bulk-replace") is True

    # 2. Empty qualifier parity (no empty "()" suffix)
    res_qual = client.get("/translate/archetype", params={"name": "- Dragon Warrior -"})
    assert res_qual.status_code == 200
    assert res_qual.json()["translated"] == "Воин на драконах"
    assert "()" not in res_qual.json()["translated"]

    # 3. Seed rows + verify representation-scoped ETag isolation across queries
    seed = client.post(
        "/translate/archetype/bulk-upsert",
        headers=ADMIN_HEADERS,
        json={
            "items": [
                {"name_en": "Alpha Mage", "name_ru": "Альфа Маг"},
                {"name_en": "Beta Mage", "name_ru": "Бета Маг"},
            ]
        },
    )
    assert seed.status_code == 200

    r_lim1 = client.get("/translate/archetype", params={"limit": 1})
    assert r_lim1.status_code == 200
    assert len(r_lim1.json()["items"]) == 1
    etag_lim1 = r_lim1.headers["ETag"]

    # Same ETag on a different query representation MUST NOT return 304
    r_lim100 = client.get(
        "/translate/archetype",
        params={"limit": 100, "include_map": "true"},
        headers={"If-None-Match": etag_lim1},
    )
    assert r_lim100.status_code == 200
    assert len(r_lim100.json()["items"]) == 2
    assert "layered_map" in r_lim100.json()
    assert r_lim100.headers["ETag"] != etag_lim1
    assert "updated_by" not in r_lim100.json()["items"][0]

    # Exact same query representation returns 304
    r_304 = client.get(
        "/translate/archetype",
        params={"limit": 1},
        headers={"If-None-Match": etag_lim1},
    )
    assert r_304.status_code == 304

    # Dictionary endpoint also strips updated_by
    dict_res = client.get("/translate/archetype/dictionary")
    assert dict_res.status_code == 200
    assert all("updated_by" not in item for item in dict_res.json()["items"])

    # 4. ReDoS nested quantifier and unknown replacement group return 422 cleanly
    redos = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={"find": "(a+)+!", "replace": "x", "use_regex": True, "dry_run": True},
    )
    assert redos.status_code == 422

    bad_group = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={
            "find": "Маг",
            "replace": r"\g<missing>",
            "use_regex": True,
            "dry_run": True,
        },
    )
    assert bad_group.status_code == 422

    # 5. Per-string length limits enforced on public batch and single lookup
    too_long = "A" * 200
    assert (
        client.post("/translate/archetype/batch", json={"names": [too_long]}).status_code
        == 422
    )
    assert (
        client.get("/translate/archetype", params={"name": too_long}).status_code == 422
    )
    assert (
        client.get("/translate/archetype", params={"names": too_long}).status_code == 422
    )

    # 6. Shifting name_en replace (A -> B and B -> C in one atomic batch + undo)
    shift_seed = client.post(
        "/translate/archetype/bulk-upsert",
        headers=ADMIN_HEADERS,
        json={
            "items": [
                {"name_en": "Tier 1 Mage", "name_ru": "Тир 1 Маг"},
                {"name_en": "Tier 2 Mage", "name_ru": "Тир 2 Маг"},
            ]
        },
    )
    assert shift_seed.status_code == 200

    shift = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={
            "find": r"Tier (\d) Mage",
            "replace": r"Tier \g<1>0 Mage",
            "field": "name_en",
            "use_regex": True,
            "dry_run": False,
        },
    )
    assert shift.status_code == 200
    assert shift.json()["applied"] == 2
    shift_batch = shift.json()["batch_id"]

    # Specifically test colliding rename chain: Stage 1 -> Stage 2 and Stage 2 -> Stage 3
    chain_seed = client.post(
        "/translate/archetype/bulk-upsert",
        headers=ADMIN_HEADERS,
        json={
            "items": [
                {"name_en": "Deck X", "name_ru": "Колода 1"},
                {"name_en": "Deck XX", "name_ru": "Колода 2"},
            ]
        },
    )
    assert chain_seed.status_code == 200
    chain_replace = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={
            "find": r"(Deck X+)",
            "replace": r"\1X",
            "field": "name_en",
            "use_regex": True,
            "dry_run": False,
        },
    )
    assert chain_replace.status_code == 200
    assert chain_replace.json()["applied"] == 2
    chain_batch = chain_replace.json()["batch_id"]
    after_chain = {
        r["name_en"]: r["name_ru"]
        for r in client.get("/translate/archetype", params={"search": "Deck X"}).json()[
            "items"
        ]
    }
    assert after_chain == {"Deck XX": "Колода 1", "Deck XXX": "Колода 2"}

    # Undo colliding rename chain atomically restores original keys
    undo_chain = client.post(
        f"/translate/archetype/undo/{chain_batch}", headers=ADMIN_HEADERS
    )
    assert undo_chain.status_code == 200
    assert undo_chain.json()["restored"] == 2
    restored_chain = {
        r["name_en"]: r["name_ru"]
        for r in client.get("/translate/archetype", params={"search": "Deck X"}).json()[
            "items"
        ]
    }
    assert restored_chain == {"Deck X": "Колода 1", "Deck XX": "Колода 2"}
    assert shift_batch

    # 7. Real EXTRA_DATASETS shapes (hsguru_brawl, hsguru_fun_decks, hsguru_streamer_decks_legend_1000)
    datasets_dir = isolated_env / "datasets"
    datasets_dir.mkdir(parents=True, exist_ok=True)
    valid_code = "AAECAQcG69YHstgHq+AH3fEHj/cHw4sIDOPmBqWFB8eHB+iHB5XCB5vCB5zCB6ngB/vgB5L3B5v3B4f8BwAA"
    (datasets_dir / "hsguru_brawl.json").write_text(
        json.dumps(
            {
                "data": {
                    "structured": {
                        "meta": [
                            {
                                "key": "all",
                                "rows": [
                                    {
                                        "archetype": "Brawl Hero Warrior",
                                        "deck_code": valid_code,
                                    }
                                ],
                            }
                        ],
                        "decks": [
                            {
                                "rank": "all",
                                "rows": [
                                    {
                                        "archetype": "Brawl Deck Hunter",
                                        "deck_code": valid_code,
                                    }
                                ],
                            }
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (datasets_dir / "hsguru_fun_decks.json").write_text(
        json.dumps(
            {
                "data": {
                    "structured": {
                        "rows": [
                            {
                                "title": "Fun Meme Priest",
                                "deck_code": valid_code,
                            }
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (datasets_dir / "hsguru_streamer_decks_legend_1000.json").write_text(
        json.dumps(
            {
                "data": {
                    "structured": {
                        "rows": [
                            {
                                "Deck": f"### Streamer Miracle Rogue {valid_code}",
                                "deck_code": valid_code,
                            }
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    cov_extra = client.get(
        "/translate/archetype/coverage",
        headers=ADMIN_HEADERS,
        params={"include_extra": "true"},
    )
    assert cov_extra.status_code == 200
    observed_names = {item["nameEn"] for item in cov_extra.json()["items"]}
    assert "Brawl Hero Warrior" in observed_names
    assert "Brawl Deck Hunter" in observed_names
    assert "Fun Meme Priest" in observed_names
    assert "Streamer Miracle Rogue" in observed_names

    # 8. History exact count even for large batches (>50 rows)
    large_items = [
        {"name_en": f"Batch Deck {i} Mage", "name_ru": f"Пакетная колода {i} Маг"}
        for i in range(60)
    ]
    large_res = client.post(
        "/translate/archetype/bulk-upsert",
        headers=ADMIN_HEADERS,
        json={"items": large_items},
    )
    assert large_res.status_code == 200
    large_batch = large_res.json()["batch_id"]
    hist = client.get("/translate/archetype/history", headers=ADMIN_HEADERS, params={"limit": 5})
    assert hist.status_code == 200
    top = hist.json()["items"][0]
    assert top["batch_id"] == large_batch
    assert top["count"] == 60
    assert len(top["samples"]) == 8
    assert top["actor"] == "Owner Admin (legacy-bootstrap)"


def test_conflicted_undo_partial_chain_redos_bypasses_and_plain_streamer_deck(
    client: TestClient, isolated_env: Path
) -> None:
    # 1. Regex AST bypasses (ATOMIC_GROUP and BRANCH inside repeat) return 422
    for bad_pattern in ("(?>(a+)+!)", "(?>a{1,10000})", "(a|a)+!", "(a|aa)+!"):
        resp = client.post(
            "/translate/archetype/bulk-replace",
            headers=ADMIN_HEADERS,
            json={
                "find": bad_pattern,
                "replace": "x",
                "use_regex": True,
                "dry_run": True,
            },
        )
        assert resp.status_code == 422, f"Expected 422 for {bad_pattern}, got {resp.status_code}"

    # 2. Single-row conflicted undo must NEVER leave __undo__ sentinel in name_en_key
    c_a = client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"name_en": "Undo A Mage", "name_ru": "Отмена А Маг"},
    )
    assert c_a.status_code == 201
    row_a_id = c_a.json()["item"]["id"]

    renamed = client.patch(
        f"/translate/archetype/items/{row_a_id}",
        headers=ADMIN_HEADERS,
        json={"name_en": "Undo B Mage"},
    )
    assert renamed.status_code == 200
    rename_batch = renamed.json()["batch_id"]

    # Someone else now creates a new "Undo A Mage"
    recreated = client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"name_en": "Undo A Mage", "name_ru": "Новый А Маг"},
    )
    assert recreated.status_code == 201

    undo_single = client.post(
        f"/translate/archetype/undo/{rename_batch}", headers=ADMIN_HEADERS
    )
    assert undo_single.status_code == 200
    assert undo_single.json()["restored"] == 0
    assert undo_single.json()["skipped"] == 1

    # Row must keep its clean key "undo b mage" and exact lookup must still work
    all_rows = client.get("/translate/archetype/dictionary").json()["items"]
    assert all(not r["name_en_key"].startswith("__undo__") for r in all_rows)
    lookup_b = client.get("/translate/archetype", params={"name": "Undo B Mage"}).json()
    assert lookup_b["match"] == "exact"
    assert lookup_b["translated"] == "Отмена А Маг"

    # 3. Shifting-chain conflicted undo cascades cleanly without leaving sentinels
    chain_seed = client.post(
        "/translate/archetype/bulk-upsert",
        headers=ADMIN_HEADERS,
        json={
            "items": [
                {"name_en": "Chain X", "name_ru": "Цепь 1"},
                {"name_en": "Chain XX", "name_ru": "Цепь 2"},
            ]
        },
    )
    assert chain_seed.status_code == 200
    chain_shift = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={
            "find": r"(Chain X+)",
            "replace": r"\1X",
            "field": "name_en",
            "use_regex": True,
            "dry_run": False,
        },
    )
    assert chain_shift.status_code == 200
    assert chain_shift.json()["applied"] == 2
    chain_batch = chain_shift.json()["batch_id"]

    # Re-occupy "Chain X" so restoring Chain XX -> Chain X conflicts, cascading to Chain XXX -> Chain XX
    assert (
        client.post(
            "/translate/archetype/items",
            headers=ADMIN_HEADERS,
            json={"name_en": "Chain X", "name_ru": "Новая Цепь"},
        ).status_code
        == 201
    )
    undo_chain = client.post(
        f"/translate/archetype/undo/{chain_batch}", headers=ADMIN_HEADERS
    )
    assert undo_chain.status_code == 200
    assert undo_chain.json()["restored"] == 0
    assert undo_chain.json()["skipped"] == 2
    all_after = client.get("/translate/archetype/dictionary").json()["items"]
    assert all(not r["name_en_key"].startswith("__undo__") for r in all_after)
    assert (
        client.get("/translate/archetype", params={"name": "Chain XX"}).json()["translated"]
        == "Цепь 1"
    )
    assert (
        client.get("/translate/archetype", params={"name": "Chain XXX"}).json()["translated"]
        == "Цепь 2"
    )

    # 4. Partial shifting chain in bulk_replace cascades conflicts identically in dry_run and apply
    part_seed = client.post(
        "/translate/archetype/bulk-upsert",
        headers=ADMIN_HEADERS,
        json={
            "items": [
                {"name_en": "Shift Z", "name_ru": "Сдвиг 1"},
                {"name_en": "Shift ZZ", "name_ru": "Сдвиг 2"},
                {"name_en": "Shift ZZZ", "name_ru": "Сдвиг 3"},
            ]
        },
    )
    assert part_seed.status_code == 200
    by_name = {r["name_en"]: r["id"] for r in part_seed.json()["items"]}
    subset = [by_name["Shift Z"], by_name["Shift ZZ"]]

    dry = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={
            "find": r"(Shift Z+)",
            "replace": r"\1Z",
            "field": "name_en",
            "use_regex": True,
            "ids": subset,
            "dry_run": True,
        },
    )
    assert dry.status_code == 200
    assert dry.json()["matched"] == 0
    assert len(dry.json()["conflicts"]) == 2

    applied = client.post(
        "/translate/archetype/bulk-replace",
        headers=ADMIN_HEADERS,
        json={
            "find": r"(Shift Z+)",
            "replace": r"\1Z",
            "field": "name_en",
            "use_regex": True,
            "ids": subset,
            "dry_run": False,
        },
    )
    assert applied.status_code == 200
    assert applied.json()["applied"] == 0
    assert len(applied.json()["conflicts"]) == 2

    # 5. Plain-title, multi-line, and base64-padded (==) Deck rows in streamer dataset
    datasets_dir = isolated_env / "datasets"
    datasets_dir.mkdir(parents=True, exist_ok=True)
    valid_code = "AAECAQcG69YHstgHq+AH3fEHj/cHw4sIDOPmBqWFB8eHB+iHB5XCB5vCB5zCB6ngB/vgB5L3B5v3B4f8BwAA"
    padded_code = "AAECAQcG69YHstgHq+AH3fEHj/cHw4sIDOPmBqWFB8eHB+iHB5XCB5vCB5zCB6ngB/vgB5L3B5v3B4f8Bw=="
    (datasets_dir / "hsguru_streamer_decks_legend_1000.json").write_text(
        json.dumps(
            {
                "data": {
                    "structured": {
                        "rows": [
                            {"Deck": "Plain Streamer Paladin", "deck_code": valid_code},
                            {
                                "Deck": f"### Multiline Streamer Shaman\n# Class: Shaman\n{valid_code}",
                                "deck_code": valid_code,
                            },
                            {"Deck": f"Padded Streamer Hunter {padded_code}", "deck_code": padded_code},
                            {"Deck": padded_code, "deck_code": padded_code},
                            {"Deck": valid_code, "deck_code": valid_code},
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    cov = client.get(
        "/translate/archetype/coverage",
        headers=ADMIN_HEADERS,
        params={"include_extra": "true"},
    )
    assert cov.status_code == 200
    observed = {item["nameEn"] for item in cov.json()["items"]}
    assert "Plain Streamer Paladin" in observed
    assert "Multiline Streamer Shaman" in observed
    assert "Padded Streamer Hunter" in observed
    assert "==" not in observed
    assert valid_code not in observed
    assert padded_code not in observed

    # 6. Mixed create+update bulk_upsert undo executes DELETEs before UPDATEs
    beta_create = client.post(
        "/translate/archetype/items",
        headers=ADMIN_HEADERS,
        json={"name_en": "Mixed Beta Mage", "name_ru": "Бета 0"},
    )
    assert beta_create.status_code == 201
    beta_id = beta_create.json()["item"]["id"]

    mixed = client.post(
        "/translate/archetype/bulk-upsert",
        headers=ADMIN_HEADERS,
        json={
            "items": [
                {"name_en": "Mixed Alpha Mage", "name_ru": "Альфа 1"},
                {"name_en": "Mixed Beta Mage", "name_ru": "Бета 1"},
            ]
        },
    )
    assert mixed.status_code == 200
    mixed_batch = mixed.json()["batch_id"]
    alpha_id = next(
        r["id"] for r in mixed.json()["items"] if r["name_en"] == "Mixed Alpha Mage"
    )

    # Reassign keys so restoring beta_id needs the key currently held by alpha_id (which undo deletes)
    assert (
        client.patch(
            f"/translate/archetype/items/{beta_id}",
            headers=ADMIN_HEADERS,
            json={"name_en": "Mixed Gamma Mage"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/translate/archetype/items/{alpha_id}",
            headers=ADMIN_HEADERS,
            json={"name_en": "Mixed Beta Mage"},
        ).status_code
        == 200
    )

    undo_mixed = client.post(
        f"/translate/archetype/undo/{mixed_batch}", headers=ADMIN_HEADERS
    )
    assert undo_mixed.status_code == 200
    assert undo_mixed.json()["deleted"] == 1
    assert undo_mixed.json()["restored"] == 1
    assert (
        client.get("/translate/archetype", params={"name": "Mixed Beta Mage"}).json()[
            "translated"
        ]
        == "Бета 0"
    )


def test_smart_auto_translate_learned_stems_plurals_and_card_resolver() -> None:
    from app.archetype_auto import (
        HearthstoneCardResolver,
        auto_translate_smart,
        learn_terms_from_rows,
    )

    # 1. Plural singularization & expanded Hearthstone terms/runes
    for en, expected in (
        ("Giants Mage", "Маг на великанах"),
        ("Golem Warrior", "Воин на големах"),
        ("Hooktusk Rogue", "Кривоклык Разбойник"),
        ("XL UU Rivendare DK", "Ренатал Ривендер Рыцарь смерти (UU)"),
        ("Dragons Priest", "Жрец на драконах"),
        ("Menagerie Hunter", "Зверинец Охотник"),
    ):
        res = auto_translate_smart(en)
        assert res is not None
        assert res.label == expected, f"{en} -> {res.label} != {expected}"
        assert res.complete is True

    # 2. Dynamic stem learning from verified dictionary rows (manual > blizzcore)
    learned = learn_terms_from_rows(
        [
            {"name_en": "Zephyr Warrior", "name_ru": "Зефир Воин", "source": "manual"},
            {"name_en": "Zephyr Mage", "name_ru": "Зефир Маг", "source": "manual"},
            {"name_en": "Siltfin Shaman", "name_ru": "Шаман на плавниках", "source": "manual"},
            {"name_en": "Bad Latin Rogue", "name_ru": "Bad Разбойник", "source": "manual"},
        ]
    )
    assert learned["zephyr"] == {"p": "Зефир"}
    assert learned["siltfin"] == {"s": "на плавниках"}
    assert "bad latin" not in learned

    smart_learned = auto_translate_smart("XL Zephyr Rogue", learned_terms=learned)
    assert smart_learned is not None
    assert smart_learned.label == "Ренатал Зефир Разбойник"
    assert smart_learned.complete is True
    assert "dictionary" in smart_learned.sources

    # 3. Deck-aware & global HearthstoneJSON card resolver
    resolver = HearthstoneCardResolver()
    resolver._loaded = True
    resolver._by_dbf = {
        99001: ("Fyrakk the Blazing", "Фиракк Пылающий", "LEGENDARY"),
        99002: ("Captain Zarg", "Капитан Зарг", "LEGENDARY"),
    }
    resolver._exact_en = {"captain zarg": "Капитан Зарг"}
    resolver._legendary_token = {"zarg": "Зарг"}

    from_deck = auto_translate_smart(
        "Zarg Druid",
        deck_dbf_ids=(99002,),
        card_resolver=resolver,
    )
    assert from_deck is not None
    assert from_deck.label == "Зарг Друид"
    assert from_deck.complete is True
    assert "deck_card" in from_deck.sources


def test_expanded_deck_code_period_catalog_identity_and_approximate_fallback(
    client: TestClient, isolated_env: Path
) -> None:
    ds_dir = isolated_env / "datasets"
    ds_dir.mkdir(parents=True, exist_ok=True)
    valid_code = "AAECAaoICMODB9C/B4LUB5vUB9DbB4jdB6f3B/OJCAvt5gbgnQexsAePvgfJwAfI5QfX6Qfm/Qe3/gfA/wf7iQgAAA=="
    period_catalog = ds_dir / "hsguru_deck_catalog_wild_all_black_empire_ban.json"
    period_catalog.write_text(
        json.dumps(
            {
                "data": [
                    {
                        "archetype": "Rafaam Warlock",
                        "deck_code": valid_code,
                        "win_rate": 54.2,
                    },
                    {
                        "archetype": "C'Thun Demon Hunter",
                        "deck_code": valid_code,
                        "win_rate": 51.0,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    # Exact identity fold: "C'Thun DH" matches "C'Thun Demon Hunter" in period catalog
    r_ident = client.get(
        "/translate/archetype/deck-code",
        headers=ADMIN_HEADERS,
        params={"name": "C'Thun DH", "allow_upstream": "false"},
    )
    assert r_ident.status_code == 200
    body_ident = r_ident.json()
    assert body_ident["deckCode"] == valid_code
    assert body_ident["approximate"] is False
    assert body_ident["source"] == "catalog_archive"

    # Relaxed qualifier fallback: "STD XL Rafaam Warlock" matches "Rafaam Warlock" with approximate=True
    r_approx = client.get(
        "/translate/archetype/deck-code",
        headers=ADMIN_HEADERS,
        params={"name": "STD XL Rafaam Warlock", "allow_upstream": "false"},
    )
    assert r_approx.status_code == 200
    body_approx = r_approx.json()
    assert body_approx["deckCode"] == valid_code
    assert body_approx["approximate"] is True
    assert body_approx["matchedArchetype"] == "Rafaam Warlock"
    # Approximate fallback must NOT pollute the exact cache table
    assert archetype_translations.get_cached_deck_code("STD XL Rafaam Warlock") is None


def test_manacost_corpus_suggestions_and_endpoint(
    client: TestClient, isolated_env: Path
) -> None:
    from app import manacost_corpus

    # Create a miniature Manacost / VS corpus DB in isolated_env
    corpus_db = isolated_env / manacost_corpus.CORPUS_FILENAME
    sample_code = "AAECAaoICMODB9C/B4LUB5vUB9DbB4jdB6f3B/OJCAvt5gbgnQexsAePvgfJwAfI5QfX6Qfm/Qe3/gfA/wf7iQgAAA=="
    from app.archetype_auto import decode_deck_dbf_ids

    dbfs = decode_deck_dbf_ids(sample_code)
    assert len(dbfs) >= 10

    conn = sqlite3.connect(str(corpus_db))
    conn.executescript(
        """
        CREATE TABLE corpus_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE corpus_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label_ru TEXT NOT NULL,
            label_key TEXT NOT NULL,
            class_key TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            post_id INTEGER,
            post_title TEXT NOT NULL,
            post_url TEXT NOT NULL,
            post_date TEXT NOT NULL,
            is_vs INTEGER NOT NULL DEFAULT 0,
            vs_number INTEGER,
            deck_code TEXT,
            card_dbf_ids TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.executemany(
        "INSERT INTO corpus_meta(key, value) VALUES (?, ?)",
        [
            ("built_at", "2026-12-06T00:00:00Z"),
            ("vs_reports_count", "363"),
            ("articles_count", "2000"),
            ("decks_count", "5000"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO corpus_entries (
            label_ru, label_key, class_key, source_kind, post_id,
            post_title, post_url, post_date, is_vs, vs_number, deck_code, card_dbf_ids
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "К'Тун Зи Шаман",
                "к'тун зи шаман",
                "shaman",
                "vs_tab",
                324825,
                "Мета-отчет Vicious Syndicate #363",
                "https://hs-manacost.ru/vicious-syndicate-meta-otchet-363/",
                "2026-11-29",
                1,
                363,
                sample_code,
                ",".join(str(d) for d in dbfs),
            ),
            (
                "Рафаам Чернокнижник",
                "рафаам чернокнижник",
                "warlock",
                "vs_mention",
                324825,
                "Мета-отчет Vicious Syndicate #363",
                "https://hs-manacost.ru/vicious-syndicate-meta-otchet-363/",
                "2026-11-29",
                1,
                363,
                None,
                "",
            ),
        ],
    )
    conn.commit()
    conn.close()

    # Auth required
    unauth = client.get("/translate/archetype/suggestions", params={"name": "Rafaam Warlock"})
    assert unauth.status_code == 401

    # Text/VS stem match
    res_vs = client.get(
        "/translate/archetype/suggestions",
        headers=ADMIN_HEADERS,
        params={"name": "Rafaam Warlock"},
    )
    assert res_vs.status_code == 200
    body_vs = res_vs.json()
    assert body_vs["success"] is True
    assert body_vs["auto"]["label"] == "Рафаам Чернокнижник"
    assert body_vs["corpusStats"]["vsReports"] == 363
    assert len(body_vs["manacost"]) >= 1
    assert body_vs["manacost"][0]["labelRu"] == "Рафаам Чернокнижник"
    assert body_vs["manacost"][0]["latestVsNumber"] == 363
    assert body_vs["manacost"][0]["examples"][0]["url"].startswith("https://hs-manacost.ru/")

    # Deck card-overlap match even for opaque English name ("Mystery Shaman")
    res_deck = client.get(
        "/translate/archetype/suggestions",
        headers=ADMIN_HEADERS,
        params={"name": "Mystery Shaman", "deck_code": sample_code},
    )
    assert res_deck.status_code == 200
    body_deck = res_deck.json()
    assert len(body_deck["manacost"]) >= 1
    assert body_deck["manacost"][0]["labelRu"] == "К'Тун Зи Шаман"
    assert body_deck["manacost"][0]["cardOverlap"] == 1.0
    assert body_deck["manacost"][0]["matchType"] == "deck_overlap"


def test_review_hardening_regressions(isolated_env: Path) -> None:
    import importlib.util

    from app import archetype_auto, manacost_corpus
    from app.archetype_labels import _singular_candidate

    # 1. HearthstoneCardResolver must NOT permanently poison itself when files are absent initially,
    #    and must pick up new/updated HearthstoneJSON files atomically.
    resolver = archetype_auto.HearthstoneCardResolver()
    assert resolver.resolve_phrase("faelin") is None
    (isolated_env / "hearthstonejson.cards.enUS.json").write_text(
        json.dumps(
            {
                "fetched_at": 1796515000.0,
                "cards": [
                    {
                        "dbfId": 74932,
                        "name": "Ambassador Faelin",
                        "collectible": True,
                        "rarity": "LEGENDARY",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (isolated_env / "hearthstonejson.cards.ruRU.json").write_text(
        json.dumps(
            {
                "fetched_at": 1796515000.0,
                "cards": [
                    {
                        "dbfId": 74932,
                        "name": "Посол Фейлин",
                        "collectible": True,
                        "rarity": "LEGENDARY",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    hit = resolver.resolve_phrase("faelin")
    assert hit is not None
    assert hit[0] == {"p": "Фейлин"}
    assert hit[1] == "hsjson_legendary"

    # 2. Corpus URL sanitization (drops javascript:/http:/untrusted hosts),
    #    safe SQLite URI with '#' in path, and Dice overlap capped <= 1.0 despite duplicate dbfs.
    hash_dir = isolated_env / "dir#with?hash"
    hash_dir.mkdir(parents=True)
    corpus_db = hash_dir / manacost_corpus.CORPUS_FILENAME
    dbfs = [101, 102, 103, 104, 105, 106, 107, 108, 109, 110]
    conn = sqlite3.connect(str(corpus_db))
    conn.executescript(
        """
        CREATE TABLE corpus_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE corpus_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label_ru TEXT NOT NULL,
            label_key TEXT NOT NULL,
            class_key TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            post_id INTEGER,
            post_title TEXT NOT NULL,
            post_url TEXT NOT NULL,
            post_date TEXT NOT NULL,
            is_vs INTEGER NOT NULL DEFAULT 0,
            vs_number INTEGER,
            deck_code TEXT,
            card_dbf_ids TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.executemany(
        "INSERT INTO corpus_meta(key, value) VALUES (?, ?)",
        [("vs_reports_count", "bad_int"), ("articles_count", "5"), ("decks_count", "2")],
    )
    conn.executemany(
        """
        INSERT INTO corpus_entries (
            label_ru, label_key, class_key, source_kind, post_id,
            post_title, post_url, post_date, is_vs, vs_number, deck_code, card_dbf_ids
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "Злой Воин",
                "злой воин",
                "warrior",
                "vs_tab",
                1,
                "XSS Test",
                "javascript:alert(1)",
                "2026-12-01",
                1,
                364,
                None,
                ",".join(str(x) for x in [*dbfs, *dbfs]),
            ),
            (
                "Злой Воин",
                "злой воин",
                "warrior",
                "vs_tab",
                2,
                "Evil Host",
                "https://evil.example/phish",
                "2026-12-01",
                1,
                364,
                None,
                "",
            ),
            (
                "Злой Воин",
                "злой воин",
                "warrior",
                "vs_tab",
                3,
                "Legit VS",
                "https://hs-manacost.ru/vicious-syndicate-364/",
                "2026-12-01",
                1,
                364,
                None,
                "",
            ),
        ],
    )
    conn.commit()
    conn.close()

    suggestions = manacost_corpus.suggest_manacost_translations(
        "Mystery Warrior",
        deck_dbf_ids=[*dbfs, *dbfs],
        corpus_path=corpus_db,
    )
    assert len(suggestions) == 1
    assert suggestions[0]["cardOverlap"] == 1.0
    assert [ex["url"] for ex in suggestions[0]["examples"]] == [
        "https://hs-manacost.ru/vicious-syndicate-364/"
    ]
    assert manacost_corpus.get_corpus_stats(corpus_db)["vsReports"] == 0

    # 3. Plural singularization ("corpses" -> "corpse") and Tier-3 relaxed guard
    #    (must not strip modifier-only name down to bare class name).
    assert _singular_candidate("corpses") == "corpse"
    assert _singular_candidate("rushes") == "rush"
    sample_code = "AAECAaoICMODB9C/B4LUB5vUB9DbB4jdB6f3B/OJCAvt5gbgnQexsAePvgfJwAfI5QfX6Qfm/Qe3/gfA/wf7iQgAAA=="
    by_key = {"dk": (sample_code, "catalog", "DK")}
    code, _src, _matched, _approx = archetype_coverage._match_local_deck(
        "BBU DK", by_key, {}, allow_approximate=True
    )
    assert code is None

    # 4. Sync script parser hardening (apostrophes in [su_tab], Russian normalization, varint bounds).
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "sync-manacost-corpus.py"
    spec = importlib.util.spec_from_file_location("sync_manacost_corpus", script_path)
    assert spec and spec.loader
    sync_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync_mod)

    assert sync_mod.normalize_archetype_ru("Метеор Шаман") == ("Метеор Шаман", "shaman")
    assert sync_mod.normalize_archetype_ru("Чернокнижник на демонах и вепрях") == (
        "Чернокнижник на демонах и вепрях",
        "warlock",
    )
    assert sync_mod.normalize_archetype_ru("Лок'Холар Друид") == (
        "Лок'Холар Друид",
        "druid",
    )
    assert sync_mod.normalize_archetype_ru("Большого Шамана") is None
    tab_match = sync_mod._SU_TAB_RE.search('[su_tab title="К\'Тун Воин"]body[/su_tab]')
    assert tab_match is not None
    assert (tab_match.group(1) or tab_match.group(2)) == "К'Тун Воин"
    # Overflow varint payload must safely return empty tuple
    assert sync_mod.decode_deck_dbfs_pure("A" + "g" * 40) == ()


def test_single_flight_snapshot_rebuild_and_middleware_principal_reuse(
    client: TestClient,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time

    from app.api_tokens import ApiTokenStore
    from app.redis_cache import TieredCache
    from tests.test_redis_cache import FakeBackend

    # 1. Single-flight rebuild: concurrent cold readers rebuild the snapshot once.
    archetype_translations.create_translation(
        name_en="Dragon Warrior", name_ru="Воин на драконах"
    )
    archetype_translations.invalidate_translations_cache()

    orig_learn = archetype_translations.learn_terms_from_rows
    calls = 0
    calls_lock = threading.Lock()
    barrier = threading.Barrier(4)

    def slow_learn(rows):
        nonlocal calls
        with calls_lock:
            calls += 1
        time.sleep(0.03)
        return orig_learn(rows)

    monkeypatch.setattr(archetype_translations, "learn_terms_from_rows", slow_learn)

    snapshots = []

    def worker():
        barrier.wait(timeout=5)
        snapshots.append(archetype_translations.get_dictionary_snapshot())

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert calls == 1
    assert len(snapshots) == 4
    assert all(s is snapshots[0] for s in snapshots)

    # 2. Middleware-verified principal is reused by /translate/archetype admin routes
    #    (one token DB lookup per request), still enforces admin scope & instant revocation.
    store = ApiTokenStore(database_path=isolated_env / "tokens.sqlite3")
    admin_tok = store.issue(
        name="Archetype proxy",
        scopes=["admin"],
        expires_in_days=30,
        created_by="test",
    )
    read_tok = store.issue(
        name="Read only",
        scopes=["database:read"],
        expires_in_days=30,
        created_by="test",
    )
    monkeypatch.setattr("app.api_tokens._default_store", store)
    monkeypatch.setattr(
        "app.api_token_limits.get_tiered_cache",
        lambda: TieredCache(FakeBackend(), max_local_entries=0),
    )

    auth_calls = 0
    orig_auth = store.authenticate

    def counting_auth(token: str, *, required_scope: str | None = None):
        nonlocal auth_calls
        auth_calls += 1
        return orig_auth(token, required_scope=required_scope)

    monkeypatch.setattr(store, "authenticate", counting_auth)

    ok = client.post(
        "/translate/archetype/items",
        headers={"Authorization": f"Bearer {admin_tok.token}"},
        json={"name_en": "Tauntlock", "name_ru": "Таунт Лок"},
    )
    assert ok.status_code == 201
    assert auth_calls == 1

    denied = client.post(
        "/translate/archetype/items",
        headers={"Authorization": f"Bearer {read_tok.token}"},
        json={"name_en": "Boar Priest", "name_ru": "Жрец на вепрях"},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "INSUFFICIENT_SCOPE"
    assert auth_calls == 2

    assert store.revoke(admin_tok.id, revoked_by="test") is True
    revoked = client.post(
        "/translate/archetype/items",
        headers={"Authorization": f"Bearer {admin_tok.token}"},
        json={"name_en": "Boar Priest", "name_ru": "Жрец на вепрях"},
    )
    assert revoked.status_code == 401
    assert revoked.json()["detail"]["code"] == "TOKEN_REVOKED"

    # Conflicting Authorization + X-API-Key must fail closed (400), and subsequent
    # unauthenticated request must never inherit a previous request's principal.
    ambiguous = client.post(
        "/translate/archetype/items",
        headers={
            "Authorization": f"Bearer {admin_tok.token}",
            "X-API-Key": "different-key",
        },
        json={"name_en": "Boar Priest", "name_ru": "Жрец на вепрях"},
    )
    assert ambiguous.status_code == 400
    assert ambiguous.json()["detail"]["code"] == "AMBIGUOUS_CREDENTIALS"

    unauth = client.post(
        "/translate/archetype/items",
        json={"name_en": "Boar Priest", "name_ru": "Жрец на вепрях"},
    )
    assert unauth.status_code == 401

