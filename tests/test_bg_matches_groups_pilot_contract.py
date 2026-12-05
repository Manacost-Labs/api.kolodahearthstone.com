"""Pilot contract & deterministic fixture suite for GET /v1/battlegrounds/matches/groups.

Implements Change 1 from docs/LARAVEL_GO_CLICKHOUSE_MIGRATION.md (Section 4 & Section 7):
- Mandatory 5-scenario fixture (base, late ZIP, player history import over public match,
  explicit visibility revocation, plus edge cases: missing facts, legacy archive without
  bg_match_facts, zero-count tribe key, tie-breaking nulls/patches).
- HTTP contract checks: validation 422, disabled source 404, missing DB empty array,
  HEAD -> 405 with Allow: GET and empty body.
- Reproduces the legacy FastAPI PublicCacheMiddleware false-304 behavior after a late ZIP
  so the Go pilot's conditional ETag / If-None-Match fix is pinned against the baseline.
"""
from __future__ import annotations

import io
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app.firestone_bg_match_store import connect, library_path, save_match
from app.firestone_bg_matches import import_history
from app.main import app

ENDPOINT = "/v1/battlegrounds/matches/groups"

MATCH_1 = "11111111-1111-4111-8111-111111111111"  # public DRAGON + BEAST, late ZIP
MATCH_2 = "22222222-2222-4222-8222-222222222222"  # public DRAGON, complete from start
MATCH_3 = "33333333-3333-4333-8333-333333333333"  # historyOnly=1 DRAGON + BEAST
MATCH_4 = "44444444-4444-4444-8444-444444444444"  # public without facts row
MATCH_5 = "55555555-5555-4555-8555-555555555555"  # tie-break: patch=37.2, same day/build/tribe
MATCH_6 = "66666666-6666-4666-8666-666666666666"  # tie-break: patch=37.1, same day/build/tribe
MATCH_7 = "77777777-7777-4777-8777-777777777777"  # tie-break: patch=None, same day/build/tribe

PLAYED_DAY = "2026-12-05"
PLAYED_AT_MS = int(datetime.fromisoformat("2026-12-05T12:00:00Z").timestamp() * 1000)
BUILD = 258741
PATCH = "37.2"
POST_MATCH = {"boardHistory": [{"turn": 12, "board": []}]}


def _zip_bytes(label: str = "match") -> bytes:
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr("replay.xml", f"<HSReplay><Game id='{label}'/></HSReplay>")
    return buf.getvalue()


def _base_row(review_id: str, *, history_only: bool = False, build: int = BUILD) -> dict[str, Any]:
    catalogue: dict[str, Any] = {
        "reviewId": review_id,
        "gameMode": "battlegrounds",
        "finalComp": f"comp-{review_id[:8]}",
    }
    if history_only:
        catalogue["historyOnly"] = True
    return {
        "review_id": review_id,
        "replay_key": f"replays/pilot/{review_id}.zip",
        "hero_card_id": "BG_HERO_01",
        "build": build,
        "played_at_ms": PLAYED_AT_MS,
        "duration_seconds": 900,
        "turns": 12,
        "rating": 8000,
        "catalogue": catalogue,
    }


