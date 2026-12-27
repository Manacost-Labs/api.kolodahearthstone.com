#!/usr/bin/env python3
"""The catalogue merge of sync-shadow.php against a throwaway PostgreSQL.

Runs the real SQL taken from the PHP file. Starts its own disposable container
(no volumes, no ports, no network) from the image pinned in
platform/postgres/docker-compose.yml. Needs docker; no credentials.
"""
import os
from pathlib import Path
import re
import subprocess
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOCKER = os.environ.get('DOCKER', 'docker').split()
CONTAINER = f'hs-catalog-merge-test-{os.getpid()}'
IMAGE = re.search(r'image: (postgres:\S+)', (ROOT / 'postgres/docker-compose.yml').read_text())[1]
MERGE = re.search(r'DO \$merge\$.*?\$merge\$;', (ROOT / 'scripts/sync-shadow.php').read_text(), re.DOTALL)[0]


def psql(sql, fail=False):
    result = subprocess.run(
        [*DOCKER, 'exec', '-i', CONTAINER, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
         '-U', 'platform', '-d', 'hs_data'], input=sql, text=True, capture_output=True, timeout=120)
    if fail:
        if result.returncode == 0:
            raise AssertionError('expected the statement to fail')
        return result.stderr
    if result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


def merge(fail=False):
    return psql(f'BEGIN; SET LOCAL session_replication_role = replica;\n{MERGE}\nCOMMIT;', fail)


def stage(table, columns, *rows):
    """Load one source table the way pgloader does: same shape, its own rows."""
    psql(f'CREATE TABLE catalog_stage.{table} (LIKE catalog.{table} INCLUDING DEFAULTS);'
         + ''.join(f'INSERT INTO catalog_stage.{table} ({columns}) VALUES ({row});' for row in rows))


def setUpModule():
    subprocess.run([*DOCKER, 'run', '-d', '--name', CONTAINER, '--network', 'none',
                    '-e', 'POSTGRES_USER=platform', '-e', 'POSTGRES_PASSWORD=ci-only',
                    '-e', 'POSTGRES_DB=hs_data', IMAGE], check=True, stdout=subprocess.DEVNULL)
    unittest.addModuleCleanup(subprocess.run, [*DOCKER, 'rm', '-fv', CONTAINER],
                              stdout=subprocess.DEVNULL)
    for _ in range(60):
        # Only the final server accepts TCP; the init-phase one does not.
        probe = subprocess.run([*DOCKER, 'exec', CONTAINER, 'psql', '-h', '127.0.0.1', '-U', 'platform',
                                '-d', 'hs_data', '-tAc', 'SELECT 1'], capture_output=True)
        if probe.returncode == 0:
            break
        time.sleep(1)


