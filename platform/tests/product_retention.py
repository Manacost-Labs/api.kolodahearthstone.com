"""Regression cases for lossless history and the scheduled maintenance job."""

import asyncio
import subprocess
from pathlib import Path

import psycopg
import pytest


async def check_archive_metadata(dsn):
    from app.graphql_api.repository import PostgresGraphQLRepository

    repo = PostgresGraphQLRepository(dsn.replace("user=platform", "user=api_reader"))
    try:
        page = await repo.collections(
            schema_name="analytics",
            search="card_popularity_history",
            after=None,
            limit=10,
            offset=0,
        )
        assert page.total == 1
        assert page.items[0]["estimated_row_count"] > 1
        records = await repo.records(
            collection="analytics.card_popularity_history",
            fields=["id"],
            filters={},
            order_by="id",
            descending=False,
            limit=10,
            offset=0,
            after=None,
        )
        assert records.total == len(records.items) == 4
        for name, count in (("old", 4), ("old' OR TRUE --", 0)):
            selected = await repo.records(
                collection="analytics.card_popularity_history",
                fields=["id"],
                filters={"card_name": name, "class": "Mage", "source_id": "s"},
                order_by="id",
                descending=False,
                limit=10,
                offset=0,
                after=None,
            )
            assert selected.total == len(selected.items) == count
    finally:
        await repo.close()


async def check_pages(dsn, expected, *, indexed=True):
    from app.graphql_api.repository import PostgresGraphQLRepository

    class ExplainPages(PostgresGraphQLRepository):
        async def _fetch_page(self, *, count_query, rows_query, params):
            from psycopg import sql

            for query in (count_query, rows_query):
                plan = await self._fetch_one(
                    sql.SQL("EXPLAIN (FORMAT JSON) ") + query, params
                )
                assert "Function Scan" not in str(plan) or "card_history_page" in str(
                    plan
                )
                assert "card_archive" not in str(plan), "expanded all archive groups"
            return await super()._fetch_page(
                count_query=count_query, rows_query=rows_query, params=params
            )

    repository = ExplainPages if indexed else PostgresGraphQLRepository
    repo = repository(dsn.replace("user=platform", "user=api_reader"))
    try:
        for desc in (False, True):
            rows = expected[::-1] if desc else expected
            args = {
                "collection": "analytics.card_popularity_history",
                "fields": ["id", "popularity"],
                "filters": {},
                "order_by": "id" if desc else None,
                "descending": desc,
            }
            after = None
            for i in range(0, len(rows), 2):
                page = await repo.records(**args, limit=2, offset=0, after=after)
                assert page.total == len(rows)
                assert [(r["id"], r["popularity"]) for r in page.items] == rows[
                    i : i + 2
                ]
                assert page.has_next_page == (i + 2 < len(rows))
                after = page.next_cursor
            args["fields"] = ["popularity"]
            for offset in (1, len(rows) + 10):
                page = await repo.records(**args, limit=2, offset=offset, after=None)
                assert page.total == len(rows)
                assert page.items == [
                    {"popularity": v} for _, v in rows[offset : offset + 2]
                ]
    finally:
        await repo.close()


