"""Cross-store integrity at the public database boundary."""

import sqlite3
from contextlib import closing

import pytest

from app import db, storage
from app.deck_index import read_deck_page

REMOVED = ("hearthstone_decks", "metastats_decks")
RADAR = "vicious_syndicate_radars"
ARENA = "hsreplay_arena_winning_decks"


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    db.init_db()


def page(source=None):
    return read_deck_page(
        class_name=None,
        format_name=None,
        source_id=source,
        min_win_rate=None,
        q=None,
        limit=100,
        offset=0,
    )


def data(**structured):
    return {"fetched_at": "2026-01-02T10:00:00Z", "data": {"structured": structured}}


def test_orphan_is_rejected():
    with closing(db.get_db_connection()) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO archetype_matchups VALUES (999,1,NULL,NULL,NULL,NULL)"
        )


@pytest.mark.parametrize("source", REMOVED)
def test_retired_publications_never_enter_or_overwrite_shared_decks(source):
    storage.save_dataset(
        RADAR, data(radars=[{"deck_code": "same", "archetype": "Keep"}])
    )
    storage.save_dataset(
        source,
        data(
            decks=[
                {
                    "deck_code": code,
                    "win_rate": "60%",
                    "archetype": "Wrong",
                    "archetype_name": "Wrong",
                }
                for code in ("same", "other")
            ]
        ),
    )
    assert storage.load_dataset(source)
    assert page(source) == (0, [])
    assert [(r["source_id"], r["archetype"], r["win_rate"]) for r in page()[1]] == [
        (RADAR, "Keep", None)
    ]
    with closing(db.get_db_connection()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0] == 1


def test_preexisting_rows_hidden_then_archived_once():
    with closing(db.get_db_connection()) as conn, conn:
        conn.executemany(
            """INSERT INTO decks(source_id, class, archetype, deck_code, added_at, updated_at)
                         VALUES (?, 'Mage', 'Old', ?, '2026-01-01','2026-01-01')""",
            [(s, s) for s in REMOVED],
        )
    assert page() == (0, [])
    assert all(page(s) == (0, []) for s in REMOVED)
    db.init_db()
    db.init_db()
    with closing(db.get_db_connection()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM retired_decks").fetchone()[0] == 2


def test_allowed_sources_sharing_a_code_keep_their_own_stats():
    for _ in range(2):
        db.store_dataset_to_db(
            RADAR, data(radars=[{"deck_code": "shared", "archetype": "Tempo"}])
        )
        db.store_dataset_to_db(
            ARENA,
            data(
                decks=[{"final_deckstring": "shared", "draft_id": "d", "record": "9-1"}]
            ),
        )
    assert page(RADAR)[0] == page(ARENA)[0] == 1
    assert page(RADAR)[1][0]["win_rate"] is None
    assert page(ARENA)[1][0]["win_rate"] == 90


def test_sql_failure_leaves_previous_dataset_and_receipt():
    previous = data(radars=[{"deck_code": "valid"}])
    storage.save_dataset(RADAR, previous)
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute(
            "CREATE TRIGGER reject BEFORE INSERT ON decks BEGIN SELECT RAISE(ABORT,'write failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        storage.save_dataset(RADAR, data(radars=[{"deck_code": "broken"}]))
    assert storage.load_dataset(RADAR) == previous
    assert [r["deck_code"] for r in page()[1]] == ["valid"]


def test_file_failure_rolls_back_index(monkeypatch):
    def fail(*args):
        raise OSError("no space")

    monkeypatch.setattr(storage, "write_json", fail)
    with pytest.raises(OSError):
        storage.save_dataset(RADAR, data(radars=[{"deck_code": "broken"}]))
    assert page() == (0, [])


def test_upgrade_preserves_ids_and_removes_global_code_uniqueness(tmp_path):
    with sqlite3.connect(tmp_path / "hs_parses.db") as conn:
        conn.execute("DROP TABLE decks")
        conn.execute("""CREATE TABLE decks (
          id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL, class TEXT NOT NULL,
          archetype TEXT NOT NULL, deck_code TEXT UNIQUE, win_rate REAL, score TEXT,
          title TEXT, url TEXT, format TEXT, added_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        conn.execute(
            "INSERT INTO decks VALUES(17,?,'Mage','Tempo','same',60,'6-4','MetaStats',NULL,'Wild','1','1')",
            (RADAR,),
        )
        conn.execute(
            "INSERT INTO decks VALUES(18,?,'Mage','Old','old',NULL,NULL,NULL,NULL,NULL,'1','1')",
            (REMOVED[0],),
        )
    db.init_db()
    db.store_dataset_to_db(
        ARENA, data(decks=[{"final_deckstring": "same", "draft_id": "d"}])
    )
    assert page(RADAR)[1][0]["id"] == 17
    assert page(ARENA)[1][0]["id"] > 18
    assert all(
        page(RADAR)[1][0][key] is None
        for key in ("win_rate", "score", "title", "format")
    )


@pytest.mark.parametrize("existing", [False, True])
def test_commit_failure_restores_compatibility_file(monkeypatch, existing):
    from contextlib import contextmanager

    if existing:
        storage.save_dataset(RADAR, data(radars=[]))
    original = db.dataset_transaction

    @contextmanager
    def fail_commit():
        with original() as conn:
            yield conn
            raise sqlite3.OperationalError("commit failed")

    monkeypatch.setattr(db, "dataset_transaction", fail_commit)
    with pytest.raises(sqlite3.OperationalError, match="commit failed"):
        storage.save_dataset(RADAR, data(radars=[{"deck_code": "broken"}]))
    assert page() == (0, [])
    assert storage.load_dataset(RADAR) == (data(radars=[]) if existing else None)


@pytest.mark.parametrize(
    "module", ["hsreplay_mulligan", "hsreplay_card_choices", "hsreplay_bg_minion_stats"]
)
def test_multi_query_read_keeps_snapshot_during_replacement(module):
    from importlib import import_module

    def read(conn):
        first = conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0]
        db.store_dataset_to_db(RADAR, data(radars=[{"deck_code": "later"}]))
        return first, conn.execute("SELECT COUNT(*) FROM decks").fetchone()[0]

    assert import_module(f"app.{module}")._read(read) == (0, 0)
    assert page()[0] == 1


def test_streamer_page_uses_one_connection(monkeypatch):
    import asyncio
    from app import hsguru_streamers as streamers
    from unittest.mock import Mock

    connect = Mock(wraps=db.get_db_connection)
    monkeypatch.setattr(streamers, "get_db_connection", connect)
    result = asyncio.run(streamers.list_streamers(streamers.sqlite_fetch))
    assert result["total"] == 0
    assert connect.call_count == 1


def test_public_matrix_projection_matches_the_standalone_worker():
    from pathlib import Path
    from runpy import run_path
    from app.matchup_contract import PUBLIC_COLUMNS

    worker = run_path(
        str(Path(__file__).parents[1] / "platform/scripts/stage-analytics.py")
    )
    assert PUBLIC_COLUMNS == worker["PUBLIC_COLUMNS"]
