"""Exercises the disposable cluster built by product-postgres.test.py only."""

import asyncio
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
import pytest


def check_pagination(dsn):
    from app.graphql_api.repository import PostgresGraphQLRepository

    async def walk(legacy_impact=None):
        repo = PostgresGraphQLRepository(
            dsn.replace("user=platform", "user=api_reader")
        )
        try:
            after = None
            ids = []
            for _ in range(3):
                page = await repo.battleground_minions(
                    search=None,
                    tavern_tier=None,
                    mmr_percentile=None,
                    time_range=None,
                    limit=1,
                    offset=0,
                    after=after,
                )
                assert page.total == 2
                ids.extend(r["dbf_id"] for r in page.items)
                if not page.has_next_page:
                    break
                after = json.loads(json.dumps(page.next_cursor))["values"]
                if legacy_impact is not None:
                    # Cursors already in clients contain the short float4 text.
                    after[3] = -legacy_impact
            assert ids == [11, 12], ids
        finally:
            await repo.close()

    # Two equal float4 values whose decimal text cannot represent the stored
    # value exactly. A rounded boundary can skip a tie or return it twice.
    with psycopg.connect(dsn, autocommit=True) as conn:
        for impact in (0.1, 0.7):
            conn.execute("UPDATE product.bg_minion_snapshots SET impact=%s", (impact,))
            asyncio.run(walk())
            asyncio.run(walk(legacy_impact=impact))


def check_plans(dsn):
    def nodes(plan):
        yield plan
        for child in plan.get("Plans", []):
            yield from nodes(child)

    with psycopg.connect(dsn) as pg:
        for view in ("archetype_latest", "bg_minion_latest"):
            plan = pg.execute(
                f"EXPLAIN (FORMAT JSON) SELECT * FROM hub.{view}"
            ).fetchone()[0][0]["Plan"]
            assert not any(
                n.get("Parent Relationship") == "SubPlan" for n in nodes(plan)
            ), view


def check_history_index(dsn):
    with psycopg.connect(dsn) as pg:
        pg.execute("""INSERT INTO product.card_popularity_history
            (source_id, card_name, popularity, recorded_at)
            SELECT 'mock', 'probe', 0.1, n::text FROM generate_series(1,5000) n""")
        pg.execute("ANALYZE product.card_popularity_history")
        plan = pg.execute("""EXPLAIN (FORMAT JSON) SELECT * FROM product.card_popularity_history
            WHERE card_name='probe' ORDER BY recorded_at, id LIMIT 100""").fetchone()[
            0
        ][0]["Plan"]
        assert plan["Plans"][0]["Node Type"] == "Index Scan", plan["Plans"][0][
            "Node Type"
        ]
        pg.rollback()


def check_reuse(dsn):
    from app.db import get_db_connection

    first = get_db_connection()
    pid = first.execute("SELECT pg_backend_pid()").fetchone()[0]
    first.execute("CREATE TEMP TABLE stale(i int)")
    first.execute("SET timezone='Europe/Paris'")
    first.execute("BEGIN")
    with pytest.raises(psycopg.errors.DivisionByZero):
        first.execute("SELECT 1/0")
    first.close()
    first.close()
    with closing(get_db_connection()) as second:
        assert not second.in_transaction
        assert second.execute(
            "SELECT pg_backend_pid(), to_regclass('pg_temp.stale'), current_setting('timezone')"
        ).fetchone() == (pid, None, "UTC"), (
            "backend was replaced or leaked session state"
        )
        with pytest.raises(psycopg.Error):
            first.execute("SELECT 1")
        assert second.execute("SELECT 1").fetchone()[0] == 1


def check_copy_memory(dsn):
    from app.product_migration import _copy_table

    statm = Path("/proc/self/statm")
    if not statm.exists():
        return

    def rss():
        return int(statm.read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")

    with closing(sqlite3.connect(":memory:")) as src, psycopg.connect(dsn) as pg:
        src.execute("CREATE TABLE backlog(payload text)")
        src.executemany(
            "INSERT INTO backlog VALUES (?)", (("a" * 2048,) for _ in range(25000))
        )
        with pg.transaction(force_rollback=True):
            pg.execute("CREATE TABLE product.backlog(payload text)")
            pg.execute("""CREATE FUNCTION pg_temp.slow_start() RETURNS trigger LANGUAGE plpgsql
                AS $$ BEGIN PERFORM pg_sleep(0.75); RETURN NULL; END $$""")
            pg.execute("""CREATE TRIGGER slow BEFORE INSERT ON product.backlog
                FOR EACH STATEMENT EXECUTE FUNCTION pg_temp.slow_start()""")
            initial = rss()
            peak = initial

            def observe(cursor, row):
                nonlocal peak
                if len(row) == 1 and len(str(row[0])) > 1000:
                    peak = max(peak, rss())
                return row

            src.row_factory = observe
            counts = {}
            _copy_table(src, pg, "backlog", counts)
            assert counts["backlog"] == 25000
            assert peak - initial < 24 * 1024**2, (peak - initial) // 1024**2


def check_pool_lifecycle(dsn):
    from app.db import get_db_connection
    from app.product_db import close_product_pool

    with closing(get_db_connection()) as conn, conn:
        assert conn.execute("SELECT current_user").fetchone()[0] == "parser"
        with pytest.raises(psycopg.errors.DivisionByZero), conn:
            conn.execute("SELECT 1 / 0")
        assert conn.execute("SELECT 1").fetchone()[0] == 1
        pid = conn.execute("SELECT pg_backend_pid()").fetchone()[0]

    # A running pool must not cache permission to use a rolled-back target.
    with psycopg.connect(dsn, autocommit=True) as owner:
        owner.execute("DELETE FROM product.cutover")
        try:
            with pytest.raises(RuntimeError):
                get_db_connection().close()
        finally:
            owner.execute("INSERT INTO product.cutover(ready) VALUES(true)")
    close_product_pool()
    with closing(get_db_connection()) as conn:
        assert conn.execute("SELECT pg_backend_pid()").fetchone()[0] != pid


def check_regressions(dsn):
    check_pagination(dsn)
    check_plans(dsn)
    check_history_index(dsn)
    check_reuse(dsn)
    check_pool_lifecycle(dsn)
    check_copy_memory(dsn)
