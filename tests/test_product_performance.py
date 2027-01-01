"""Stable page boundaries and bounded reads, including ties on indexed columns."""

from contextlib import closing

import pytest

from app import db, main
from app import hsreplay_archetypes_db as archetypes
from app.hsguru_deck_radar import reconcile_streamer_snapshot
from tests import test_current_snapshot_consistency as snapshots


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PRODUCT_BACKEND", "sqlite")
    db.init_db()
    snapshots.CurrentSnapshotConsistencyTest()._insert_archetype_run(
        state="ok", archetype_ids=[1]
    )
    with closing(db.get_db_connection()) as conn, conn:
        conn.executemany(
            "INSERT INTO archetype_matchups(snapshot_id,opponent_archetype_id,total_games) VALUES (1,?,20)",
            [(4,), (2,)],
        )
        conn.executemany(
            "INSERT INTO archetype_decks(id,snapshot_id,deck_id,total_games) VALUES (?,1,?,20)",
            [(1, "one"), (2, "two"), (3, "empty")],
        )
        conn.executemany(
            """INSERT INTO archetype_deck_cards(archetype_deck_id,dbf_id,card_name,count,sideboard)
               VALUES (?,?,'same',1,?)""",
            [(1, 5, 1), (2, 9, 0), (1, 4, 0)],
        )
        # Exercise alternative valid plans for ties.
        conn.execute(
            "CREATE INDEX tie_match ON archetype_matchups(snapshot_id,total_games DESC,opponent_archetype_id DESC)"
        )
        conn.execute(
            "CREATE INDEX tie_card ON card_popularity_history(card_name,recorded_at,id DESC)"
        )
        conn.executemany(
            """INSERT INTO card_popularity_history(source_id,card_name,popularity,recorded_at)
               VALUES (?,'one',0.1,'2026-01-01')""",
            [("a",), ("b",)],
        )

    statements = []
    original = db.get_db_connection

    def traced():
        conn = original()
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(archetypes, "get_db_connection", traced)
    monkeypatch.setattr(db, "get_db_connection", traced)
    return statements


def test_card_history_ties_keep_lowest_id(database):
    assert main.db_card_trends("one", None, None, 1)["trends"][0]["id"] == 1


def test_archetype_ties_use_same_order_on_both_routes(database):
    info = archetypes.get_archetype_detail(1)
    assert [r["opponent_archetype_id"] for r in info["matchups"]] == [2, 4]
    assert [r["id"] for r in info["decks"]] == [1, 2, 3]
    assert (
        main.db_archetype_matchups(1, "LEGEND", "RANKED_STANDARD", 0, 1)["matchups"]
        == info["matchups"][:1]
    )
    assert (
        main.db_archetype_decks(1, "LEGEND", "RANKED_STANDARD", True, 1)["decks"]
        == info["decks"][:1]
    )


@pytest.mark.parametrize("detail", [True, False])
def test_one_query_for_all_deck_cards(database, detail):
    result = (
        archetypes.get_archetype_detail(1)
        if detail
        else main.db_archetype_decks(1, "LEGEND", "RANKED_STANDARD", True, 50)
    )
    assert {
        deck["id"]: [row["dbf_id"] for row in deck["cards"]] for deck in result["decks"]
    } == {1: [4, 5], 2: [9], 3: []}
    assert sum("FROM archetype_deck_cards" in sql for sql in database) == 1


def test_radar_allows_missing_heading(database):
    result = reconcile_streamer_snapshot(
        {
            "fetched_at": "2026-01-01",
            "data": {"structured": {"rows": [{"deck_code": "a"}]}},
        }
    )
    assert result["observations"] == 1


def test_deck_pool_refresh_does_not_borrow_while_holding_connection(
    database, monkeypatch
):
    import asyncio
    from datetime import UTC, datetime

    from app import hsreplay_mulligan as mulligan
    from tests.test_hsreplay_mulligan import ONE_DECK, FakeHsReplay

    with closing(db.get_db_connection()) as conn:
        monkeypatch.setattr(
            mulligan, "get_db_connection", lambda: pytest.fail("nested checkout")
        )
        asyncio.run(
            mulligan._refresh_deck_pools(
                conn,
                FakeHsReplay(),
                settings=ONE_DECK,
                now=datetime(2026, 11, 1, tzinfo=UTC),
                premium_ok=True,
            )
        )


