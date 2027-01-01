"""Migrate a synthetic SQLite database and exercise the real PostgreSQL repositories."""

import os
import asyncio
import pytest
import psycopg
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def check(directory, dsn, env):
    os.environ["HS_API_DATA_DIR"] = directory
    os.environ["HS_PRODUCT_BACKEND"] = "sqlite"
    from app import db, storage
    from app.deck_index import read_deck_page
    from app import hsreplay_archetypes_db as archetypes
    from app import hsreplay_bg_minions_db as minions
    from app import hsguru_mulligan_store as guru, hsreplay_mulligan_store as replay
    from app import (
        hsreplay_card_choices_store as choices,
        hsguru_streamers_store as streamers,
    )
    from app import hsguru_meta_matrix, patches_db
    from tests.test_current_snapshot_consistency import CurrentSnapshotConsistencyTest

    db.init_db()
    stamp = "2026-10-12T12:00:00+00:00"
    fixture = CurrentSnapshotConsistencyTest()
    fixture._insert_archetype_run(state="ok", archetype_ids=[1, 2])
    fixture._insert_archetype_run(state="partial", archetype_ids=[1])
    fixture._insert_bg_run(state="ok", dbf_ids=[11, 12])
    fixture._insert_bg_run(state="partial", dbf_ids=[11])
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute("INSERT INTO archetype_decks(id,snapshot_id,deck_id) VALUES (10,1,'order')")
        conn.executemany(
            "INSERT INTO archetype_deck_cards(archetype_deck_id,dbf_id,card_name,count) "
            "VALUES (10,?,?,1)",
            [(3, "abc"), (2, "Zed"), (1, "Zed")],
        )
        conn.execute("CREATE TABLE unrelated_private_table (id integer primary key)")
        # Earlier SQLite databases do not have per-snapshot labels.
        conn.execute("DROP TABLE archetype_snapshot_metadata")
        conn.executemany(
            """INSERT INTO decks (source_id, class, archetype, deck_code, added_at, updated_at)
                           VALUES (?, 'Mage', 'Old', ?, ?, ?)""",
            [
                (s, s, stamp, stamp)
                for s in (
                    "vicious_syndicate_radars",
                    "metastats_decks",
                    "hearthstone_decks",
                )
            ],
        )
        conn.execute(
            "UPDATE decks SET win_rate=60, score='6-4', title='MetaStats', format='Wild'"
        )
        conn.execute("""INSERT INTO card_popularity_history
            (id,source_id,class,archetype,card_name,popularity,recorded_at)
            VALUES (17,'s','Mage','A','migration',0.0,'2001-01-02'),
                   (19,'s','Mage','A','migration',9.75,'2001-01-01'),
                   (18,'s',NULL,'A','migration',1.25,'2001-01-02'),
                   (20,'s','Mage','A','migration',8.5,'2099-01-01')""")
    source = db.get_db_path()
    os.environ["HS_PRODUCT_BACKEND"] = "postgres"
    os.environ["HS_PRODUCT_DATABASE_URL"] = dsn
    try:
        db.get_db_connection().close()
    except RuntimeError:
        pass
    else:
        raise AssertionError(
            "an uninitialized PostgreSQL must never fall back to SQLite"
        )
    from app.product_migration import migrate, TABLES
    from app.graphql_api.repository import PostgresGraphQLRepository

    with psycopg.connect(dsn) as pg:
        pg.execute("CREATE ROLE parser LOGIN IN ROLE hs_product_writer")
        pg.execute("CREATE ROLE api_reader LOGIN IN ROLE hs_data_reader")
        with pg.transaction(force_rollback=True):
            pg.execute(
                "INSERT INTO analytics.decks VALUES (1,'a','code'), (2,'b','code')"
            )
            with pytest.raises(psycopg.errors.UniqueViolation), pg.transaction():
                pg.execute("INSERT INTO analytics.decks VALUES (3,'a','code')")
        pg.execute("INSERT INTO analytics.decks VALUES (88,'metastats_decks','old')")
        assert migrate(source, pg, dry_run=True)["decks"] == 1
        assert pg.execute("SELECT id FROM analytics.decks").fetchone()[0] == 88
        assert pg.execute("SELECT count(*) FROM product.decks").fetchone()[0] == 0
        assert pg.execute("SELECT count(*) FROM product.cutover").fetchone()[0] == 0
    with closing(sqlite3.connect(source)) as sqlite, sqlite:
        sqlite.execute(
            "INSERT INTO archetype_matchups VALUES (999,1,NULL,NULL,NULL,NULL)"
        )
    with psycopg.connect(dsn) as pg, pytest.raises(RuntimeError, match="Orphaned"):
        migrate(source, pg)
    with closing(sqlite3.connect(source)) as sqlite, sqlite:
        sqlite.execute("DELETE FROM archetype_matchups WHERE snapshot_id=999")
        sqlite.execute("""INSERT INTO hsreplay_card_choice_targets
            (target_key,card_id,dbf_id,format,rank,kind,tier,priority,planned_at,latest_snapshot_id)
            VALUES ('k','CARD',1,'standard','legend','a',1,1,'today',999)""")
    with psycopg.connect(dsn) as pg, pytest.raises(psycopg.errors.ForeignKeyViolation):
        migrate(source, pg, dry_run=True)
    with closing(sqlite3.connect(source)) as sqlite, sqlite:
        sqlite.execute("DELETE FROM hsreplay_card_choice_targets WHERE target_key='k'")
    with psycopg.connect(dsn) as pg:
        with pg.transaction(force_rollback=True):
            pg.execute(
                "ALTER TABLE analytics.hsguru_matchup_slices ADD COLUMN last_error text"
            )
            with pytest.raises(RuntimeError, match="public column"):
                migrate(source, pg, dry_run=True)
        with pg.transaction(force_rollback=True):
            pg.execute("""INSERT INTO analytics.hsguru_matchup_slices
                (id,slice_key,format,rank,period,coin,active,planned_at,state)
                VALUES (1,'one','standard','legend','day','all',1,'today','pending')""")
            with pytest.raises(RuntimeError, match="populated matchup"):
                migrate(source, pg, dry_run=True)
    for payload in (
        '{"archetypes":[],"cells":[],"total_games":0,"source_url":"private"}',
        '{"archetypes":[],"cells":[],"total_games":0}',
    ):
        with closing(sqlite3.connect(source)) as sqlite, sqlite:
            sqlite.execute(
                """INSERT INTO hsguru_matchup_slices
                (slice_key,format,rank,period,coin,planned_at,state,payload_json,content_hash,
                 last_success_at,total_games,archetypes,cells)
                VALUES ('x','standard','legend','day','all','today','ok',?,?,'today',0,0,0)""",
                (payload, "a" * 64),
            )
        with (
            psycopg.connect(dsn) as pg,
            pytest.raises(RuntimeError, match="HSGuru matchup"),
        ):
            migrate(source, pg, dry_run=True)
        with closing(sqlite3.connect(source)) as sqlite, sqlite:
            sqlite.execute("DELETE FROM hsguru_matchup_slices WHERE slice_key='x'")
    with psycopg.connect(dsn) as pg:
        counts = migrate(source, pg)
        assert (
            pg.execute(
                "SELECT win_rate,score,title,format FROM product.decks"
            ).fetchone()
            == (None,) * 4
        )
        assert len(TABLES) == 49 and set(counts) == {*TABLES, "retired_decks"}
        assert (
            pg.execute("""SELECT count(DISTINCT view_name) FROM information_schema.view_table_usage
            WHERE view_schema='analytics' AND table_schema='product' AND view_name=table_name""").fetchone()[
                0
            ]
            == 48
        )
        assert (
            pg.execute("""SELECT count(*) FROM information_schema.columns
            WHERE table_schema='analytics' AND table_name='hsguru_matchup_slices'
            AND column_name IN ('last_error','backend','source_url')""").fetchone()[0]
            == 0
        )
        assert pg.execute(
            "SELECT id,popularity FROM product.archived_cards ORDER BY id"
        ).fetchall() == [(17, 0.0), (19, 9.75)]
        assert pg.execute(
            "SELECT id FROM product.card_popularity_history ORDER BY id"
        ).fetchall() == [(18,), (20,)]
        assert (
            pg.execute(
                "SELECT count(*) FROM analytics.card_popularity_history"
            ).fetchone()[0]
            == 4
        )
        assert (
            pg.execute(
                "SELECT nextval('product.card_popularity_history_id_seq')"
            ).fetchone()[0]
            > 20
        )
        assert pg.execute("SELECT analytics.card_history_size()").fetchone() == (4,)
        assert pg.execute(
            "SELECT id FROM analytics.card_history_page(17, false, 3, 0) ORDER BY id"
        ).fetchall() == [(18,), (19,), (20,)]
        pg.execute("DELETE FROM product.card_popularity_history")
        pg.execute("DELETE FROM product.card_archive")
        assert pg.execute("SELECT id FROM previous_analytics.decks").fetchone()[0] == 88
        with pytest.raises(RuntimeError, match="already migrated"):
            migrate(source, pg)
        assert counts["decks"] == 1 and counts["retired_decks"] == 2
        assert (
            pg.execute(
                "SELECT to_regclass('product.unrelated_private_table')"
            ).fetchone()[0]
            is None
        )
        assert pg.execute("SELECT count(*) FROM analytics.decks").fetchone()[0] == 1
        assert (
            pg.execute("SELECT count(*) FROM hub.archetype_latest").fetchone()[0] == 2
        )
        assert (
            pg.execute("SELECT count(*) FROM hub.bg_minion_latest").fetchone()[0] == 2
        )
    with sqlite3.connect(source) as sqlite:
        assert sqlite.execute("SELECT count(*) FROM decks").fetchone()[0] == 3
    os.environ["HS_PRODUCT_DATABASE_URL"] = dsn.replace("user=platform", "user=parser")
    source.rename(source.with_suffix(".offline"))
    from product_regressions import check_regressions

    check_regressions(dsn)
    from product_retention import check_retention

    check_retention(dsn, env)
    assert archetypes.list_archetype_snapshots()["total"] == 2
    # Preserve SQLite byte ordering even when the cluster uses en_US.utf8.
    assert [card["dbf_id"] for card in archetypes.get_archetype_deck_cards(10)] == [1, 2, 3]
    assert minions.list_minion_snapshots()["total"] == 2
    assert archetypes.latest_run()["state"] == "partial"
    assert minions._published_catalog() == {}
    storage.save_dataset(
        "vicious_syndicate_radars",
        {
            "fetched_at": stamp,
            "data": {
                "structured": {
                    "radars": [
                        {
                            "deck_code": "code",
                            "archetype": "Tempo",
                            "nodes": [{"name": "Card", "radius": 2}],
                        }
                    ]
                }
            },
        },
    )
    storage.save_dataset(
        "metastats_decks",
        {
            "fetched_at": stamp,
            "data": {
                "structured": {
                    "decks": [{"deck_code": "code", "archetype_name": "Other"}]
                }
            },
        },
    )
    total, rows = read_deck_page(
        class_name=None,
        format_name=None,
        source_id=None,
        min_win_rate=None,
        q="tempo",
        limit=10,
        offset=0,
    )
    assert total == 1 and rows[0]["archetype"] == "Tempo" and rows[0]["id"] > 3
    with closing(db.get_db_connection()) as conn:
        for store in (guru, replay, choices, streamers):
            assert store.start_run(conn, started_at=stamp) == 1
        assert guru.sync_targets(conn, [], planned_at=stamp) == 0
        assert replay.sync_targets(conn, [], planned_at=stamp) == 0
        assert replay.deck_pool_as_of(conn, format_name="standard", rank="all") is None
        assert conn.execute("SELECT count(*) FROM fetch_log").fetchone()[0] == 2
        assert (
            conn.execute("SELECT count(*) FROM card_popularity_history").fetchone()[0]
            == 1
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM cutover")
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "INSERT INTO archetype_matchups VALUES (999,1,NULL,NULL,NULL,NULL)"
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO decks(source_id,class,archetype,added_at,updated_at) VALUES ('metastats_decks','c','a','1','1')"
            )

    # A default page must not scan and discard thousands of Arena decks.
    with (
        psycopg.connect(dsn, autocommit=True) as pg,
        pg.transaction(force_rollback=True),
    ):
        pg.execute("""
            INSERT INTO product.decks (id,source_id,class,archetype,added_at,updated_at)
            SELECT -i,'hsreplay_arena_winning_decks','Mage','A','2026','2026'
            FROM generate_series(1,4000) AS i
        """)
        pg.execute("ANALYZE product.decks")
        plan = pg.execute(
            """
            EXPLAIN (ANALYZE, FORMAT JSON)
            SELECT id FROM product.decks WHERE source_id NOT IN (%s,%s)
              AND source_id != 'hsreplay_arena_winning_decks'
            ORDER BY updated_at DESC, id LIMIT 50
        """,
            ("hearthstone_decks", "metastats_decks"),
        ).fetchone()[0][0]["Plan"]
        assert plan["Actual Rows"] == 2  # Imported radar plus the new publication.

        def discarded(node):
            return node.get("Rows Removed by Filter", 0) + sum(
                discarded(child) for child in node.get("Plans", [])
            )

        assert discarded(plan) < 100, plan

    async def verify_reader():
        repo = PostgresGraphQLRepository(
            dsn.replace("user=platform", "user=api_reader")
        )
        try:
            options = dict(
                collection="analytics.decks",
                fields=["id", "source_id"],
                filters={},
                order_by="id",
                descending=False,
                limit=1,
                offset=0,
            )
            first = await repo.records(**options, after=None)
            assert first.total == 2 and first.next_cursor["mode"] == "keyset"
            second = await repo.records(**options, after=first.next_cursor)
            assert first.items[0]["id"] < second.items[0]["id"]
            assert await repo._fetch_one(
                "SELECT count(*) AS total FROM hub.bg_minion_latest"
            ) == {"total": 2}
            # Commit a new target between the two SELECTs of a real resolver.
            original = repo._fetch_one

            async def publish_during_read(query, params=None):
                result = await original(query, params)
                with closing(db.get_db_connection()) as writer, writer:
                    writer.execute("""INSERT INTO hsreplay_card_choice_targets
                        (target_key, card_id, dbf_id, format, rank, kind, tier, priority, planned_at)
                        VALUES ('probe','PROBE',1,'standard','legend','a',1,1,'today')""")
                return result

            repo._fetch_one = publish_during_read
            criteria = dict(card_id="PROBE", format_name="standard", rank="legend")
            assert "target" not in await repo.hsreplay_card_choices(**criteria)
            repo._fetch_one = original
            assert "target" in await repo.hsreplay_card_choices(**criteria)
            with closing(db.get_db_connection()) as writer, writer:
                writer.execute(
                    "DELETE FROM hsreplay_card_choice_targets WHERE target_key='probe'"
                )
        finally:
            await repo.close()

    asyncio.run(verify_reader())
    assert archetypes.reconcile_interrupted_refreshes() == 0
    from tests.test_hsguru_deck_radar import _dataset, DECK_A, DECK_B
    from app.hsguru_deck_radar import (
        reconcile_streamer_snapshot,
        list_deck_radar_events,
    )

    reconcile_streamer_snapshot(_dataset("2026-09-16T10:00:00+00:00", DECK_A))
    reconcile_streamer_snapshot(_dataset("2026-09-16T10:15:00+00:00", DECK_A, DECK_B))
    assert list_deck_radar_events()["total"] == 1
    filters = dict(
        game_type="RANKED_STANDARD",
        rank_range="LEGEND",
        region="REGION_EU",
        summary_time_range="LAST_7_DAYS",
        deck_time_range="LAST_30_DAYS",
    )
    run = archetypes._begin_run(**filters, archetypes_total=1)
    for _ in range(2):
        archetypes.store_archetype_snapshot(
            run_id=run,
            archetype={"archetype_id": 3, "name": "New"},
            snapshot={
                "filters": dict(filters, mulligan_time_range="LAST_7_DAYS"),
                "fetched_at": stamp,
                "as_of": {},
                "summary": {},
                "decks": [{"deck_id": "d1", "raw_deck_list": "[]"}],
            },
        )
    archetypes._finish_run(run, state="ok", archetypes_ok=1, write_source_status=False)
    assert archetypes.list_archetype_snapshots()["total"] == 1
    for state, expected in (("partial", "New"), ("ok", "Renamed")):
        other = archetypes._begin_run(**filters, archetypes_total=1)
        archetypes.store_archetype_snapshot(
            run_id=other,
            archetype={"archetype_id": 3, "name": "Renamed"},
            snapshot={
                "filters": dict(filters, mulligan_time_range="LAST_7_DAYS"),
                "fetched_at": stamp,
                "as_of": {},
                "summary": {},
            },
        )
        archetypes._finish_run(
            other, state=state, archetypes_ok=1, write_source_status=False
        )
        with psycopg.connect(dsn) as pg:
            assert pg.execute(
                "SELECT name FROM hub.archetype_latest WHERE archetype_id=3"
            ).fetchone() == (expected,)
    archetypes._finish_run(
        other, state="failed", archetypes_ok=1, write_source_status=False
    )
    assert archetypes.get_latest_archetype_snapshot(3)["name"] == "New"
    with psycopg.connect(dsn) as pg:
        assert pg.execute(
            "SELECT name FROM hub.archetype_latest WHERE archetype_id=3"
        ).fetchone() == ("New",)
    run = minions._start_run(mmr_percentile="TOP_50_PERCENT", time_range="LAST_7_DAYS")
    with closing(db.get_db_connection()) as conn, conn:
        assert (
            minions._store_minions(
                conn,
                run,
                {"minions": [{"dbfId": 17, "combat_rounds": [{"combat_round": 1}]}]},
                stamp,
            )
            == 1
        )
        minions._finish_run(run, state="ok", minions_total=1, minions_ok=1, conn=conn)
    assert minions.list_minion_snapshots()["total"] == 1
    patches_db.upsert_patch({"version": "36.1"})
    assert patches_db.count_patches() == 1
    assert patches_db.list_patches(q="36.1")["total"] == 1
    hsguru_meta_matrix._record_current_history([], stamp)
    assert not source.exists(), "PostgreSQL operation recreated the SQLite file"
    # Reuse offline, mocked publisher fixtures against the restricted writer role.
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "-p",
            "no:cacheprovider",
            "tests/test_hsguru_streamers.py::test_streamer_reads",
            "tests/test_hsguru_matchups.py::test_first_run_reads_every_slice_and_later_runs_only_due_ones",
            "tests/test_hsreplay_bg_minion_stats.py::test_refresh_stores_complete_snapshot_and_dataset",
            "tests/test_hsreplay_card_choices.py::test_refresh_stores_snapshots_only_on_change",
            "tests/test_hsreplay_mulligan.py::test_refresh_collects_every_slice_with_premium_breakdown",
            "tests/test_hsguru_mulligan.py::test_mulligan_endpoint_contract",
        ],
        cwd=ROOT,
        check=True,
    )
    with psycopg.connect(dsn) as pg:
        for prefix in ("hsreplay_mulligan", "hsreplay_card_choice", "hsguru_stat"):
            with pytest.raises(psycopg.errors.ForeignKeyViolation), pg.transaction():
                changed = pg.execute(f"""UPDATE product.{prefix}_targets AS t SET latest_snapshot_id = (
                    SELECT id FROM product.{prefix}_snapshots WHERE target_id != t.id LIMIT 1
                ) WHERE EXISTS (SELECT FROM product.{prefix}_snapshots WHERE target_id != t.id)""")
                assert changed.rowcount > 0
                pg.execute("SET CONSTRAINTS ALL IMMEDIATE")
    print("PostgreSQL migration, projections, repository and write checks passed")


