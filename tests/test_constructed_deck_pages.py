"""Both deck lists must be pageable beyond 10,200 rows without reordering tied updates."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app import db
from app.main import app

client = TestClient(app)
ARENA = "hsreplay_arena_winning_decks"
ROUTES = ("/v1/constructed/decks", "/api/db/decks")
TOTAL = 13_703
STAMP = "2026-10-12T08:00:00+00:00"


def open_index(path: Path, factory=sqlite3.Connection):
    conn = sqlite3.connect(path, factory=factory, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@pytest.fixture
def index(tmp_path, monkeypatch):
    path = tmp_path / "decks.sqlite"
    conn = open_index(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE decks (
        id INTEGER PRIMARY KEY, source_id TEXT, title TEXT, archetype TEXT, class TEXT,
        format TEXT, deck_code TEXT, win_rate REAL, updated_at TEXT, extra TEXT
    )""")
    # SQLite can satisfy the previous ORDER BY using this index backwards,
    # including its own implicit rowid order. A tie must not rely on that plan.
    conn.execute("CREATE INDEX fixture_time ON decks(updated_at)")
    conn.executemany("INSERT INTO decks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
        (n, ARENA, f"Test {n}", "Tempo", "Mage", "Arena", f"Code{n}", 42, STAMP, "value")
        for n in range(1, TOTAL + 1)
    ))
    conn.executemany("INSERT INTO decks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        (TOTAL+1, "alpha", "One", "Reserved", "Mage", "Wild", "First", 50, STAMP, "x"),
        (TOTAL+2, "alpha", "Two", "Spell", "Druid", "Wild", "Second", 73, STAMP, None),
        (TOTAL+3, "beta", "Three", "Tempo", "Mage", "Standard", "Third", 60, "2026-11-01", "y"),
    ])
    conn.commit()
    conn.close()
    monkeypatch.setattr(db, "get_db_connection", lambda: open_index(path))
    return path


def page(route, **params):
    response = client.get(route, params=params)
    assert response.status_code == 200
    data = response.json()
    if "decks" in data:
        assert set(data) == {"decks", "total", "offset", "limit"}
        rows, total, meta = data["decks"], data["total"], data
    else:
        rows, total, meta = data["data"], data["meta"]["count"], data["meta"]
    assert meta["limit"] == params.get("limit", 50)
    assert meta["offset"] == params.get("offset", 0)
    return total, rows


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("offset", [0, 9_999, 10_000, 10_200, TOTAL-3, TOTAL, TOTAL+1, 2_147_483_647])
def test_deep_offset_is_a_valid_position(index, route, offset):
    total, rows = page(route, source_id=ARENA, offset=offset, limit=200)
    assert total == TOTAL
    assert [row["id"] for row in rows] == list(range(offset+1, min(offset+200, TOTAL)+1))
    assert all(row["extra"] == "value" and row["class"] == "Mage" for row in rows)


@pytest.mark.parametrize("route", ROUTES)
def test_walk_the_whole_selection_once_including_the_final_short_page(index, route):
    keys = []
    for offset in range(0, TOTAL, 200):
        total, rows = page(route, source_id=ARENA, limit=200, offset=offset)
        assert total == TOTAL
        keys.extend(row["id"] for row in rows)
    assert keys == list(range(1, TOTAL+1))


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("params,expected", [
    ({}, [3, 1, 2]), ({"format_name": "wild", "class_name": "MAGE"}, [1]),
    ({"q": "First"}, [1]), ({"q": "spell"}, [2]), ({"q": "three"}, [3]),
    ({"q": "' or 1=1 --"}, []), ({"class_name": "Mage", "min_win_rate": 60}, [3]),
    ({"source_id": "alpha", "min_win_rate": 51, "q": "SPELL"}, [2]),
])
def test_keep_all_existing_filters_and_the_default_arena_exclusion(index, route, params, expected):
    total, rows = page(route, **params)
    assert total == len(expected)
    assert [r["id"]-TOTAL for r in rows] == expected


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("params", [{"limit": 201}, {"limit": 0}, {"offset": -1}, {"offset": 1 << 64}])
def test_page_size_and_integer_boundaries(index, route, params):
    assert client.get(route, params=params).status_code == 422


@pytest.mark.parametrize("route", ROUTES)
def test_concurrent_deletion_between_count_and_rows_uses_a_single_read_snapshot(index, monkeypatch, route):
    changed = []

    class Reader(sqlite3.Connection):
        def execute(self, query, *args, **kwargs):
            result = super().execute(query, *args, **kwargs)
            if "COUNT(*)" in query.upper() and not changed:
                writer = open_index(index)
                writer.execute("delete from decks where id=?", (TOTAL+3,))
                writer.commit()
                writer.close()
                changed.append(True)
            return result

    monkeypatch.setattr(db, "get_db_connection", lambda: open_index(index, Reader))
    total, rows = page(route)
    assert changed and total == len(rows) == 3
    assert page(route)[0] == 2

@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("change", ["metric", "remove", "append", "unchanged"])
def test_etag_describes_the_specific_page_even_with_same_last_clock(index, route, change):
    url = route + "?limit=1&offset=1"
    before = client.get(url)
    assert before.status_code == 200 and before.headers.get("etag")
    writer = open_index(index)
    if change == "metric":
        writer.execute("UPDATE decks SET win_rate=67 WHERE id=?", (TOTAL+1,))
    elif change == "remove":
        writer.execute("DELETE FROM decks WHERE id=?", (TOTAL+2,))
    elif change == "append":
        writer.execute("INSERT INTO decks(id,source_id,updated_at) VALUES (?,?,?)", (TOTAL+4, "alpha", STAMP))
    writer.commit()
    writer.close()
    headers = {"If-None-Match": before.headers["etag"]}
    after = client.get(url, headers=headers)
    if change == "unchanged":
        assert after.status_code == 304 and after.content == b""
    else:
        assert after.status_code == 200 and before.content != after.content
        assert before.headers["etag"] != after.headers["etag"]
    assert client.get(url.replace("offset=1", "offset=0"), headers=headers).status_code == 200


def test_etag_accounts_for_freshness_change_without_writes(index, monkeypatch):
    from app.routers import constructed

    path = "/v1/constructed/decks"
    monkeypatch.setattr(constructed, "timestamp_is_stale", lambda _: False)
    first = client.get(path)
    assert first.json()["meta"]["stale"] is False
    monkeypatch.setattr(constructed, "timestamp_is_stale", lambda _: True)
    second = client.get(path, headers={"If-None-Match": first.headers["etag"]})
    assert second.status_code == 200 and second.json()["meta"]["stale"] is True


@pytest.mark.parametrize("route", ROUTES)
def test_one_connection_and_no_full_revision_scan(index, monkeypatch, route):
    queries = []
    opened = []

    def connect():
        opened.append(True)
        conn = open_index(index)
        conn.set_trace_callback(queries.append)
        return conn

    monkeypatch.setattr(db, "get_db_connection", connect)
    assert client.get(route).status_code == 200
    assert len(opened) == 1
    assert not any("MAX(UPDATED_AT)" in q.upper() for q in queries)