def test_deck_pages_skip_unrelated_arena_rows_and_keep_ties(database, monkeypatch):
    from app.deck_index import read_deck_page

    arena = "hsreplay_arena_winning_decks"
    with closing(db.get_db_connection()) as conn, conn:
        conn.executemany(
            """INSERT INTO decks(id,source_id,class,archetype,added_at,updated_at)
               VALUES (?,?,'Mage','Tempo','2026','2026')""",
            [(i, arena) for i in range(1, 4001)]
            + [(4001, "other"), (4002, "other"), (4003, "hearthstone_decks")],
        )
    connect = db.get_db_connection
    steps = []

    def measured():
        conn = connect()
        conn.set_progress_handler(lambda: steps.append(1), 100)
        return conn

    monkeypatch.setattr(db, "get_db_connection", measured)
    args = {
        "class_name": None,
        "format_name": None,
        "min_win_rate": None,
        "q": None,
        "limit": 1,
    }
    total, rows = read_deck_page(source_id=None, offset=1, **args)
    assert total == 2 and [row["id"] for row in rows] == [4002]
    # A full scan of 4,000 arena entries costs far more than 2,000 VM steps.
    assert len(steps) < 20
    steps.clear()
    total, rows = read_deck_page(source_id=arena, offset=3999, **args)
    assert total == 4000 and [row["id"] for row in rows] == [4000]
    # Counting and skipping keys is linear. Sorting wide records is much costlier.
    assert len(steps) < 500


def test_streamer_window_total_and_bounded_recent_decks(database):
    import asyncio
    from datetime import UTC, datetime

    from app import hsguru_streamers as streams

    now = datetime(2026, 9, 1, tzinfo=UTC)
    with closing(db.get_db_connection()) as conn, conn:
        conn.executemany(
            """INSERT INTO hsguru_streamers(id,display_name,first_seen_at,updated_at)
               VALUES (?, 'test', '2025', '2026')""",
            [(1,), (2,)],
        )
        conn.executemany(
            """INSERT INTO hsguru_streamer_decks(
                   streamer_id,deck_id,format,deck_code,archetype,player_class,
                   last_played_at,first_seen_at,updated_at)
               VALUES (?,?,'standard','code','test',?,?,'2025','2026')""",
            [(1, i, "MAGE", "2025-01-01") for i in range(3000)]
            + [
                (1, 3000, "MAGE", "2026-08-31"),
                (1, 3001, "MAGE", "2026-08-31"),
                (1, 3002, "ROGUE", "2026-09-01"),
                (2, 4000, "MAGE", "2026-08-30"),
            ],
        )
        steps = []
        conn.set_progress_handler(lambda: steps.append(1), 100)
        calls = []

        async def fetch(sql, params):
            calls.append(sql)
            return [dict(row) for row in conn.execute(sql, params)]

        def page(offset, limit=1):
            return asyncio.run(
                streams.list_streamers(
                    fetch,
                    now=now,
                    limit=limit,
                    offset=offset,
                    player_class="MAGE",
                    format_name="standard",
                    decks_per_streamer=3,
                )
            )

        first = page(0)
        assert first["total"] == 2
        item = first["items"][0]
        assert item["window"]["decks"] == 2
        assert [x["deck_id"] for x in item["recent_decks"]] == [3001, 3000, 2999]
        # Page with total, live status, recent decks, VODs. No second aggregation.
        assert len(calls) <= 4
        # Ranking the 3,000 historical decks would exceed this bound.
        assert len(steps) < 600
        assert page(1)["items"][0]["id"] == 2
        assert page(2) == {"items": [], "total": 2, "limit": 1, "offset": 2}
        assert page(0, 0)["total"] == 2


