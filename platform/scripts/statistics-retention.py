#!/usr/bin/env python3
"""Keep 14 full days of game statistics, then one snapshot per day (ADR-004).

  product   archive card history and expired parser bookkeeping after cutover
  thin      delete expired snapshots, oldest first, a bounded batch per run
  compact   rewrite analytics.game_stat_rows without expired snapshots, which
            returns the disk space; the replaced table stays as a private copy
  drop-old  drop the copy `compact` left behind

Which snapshots expire is defined once, in analytics.expired_game_stat_snapshots().
Writers must be excluded: run through `run-scheduled-sync` (import, compact).

Environment (defaults target the production platform compose stack):
  PLATFORM_DOCKER, PLATFORM_PSQL_CONTAINER  as in apply-migrations.sh
  HS_DATA_THIN_BATCH             snapshots deleted per run (5000); 0 stops thinning
  HS_DATA_COMPACT_RESERVE_GIB    disk space that must stay free (10)
  HS_DATA_COMPACT_SWAP_ATTEMPTS  tries to get the table for the swap (60)
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

COMPOSE_DIR = Path(__file__).resolve().parents[1] / 'postgres'
GIB = 1024 ** 3

THIN = """
BEGIN;
SET LOCAL lock_timeout = '30s';
CREATE TEMP TABLE expired ON COMMIT DROP AS
    SELECT snapshot_id FROM analytics.expired_game_stat_snapshots();
CREATE TEMP TABLE batch ON COMMIT DROP AS
    SELECT snapshot_id FROM expired ORDER BY snapshot_id LIMIT {batch};
ANALYZE batch;
-- The planner underestimates how many snapshots the table holds and would scan
-- all of it; the primary key finds a batch directly.
SET LOCAL enable_seqscan = off;
CREATE TEMP TABLE gone ON COMMIT DROP AS
WITH deleted AS (
    DELETE FROM analytics.game_stat_rows AS stored USING batch
     WHERE stored.snapshot_id = batch.snapshot_id RETURNING 1
)
SELECT count(*) AS row_count FROM deleted;
DELETE FROM analytics.game_stat_snapshots AS header USING batch
 WHERE header.id = batch.snapshot_id;
SELECT jsonb_build_object(
    'snapshots_deleted', (SELECT count(*) FROM batch),
    'rows_deleted', (SELECT row_count FROM gone),
    'snapshots_left', (SELECT count(*) FROM expired) - (SELECT count(*) FROM batch));
COMMIT;
"""

# Only snapshots with rows take space; right after `compact` most expired ones have none.
SPACE = """
SELECT jsonb_build_object(
    'bytes', pg_total_relation_size('analytics.game_stat_rows'),
    'snapshots', count(*), 'expired', count(expired.snapshot_id))
  FROM analytics.game_stat_snapshots AS header
  LEFT JOIN analytics.expired_game_stat_snapshots() AS expired ON expired.snapshot_id = header.id
 WHERE EXISTS (SELECT 1 FROM analytics.game_stat_rows AS stored WHERE stored.snapshot_id = header.id);
"""

# One transaction: any failure, timeout or lost connection leaves the original
# table in place. Readers are blocked only during the final renames.
COMPACT = r"""
BEGIN;
-- pg_catalog only: view definitions and names below are always schema-qualified.
SET LOCAL search_path = pg_catalog;
SET LOCAL lock_timeout = '30s';
SET LOCAL work_mem = '256MB';
SET LOCAL maintenance_work_mem = '1GB';
-- The container has 64 MB of /dev/shm; parallel workers would exhaust it.
SET LOCAL max_parallel_workers_per_gather = 0;
SET LOCAL max_parallel_maintenance_workers = 0;
LOCK TABLE analytics.game_stat_rows, analytics.game_stat_snapshots IN SHARE MODE;

-- Refuse anything the rewrite would silently lose.
DO $$
DECLARE
    source oid := 'analytics.game_stat_rows'::regclass;
    found text;