def check_history_totals(pg, dsn):
    from contextlib import closing

    from app import db

    # A page total must not touch the large relations, even for an empty table.
    with psycopg.connect(dsn) as locker:
        locker.execute(
            "LOCK TABLE product.card_popularity_history, product.history_blocks "
            "IN ACCESS EXCLUSIVE MODE"
        )
        with pg.transaction():
            pg.execute("SET LOCAL lock_timeout='500ms'")
            assert pg.execute("SELECT analytics.card_history_size()").fetchone() == (0,)

    with (
        closing(db.get_db_connection()) as writer,
        writer.raw.transaction(force_rollback=True),
    ):
        cards = [{"name": f"item {i}", "deck_popularity": "15%"} for i in range(600)]
        cards.insert(1, {"name": "item 0", "deck_popularity": "11%"})
        payload = {"fetched_at": "2099-01-01", "structured": {"cards": cards}}
        for _ in range(2):
            db.store_dataset_to_db("hsreplay_cards_legend_3d", payload, conn=writer)
        assert writer.execute(
            "SELECT popularity FROM card_popularity_history WHERE card_name='item 0'"
        ).fetchone() == (11.0,)
        assert writer.execute(
            "SELECT count(*) FROM card_popularity_history"
        ).fetchone() == (600,)
        assert pg.execute("SELECT analytics.card_history_size()").fetchone() == (0,)
        # An independent writer must not queue behind a common counter row.
        with pg.transaction(force_rollback=True):
            pg.execute("SET LOCAL lock_timeout='500ms'")
            pg.execute("""INSERT INTO product.card_popularity_history
                (source_id,card_name,popularity,recorded_at) VALUES ('x','other',1,'2099')""")
            assert pg.execute("SELECT analytics.card_history_size()").fetchone() == (1,)
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            writer.raw.transaction(),
        ):
            writer.execute("DELETE FROM product.history_totals")
    assert pg.execute("SELECT analytics.card_history_size()").fetchone() == (0,)
    with pg.transaction(force_rollback=True):
        pg.execute("""INSERT INTO product.card_popularity_history
            (source_id,card_name,popularity,recorded_at) VALUES ('x','y',1,'2000')""")
        assert pg.execute("SELECT analytics.card_history_size()").fetchone() == (1,)
        pg.execute("TRUNCATE product.card_popularity_history")
        assert pg.execute("SELECT analytics.card_history_size()").fetchone() == (0,)