class CatalogMerge(unittest.TestCase):
    def setUp(self):
        # The shapes and unique keys of the mirrored tables that matter here.
        psql("""DROP SCHEMA IF EXISTS catalog CASCADE; DROP SCHEMA IF EXISTS catalog_stage CASCADE;
                CREATE SCHEMA catalog; CREATE SCHEMA catalog_stage;
                CREATE TABLE catalog.battlegrounds_heroes (card_id text PRIMARY KEY, dbf bigint NOT NULL UNIQUE, name_ru text);
                CREATE TABLE catalog.constructed_cards (LIKE catalog.battlegrounds_heroes INCLUDING ALL);
                CREATE TABLE catalog.cards (id bigint PRIMARY KEY, card_id text NOT NULL UNIQUE);
                CREATE TABLE catalog.catalog_card_versions (id bigint PRIMARY KEY, card_id text NOT NULL);""")

    def test_a_card_that_got_its_permanent_id_replaces_the_provisional_one(self):
        for table in ('battlegrounds_heroes', 'constructed_cards'):
            with self.subTest(table):
                self.setUp()
                psql(f"""INSERT INTO catalog.{table} VALUES
                         ('blizzard:136099', 136099, 'Главарь Ванесса'), ('BG20_HERO_100', 1, 'Прежний')""")
                stage(table, 'card_id, dbf, name_ru',
                      "'BG37_HERO_300', 136099, 'Главарь Ванесса'", "'BG20_HERO_100', 1, 'Прежний'")
                merge()
                self.assertEqual('BG20_HERO_100|1\nBG37_HERO_300|136099',
                                 psql(f'SELECT card_id, dbf FROM catalog.{table} ORDER BY 1'))

    def test_a_row_recreated_under_a_new_surrogate_id_replaces_the_old_one(self):
        psql("INSERT INTO catalog.cards VALUES (1, 'A'), (2, 'B')")
        stage('cards', 'id, card_id', "1, 'A'", "3, 'B'")
        merge()
        self.assertEqual('1|A\n3|B', psql('SELECT * FROM catalog.cards ORDER BY 1'))

    def test_changed_rows_are_updated_and_unchanged_rows_are_not_rewritten(self):
        psql("INSERT INTO catalog.battlegrounds_heroes VALUES ('A', 1, 'a'), ('B', 2, 'b'), ('GONE', 3, 'c')")
        before = psql("SELECT xmin FROM catalog.battlegrounds_heroes WHERE card_id = 'A'")
        stage('battlegrounds_heroes', 'card_id, dbf, name_ru', "'A', 1, 'a'", "'B', 2, 'новое'", "'NEW', 4, 'd'")
        merge()
        self.assertEqual('A|1|a\nB|2|новое\nNEW|4|d',
                         psql('SELECT * FROM catalog.battlegrounds_heroes ORDER BY 1'))
        self.assertEqual(before, psql("SELECT xmin FROM catalog.battlegrounds_heroes WHERE card_id = 'A'"))

    def test_keyless_catalog_keeps_backup_readers_compatible(self):
        psql("CREATE TABLE catalog.backup_sample (name text, note jsonb);"
             "INSERT INTO catalog.backup_sample VALUES ('old', 'null')")
        # Duplicates are part of the source snapshot when there is no key.
        stage('backup_sample', 'name, note', "'new', '{}'", "'new', '{}'", "'another', NULL")
        locks = psql(f"""BEGIN;
            SET LOCAL session_replication_role = replica;
            {MERGE}
            SELECT count(*) FROM pg_locks WHERE pid=pg_backend_pid()
              AND relation='catalog.backup_sample'::regclass
              AND mode='AccessExclusiveLock';
            COMMIT;""")
        self.assertEqual('0', locks)
        self.assertEqual('another|1\nnew|2', psql(
            'SELECT name, count(*) FROM catalog.backup_sample GROUP BY name ORDER BY name'))
        psql('DELETE FROM catalog_stage.backup_sample')
        merge()
        self.assertEqual('0', psql('SELECT count(*) FROM catalog.backup_sample'))

    def test_a_failed_insert_keeps_the_previous_keyless_snapshot(self):
        psql("CREATE TABLE catalog.backup_sample (value integer CHECK (value > 0));"
             "INSERT INTO catalog.backup_sample VALUES (42)")
        stage('backup_sample', 'value', '41', '-1')
        self.assertIn('check constraint', merge(fail=True))
        self.assertEqual('42', psql('SELECT value FROM catalog.backup_sample'))

    def test_card_history_keeps_versions_that_left_the_source(self):
        psql("INSERT INTO catalog.catalog_card_versions VALUES (1, 'A'), (2, 'A')")
        stage('catalog_card_versions', 'id, card_id', "2, 'A'", "3, 'A'", "4, 'B'")
        merge()
        self.assertEqual('1\n2\n3\n4', psql('SELECT id FROM catalog.catalog_card_versions ORDER BY 1'))

    def test_two_live_cards_swapping_a_dbf_abort_the_merge_untouched(self):
        # A known limit: it must fail as a whole, never half-applied.
        psql("INSERT INTO catalog.battlegrounds_heroes VALUES ('A', 1, 'a'), ('B', 2, 'b'), ('GONE', 3, 'c')")
        stage('battlegrounds_heroes', 'card_id, dbf, name_ru', "'A', 2, 'a'", "'B', 1, 'b'")
        self.assertIn('duplicate key value', merge(fail=True))
        self.assertEqual('A|1\nB|2\nGONE|3', psql('SELECT card_id, dbf FROM catalog.battlegrounds_heroes ORDER BY 1'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