BEGIN
    IF to_regclass('analytics.game_stat_rows_before_compact') IS NOT NULL THEN
        RAISE EXCEPTION 'analytics.game_stat_rows_before_compact still exists; run drop-old first';
    END IF;
    SELECT string_agg(c.relname, ', ') INTO found
      FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
     WHERE i.indrelid = source AND c.relname NOT IN
           ('game_stat_rows_pkey', 'game_stat_rows_entity_history_idx', 'game_stat_rows_card_idx');
    IF found IS NOT NULL THEN
        RAISE EXCEPTION 'unexpected indexes: %', found;
    END IF;
    SELECT string_agg(tgname, ', ') INTO found
      FROM pg_trigger WHERE tgrelid = source AND NOT tgisinternal;
    IF found IS NOT NULL THEN
        RAISE EXCEPTION 'unexpected triggers: %', found;
    END IF;
    SELECT string_agg(DISTINCT pg_describe_object(d.classid, d.objid, d.objsubid), ', ') INTO found
      FROM pg_depend d
      LEFT JOIN pg_rewrite rule ON d.classid = 'pg_rewrite'::regclass AND rule.oid = d.objid
      LEFT JOIN pg_class owner ON owner.oid = rule.ev_class
      LEFT JOIN pg_constraint con ON d.classid = 'pg_constraint'::regclass AND con.oid = d.objid
     WHERE d.refclassid = 'pg_class'::regclass AND d.refobjid = source
       AND NOT CASE d.classid
           WHEN 'pg_rewrite'::regclass THEN owner.relkind = 'v' AND owner.reloptions IS NULL
           WHEN 'pg_constraint'::regclass THEN con.conrelid = source
           ELSE d.classid IN ('pg_class'::regclass, 'pg_type'::regclass,
                              'pg_attrdef'::regclass, 'pg_trigger'::regclass)
       END;
    IF found IS NOT NULL THEN
        RAISE EXCEPTION 'dependent objects cannot be moved: %', found;
    END IF;
END $$;

CREATE TEMP TABLE expired ON COMMIT DROP AS
    SELECT snapshot_id FROM analytics.expired_game_stat_snapshots();
CREATE UNIQUE INDEX ON expired (snapshot_id);
ANALYZE expired;

CREATE TABLE analytics.game_stat_rows_compact
    (LIKE analytics.game_stat_rows INCLUDING ALL EXCLUDING INDEXES);
INSERT INTO analytics.game_stat_rows_compact
SELECT stored.* FROM analytics.game_stat_rows AS stored
 WHERE NOT EXISTS (SELECT 1 FROM expired WHERE expired.snapshot_id = stored.snapshot_id);

ALTER TABLE analytics.game_stat_rows_compact
    ADD CONSTRAINT game_stat_rows_compact_pkey PRIMARY KEY (snapshot_id, entity_key);
CREATE INDEX game_stat_rows_compact_entity_history_idx
    ON analytics.game_stat_rows_compact (entity_key, snapshot_id);
CREATE INDEX game_stat_rows_compact_card_idx
    ON analytics.game_stat_rows_compact (card_id, dbf_id);
ALTER TABLE analytics.game_stat_rows_compact
    ADD CONSTRAINT game_stat_rows_compact_snapshot_id_fkey
    FOREIGN KEY (snapshot_id) REFERENCES analytics.game_stat_snapshots (id) ON DELETE CASCADE;
ANALYZE analytics.game_stat_rows_compact;

CREATE TEMP TABLE result ON COMMIT DROP AS
SELECT count(*) AS rows_before, count(expired.snapshot_id) AS rows_expired,
       (SELECT count(*) FROM analytics.game_stat_rows_compact) AS rows_kept
  FROM analytics.game_stat_rows AS stored
  LEFT JOIN expired ON expired.snapshot_id = stored.snapshot_id;

DO $$
DECLARE
    source oid := 'analytics.game_stat_rows'::regclass;
    target oid := 'analytics.game_stat_rows_compact'::regclass;
    source_owner oid := (SELECT relowner FROM pg_class WHERE oid = source);
    item record;