def check_sparse_pages(pg, dsn):
    # Gaps, a partial first block, the same month packed twice and late changes.
    with (
        psycopg.connect(dsn.replace("user=platform", "user=api_reader")) as reader,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        reader.execute("SELECT * FROM product.history_blocks")
    pg.execute("""INSERT INTO product.card_popularity_history
        (id,source_id,class,archetype,card_name,popularity,recorded_at) VALUES
        (-1,'s','Mage','A','x',1,'2001-01-03'),
        (127,'s','Mage','A','x',2,'2001-01-01'),
        (128,'s','Mage','A','x',3,'2099-01-01'),
        (5000000000,'s','Mage','A','x',4,'2001-01-02')""")
    assert pg.execute("SELECT product.maintain_history()").fetchone()[0]["cards"] == 3
    pg.execute("""INSERT INTO product.card_popularity_history
        (id,source_id,class,archetype,card_name,popularity,recorded_at) VALUES
        (125,'s','Mage','A','x',5,'2001-01-04'),
        (130,'s','Mage','A','y',6,'2001-01-02'),
        (131,'s','Mage','A','x',7,'2001-01-03')""")
    assert pg.execute("SELECT product.maintain_history()").fetchone()[0]["cards"] == 2
    expected = [(-1, 7), (125, 5), (127, 2), (128, 3), (130, 6), (5000000000, 4)]
    asyncio.run(check_pages(dsn, expected))
    # Older published views do not have the helper functions.
    pg.execute("ALTER FUNCTION analytics.card_history_size() RENAME TO saved_size")
    try:
        asyncio.run(check_pages(dsn, expected, indexed=False))
    finally:
        pg.execute("ALTER FUNCTION analytics.saved_size() RENAME TO card_history_size")
    assert pg.execute("SELECT product.restore_card_archive()").fetchone() == (5,)
    assert pg.execute("SELECT count(*) FROM product.history_blocks").fetchone() == (0,)
    asyncio.run(check_pages(dsn, expected))
    pg.execute("DELETE FROM product.card_popularity_history")


def check_retention(dsn, env):
    from app.main import db_card_trends

    job = Path(__file__).resolve().parents[1] / "scripts/statistics-retention.py"
    with psycopg.connect(dsn, autocommit=True) as pg:
        assert pg.execute("""SELECT product.packable(to_char((now() AT TIME ZONE 'UTC')::date-31,
            'YYYY-MM-DD'),'Mage','A')""").fetchone()[0]
        assert pg.execute("SELECT to_regclass('product.card_history_all')").fetchone()[
            0
        ]
        check_history_totals(pg, dsn)
        check_sparse_pages(pg, dsn)
        pg.execute("""INSERT INTO product.card_popularity_history
            (source_id,class,archetype,card_name,popularity,recorded_at)
            VALUES ('s','Mage','A','old',1.125,'2001-01-01'),
                   ('s','Mage','A','old',2.125,'2001-01-02'),
                   ('s','Mage','A','old',4.125,'2001-01-15'),
                   ('s','Mage','A','old',5.125, to_char((now() AT TIME ZONE 'UTC')::date-30,'YYYY-MM-DD'))""")
        expected = pg.execute(
            "SELECT * FROM product.card_popularity_history ORDER BY id"
        ).fetchall()
        pg.execute("""INSERT INTO product.fetch_log(source_id,fetched_at,state,content_length)
            VALUES ('s','2001-01-01','ok',NULL),('s','2001-01-01','ok',NULL),
                   ('s','2001-01-01','ok',2),('s','2001-01-01','partial',NULL)""")
        pg.execute("""INSERT INTO product.hsguru_stat_targets
            (target_key,kind,subject_type,format,archetype,rank,period,coin,opponent_class,tier,active,planned_at)
            SELECT k,'cards','deck','f','a','r','p','c','o',1,(k='active')::int,
                CASE WHEN k='recent' THEN now()::text ELSE '2001-01-01' END
            FROM unnest(ARRAY['gone','tried','recent','active','history']) k""")
        pg.execute(
            "UPDATE product.hsguru_stat_targets SET last_attempt_at='2001-01-01' WHERE target_key='tried'"
        )
        pg.execute("""INSERT INTO product.hsguru_stat_snapshots
            (target_id,kind,subject_type,format,archetype,rank,period,coin,opponent_class,
             fetched_at,rows_total,content_hash,source_url,backend)
            SELECT id,kind,subject_type,format,archetype,rank,period,coin,opponent_class,
                '2001-01-01',0,'h','url','backend' FROM product.hsguru_stat_targets
            WHERE target_key='history'""")
        pg.execute("""INSERT INTO product.hsreplay_mulligan_targets
            (target_key,deck_id,format,rank,initiative,period,tier,premium,active,planned_at)
            VALUES ('unused','1','f','r','i','p',1,0,0,'2001-01-01')""")
        with pg.transaction(force_rollback=True):
            pg.execute("SELECT product.maintain_history()")
            assert (
                pg.execute("SELECT count(*) FROM product.card_archive").fetchone()[0]
                == 1
            )
        assert (
            pg.execute("SELECT count(*) FROM product.card_archive").fetchone()[0] == 0
        )
        with psycopg.connect(dsn) as busy:
            busy.execute(
                "LOCK TABLE product.card_popularity_history IN ROW EXCLUSIVE MODE"
            )
            pg.execute("SET lock_timeout='500ms'")
            assert pg.execute("SELECT product.maintain_history()").fetchone()[0][
                "skipped"
            ]
        for command in ("thin", "product"):
            subprocess.run([job, command], env=env, check=True)
            assert (
                pg.execute(
                    "SELECT * FROM product.card_history_all ORDER BY id"
                ).fetchall()
                == expected
            )
            assert (
                pg.execute(
                    "SELECT count(*) FROM product.card_popularity_history"
                ).fetchone()[0]
                == 1
            )
            assert (
                pg.execute(
                    "SELECT count(*) FROM analytics.card_popularity_history"
                ).fetchone()[0]
                == 4
            )
            assert (
                pg.execute("SELECT count(*) FROM product.fetch_log").fetchone()[0] == 3
            )
            assert (
                pg.execute(
                    "SELECT count(*) FROM product.housekeeping_archive"
                ).fetchone()[0]
                == 3
            )
            assert pg.execute(
                "SELECT target_key FROM product.hsguru_stat_targets ORDER BY 1"
            ).fetchall() == [("active",), ("history",), ("recent",), ("tried",)]
            assert (
                pg.execute(
                    "SELECT count(*) FROM product.hsreplay_mulligan_targets"
                ).fetchone()[0]
                == 0
            )
        pg.execute("ANALYZE product.card_popularity_history")
        pg.execute("ANALYZE product.card_archive")
        asyncio.run(check_archive_metadata(dsn))
        summary = pg.execute("SELECT * FROM product.retention_status").fetchone()
        assert summary[:5] == (1, 3, 1, 1, 2)
        assert pg.execute("""SELECT observations,mean_popularity FROM product.card_history_weekly
            WHERE week_start='2001-01-01'""").fetchone() == (2, 1.625)
        with psycopg.connect(
            dsn.replace("user=platform", "user=parser"), autocommit=True
        ) as writer:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                writer.execute("DELETE FROM product.housekeeping_archive")
            with pytest.raises(psycopg.errors.NotNullViolation):
                writer.execute("""INSERT INTO product.card_popularity_history
                    (source_id,class,archetype,card_name,popularity,recorded_at)
                    VALUES ('s','Mage','A','old',NULL,'2001-01-02')""")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                writer.execute("UPDATE product.card_popularity_history SET id=17")
            writer.execute("""INSERT INTO product.card_popularity_history
                (source_id,class,archetype,card_name,popularity,recorded_at)
                VALUES ('s','Mage','A','old',7.0,'2001-01-02')
                ON CONFLICT(source_id,class,archetype,card_name,recorded_at)
                DO UPDATE SET popularity=excluded.popularity""")
        data = db_card_trends("old", "s", "Mage", 100)["trends"]
        assert [x["id"] for x in data] == [x[0] for x in expected]
        assert [x["popularity"] for x in data] == [1.125, 7.0, 4.125, 5.125]
        with pg.transaction(force_rollback=True):
            assert (
                pg.execute("SELECT product.restore_card_archive()").fetchone()[0] == 3
            )
            assert (
                pg.execute("SELECT count(*) FROM product.card_archive").fetchone()[0]
                == 0
            )
            assert (
                pg.execute(
                    "SELECT count(*) FROM product.card_popularity_history"
                ).fetchone()[0]
                == 4
            )
            assert (
                pg.execute("SELECT product.restore_housekeeping()").fetchone()[0] == 3
            )
            assert (
                pg.execute("SELECT count(*) FROM product.fetch_log").fetchone()[0] == 4
            )
            assert (
                pg.execute(
                    "SELECT count(*) FROM product.hsguru_stat_targets"
                ).fetchone()[0]
                == 5
            )
        with pg.transaction(force_rollback=True):
            pg.execute("""INSERT INTO product.hsreplay_mulligan_targets
                (target_key,deck_id,format,rank,initiative,period,tier,premium,active,planned_at)
                VALUES ('unused','1','f','r','i','p',1,0,1,'2099-01-01')""")
            assert (
                pg.execute("SELECT product.restore_housekeeping()").fetchone()[0] == 2
            )
            assert pg.execute(
                "SELECT source_table FROM product.housekeeping_archive"
            ).fetchall() == [("hsreplay_mulligan_targets",)]
            assert (
                pg.execute(
                    "SELECT active FROM product.hsreplay_mulligan_targets"
                ).fetchone()[0]
                == 1
            )
        with pg.transaction(force_rollback=True):
            pg.execute("""INSERT INTO product.card_popularity_history
                (source_id,class,archetype,card_name,popularity,recorded_at)
                VALUES ('s','Mage','A','old',3,'2001-01-03')""")
            assert (
                pg.execute("SELECT product.maintain_history()").fetchone()[0]["cards"]
                == 1
            )
            assert (
                pg.execute("SELECT count(*) FROM product.archived_cards").fetchone()[0]
                == 4
            )
        # The rest of the integration suite needs the original synthetic database.
        pg.execute("DELETE FROM product.card_archive")
        pg.execute("DELETE FROM product.card_popularity_history")
        pg.execute("DELETE FROM product.housekeeping_archive")
        pg.execute("DELETE FROM product.fetch_log")
        pg.execute("DELETE FROM product.hsguru_stat_snapshots")
        pg.execute("DELETE FROM product.hsguru_stat_targets")
