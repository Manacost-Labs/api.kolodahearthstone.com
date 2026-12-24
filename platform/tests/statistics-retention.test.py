#!/usr/bin/env python3
"""Statistics retention against a throwaway PostgreSQL with every migration applied.

Starts its own disposable container (no volumes, no ports, no network) from the
image pinned in platform/postgres/docker-compose.yml. Needs docker; no credentials.
"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/statistics-retention.py'
DOCKER = os.environ.get('DOCKER', 'docker').split()
CONTAINER = f'hs-statistics-retention-test-{os.getpid()}'
IMAGE = re.search(r'image: (postgres:\S+)', (ROOT / 'postgres/docker-compose.yml').read_text())[1]
ENV = {**os.environ, 'PLATFORM_DOCKER': ' '.join(DOCKER), 'PLATFORM_PSQL_CONTAINER': CONTAINER,
       'HS_DATA_COMPACT_RESERVE_GIB': '0'}
ENV.pop('HS_DATA_SYNC_APPLICATION_NAME', None)
AS_OF = '2026-12-24T12:00:00Z'
KEPT_INDEXES = {'game_stat_rows_pkey', 'game_stat_rows_entity_history_idx', 'game_stat_rows_card_idx'}


def psql(sql, database='hs_data', fail=False):
    result = subprocess.run(
        [*DOCKER, 'exec', '-i', CONTAINER, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
         '-U', 'platform', '-d', database], input=sql, text=True, capture_output=True, timeout=120)
    if fail:
        if result.returncode == 0:
            raise AssertionError('expected the statement to fail')
        return result.stderr
    if result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


def retention(command, fail=False, **env):
    result = subprocess.run([str(SCRIPT), command], env={**ENV, **env}, text=True,
                            capture_output=True, timeout=300)
    if fail:
        if result.returncode == 0:
            raise AssertionError(f'{command} must fail: {result.stdout}')
        return result.stderr
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return json.loads(result.stdout.strip().splitlines()[-1])


def setUpModule():
    subprocess.run([*DOCKER, 'run', '-d', '--name', CONTAINER, '--network', 'none',
                    '-e', 'POSTGRES_USER=platform', '-e', 'POSTGRES_PASSWORD=ci-only',
                    '-e', 'POSTGRES_DB=platform', IMAGE], check=True, stdout=subprocess.DEVNULL)
    unittest.addModuleCleanup(subprocess.run, [*DOCKER, 'rm', '-fv', CONTAINER],
                              stdout=subprocess.DEVNULL)
    for _ in range(60):
        # Only the final server accepts TCP; the init-phase one does not.
        probe = subprocess.run([*DOCKER, 'exec', CONTAINER, 'psql', '-h', '127.0.0.1', '-U', 'platform',
                                '-d', 'platform', '-tAc', 'SELECT 1'], capture_output=True)
        if probe.returncode == 0:
            break
        time.sleep(1)
    psql('CREATE DATABASE hs_data', 'platform')
    psql((ROOT / 'tests/fixtures/pgloader-baseline.sql').read_text())
    subprocess.run([str(ROOT / 'scripts/apply-migrations.sh')], env=ENV, check=True,
                   stdout=subprocess.DEVNULL)


def add_snapshot(name, fetched_at, *, rank='legend', patch='37.2', source='src', raw=True, cards=2):
    """One stored import: a snapshot header, its rows and (normally) the raw payload."""
    patch_sql = 'NULL' if patch is None else f"'{patch}'"
    psql(f"""
        WITH s AS (
            INSERT INTO analytics.game_stat_snapshots (snapshot_key, source_id, dataset_version,
                domain, entity_type, rank_range, patch, fetched_at)
            VALUES ('{name}', '{source}', '{name}', 'constructed_cards', 'card', '{rank}',
                    {patch_sql}, '{fetched_at}') RETURNING id)
        INSERT INTO analytics.game_stat_rows (snapshot_id, entity_key, entity_type, card_id, name, win_rate, metrics)
        SELECT id, 'card-' || n, 'card', 'CARD_' || n, 'Карта ' || n, 50.1234, jsonb_build_object('of', '{name}', 'n', n)
          FROM s, generate_series(1, {cards}) n;""")
    if raw:
        psql(f"""INSERT INTO raw.datasets (source_id, dataset_version, fetched_at, state, payload)
                 VALUES ('{source}', '{name}', '{fetched_at}', 'ok', '{{}}')""")


def names(sql):
    return set(filter(None, psql(sql).splitlines()))


def expired(as_of=AS_OF):
    return names(f"""SELECT s.snapshot_key FROM analytics.expired_game_stat_snapshots('{as_of}') e
                     JOIN analytics.game_stat_snapshots s ON s.id = e.snapshot_id""")


def rows(keys=None):
    where = '' if keys is None else "WHERE s.snapshot_key IN ('" + "','".join(keys) + "')"
    return psql(f"""SELECT to_jsonb(r) FROM analytics.game_stat_rows r
                    JOIN analytics.game_stat_snapshots s ON s.id = r.snapshot_id {where}
                    ORDER BY r.snapshot_id, r.entity_key""")


class Fixture(unittest.TestCase):
    def setUp(self):
        psql("""DROP TABLE IF EXISTS analytics.game_stat_rows_before_compact;
                TRUNCATE analytics.game_stat_rows, analytics.game_stat_snapshots, raw.datasets""")


class ExpiryRule(Fixture):
    def test_every_snapshot_of_the_last_fourteen_full_days_is_kept(self):
        for hour in ('01', '09', '23'):
            add_snapshot(f'today-{hour}', f'2026-12-24T{hour}:00:00Z')
            add_snapshot(f'oldest-full-day-{hour}', f'2026-12-10T{hour}:00:00Z')
        self.assertEqual(set(), expired())

    def test_an_older_day_keeps_only_its_last_snapshot(self):
        for hour in ('00', '09', '23'):
            add_snapshot(f'day9-{hour}', f'2026-12-09T{hour}:00:00Z')
        add_snapshot('day8-only', '2026-12-08T03:00:00Z')
        self.assertEqual({'day9-00', 'day9-09'}, expired())

    def test_days_are_utc_regardless_of_the_session_time_zone(self):
        add_snapshot('before-midnight', '2026-12-08T23:30:00Z')
        add_snapshot('after-midnight', '2026-12-09T00:30:00Z')
        found = psql(f"""SET TIME ZONE 'America/New_York';
                         SELECT count(*) FROM analytics.expired_game_stat_snapshots('{AS_OF}')""")
        self.assertEqual('0', found)

    def test_every_slice_has_its_own_daily_snapshot(self):
        add_snapshot('legend', '2026-12-01T01:00:00Z', rank='legend')
        add_snapshot('diamond', '2026-12-01T02:00:00Z', rank='diamond')
        add_snapshot('other-source', '2026-12-01T03:00:00Z', source='src2')
        self.assertEqual(set(), expired())

    def test_the_last_snapshot_of_each_patch_survives_a_patch_day(self):
        add_snapshot('old-early', '2026-12-01T01:00:00Z', patch='37.0')
        add_snapshot('old-late', '2026-12-01T05:00:00Z', patch='37.0')
        add_snapshot('new-late', '2026-12-01T20:00:00Z', patch='37.2')
        self.assertEqual({'old-early'}, expired())

    def test_unknown_patch_is_one_group(self):
        add_snapshot('early', '2026-12-01T01:00:00Z', patch=None)
        add_snapshot('late', '2026-12-01T05:00:00Z', patch=None)
        self.assertEqual({'early'}, expired())

    def test_a_snapshot_that_raw_data_cannot_rebuild_is_kept(self):
        add_snapshot('no-raw', '2026-12-01T01:00:00Z', raw=False)
        add_snapshot('early', '2026-12-01T02:00:00Z')
        add_snapshot('late', '2026-12-01T05:00:00Z')
        self.assertEqual({'early'}, expired())

    def test_a_day_that_ends_with_an_empty_snapshot_keeps_its_data(self):
        add_snapshot('data-early', '2026-12-01T01:00:00Z')
        add_snapshot('data-late', '2026-12-01T05:00:00Z')
        add_snapshot('empty-middle', '2026-12-01T09:00:00Z', cards=0)
        add_snapshot('empty-last', '2026-12-01T20:00:00Z', cards=0)
        # The empty last one stays too: it may be what the API serves as latest.
        self.assertEqual({'data-early', 'empty-middle'}, expired())

    def test_the_snapshot_served_as_latest_never_expires(self):
        # A stalled source: both imports carry one source timestamp, the second is re-imported.
        add_snapshot('current', '2026-11-01T05:00:00Z')
        add_snapshot('sibling', '2026-11-01T05:00:00Z')
        psql("UPDATE analytics.game_stat_snapshots SET imported_at = now() + interval '1 hour' "
             "WHERE snapshot_key = 'current'")
        served = psql('SELECT snapshot_key FROM hub.game_stat_snapshot_latest')
        self.assertEqual('current', served)
        self.assertEqual({'sibling'}, expired())


class Migration(Fixture):
    def test_only_the_used_indexes_remain(self):
        self.assertEqual(KEPT_INDEXES, names(
            "SELECT indexname FROM pg_indexes WHERE schemaname='analytics' AND tablename='game_stat_rows'"))
        self.assertNotIn('raw_datasets_payload_idx', names(
            "SELECT indexname FROM pg_indexes WHERE schemaname='raw' AND tablename='datasets'"))


class Thin(Fixture):
    def fill(self):
        for hour in ('01', '09', '23'):
            add_snapshot(f'old-{hour}', f'2026-10-05T{hour}:00:00Z')
            add_snapshot(f'older-{hour}', f'2026-10-04T{hour}:00:00Z')
        add_snapshot('fresh-1', time.strftime('%Y-%m-%dT00:00:01Z', time.gmtime()))
        add_snapshot('fresh-2', time.strftime('%Y-%m-%dT00:00:02Z', time.gmtime()))
        return ['old-23', 'older-23', 'fresh-1', 'fresh-2']

    def test_expired_snapshots_go_and_the_rest_is_untouched(self):
        kept = self.fill()
        before, latest = rows(kept), psql('SELECT * FROM hub.game_stat_latest ORDER BY entity_key')
        event = retention('thin')
        self.assertEqual((4, 8, 0), (event['snapshots_deleted'], event['rows_deleted'], event['snapshots_left']))
        self.assertEqual(before, rows())
        self.assertEqual(set(kept), names('SELECT snapshot_key FROM analytics.game_stat_snapshots'))
        self.assertEqual(latest, psql('SELECT * FROM hub.game_stat_latest ORDER BY entity_key'))
        self.assertEqual('8', psql('SELECT count(*) FROM raw.datasets'))

    def test_a_second_run_changes_nothing(self):
        self.fill()
        retention('thin')
        before = rows()
        event = retention('thin')
        self.assertEqual((0, 0), (event['snapshots_deleted'], event['rows_deleted']))
        self.assertEqual(before, rows())

    def test_a_backlog_is_worked_off_in_batches(self):
        self.fill()
        event = retention('thin', HS_DATA_THIN_BATCH='3')
        self.assertEqual((3, 1), (event['snapshots_deleted'], event['snapshots_left']))
        event = retention('thin', HS_DATA_THIN_BATCH='3')
        self.assertEqual((1, 0), (event['snapshots_deleted'], event['snapshots_left']))


class Compact(Fixture):
    def setUp(self):
        super().setUp()
        for hour in ('01', '09', '23'):
            add_snapshot(f'old-{hour}', f'2026-10-05T{hour}:00:00Z')
        add_snapshot('fresh', time.strftime('%Y-%m-%dT00:00:01Z', time.gmtime()))
        self.kept = ['old-23', 'fresh']

    def shape(self):
        """Everything about the table that consumers and the importer rely on."""
        return psql("""
            SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, pg_get_expr(d.adbin, d.adrelid)
              FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
             WHERE a.attrelid = 'analytics.game_stat_rows'::regclass AND a.attnum > 0 ORDER BY a.attnum;
            SELECT conname, pg_get_constraintdef(oid), convalidated FROM pg_constraint
             WHERE conrelid = 'analytics.game_stat_rows'::regclass ORDER BY conname;
            SELECT indexname, indexdef FROM pg_indexes
             WHERE schemaname = 'analytics' AND tablename = 'game_stat_rows' ORDER BY indexname;
            SELECT c.relname, c.relowner::regrole, (SELECT array_agg(x::text ORDER BY x::text) FROM unnest(c.relacl) x)
              FROM pg_class c WHERE c.oid IN ('analytics.game_stat_rows'::regclass,
                   'hub.game_stat_latest'::regclass, 'hub.data_overview'::regclass) ORDER BY 1;
            SELECT pg_get_viewdef('hub.game_stat_latest'::regclass), pg_get_viewdef('hub.data_overview'::regclass);""")

    def test_only_kept_rows_remain_and_the_table_keeps_its_shape(self):
        before, shape = rows(self.kept), self.shape()
        latest = psql('SELECT * FROM hub.game_stat_latest ORDER BY entity_key')
        event = retention('compact')
        self.assertEqual((8, 4), (event['rows_before'], event['rows_kept']))
        self.assertEqual(before, rows())
        self.assertEqual(shape, self.shape())
        self.assertEqual(latest, psql('SELECT * FROM hub.game_stat_latest ORDER BY entity_key'))

    def test_views_and_writes_use_the_new_table(self):
        retention('compact')
        add_snapshot('after', time.strftime('%Y-%m-%dT00:00:09Z', time.gmtime()), cards=5)
        self.assertEqual('5', psql("SELECT count(*) FROM hub.game_stat_latest WHERE dataset_version = 'after'"))
        self.assertEqual('9', psql("SELECT records FROM hub.data_overview WHERE dataset = 'Unified game-stat rows'"))
        psql("DELETE FROM analytics.game_stat_snapshots WHERE snapshot_key = 'after'")
        self.assertEqual('4', psql('SELECT count(*) FROM analytics.game_stat_rows'))

    def test_the_old_table_is_a_private_untouched_copy_until_it_is_dropped(self):
        retention('compact')
        old = 'analytics.game_stat_rows_before_compact'
        self.assertEqual('f|f', psql(f"SELECT has_table_privilege('hs_data_reader', '{old}', 'SELECT'), "
                                     f"has_table_privilege('hs_data_writer', '{old}', 'SELECT')"))
        retention('thin')  # removes the expired headers; must not reach into the copy
        self.assertEqual('8', psql(f'SELECT count(*) FROM {old}'))
        retention('drop-old')
        self.assertEqual('t', psql(f"SELECT to_regclass('{old}') IS NULL"))
        self.assertEqual('4', psql('SELECT count(*) FROM analytics.game_stat_rows'))

    def test_the_documented_rollback_restores_every_row(self):
        before = rows()
        retention('compact')
        statement = re.search(r'^INSERT INTO analytics\.game_stat_rows$.*?;',
                              (ROOT / 'docs/OPERATIONS.md').read_text(), re.S | re.M)[0]
        psql(statement)
        self.assertEqual(before, rows())
        retention('thin', HS_DATA_THIN_BATCH='0')  # the documented switch keeps them
        self.assertEqual(before, rows())

    def test_a_second_compact_never_overwrites_the_copy(self):
        retention('compact')
        self.assertIn('game_stat_rows_before_compact', retention('compact', fail=True))
        self.assertEqual('8', psql('SELECT count(*) FROM analytics.game_stat_rows_before_compact'))

    def assert_refused(self, message, **env):
        before, shape = rows(), self.shape()
        self.assertIn(message, retention('compact', fail=True, **env))
        self.assertEqual(before, rows())
        self.assertEqual(shape, self.shape())
        self.assertEqual('t', psql("SELECT to_regclass('analytics.game_stat_rows_compact') IS NULL "
                                   "AND to_regclass('analytics.game_stat_rows_before_compact') IS NULL"))

    def test_an_index_it_would_lose_stops_the_rewrite(self):
        psql('CREATE INDEX surprise_idx ON analytics.game_stat_rows (tier)')
        self.addCleanup(psql, 'DROP INDEX analytics.surprise_idx')
        self.assert_refused('unexpected indexes')

    def test_a_trigger_it_would_lose_stops_the_rewrite(self):
        psql("""CREATE FUNCTION public.noop() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END';
                CREATE TRIGGER surprise BEFORE INSERT ON analytics.game_stat_rows
                FOR EACH ROW EXECUTE FUNCTION public.noop()""")
        self.addCleanup(psql, 'DROP FUNCTION public.noop() CASCADE')
        self.assert_refused('unexpected triggers')

    def test_a_dependent_object_it_cannot_move_stops_the_rewrite(self):
        psql('CREATE MATERIALIZED VIEW public.surprise AS SELECT count(*) FROM analytics.game_stat_rows')
        self.addCleanup(psql, 'DROP MATERIALIZED VIEW public.surprise')
        self.assert_refused('cannot be moved')

    def test_the_space_estimate_ignores_headers_without_rows(self):
        retention('compact')
        retention('drop-old')
        # Two of four headers are expired but already empty; every stored row stays.
        self.assertEqual({'snapshots': 2, 'expired': 0}, self.space())

    def test_the_space_estimate_counts_expired_snapshots_with_rows(self):
        self.assertEqual({'snapshots': 4, 'expired': 2}, self.space())

    def space(self):
        loader = importlib.machinery.SourceFileLoader('statistics_retention', str(SCRIPT))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        estimate = json.loads(psql(module.SPACE))
        del estimate['bytes']
        return estimate

    def test_too_little_disk_space_stops_the_rewrite(self):
        self.assert_refused('free disk space', HS_DATA_COMPACT_RESERVE_GIB='1000000')

    def session(self, sql):
        """A concurrent client; its output is read with communicate()."""
        client = subprocess.Popen(
            [*DOCKER, 'exec', '-i', CONTAINER, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
             '-U', 'platform', '-d', 'hs_data'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        client.stdin.write("SET application_name = 'concurrent';\n" + sql)
        client.stdin.close()
        client.stdin = None
        self.addCleanup(client.communicate)
        self.addCleanup(psql, "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                              "WHERE application_name = 'concurrent'")
        return client

    def wait_for(self, condition):
        for _ in range(300):
            if psql(f'SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE {condition})') == 't':
                return
            time.sleep(0.1)
        self.fail(f'never happened: {condition}')

    def test_a_busy_table_rolls_everything_back(self):
        self.session('BEGIN; SELECT count(*) FROM hub.game_stat_latest; SELECT pg_sleep(60);')
        self.wait_for("application_name = 'concurrent' AND wait_event = 'PgSleep'")
        self.assert_refused('busy', HS_DATA_COMPACT_SWAP_ATTEMPTS='1')

    def test_between_attempts_reads_work_writes_wait_and_the_swap_is_retried(self):
        before = rows(self.kept)
        self.session('BEGIN; SELECT count(*) FROM hub.game_stat_latest; SELECT pg_sleep(6);')
        self.wait_for("application_name = 'concurrent' AND wait_event = 'PgSleep'")
        compact = subprocess.Popen([str(SCRIPT), 'compact'], env=ENV, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.wait_for("application_name = 'hsdp-statistics-retention' AND wait_event = 'PgSleep'")
        self.assertEqual('8', psql('SELECT count(*) FROM analytics.game_stat_rows'))
        self.assertIn('lock timeout', psql("SET lock_timeout = '100ms'; DELETE FROM analytics.game_stat_rows",
                                           fail=True))
        output, errors = compact.communicate(timeout=60)
        self.assertEqual(0, compact.returncode, output + errors)
        self.assertEqual(before, rows())

    def test_a_history_request_in_flight_is_not_killed_by_the_swap(self):
        # statisticHistory locks snapshots, then rows. The swap must take them in that order.
        reader = self.session("""DO $$ BEGIN
            PERFORM 1 FROM analytics.game_stat_snapshots LIMIT 1;
            PERFORM set_config('application_name', 'concurrent-holding', false);
            FOR i IN 1..600 LOOP
                EXIT WHEN EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted);
                PERFORM pg_sleep(0.05);
            END LOOP;
            PERFORM pg_sleep(1.2);  -- longer than deadlock_timeout, so this session is the victim
            PERFORM 1 FROM analytics.game_stat_rows LIMIT 1;
        END $$; SELECT 'answered';""")
        self.wait_for("application_name = 'concurrent-holding'")
        retention('compact')
        output, errors = reader.communicate(timeout=60)
        self.assertEqual('answered', output.strip(), errors)


class DropOld(Fixture):
    def test_without_a_copy_there_is_nothing_to_drop(self):
        add_snapshot('fresh', AS_OF)
        self.assertIn('nothing to drop', retention('drop-old', fail=True))
        self.assertEqual('2', psql('SELECT count(*) FROM analytics.game_stat_rows'))


class Schedule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader('run_scheduled_sync', str(ROOT / 'scripts/run-scheduled-sync'))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        cls.sync = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.sync)

    def test_every_import_thins_statistics_last(self):
        self.assertEqual(['statistics-retention.py', 'thin'], self.sync.STEPS['import'][-1])

    def test_compact_is_a_separate_manual_job(self):
        self.assertEqual([['statistics-retention.py', 'compact']], self.sync.STEPS['compact'])

    def test_catch_up_is_the_shadow_sync_with_a_longer_budget(self):
        self.assertEqual([['sync-shadow.php']], self.sync.STEPS['shadow'])
        self.assertEqual([['sync-shadow.php', '--catch-up']], self.sync.STEPS['catch-up'])
        self.assertGreater(self.sync.RUN_TIMEOUT['catch-up'], self.sync.RUN_TIMEOUT['shadow'])

    def test_every_job_has_a_budget_and_existing_executables(self):
        self.assertEqual(set(self.sync.STEPS), set(self.sync.RUN_TIMEOUT))
        for steps in self.sync.STEPS.values():
            for script, *_ in steps:
                self.assertTrue(os.access(ROOT / 'scripts' / script, os.X_OK), script)


if __name__ == '__main__':
    unittest.main(verbosity=2)