BEGIN
    IF (SELECT rows_before - rows_expired <> rows_kept FROM result) THEN
        RAISE EXCEPTION 'row counts do not add up: %', (SELECT to_jsonb(result) FROM result);
    END IF;

    EXECUTE format('ALTER TABLE analytics.game_stat_rows_compact OWNER TO %s', source_owner::regrole);
    FOR item IN
        SELECT acl.*, CASE acl.grantee WHEN 0 THEN 'PUBLIC' ELSE acl.grantee::regrole::text END AS role
          FROM pg_class c, aclexplode(c.relacl) acl WHERE c.oid = source
    LOOP
        EXECUTE format('GRANT %s ON analytics.game_stat_rows_compact TO %s%s', item.privilege_type, item.role,
                       CASE WHEN item.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
    END LOOP;
    IF EXISTS (
        (SELECT grantee, privilege_type, is_grantable FROM pg_class c, aclexplode(c.relacl) WHERE c.oid = source
         EXCEPT SELECT grantee, privilege_type, is_grantable FROM pg_class c, aclexplode(c.relacl) WHERE c.oid = target)
        UNION ALL
        (SELECT grantee, privilege_type, is_grantable FROM pg_class c, aclexplode(c.relacl) WHERE c.oid = target
         EXCEPT SELECT grantee, privilege_type, is_grantable FROM pg_class c, aclexplode(c.relacl) WHERE c.oid = source)
    ) THEN
        RAISE EXCEPTION 'grants of the new table differ from the original';
    END IF;

    -- Short attempts: readers never queue behind this lock for more than a few seconds.
    PERFORM set_config('lock_timeout', '3s', true);
    FOR attempt IN 1..{attempts} LOOP
        BEGIN
            -- Lock in the order readers do (views, snapshots, rows): otherwise a
            -- request in flight and this swap wait for each other and one is killed.
            FOR item IN
                SELECT DISTINCT rule.ev_class::regclass AS view, pg_get_viewdef(rule.ev_class) AS definition
                  FROM pg_depend d JOIN pg_rewrite rule ON rule.oid = d.objid
                 WHERE d.classid = 'pg_rewrite'::regclass
                   AND d.refclassid = 'pg_class'::regclass AND d.refobjid = source
                 ORDER BY 1
            LOOP
                EXECUTE format('CREATE OR REPLACE VIEW %s AS %s', item.view, regexp_replace(
                    item.definition, '\manalytics\.game_stat_rows\M', 'analytics.game_stat_rows_compact', 'g'));
            END LOOP;
            LOCK TABLE analytics.game_stat_snapshots, analytics.game_stat_rows IN ACCESS EXCLUSIVE MODE;
            ALTER TABLE analytics.game_stat_rows DROP CONSTRAINT game_stat_rows_snapshot_id_fkey;
            ALTER TABLE analytics.game_stat_rows RENAME TO game_stat_rows_before_compact;
            ALTER TABLE analytics.game_stat_rows_compact RENAME TO game_stat_rows;
            ALTER INDEX analytics.game_stat_rows_pkey RENAME TO game_stat_rows_before_compact_pkey;
            ALTER INDEX analytics.game_stat_rows_entity_history_idx
                RENAME TO game_stat_rows_before_compact_entity_history_idx;
            ALTER INDEX analytics.game_stat_rows_card_idx RENAME TO game_stat_rows_before_compact_card_idx;
            ALTER INDEX analytics.game_stat_rows_compact_pkey RENAME TO game_stat_rows_pkey;
            ALTER INDEX analytics.game_stat_rows_compact_entity_history_idx
                RENAME TO game_stat_rows_entity_history_idx;
            ALTER INDEX analytics.game_stat_rows_compact_card_idx RENAME TO game_stat_rows_card_idx;
            ALTER TABLE analytics.game_stat_rows
                RENAME CONSTRAINT game_stat_rows_compact_snapshot_id_fkey TO game_stat_rows_snapshot_id_fkey;
            EXIT;
        EXCEPTION WHEN lock_not_available OR deadlock_detected THEN
            IF attempt = {attempts} THEN
                RAISE EXCEPTION 'analytics.game_stat_rows is busy; nothing was changed';
            END IF;
            PERFORM pg_sleep(5);
        END;
    END LOOP;

    -- The public API lists every table its role may read; the copy is not data to serve.
    FOR item IN
        SELECT DISTINCT acl.grantee::regrole AS role FROM pg_class c, aclexplode(c.relacl) acl
         WHERE c.oid = source AND acl.grantee NOT IN (0, source_owner)
    LOOP
        EXECUTE format('REVOKE ALL ON analytics.game_stat_rows_before_compact FROM %s', item.role);
    END LOOP;
    REVOKE ALL ON analytics.game_stat_rows_before_compact FROM PUBLIC;
END $$;
SELECT to_jsonb(result) FROM result;
COMMIT;
"""

DROP_OLD = """
SET lock_timeout = '30s';
DO $$ BEGIN
    IF to_regclass('analytics.game_stat_rows_before_compact') IS NULL THEN
        RAISE EXCEPTION 'nothing to drop: analytics.game_stat_rows_before_compact does not exist';
    END IF;
END $$;
SELECT jsonb_build_object('bytes_freed', pg_total_relation_size('analytics.game_stat_rows_before_compact'));
DROP TABLE analytics.game_stat_rows_before_compact;
"""


def container_exec(argv: list[str], stdin: str = '') -> str:
    docker = os.environ.get('PLATFORM_DOCKER', 'sudo -n docker').split()
    container = os.environ.get('PLATFORM_PSQL_CONTAINER')
    # The scheduler finds and stops its database sessions by this name.
    tag = os.environ.get('HS_DATA_SYNC_APPLICATION_NAME') or 'hsdp-statistics-retention'
    if container:
        prefix = [*docker, 'exec', '-i', '-e', f'PGAPPNAME={tag}', container]
    else:
        prefix = [*docker, 'compose', '--project-directory', str(COMPOSE_DIR),
                  '-f', str(COMPOSE_DIR / 'docker-compose.yml'),
                  'exec', '-T', '-e', f'PGAPPNAME={tag}', 'postgres']
    result = subprocess.run([*prefix, *argv], input=stdin, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f'command failed with exit code {result.returncode}')
    return result.stdout.strip()


def query(sql: str) -> dict:
    output = container_exec(['sh', '-eu', '-c',
                             'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d hs_data'], sql)
    return json.loads(output)


def require_disk_space() -> None:
    """The copy exists next to the original; running out of disk would stop the whole server."""
    table = query(SPACE)
    kept_share = 1 - table['expired'] / max(table['snapshots'], 1)
    reserve = int(os.environ.get('HS_DATA_COMPACT_RESERVE_GIB', '10'))
    needed = int(table['bytes'] * kept_share * 1.3) + reserve * GIB
    free = int(container_exec(['sh', '-eu', '-c', 'df -B1 --output=avail "$PGDATA" | tail -n 1']))
    if free < needed:
        raise RuntimeError(f'not enough free disk space: {free / GIB:.0f} GiB free, {needed / GIB:.0f} GiB needed')


def run(command: str) -> dict:
    if command == 'product':
        return query("""
            BEGIN;
            SET LOCAL lock_timeout='3s';
            SET LOCAL statement_timeout='10s';
            SET LOCAL timezone='UTC';
            SELECT product.maintain_history();
            COMMIT;
        """)
    if command == 'thin':
        result = query(THIN.format(batch=int(os.environ.get('HS_DATA_THIN_BATCH', '5000'))))
        if os.environ.get('HS_PRODUCT_MAINTENANCE', '1') != '0':
            result['product'] = run('product')
        return result
    if command == 'compact':
        require_disk_space()
        return query(COMPACT.replace('{attempts}', str(int(os.environ.get('HS_DATA_COMPACT_SWAP_ATTEMPTS', '60')))))
    return query(DROP_OLD)


def log(level: str, event: str, **context: object) -> None:
    stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
    print(json.dumps({'timestamp': stamp, 'level': level, 'event': event, **context}, ensure_ascii=False),
          file=sys.stderr if level == 'error' else sys.stdout, flush=True)


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ('product', 'thin', 'compact', 'drop-old'):
        print('Usage: statistics-retention.py product|thin|compact|drop-old', file=sys.stderr)
        return 64
    event = 'statistics_' + argv[0].replace('-', '_')
    try:
        log('info', event + '_completed', **run(argv[0]))
    except (RuntimeError, ValueError) as error:
        log('error', event + '_failed', error_message=str(error))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
