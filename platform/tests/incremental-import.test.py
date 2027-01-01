#!/usr/bin/env python3
"""Execute the importers' actual SQL against an explicitly isolated PG fixture.

Requires an existing disposable container labelled
manacost.task=incremental-import-20260906, network=none, no volumes/ports,
and tmpfs PGDATA. Never accepts a production database URL or credentials.
"""
import argparse
import csv
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--container', required=True)
parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
args, test_args = parser.parse_known_args()
if args.container != 'hs-incremental-fixture-20260906':
    parser.error('only the explicitly named disposable fixture is accepted')
info = json.loads(subprocess.check_output(
    ['sudo', '-n', 'docker', 'inspect', args.container], text=True))[0]
if not (info['Config'].get('Labels', {}).get('manacost.task') == 'incremental-import-20260906'
        and info['HostConfig']['NetworkMode'] == 'none'
        and not info['Mounts'] and not info['HostConfig'].get('PortBindings')
        and '/var/lib/postgresql/data' in info['HostConfig'].get('Tmpfs', {})
        and info['HostConfig']['Memory'] > 0):
    parser.error('fixture isolation checks failed')
CONTAINER = info['Id']


def psql(sql, fail=False):
    result = subprocess.run(
        ['sudo', '-n', 'docker', 'exec', '-i', CONTAINER,
         'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres'],
        input=sql, text=True, capture_output=True, timeout=60)
    if not fail and result.returncode:
        raise AssertionError(result.stderr)
    if fail and result.returncode == 0:
        raise AssertionError('expected import failure')
    return result.stdout.strip()


def blocks(name):
    return re.findall(r"<<<'SQL'\n(.*?)\nSQL", (args.root / 'scripts' / name).read_text(), re.S)


def copy_rows(rows):
    # Match PHP fputcsv: null is unquoted empty; an empty string is not used
    # by these synthetic fixtures. JSON and embedded line breaks use CSV quoting.
    out = io.StringIO()
    csv.writer(out, lineterminator='\n').writerows(rows)
    return out.getvalue() + '\\.\n'


def raw_row(version='v1', payload=None, fetched='2026-09-06T00:00:00Z', state='ok'):
    return ['fixture-source', version, fetched, state,
            json.dumps({'value': 1} if payload is None else payload), 'f']


def snapshot(key='snapshot-a', version='v1', fetched='2026-09-06T00:00:00Z'):
    return [key, 'fixture-stats', version, 'constructed_cards', 'card',
            'standard', 'legend', 'day', 'default', 'all', 'test-patch',
            'https://example.invalid/stats', fetched, '{}']


def row(key='card-a', snap='snapshot-a', name='Fixture card', rate='51.123456', metrics=None):
    return [snap, key, 'card', key, 123, name, 'Карта', 'MAGE', None,
            1000, rate, None, '15.234567', None, '0.1234567',
            None, None, json.dumps({'x': 1} if metrics is None else metrics)]


def run_raw(rows, fail=False):
    parts = blocks('import-datasets.php')
    assert len(parts) == 2
    return psql(parts[0] + '\n' + copy_rows(rows) + parts[1] + '\nCOMMIT;', fail)


def run_stats(snapshots, rows, fail=False):
    parts = blocks('import-statistics.php')
    assert len(parts) == 3
    return psql('BEGIN;\n' + parts[0] + '\n' + copy_rows(snapshots) + parts[1] + '\n'
                + copy_rows(rows) + parts[2] + '\nCOMMIT;', fail)


def result(source):
    return json.loads(psql("SELECT jsonb_build_object('read',rows_read,'written',rows_written,"
                          "'details',details) FROM platform.sync_runs WHERE source_id='"
                          + source + "' ORDER BY id DESC LIMIT 1"))


def state(table, order):
    return json.loads(psql(f'SELECT coalesce(jsonb_agg(t ORDER BY {order}),\'[]\') '
                          f'FROM (SELECT *,xmin::text AS row_version FROM {table}) t'))


class IncrementalImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        psql('DROP SCHEMA IF EXISTS hub,analytics,raw,platform,catalog CASCADE;')
        psql((args.root / 'sql/001_platform.sql').read_text())
        stats = (args.root / 'sql/004_game_statistics.sql').read_text()
        schema = stats[:stats.index('CREATE OR REPLACE VIEW hub.data_overview')]
        psql('CREATE SCHEMA hub;\n' + schema + 'COMMIT;')
        psql("INSERT INTO platform.data_sources(source_id,source_kind,display_name,target_schema) "
             "VALUES ('statistics-normalized','json','fixture','analytics');")

    def setUp(self):
        psql('TRUNCATE analytics.game_stat_rows,analytics.game_stat_snapshots,raw.datasets,platform.sync_runs RESTART IDENTITY CASCADE;')

    def test_raw_identical_does_not_rewrite_or_fake_write_count(self):
        run_raw([raw_row()])
        before = state('raw.datasets', 'source_id')
        checked = psql("SELECT last_synced_at FROM platform.data_sources WHERE source_id='parser-json'")
        run_raw([raw_row()])
        self.assertEqual(before, state('raw.datasets', 'source_id'))
        self.assertEqual(0, result('parser-json')['written'])
        self.assertEqual(1, result('parser-json')['details']['rows_unchanged'])
        self.assertNotEqual(checked, psql("SELECT last_synced_at FROM platform.data_sources WHERE source_id='parser-json'"))

    def test_raw_same_version_correction_nulls_and_history(self):
        run_raw([raw_row()])
        run_raw([raw_row(payload={'value': 2}, fetched=None, state=None)])
        actual = state('raw.datasets', 'source_id')[0]
        self.assertEqual({'value': 2}, actual['payload'])
        self.assertIsNone(actual['state'])
        self.assertIsNone(actual['fetched_at'])
        self.assertEqual(1, result('parser-json')['written'])
        run_raw([raw_row(version='v2')])
        self.assertEqual(2, len(state('raw.datasets', 'dataset_version')))

    def test_raw_json_key_order_is_not_a_change(self):
        run_raw([raw_row(payload={'a': 1, 'b': 2})])
        before = state('raw.datasets', 'source_id')
        run_raw([raw_row(payload={'b': 2, 'a': 1})])
        self.assertEqual(before, state('raw.datasets', 'source_id'))

    def test_raw_existing_version_reactivation_keeps_latest_selection(self):
        for fetched in ['2026-09-06T00:00:00Z', None]:
            run_raw([raw_row(version='v1', fetched=fetched)])
            run_raw([raw_row(version='v2', fetched=fetched)])
            run_raw([raw_row(version='v1', fetched=fetched)])
            selected = psql('SELECT dataset_version FROM raw.datasets ORDER BY fetched_at DESC NULLS LAST, imported_at DESC LIMIT 1')
            self.assertEqual('v1', selected)
            before = state('raw.datasets', 'dataset_version')
            run_raw([raw_row(version='v1', fetched=fetched)])
            after = state('raw.datasets', 'dataset_version')
            if fetched is None:
                # Existing API uses imported_at for sources without fetched_at.
                self.assertNotEqual(before[0]['imported_at'], after[0]['imported_at'])
            else:
                self.assertEqual(before, after)
            psql('TRUNCATE raw.datasets')

    def test_streamer_history_inserts_only_gaps_and_never_promotes_or_rewrites(self):
        def publication(tick, version, history='t', source='hsreplay_streamer_decks'):
            return [source, version, f'2026-09-06T00:{tick:02d}:00Z', 'ok',
                    json.dumps({'version': version}), history]

        live = publication(45, 'live', 'f')
        run_raw([publication(0, 'old', 'f'), live])
        before = state('raw.datasets', 'dataset_version')
        replay = [live, publication(0, 'old'), publication(0, 'ambiguous'),
                  publication(15, 'gap'), publication(30, 'another'),
                  publication(31, 'old'), publication(45, 'tie'), publication(50, 'future'),
                  publication(1, 'other', source='another-source')]
        run_raw(replay)
        checked = state('raw.datasets', 'dataset_version')
        self.assertEqual({'gap', 'another', 'live', 'old'}, {r['dataset_version'] for r in checked})
        self.assertEqual(before, [r for r in checked if r['dataset_version'] in {'old', 'live'}])
        self.assertEqual(2, result('parser-json')['details']['history_written'])
        self.assertEqual(2, result('parser-json')['written'])
        self.assertEqual(len(replay), result('parser-json')['read'])
        self.assertEqual('live', psql('SELECT dataset_version FROM raw.datasets '
                                     'ORDER BY fetched_at DESC NULLS LAST, imported_at DESC LIMIT 1'))
        run_raw(replay)
        self.assertEqual(checked, state('raw.datasets', 'dataset_version'))
        self.assertEqual(0, result('parser-json')['written'])
        self.assertEqual(0, result('parser-json')['details']['history_written'])
        self.assertEqual(len(replay), result('parser-json')['details']['rows_unchanged'])

    def test_streamer_history_needs_a_valid_later_live_publication_in_the_same_batch(self):
        row = ['hsreplay_streamer_decks', 'history', '2026-09-06T00:00:00Z', 'ok', '{}', 't']
        newer = [row[0], 'live', '2026-09-06T00:15:00Z', 'ok', '{}', 'f']
        run_raw([row])
        self.assertEqual([], state('raw.datasets', 'source_id'))
        run_raw([newer, row, raw_row(version=None)], fail=True)
        self.assertEqual([], state('raw.datasets', 'source_id'))
        newer[3] = 'fetch_error'
        run_raw([row, newer])
        self.assertEqual(['live'], [r['dataset_version'] for r in state('raw.datasets', 'source_id')])
        newer[3] = 'ok'
        row[3] = 'partial'
        run_raw([row, newer])
        self.assertEqual(['live'], [r['dataset_version'] for r in state('raw.datasets', 'source_id')])

    def test_raw_failure_rolls_back_all_changes(self):
        run_raw([raw_row()])
        before = state('raw.datasets', 'source_id')
        run_raw([raw_row(payload={'value': 3}), raw_row(version=None)], fail=True)
        self.assertEqual(before, state('raw.datasets', 'source_id'))
        self.assertEqual('1', psql('SELECT count(*) FROM platform.sync_runs'))

    def test_stats_identical_precision_and_freshness(self):
        run_stats([snapshot()], [row(), row('card-b')])
        before = state('analytics.game_stat_rows', 'entity_key')
        snap = state('analytics.game_stat_snapshots', 'id')[0]
        run_stats([snapshot()], [row(), row('card-b')])
        self.assertEqual(before, state('analytics.game_stat_rows', 'entity_key'))
        self.assertEqual(0, result('statistics-normalized')['written'])
        self.assertEqual(2, result('statistics-normalized')['details']['rows_unchanged'])
        self.assertEqual(0, result('statistics-normalized')['details']['rows_deleted'])
        after = state('analytics.game_stat_snapshots', 'id')[0]
        self.assertEqual(snap['id'], after['id'])
        self.assertNotEqual(snap['imported_at'], after['imported_at'])

    def test_stats_same_version_changes_all_fields_and_retains_history(self):
        run_stats([snapshot(), snapshot('history', 'old')], [row(), row('old-card', 'history')])
        old = state('analytics.game_stat_rows', 'entity_key')[1]
        changed = row(metrics={'corrected': True}, rate=None)
        changed[3:17] = [None, None, 'new', None, None, 'S', None, None, '0.0', None, '4.123456', None, 'image', 'url']
        run_stats([snapshot()], [changed])
        actual = state('analytics.game_stat_rows', 'entity_key')
        self.assertEqual(old, actual[1])
        self.assertEqual('new', actual[0]['name'])
        self.assertIsNone(actual[0]['win_rate'])
        self.assertEqual({'corrected': True}, actual[0]['metrics'])
        self.assertEqual(1, result('statistics-normalized')['written'])

    def test_stats_delete_only_missing_entities_in_imported_snapshots(self):
        run_stats([snapshot(), snapshot('other','other')],
                  [row(), row('delete-me'), row('protected','other')])
        run_stats([snapshot()], [row(), row('new-card')])
        actual = state('analytics.game_stat_rows', 'entity_key')
        self.assertEqual(['card-a','new-card','protected'], [x['entity_key'] for x in actual])
        report = result('statistics-normalized')
        self.assertEqual(1, report['written'])
        self.assertEqual(1, report['details']['rows_deleted'])
        self.assertEqual(1, report['details']['rows_unchanged'])

    def test_stats_empty_imported_snapshot_does_not_clear_other_snapshots(self):
        run_stats([snapshot(), snapshot('other','other')], [row(), row('protected','other')])
        run_stats([snapshot(), snapshot('other','other')], [row('protected','other')])
        self.assertEqual(['protected'], [x['entity_key'] for x in state('analytics.game_stat_rows','entity_key')])

    def test_stats_failure_rolls_back_deletes_updates_and_freshness(self):
        run_stats([snapshot()], [row(), row('keep-me')])
        before = state('analytics.game_stat_rows','entity_key')
        snapshots = state('analytics.game_stat_snapshots','id')
        invalid = row('broken'); invalid[2] = None
        run_stats([snapshot()], [row(name='changed'), invalid], fail=True)
        self.assertEqual(before, state('analytics.game_stat_rows','entity_key'))
        self.assertEqual(snapshots, state('analytics.game_stat_snapshots','id'))
        self.assertEqual('1', psql('SELECT count(*) FROM platform.sync_runs'))

    def test_stats_duplicate_keys_are_stable_and_counted_once(self):
        run_stats([snapshot()], [row(name='first'), row(name='second')])
        before = state('analytics.game_stat_rows','entity_key')
        run_stats([snapshot()], [row(name='first'), row(name='second')])
        self.assertEqual('first', before[0]['name'])
        self.assertEqual(before, state('analytics.game_stat_rows','entity_key'))
        report = result('statistics-normalized')
        self.assertEqual(2, report['read'])
        self.assertEqual(1, report['details']['rows_deduplicated'])
        self.assertEqual(1, report['details']['rows_unchanged'])

    def test_full_php_importers_and_completion_reports(self):
        # Adapt only private test copies' I/O boundaries. The importer bodies,
        # normalization, COPY streams, transaction SQL and report parsing run unchanged.
        with tempfile.TemporaryDirectory(prefix='hsdp-import-test-') as temporary:
            root = Path(temporary)
            data = root / 'datasets'; data.mkdir()
            (root / 'cards.json').write_text('{"cards": []}')
            for name in ['sync-context.php', 'statistics-normalizer.php', 'streamer-dataset-history.php']:
                (root / name).write_text((args.root / 'scripts' / name).read_text())
            target = """
function %s(): array {
    $process = proc_open(
        ['/usr/bin/sudo', '-n', 'docker', 'exec', '-i', '-e',
         'PGAPPNAME=' . syncApplicationName(), '%s',
         'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres'],
        [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes
    );
    return [$process, $pipes];
}
"""
            for name, function in [('import-datasets.php', 'openTarget'),
                                   ('import-statistics.php', None)]:
                code = (args.root / 'scripts' / name).read_text()
                if function:
                    needle = f'function {function}(): array'
                    self.assertEqual(1, code.count(needle))
                    code = code.replace(needle, f'function unused_{function}(): array')
                code = code.replace("'/srv/hs-data-api/data/datasets'", repr(str(data)))
                code = code.replace("'/srv/hs-data-api/data/hearthstonejson.cards.ruRU.json'", repr(str(root / 'cards.json')))
                if name == 'import-statistics.php':
                    needle = 'function statistics_fetch_firestone_heroes('
                    self.assertEqual(1, code.count(needle))
                    code = code.replace(needle, 'function unused_statistics_fetch_firestone_heroes(')
                    code += "\nfunction statistics_fetch_firestone_heroes(int $p, array $c): array { throw new RuntimeException('offline fixture'); }\n"
                (root / name).write_text(code + (target % (function, CONTAINER) if function else ''))
            payload = {'dataset_version': 'same-version', 'fetched_at': '2026-09-06T00:00:00Z',
                       'data': {'structured': {'type': 'arena_card_tiers',
                           'cards': [{'id': 'FULL_001', 'name': 'Карта', 'win_rate': 53.234567}]}}}
            source = data / 'firestone_arena_cards_normal.json'
            source.write_text(json.dumps(payload))
            def publish(fail=False):
                completed = subprocess.run(['php', str(root / 'import-datasets.php'), '--with-statistics'],
                                           text=True, capture_output=True, timeout=30)
                self.assertEqual(fail, completed.returncode != 0, completed.stderr)
                if not fail:
                    return json.loads(completed.stdout.splitlines()[-1])

            for repeat in range(2):
                report = publish()
                self.assertEqual(1 - repeat, report['rows_written'])
                self.assertEqual(repeat, report['rows_unchanged'])
                self.assertEqual('1', psql('SELECT count(*) FROM analytics.game_stat_rows'))
                self.assertEqual(1 - repeat, result('statistics-normalized')['written'])
                self.assertEqual('1', psql("SELECT count(DISTINCT completed_at) FROM platform.sync_runs "
                                          "WHERE id IN (SELECT max(id) FROM platform.sync_runs GROUP BY source_id)"))
            previous = state('raw.datasets', 'source_id')
            payload['data']['structured']['cards'][0]['win_rate'] = 999999999
            source.write_text(json.dumps(payload))
            publish(fail=True)
            self.assertEqual(previous, state('raw.datasets', 'source_id'))
            payload['data']['structured']['cards'][0]['win_rate'] = 55.678912
            source.write_text(json.dumps(payload))
            self.assertEqual(1, publish()['rows_written'])
            self.assertEqual(1, result('statistics-normalized')['written'])
            self.assertEqual('55.6789', psql("SELECT win_rate FROM analytics.game_stat_rows"))

            # Keep current bytes and a bounded overlap, as written by the Phoenix publisher.
            from datetime import datetime, timezone
            from hashlib import sha256

            source_id = 'hsreplay_streamer_decks'
            history = root / '.phoenix' / 'streamer-history'
            history.mkdir(parents=True)
            now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=123456)

            def publication(offset, damage=None):
                from datetime import timedelta
                observed = now + timedelta(minutes=offset)
                stamp = observed.isoformat()
                structured = {'type': source_id, 'fetched_at': stamp, 'formats': {
                    key: {'format_type': fmt, 'state': 'ok', 'fetched_at': stamp,
                          'rows': int(key == 'standard')}
                    for key, fmt in [('standard', 'FT_STANDARD'), ('wild', 'FT_WILD'),
                                     ('brawl', 'TAVERN_BRAWL')]},
                    'rows': [{'format': 'standard', 'id': 'example'}]}
                document = {'source_id': source_id, 'fetched_at': stamp, 'state': 'ok',
                            'backend': 'phoenix', 'http_status': 200, 'data': {'structured': structured}}
                if damage:
                    damage(document)
                raw = json.dumps(document).encode()
                sha = sha256(raw).hexdigest()
                path = history / f'{observed:%Y%m%dT%H%M%S%fZ}.{sha}.json'
                path.write_bytes(raw)
                return path, sha

            def refresh():
                r = subprocess.run(['php', str(root / 'import-datasets.php')], text=True,
                                   capture_output=True, timeout=30, check=False)
                self.assertEqual(0, r.returncode, r.stderr)
                return json.loads(r.stdout.splitlines()[-1])

            live, version = publication(0)
            (data / f'{source_id}.json').write_bytes(live.read_bytes())
            older, expected = publication(-15)
            bad, _ = publication(-30)
            bad.write_bytes(b'{')
            publication(-45, lambda d: d.update(state='partial'))
            publication(-60, lambda d: d['data']['structured']['formats']['wild'].update(rows=2))
            publication(-75, lambda d: d['data']['structured']['formats']['brawl'].update(kept_previous=True))
            publication(15)
            publication(-90, lambda d: d.update(source_id='other'))
            summary = refresh()
            self.assertEqual((2, 1, 1), (summary['rows_written'], summary['history_written'],
                                         summary['rows_unchanged']))
            before = state('raw.datasets', 'dataset_version')
            self.assertEqual({version, expected},
                             {r['dataset_version'] for r in before if r['source_id'] == source_id})
            self.assertEqual(0, refresh()['rows_written'])
            self.assertEqual(before, state('raw.datasets', 'dataset_version'))
            # Even valid JSON with the wrong digest, an old file or a link cannot be imported.
            older.unlink()
            path, _ = publication(-15, lambda d: d.update(revised=True))
            path.replace(older)
            path, _ = publication(-31)
            saved = root / 'not-a-publication'
            path.replace(saved)
            path.symlink_to(saved)
            publication(-300)
            self.assertEqual(0, refresh()['rows_written'])
            self.assertEqual(before, state('raw.datasets', 'dataset_version'))


if __name__ == '__main__':
    unittest.main(argv=[sys.argv[0]] + test_args, verbosity=2)