def test_live_decks_cross_batch_boundary_and_resolve_ties(database):
    import asyncio
    from datetime import UTC, datetime

    from app import hsguru_streamers as streams

    now = datetime(2026, 9, 1, tzinfo=UTC)
    stamp = now.isoformat()
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute(
            "INSERT INTO hsguru_streamer_runs(started_at,state,live_streams) VALUES (?,'ok',101)",
            (stamp,),
        )
        conn.executemany(
            """INSERT INTO hsguru_streamer_live(
                   run_id,login,display_name,streamer_id,platform,stream_url,started_at,observed_at)
               VALUES (1,?,'test',?,'twitch','url',?,?)""",
            [(str(i), i, stamp, stamp) for i in range(1, 102)],
        )
        conn.executemany(
            """INSERT INTO hsguru_streamer_decks(
                   streamer_id,deck_id,format,deck_code,archetype,last_played_at,first_seen_at,updated_at)
               VALUES (?,?,'standard','code','test',?,?,?)""",
            [
                (i, i * 10 + k, stamp, stamp, stamp)
                for i in range(1, 102)
                for k in (1, 2)
            ],
        )
    result = asyncio.run(
        streams.streaming_now(streams.sqlite_fetch, now=now, limit=101)
    )
    assert [row["current_deck"]["deck_id"] for row in result["items"]] == [
        i * 10 + 2 for i in range(1, 102)
    ]


def test_latest_live_observation_skips_failed_runs(database):
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute(
            "INSERT INTO hsguru_streamer_runs(started_at,state,live_streams) VALUES ('2026','ok',0)"
        )
        conn.executemany(
            "INSERT INTO hsguru_streamer_runs(started_at,state) VALUES (?, 'failed')",
            [(f"2027-{i}",) for i in range(4000)],
        )
        steps = []
        conn.set_progress_handler(lambda: steps.append(1), 100)
        observed = conn.execute(
            "SELECT MAX(started_at) FROM hsguru_streamer_runs WHERE live_streams IS NOT NULL"
        ).fetchone()[0]
        assert observed == "2026"
        assert len(steps) < 10


def test_card_publication_batches_without_losing_duplicate_order(database):
    cards = [{"name": f"card {i}", "deck_popularity": "12%"} for i in range(600)]
    cards.insert(1, {"name": "card 0", "deck_popularity": "25%"})
    payload = {"fetched_at": "2027-01-01", "structured": {"cards": cards}}
    source = "hsreplay_cards_legend_3d"
    with closing(db.get_db_connection()) as conn, conn:
        database.clear()
        db.store_dataset_to_db(source, payload, conn=conn)
        found = conn.execute(
            "SELECT card_name,popularity FROM card_popularity_history WHERE source_id=? ORDER BY id",
            (source,),
        ).fetchall()
        assert len(found) == 600
        assert tuple(found[0]) == ("card 0", 25.0)
        assert tuple(found[-1]) == ("card 599", 12.0)
        assert sum("INSERT INTO card_popularity_history" in q for q in database) <= 8


def test_long_outage_preserves_observation_until_next_success(database):
    import asyncio
    from datetime import timedelta

    from app import hsguru_streamers as streams
    from app import hsguru_streamers_store as store
    from tests.test_hsguru_streamers import NOW, _live_world, _run

    fake = _live_world(None)
    later = NOW + timedelta(days=16)
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute(
            "INSERT INTO hsguru_streamer_runs(started_at,state) VALUES (?, 'failed')",
            ((NOW + timedelta(hours=1)).isoformat(),),
        )
        store.prune(conn, now=later)
    old = asyncio.run(streams.streaming_now(streams.sqlite_fetch, now=later))
    assert old["stale"] and old["observed_at"] == NOW.isoformat()
    assert all(item["current_deck"] is None for item in old["items"])

    assert _run(fake, now=later)["ok"]
    fresh = asyncio.run(streams.streaming_now(streams.sqlite_fetch, now=later))
    assert not fresh["stale"] and fresh["observed_at"] == later.isoformat()
    with closing(db.get_db_connection()) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM hsguru_streamer_runs").fetchone()[0] == 1
        )
