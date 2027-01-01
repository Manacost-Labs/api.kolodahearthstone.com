"""One-way import into an empty, migrated PostgreSQL target from a frozen SQLite copy."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg import generators, sql
from psycopg.copy import LibpqWriter

from .db import CLEAR_RADAR_FIELDS, RETIRED_DECK_SOURCES
from .matchup_contract import PUBLIC_COLUMNS, validate_matrix

# Deliberately exclude API credentials, operational stores, and unknown input tables.
TABLES = (
    "fetch_log",
    "decks",
    "card_popularity_history",
    "archetype_refresh_runs",
    "hsreplay_archetypes",
    "archetype_snapshots",
    "archetype_snapshot_metadata",
    "archetype_matchups",
    "archetype_mulligan",
    "archetype_decks",
    "archetype_deck_cards",
    "archetype_time_series",
    "bg_minion_refresh_runs",
    "bg_minions",
    "bg_minion_snapshots",
    "bg_minion_round_stats",
    "hsguru_deck_radar_snapshots",
    "hsguru_deck_radar_observations",
    "hsguru_deck_radar_events",
    "bg_minion_stat_snapshots",
    "bg_minion_stat_summaries",
    "bg_minion_stat_rounds",
    "bg_minion_stat_positions",
    "bg_minion_stat_purchases",
    "bg_minion_stat_medians",
    "hsguru_stat_targets",
    "hsguru_stat_snapshots",
    "hsguru_mulligan_cards",
    "hsguru_class_matchups",
    "hsguru_stat_runs",
    "hsreplay_mulligan_decks",
    "hsreplay_mulligan_targets",
    "hsreplay_mulligan_snapshots",
    "hsreplay_mulligan_groups",
    "hsreplay_mulligan_cards",
    "hsreplay_mulligan_runs",
    "hsreplay_card_choice_targets",
    "hsreplay_card_choice_snapshots",
    "hsreplay_card_choice_rows",
    "hsreplay_card_choice_runs",
    "hsguru_matchup_slices",
    "hsguru_matchup_runs",
    "hsguru_streamers",
    "hsguru_streamer_decks",
    "hsguru_streamer_vods",
    "hsguru_streamer_live",
    "hsguru_streamer_runs",
    "hearthstone_patches",
    "hsguru_archetype_history",
)


class _BoundedWriter(LibpqWriter):
    """Wait for libpq to drain each chunk even on a slow target."""

    def write(self, data):
        # A single large JSON value can exceed the normal row formatter buffer.
        chunk_size = 64 * 1024
        for offset in range(0, len(data), chunk_size):
            chunk = data[offset : offset + chunk_size]
            self.connection.wait(
                generators.copy_to(self.connection.pgconn, chunk, flush=True)
            )


def _store_history(pg):
    """Split the staged copy before building the hot indexes. No dead rows on import."""
    pg.execute("""
        CREATE TEMP VIEW history_batch AS
        SELECT * FROM pg_temp.history_input
        WHERE product.packable(recorded_at,class,archetype)
    """)
    pg.execute("SELECT product.pack_batch()")
    pg.execute("DROP VIEW pg_temp.history_batch")
    pg.execute(
        "ALTER TABLE product.card_popularity_history DISABLE TRIGGER correct_archived"
    )
    pg.execute("""
        INSERT INTO product.card_popularity_history
        SELECT * FROM pg_temp.history_input
        WHERE NOT product.packable(recorded_at,class,archetype)
    """)
    pg.execute(
        "ALTER TABLE product.card_popularity_history ENABLE TRIGGER correct_archived"
    )
    pg.execute("DROP TABLE pg_temp.history_input")


def _copy_table(source, pg, name, counts):
    target = sql.Identifier("product", name)
    if pg.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(target)).fetchone():
        raise RuntimeError(f"Non-empty target {name}")
    fields = pg.execute(
        """
        SELECT column_name, is_identity FROM information_schema.columns
        WHERE table_schema='product' AND table_name=%s ORDER BY ordinal_position
    """,
        (name,),
    ).fetchall()
    columns = [field[0] for field in fields]
    existing = {r[1] for r in source.execute(f'PRAGMA table_info("{name}")')}
    if not existing and name in (
        "hearthstone_patches",
        "hsguru_archetype_history",
        "archetype_snapshot_metadata",
    ):
        counts[name] = 0
        return
    if existing != set(columns):
        if name != "decks" or existing != set(columns) - {"draft_id"}:
            raise RuntimeError(f"Unexpected columns in {name}")
        columns.remove("draft_id")
    if source.execute(
        "SELECT type FROM sqlite_schema WHERE name=?", (name,)
    ).fetchone() != ("table",):
        raise RuntimeError(f"Expected a table for {name}")
    if source.execute(f'PRAGMA foreign_key_check("{name}")').fetchone():
        raise RuntimeError(f"Orphaned records in {name}")
    fields_sql = sql.SQL(",").join(map(sql.Identifier, columns))
    projection = ",".join(f'"{c}"' for c in columns)
    query = f'SELECT {projection} FROM "{name}"'
    params = ()
    if name == "decks":
        params = RETIRED_DECK_SOURCES
        query += " WHERE source_id NOT IN (?,?)"
        counts["retired_decks"] = source.execute(
            "SELECT count(*) FROM decks WHERE source_id IN (?,?)", params
        ).fetchone()[0]
    if name == "hsguru_matchup_slices":
        digest, payload = columns.index("content_hash"), columns.index("payload_json")
    history = name == "card_popularity_history"
    if history:
        if pg.execute("SELECT 1 FROM product.card_archive LIMIT 1").fetchone():
            raise RuntimeError("Non-empty card archive")
        pg.execute("""CREATE TEMP TABLE history_input
            (LIKE product.card_popularity_history, PRIMARY KEY (id)) ON COMMIT DROP""")
        target = sql.Identifier("pg_temp", "history_input")
    copied = 0
    with (
        pg.cursor() as cursor,
        cursor.copy(
            sql.SQL("COPY {} ({}) FROM STDIN").format(target, fields_sql),
            writer=_BoundedWriter(cursor),
        ) as stream,
    ):
        for record in source.execute(query, params):
            if name == "hsguru_matchup_slices":
                validate_matrix((record[digest], record[payload]))
            stream.write_row(record)
            copied += 1
    if history:
        _store_history(pg)
        target = sql.Identifier("product", "card_history_all")
    count = pg.execute(sql.SQL("SELECT count(*) FROM {}").format(target)).fetchone()[0]
    if name == "decks":
        total = source.execute("SELECT count(*) FROM decks").fetchone()[0]
        if count + counts["retired_decks"] != total:
            raise RuntimeError("Deck reconciliation failed")
    if count != copied:
        raise RuntimeError(f"Row count mismatch in {name}")
    counts[name] = count
    if ("id", "YES") in fields:
        high = source.execute(f'SELECT coalesce(max(id),0) FROM "{name}"').fetchone()[0]
        seq = source.execute(
            "SELECT seq FROM sqlite_sequence WHERE name=?", (name,)
        ).fetchone()
        start = max(high, seq[0] if seq else 0) + 1
        pg.execute(
            sql.SQL("ALTER SEQUENCE {} RESTART WITH {}").format(
                sql.Identifier("product", name + "_id_seq"), sql.Literal(start)
            )
        )


def _publish_history_pages(pg, projection):
    # Reuse the public view's exact column list and casts, including legacy real.
    pg.execute(
        sql.SQL("""
            CREATE FUNCTION analytics.card_history_page(bigint, boolean, integer, integer)
            RETURNS SETOF analytics.card_popularity_history
            LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
            BEGIN ATOMIC
                SELECT {} FROM product.history_page($1, $2, $3, $4);
            END
        """).format(projection)
    )
    pg.execute("""
        REVOKE ALL ON FUNCTION analytics.card_history_page(bigint,boolean,integer,integer),
            analytics.card_history_size() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION analytics.card_history_page(bigint,boolean,integer,integer),
            analytics.card_history_size() TO hs_data_reader, hs_data_writer;
    """)


def _publish(pg):
    # Preserve the old mirror and its exact public column list, including restricted projections.
    views = pg.execute(
        """
        SELECT DISTINCT v.relname, pg_get_viewdef(v.oid)
          FROM pg_depend d JOIN pg_rewrite r ON r.oid=d.objid
          JOIN pg_class v ON v.oid=r.ev_class JOIN pg_class t ON t.oid=d.refobjid
         WHERE d.classid='pg_rewrite'::regclass AND d.refclassid='pg_class'::regclass
           AND v.relnamespace='hub'::regnamespace AND v.relkind='v'
           AND t.relnamespace='analytics'::regnamespace AND t.relname=ANY(%s)
    """,
        (list(TABLES),),
    ).fetchall()
    pg.execute("CREATE SCHEMA previous_analytics")
    for name in TABLES:
        if name == "archetype_snapshot_metadata":
            continue  # Internal snapshot labels are projected by hub.archetype_latest.
        relation = sql.Identifier("analytics", name)
        fields = pg.execute(
            """
            SELECT a.attname, format_type(a.atttypid,a.atttypmod)
              FROM pg_attribute a JOIN pg_class t ON t.oid=a.attrelid
             WHERE t.relnamespace='analytics'::regnamespace AND t.relname=%s
               AND t.relkind='r' AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum
        """,
            (name,),
        ).fetchall()
        if name in PUBLIC_COLUMNS:
            if tuple(col for col, _ in fields) != PUBLIC_COLUMNS[name]:
                raise RuntimeError(f"Unexpected public column list for {name}")
            if pg.execute(
                sql.SQL(
                    "SELECT EXISTS(SELECT FROM {}) AND NOT EXISTS(SELECT FROM {})"
                ).format(relation, sql.Identifier("product", name))
            ).fetchone()[0]:
                raise RuntimeError(
                    f"Refusing to erase a populated matchup mirror: {name}"
                )
        if fields:
            pg.execute(
                sql.SQL("ALTER TABLE {} SET SCHEMA previous_analytics").format(relation)
            )
        else:
            # Minimal pgloader baselines omit some legacy tables. Match its public types.
            fields = pg.execute(
                """
                SELECT column_name, data_type FROM information_schema.columns
                 WHERE table_schema='product' AND table_name=%s ORDER BY ordinal_position
            """,
                (name,),
            ).fetchall()
            fields = [
                (
                    col,
                    "jsonb"
                    if col.endswith("_json")
                    or col in ("raw_deck_list", "raw_deck_sideboard")
                    else "real"
                    if kind == "double precision"
                    else kind,
                )
                for col, kind in fields
            ]
        if any(
            kind not in ("text", "bigint", "real", "jsonb", "double precision")
            for _, kind in fields
        ):
            raise RuntimeError(f"Unsupported analytics column type in {name}")
        projection = sql.SQL(", ").join(
            sql.SQL("NULLIF(btrim({0}), '')::jsonb AS {0}").format(sql.Identifier(col))
            if kind == "jsonb"
            else sql.SQL("{0}::{1} AS {0}").format(sql.Identifier(col), sql.SQL(kind))
            for col, kind in fields
        )
        definition_sql = sql.SQL("CREATE VIEW {} AS SELECT {} FROM {}").format(
            relation, projection, sql.Identifier("product", name)
        )
        if name == "card_popularity_history":
            definition_sql += sql.SQL(
                " UNION ALL SELECT {} FROM product.archived_cards"
            ).format(projection)
        pg.execute(definition_sql)
        if name == "card_popularity_history":
            _publish_history_pages(pg, projection)
        pg.execute(
            sql.SQL("REVOKE INSERT, UPDATE, DELETE ON {} FROM hs_data_writer").format(
                relation
            )
        )
        pg.execute(
            sql.SQL("GRANT SELECT ON {} TO hs_data_reader, hs_data_writer").format(
                relation
            )
        )
        # Force validation of casts (notably jsonb) before exposing any views.
        pg.execute(sql.SQL("SELECT count(to_jsonb(t)) FROM {} t").format(relation))
    for name, definition in views:
        if name not in ("archetype_latest", "bg_minion_latest"):
            pg.execute(
                sql.SQL("CREATE OR REPLACE VIEW hub.{} AS ").format(
                    sql.Identifier(name)
                )
                + sql.SQL(definition)
            )
    pg.execute((Path(__file__).with_name("product_views.sql")).read_text())


def migrate(path: Path, pg: psycopg.Connection, *, dry_run=False) -> dict[str, int]:
    counts = {}
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    with (
        closing(sqlite3.connect(uri, uri=True)) as source,
        pg.transaction(force_rollback=dry_run),
    ):
        source.execute("PRAGMA query_only=ON")
        source.execute("PRAGMA trusted_schema=OFF")
        source.execute("BEGIN")
        pg.execute("SET LOCAL search_path=pg_catalog")
        pg.execute("SET LOCAL lock_timeout='10s'")
        pg.execute("LOCK TABLE product.cutover IN ACCESS EXCLUSIVE MODE")
        if pg.execute("SELECT 1 FROM product.cutover").fetchone():
            raise RuntimeError("Product database already migrated")
        if pg.execute("SELECT 1 FROM product.housekeeping_archive LIMIT 1").fetchone():
            raise RuntimeError("Non-empty housekeeping archive")
        for name in TABLES:
            _copy_table(source, pg, name, counts)
        pg.execute("SET CONSTRAINTS ALL IMMEDIATE")
        pg.execute(CLEAR_RADAR_FIELDS.replace("UPDATE decks", "UPDATE product.decks"))
        # Build after bulk loading to avoid random index writes during COPY.
        pg.execute(
            "CREATE INDEX idx_card_trends ON product.card_popularity_history "
            "(card_name, recorded_at, id)"
        )
        _publish(pg)
        if (
            pg.execute("SELECT analytics.card_history_size()").fetchone()[0]
            != counts["card_popularity_history"]
        ):
            raise RuntimeError("History total mismatch")
        pg.execute("INSERT INTO product.cutover(ready) VALUES(true)")
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--apply", action="store_true", help="Commit the verified import"
    )
    args = parser.parse_args()
    try:
        dsn = os.environ["HS_PRODUCT_MIGRATION_URL"]
        if not dsn.strip():
            raise ValueError("Missing target")
        with psycopg.connect(dsn) as connection:
            report = migrate(args.source, connection, dry_run=not args.apply)
    except Exception as error:  # noqa: BLE001 - never emit source rows or credentials
        # COPY errors can contain source rows, connection errors may contain credentials.
        raise SystemExit(f"Product migration failed ({type(error).__name__})") from None
    print(json.dumps({"applied": args.apply, "counts": report}))