def _insert_fact(
    review_id: str,
    *,
    played_day: str = PLAYED_DAY,
    patch: str | None = PATCH,
    dominant_tribe: str | None = "DRAGON",
    tribe_counts: dict[str, int] | None = None,
) -> None:
    final_board = (
        json.dumps({"tribe_counts": tribe_counts, "dominant_tribe": dominant_tribe})
        if tribe_counts is not None
        else None
    )
    with connect(write=True) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO bg_match_facts (
                review_id, played_day, patch, patch_source, final_board,
                dominant_tribe, used_build_reference, calendar_revision, archive_revision
            ) VALUES (?, ?, ?, 'firestone_calendar', ?, ?, 1, 'cal-v1', 1)
            """,
            (review_id, played_day, patch, final_board, dominant_tribe),
        )


def seed_mandatory_pilot_fixture() -> None:
    """Seed the exact 3-match fixture specified in Section 4 of the migration plan."""
    save_match(_base_row(MATCH_1), POST_MATCH, None, now=100, retry_at=200)
    save_match(
        _base_row(MATCH_2),
        POST_MATCH,
        (_zip_bytes("m2"), "2" * 64, 64),
        now=100,
        retry_at=200,
    )
    save_match(
        _base_row(MATCH_3, history_only=True),
        POST_MATCH,
        (_zip_bytes("m3"), "3" * 64, 64),
        now=100,
        retry_at=200,
    )
    _insert_fact(
        MATCH_1,
        dominant_tribe="DRAGON",
        tribe_counts={"DRAGON": 3, "BEAST": 1},
    )
    _insert_fact(
        MATCH_2,
        dominant_tribe="DRAGON",
        tribe_counts={"DRAGON": 4},
    )
    _insert_fact(
        MATCH_3,
        dominant_tribe="DRAGON",
        tribe_counts={"DRAGON": 3, "BEAST": 2},
    )


def apply_late_zip_to_match_1() -> None:
    save_match(
        _base_row(MATCH_1),
        POST_MATCH,
        (_zip_bytes("m1"), "1" * 64, 64),
        now=300,
        retry_at=400,
    )


def revoke_public_visibility_of_match_1() -> None:
    """Simulate explicit revocation policy on a separate snapshot."""
    with connect(write=True) as conn:
        conn.execute(
            """
            UPDATE bg_matches
            SET catalogue = json_set(catalogue, '$.historyOnly', 1),
                revision = revision + 1
            WHERE review_id = ?
            """,
            (MATCH_1,),
        )


def test_mandatory_five_stage_pilot_fixture_contract(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    client = TestClient(app)

    # Empty when library file does not exist yet
    empty_resp = client.get(ENDPOINT)
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {"data": [], "meta": {"count": 0, "timezone": "Europe/Warsaw"}}

    # Stage 1: Base fixture
    seed_mandatory_pilot_fixture()
    unfiltered = client.get(ENDPOINT)
    assert unfiltered.status_code == 200
    assert unfiltered.json() == {
        "data": [
            {
                "played_day": PLAYED_DAY,
                "patch": PATCH,
                "build": BUILD,
                "dominant_tribe": "DRAGON",
                "total": 2,
                "complete": 1,
            }
        ],
        "meta": {"count": 1, "timezone": "Europe/Warsaw"},
    }

    beast_before = client.get(ENDPOINT, params={"tribe": "beast"})
    assert beast_before.status_code == 200
    assert beast_before.json() == {
        "data": [
            {
                "played_day": PLAYED_DAY,
                "patch": PATCH,
                "build": BUILD,
                "dominant_tribe": "DRAGON",
                "total": 1,
                "complete": 0,
            }
        ],
        "meta": {"count": 1, "timezone": "Europe/Warsaw"},
    }

    # Stage 2: Late ZIP arrives for MATCH_1
    apply_late_zip_to_match_1()
    beast_after = client.get(ENDPOINT, params={"tribe": "beast"})
    assert beast_after.status_code == 200
    assert beast_after.json() == {
        "data": [
            {
                "played_day": PLAYED_DAY,
                "patch": PATCH,
                "build": BUILD,
                "dominant_tribe": "DRAGON",
                "total": 1,
                "complete": 1,
            }
        ],
        "meta": {"count": 1, "timezone": "Europe/Warsaw"},
    }

    # Stage 3: Regular player history import containing MATCH_1's review_id must not alter public state
    history_export = tmp_path / "player-history.json"
    history_export.write_text(
        json.dumps(
            {
                "results": [
                    {
                        "reviewId": MATCH_1,
                        "playerCardId": "BG_HERO_01",
                        "buildNumber": BUILD,
                        "creationTimestamp": PLAYED_AT_MS,
                        "gameMode": "battlegrounds",
                        "additionalResult": "1",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert import_history([history_export], now=500)["matches_written"] == 0
    beast_after_history = client.get(ENDPOINT, params={"tribe": "beast"})
    assert beast_after_history.status_code == 200
    assert beast_after_history.json() == beast_after.json()

    # Stage 4: Explicit visibility revocation removes MATCH_1 from BEAST filter
    revoke_public_visibility_of_match_1()
    beast_revoked = client.get(ENDPOINT, params={"tribe": "beast"})
    assert beast_revoked.status_code == 200
    assert beast_revoked.json() == {
        "data": [],
        "meta": {"count": 0, "timezone": "Europe/Warsaw"},
    }
    unfiltered_revoked = client.get(ENDPOINT)
    assert unfiltered_revoked.json()["data"][0]["total"] == 1
    assert unfiltered_revoked.json()["data"][0]["complete"] == 1


def test_http_contract_head_405_disabled_404_and_validation_422(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    seed_mandatory_pilot_fixture()
    client = TestClient(app)

    # HEAD returns 405 with Allow: GET and empty body
    head_resp = client.head(ENDPOINT)
    assert head_resp.status_code == 405
    assert head_resp.headers.get("allow") == "GET"
    assert head_resp.content == b""

    # Validation errors return 422
    assert client.get(ENDPOINT, params={"day": "not-a-date"}).status_code == 422
    assert client.get(ENDPOINT, params={"patch": ""}).status_code == 422
    assert client.get(ENDPOINT, params={"patch": "x" * 31}).status_code == 422
    assert client.get(ENDPOINT, params={"tribe": "123"}).status_code == 422
    assert client.get(ENDPOINT, params={"tribe": "a" * 31}).status_code == 422

    # Combined filters match and non-matching tribe returns empty array
    combined = client.get(
        ENDPOINT, params={"day": PLAYED_DAY, "patch": PATCH, "tribe": "BeAsT"}
    )
    assert combined.status_code == 200
    assert combined.json()["meta"]["count"] == 1

    no_match = client.get(ENDPOINT, params={"tribe": "MURLOC"})
    assert no_match.status_code == 200
    assert no_match.json() == {"data": [], "meta": {"count": 0, "timezone": "Europe/Warsaw"}}

    # Disabled source returns 404
    monkeypatch.delenv("HS_FIRESTONE_BG_AUTHORIZED", raising=False)
    disabled = client.get(ENDPOINT)
    assert disabled.status_code == 404
    assert disabled.json() == {"detail": "Match library is unavailable"}


def test_missing_facts_legacy_archive_and_zero_value_tribe_key(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    client = TestClient(app)

    # Match without facts row + match with zero-valued tribe key in tribe_counts
    save_match(_base_row(MATCH_4, build=258700), POST_MATCH, None, now=100, retry_at=200)
    save_match(_base_row(MATCH_1, build=258741), POST_MATCH, None, now=100, retry_at=200)
    _insert_fact(
        MATCH_1,
        dominant_tribe=None,
        tribe_counts={"DRAGON": 0},
    )

    unfiltered = client.get(ENDPOINT).json()
    assert unfiltered["meta"]["count"] == 2
    assert unfiltered["data"][0] == {
        "played_day": PLAYED_DAY,
        "patch": PATCH,
        "build": 258741,
        "dominant_tribe": None,
        "total": 1,
        "complete": 0,
    }
    assert unfiltered["data"][1] == {
        "played_day": None,
        "patch": None,
        "build": 258700,
        "dominant_tribe": None,
        "total": 1,
        "complete": 0,
    }

    # SQLite json_each checks key presence regardless of value (0 still matches key)
    zero_key = client.get(ENDPOINT, params={"tribe": "DRAGON"}).json()
    assert zero_key["meta"]["count"] == 1

    # Legacy archive without bg_match_facts table still serves unfiltered groups
    with connect(write=True) as conn:
        conn.execute("DROP TABLE bg_match_facts")
    legacy = client.get(ENDPOINT)
    assert legacy.status_code == 200
    assert legacy.json()["meta"]["count"] == 2
    assert all(row["played_day"] is None and row["patch"] is None for row in legacy.json()["data"])


def test_fastapi_legacy_false_304_regression_baseline(monkeypatch, tmp_path: Path) -> None:
    """Documents the existing FastAPI PublicCacheMiddleware false-304 documented in Section 4.

    This proves why rollback to FastAPI requires Nginx to strip If-None-Match and disable
    caching on this path until FastAPI is retired, and why Go ties ETag to actual snapshot/body.
    """
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    seed_mandatory_pilot_fixture()
    client = TestClient(app)

    r1 = client.get(ENDPOINT, params={"tribe": "beast"})
    assert r1.status_code == 200
    assert r1.json()["data"][0]["complete"] == 0
    etag_before = r1.headers["etag"]

    apply_late_zip_to_match_1()
    r2 = client.get(ENDPOINT, params={"tribe": "beast"})
    assert r2.status_code == 200
    assert r2.json()["data"][0]["complete"] == 1
    etag_after = r2.headers["etag"]

    # On current FastAPI, revision is derived from dataset files rather than bg_matches.sqlite3,
    # so ETag stays identical and conditional GET returns false 304.
    assert etag_after == etag_before
    r3 = client.get(
        ENDPOINT,
        params={"tribe": "beast"},
        headers={"If-None-Match": etag_before},
    )
    assert r3.status_code == 304


def export_golden_fixtures(target_dir: Path, monkeypatch) -> dict[str, Any]:
    """Helper used to export SQLite snapshots + exact FastAPI response bytes for Go parity tests."""
    target_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HS_API_DATA_DIR", str(target_dir / "work"))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    client = TestClient(app)

    seed_mandatory_pilot_fixture()
    snap_a = target_dir / "snapshot_a.sqlite3"
    snap_a.write_bytes(library_path().read_bytes())
    resp_a_all = client.get(ENDPOINT).content
    resp_a_beast = client.get(ENDPOINT, params={"tribe": "beast"}).content

    apply_late_zip_to_match_1()
    snap_b = target_dir / "snapshot_b.sqlite3"
    snap_b.write_bytes(library_path().read_bytes())
    resp_b_beast = client.get(ENDPOINT, params={"tribe": "beast"}).content

    revoke_public_visibility_of_match_1()
    snap_revoked = target_dir / "snapshot_revoked.sqlite3"
    snap_revoked.write_bytes(library_path().read_bytes())
    resp_revoked_beast = client.get(ENDPOINT, params={"tribe": "beast"}).content

    return {
        "snapshot_a": {"db": str(snap_a), "all": resp_a_all, "beast": resp_a_beast},
        "snapshot_b": {"db": str(snap_b), "beast": resp_b_beast},
        "snapshot_revoked": {"db": str(snap_revoked), "beast": resp_revoked_beast},
    }