def main():
    name = f"hs-product-test-{os.getpid()}"
    with tempfile.TemporaryDirectory() as directory:
        socket = Path(directory) / "socket"
        socket.mkdir(mode=0o777)
        socket.chmod(0o777)
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                name,
                "--network",
                "none",
                "--tmpfs",
                "/var/lib/postgresql/data",
                "-v",
                f"{socket}:/run/testpg",
                "-e",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e",
                "POSTGRES_USER=platform",
                "-e",
                "POSTGRES_DB=hs_data",
                "postgres:17.10",
                "-c",
                "unix_socket_directories=/var/run/postgresql,/run/testpg",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        try:
            for _ in range(90):
                if (
                    subprocess.run(
                        [
                            "docker",
                            "exec",
                            name,
                            "pg_isready",
                            "-h",
                            "127.0.0.1",
                            "-U",
                            "platform",
                            "-d",
                            "hs_data",
                        ],
                        capture_output=True,
                    ).returncode
                    == 0
                ):
                    break
                time.sleep(0.25)
            env = dict(
                os.environ, PLATFORM_DOCKER="docker", PLATFORM_PSQL_CONTAINER=name
            )
            with (
                ROOT / "platform/tests/fixtures/pgloader-baseline.sql"
            ).open() as baseline:
                subprocess.run(
                    [
                        "docker",
                        "exec",
                        "-i",
                        name,
                        "psql",
                        "-Xq",
                        "-U",
                        "platform",
                        "-d",
                        "hs_data",
                        "-v",
                        "ON_ERROR_STOP=1",
                    ],
                    stdin=baseline,
                    check=True,
                )
            with psycopg.connect(f"host={socket} dbname=hs_data user=platform") as pg:
                pg.execute(
                    "CREATE TABLE analytics.decks (id bigint PRIMARY KEY, source_id text, deck_code text UNIQUE)"
                )
                pg.execute("CREATE UNIQUE INDEX old_code ON analytics.decks(deck_code)")
            subprocess.run(
                [ROOT / "platform/scripts/apply-migrations.sh"], check=True, env=env
            )
            check(directory, f"host={socket} dbname=hs_data user=platform", env)
        finally:
            subprocess.run(
                ["docker", "rm", "-f", name], check=True, stdout=subprocess.DEVNULL
            )


if __name__ == "__main__":
    main()
