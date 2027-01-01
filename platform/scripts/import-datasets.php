#!/usr/bin/env php
<?php
declare(strict_types=1);

require_once __DIR__ . '/sync-context.php';
require_once __DIR__ . '/streamer-dataset-history.php';

const PLATFORM_DIR = __DIR__ . '/..';
const DATASET_DIR = '/srv/hs-data-api/data/datasets';

function logEvent(string $level, string $event, string $runId, array $context = []): void
{
    $record = array_merge([
        'timestamp' => gmdate('c'),
        'level' => $level,
        'event' => $event,
        'run_id' => $runId,
    ], $context);
    $stream = $level === 'error' ? STDERR : STDOUT;
    fwrite($stream, json_encode($record, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR) . PHP_EOL);
}

function openTarget(): array
{
    $composeDir = PLATFORM_DIR . '/postgres';
    $process = proc_open(
        [
            '/usr/bin/sudo',
            '-n',
            'docker',
            'compose',
            '--project-directory',
            $composeDir,
            '-f',
            $composeDir . '/docker-compose.yml',
            'exec',
            '-e',
            'PGAPPNAME=' . syncApplicationName(),
            '-T',
            'postgres',
            'sh',
            '-eu',
            '-c',
            'psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d hs_data',
        ],
        [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes,
        null,
        null,
        ['bypass_shell' => true],
    );
    if (!is_resource($process)) {
        throw new RuntimeException('Unable to start PostgreSQL import process');
    }
    return [$process, $pipes];
}

function writeCsvRow($stream, array $row): void
{
    $temporary = fopen('php://temp', 'w+');
    if ($temporary === false) {
        throw new RuntimeException('Unable to create CSV buffer');
    }
    fputcsv($temporary, $row, ',', '"', '');
    rewind($temporary);
    stream_copy_to_stream($temporary, $stream);
    fclose($temporary);
}

$withStatistics = in_array('--with-statistics', $argv, true);
if ($withStatistics) {
    require_once __DIR__ . '/import-statistics.php';
    $snapshotCsv = tmpfile();
    $rowCsv = tmpfile();
    if (!$snapshotCsv || !$rowCsv) {
        throw new RuntimeException('Unable to stage statistics');
    }
    $cards = statistics_cards_index();
    $normalizedSources = [];
    $snapshotCount = $rowCount = 0;
}

$files = glob(DATASET_DIR . '/*.json') ?: [];
sort($files, SORT_STRING);
$runId = bin2hex(random_bytes(8));
if ($files === []) {
    logEvent('error', 'dataset_import_failed', $runId, ['error_code' => 'no_datasets']);
    exit(1);
}

try {
    logEvent('info', 'dataset_import_started', $runId, ['source_count' => count($files)]);
    [$process, $pipes] = openTarget();
    fwrite($pipes[0], <<<'SQL'
BEGIN;
CREATE TEMP TABLE dataset_import (
    source_id text,
    dataset_version text,
    fetched_at timestamptz,
    state text,
    payload jsonb,
    is_history boolean NOT NULL
) ON COMMIT DROP;
COPY dataset_import (source_id, dataset_version, fetched_at, state, payload, is_history)
FROM STDIN WITH (FORMAT csv);
SQL
    );
    fwrite($pipes[0], PHP_EOL);

    $imported = 0;
    foreach ($files as $file) {
        $json = file_get_contents($file);
        if (!is_string($json)) {
            throw new RuntimeException("Unable to read {$file}");
        }
        $payload = json_decode($json, true, flags: JSON_THROW_ON_ERROR);
        if (!is_array($payload)) {
            throw new RuntimeException("Dataset is not a JSON object: {$file}");
        }

        $sourceId = pathinfo($file, PATHINFO_FILENAME);
        $version = (string)($payload['dataset_version'] ?? hash('sha256', $json));
        $fetchedAt = isset($payload['fetched_at']) ? (string)$payload['fetched_at'] : null;
        $state = isset($payload['state']) ? (string)$payload['state'] : null;
        writeCsvRow($pipes[0], [$sourceId, $version, $fetchedAt, $state, $json, 'f']);
        if ($sourceId === STREAMER_ID) {
            foreach (streamerHistory(dirname(DATASET_DIR), $payload) as $row) {
                writeCsvRow($pipes[0], $row);
            }
        }
        if ($withStatistics) {
            // Derive both projections from exactly the bytes sent to raw.datasets.
            foreach (normalize_statistics_dataset($sourceId, $version, $payload, $cards) as $snapshot) {
                $normalizedSources[$sourceId] = true;
                [$added, $rows] = statistics_emit_snapshot($snapshotCsv, $rowCsv, $snapshot);
                $snapshotCount += $added;
                $rowCount += $rows;
            }
        }
        $imported++;
    }

    fwrite($pipes[0], "\\." . PHP_EOL);
    fwrite($pipes[0], <<<'SQL'
-- Compare actual JSONB content: a source may correct data without changing its version.
-- Pre-filter identical rows before ON CONFLICT to avoid even tuple-lock writes.
CREATE TEMP TABLE dataset_live_result ON COMMIT DROP AS
WITH written AS (
    INSERT INTO raw.datasets AS target (source_id, dataset_version, fetched_at, state, payload)
    SELECT incoming.source_id, incoming.dataset_version, incoming.fetched_at,
           incoming.state, incoming.payload
    FROM (SELECT * FROM dataset_import WHERE NOT is_history) AS incoming
    LEFT JOIN raw.datasets AS stored
      ON stored.source_id = incoming.source_id
     AND stored.dataset_version = incoming.dataset_version
    WHERE stored.source_id IS NULL
       -- Sources without their own timestamp use imported_at as freshness in the API.
       OR incoming.fetched_at IS NULL
       OR (stored.fetched_at, stored.state, stored.payload)
          IS DISTINCT FROM (incoming.fetched_at, incoming.state, incoming.payload)
       OR EXISTS (
           -- Re-selecting a previously stored version must preserve the latest-view tie-break.
           SELECT 1 FROM raw.datasets AS sibling
           WHERE sibling.source_id = stored.source_id
             AND sibling.dataset_version <> stored.dataset_version
             AND sibling.fetched_at IS NOT DISTINCT FROM stored.fetched_at
             AND sibling.imported_at >= stored.imported_at
       )
    ON CONFLICT (source_id, dataset_version) DO UPDATE SET
        fetched_at = EXCLUDED.fetched_at,
        state = EXCLUDED.state,
        payload = EXCLUDED.payload,
        imported_at = now()
    RETURNING 1
)
SELECT count(*) AS rows_written FROM written;

-- Run after the authoritative upsert. History is insert-only. It can neither
-- resurrect a previous version at the same instant nor become the newest row.
CREATE TEMP TABLE streamer_history_result ON COMMIT DROP AS
WITH written AS (
    INSERT INTO raw.datasets (source_id, dataset_version, fetched_at, state, payload)
    SELECT h.source_id, h.dataset_version, h.fetched_at, h.state, h.payload
    FROM dataset_import AS h
    WHERE h.is_history AND h.source_id = 'hsreplay_streamer_decks' AND h.state = 'ok'
      AND EXISTS (
          SELECT 1 FROM dataset_import AS live
          WHERE NOT live.is_history AND live.source_id = h.source_id
            AND live.state = 'ok' AND live.fetched_at > h.fetched_at
            AND h.fetched_at >= live.fetched_at - interval '2 hours'
      )
      AND NOT EXISTS (
          SELECT 1 FROM raw.datasets AS existing
          WHERE existing.source_id = h.source_id AND existing.fetched_at = h.fetched_at
      )
    ON CONFLICT (source_id, dataset_version) DO NOTHING
    RETURNING 1
)
SELECT count(*) AS history_written FROM written;

CREATE TEMP TABLE dataset_import_result ON COMMIT DROP AS
SELECT rows_written + history_written AS rows_written, history_written
FROM dataset_live_result CROSS JOIN streamer_history_result;

UPDATE platform.data_sources
SET last_synced_at = now(), updated_at = now()
WHERE source_id = 'parser-json';

INSERT INTO platform.sync_runs (
    source_id, completed_at, state, rows_read, rows_written, details
)
SELECT
    'parser-json', now(), 'ok', (SELECT count(*) FROM dataset_import), rows_written,
    jsonb_build_object(
        'mode', 'snapshot',
        'write_policy', 'changed_content',
        'history_written', history_written,
        'rows_unchanged', (SELECT count(*) FROM dataset_import) - rows_written
    )
FROM dataset_import_result;
SELECT jsonb_build_object(
    'rows_written', rows_written,
    'history_written', history_written,
    'rows_unchanged', (SELECT count(*) FROM dataset_import) - rows_written
) FROM dataset_import_result;
SQL
    );
    fwrite($pipes[0], PHP_EOL);
    if ($withStatistics) {
        statistics_finish($pipes[0], $snapshotCsv, $rowCsv, $cards, $normalizedSources,
                          $snapshotCount, $rowCount, $runId);
    }
    fwrite($pipes[0], "COMMIT;\n");
    fclose($pipes[0]);

    $stdout = stream_get_contents($pipes[1]);
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    $exitCode = proc_close($process);
    if ($exitCode !== 0) {
        throw new RuntimeException('PostgreSQL dataset import failed');
    }
    $reports = explode("\n", trim((string)$stdout));
    $summary = json_decode($reports[0], true, flags: JSON_THROW_ON_ERROR);
    if ($withStatistics) {
        statistics_log('info', 'statistics_import_completed', $runId,
            json_decode($reports[1], true, flags: JSON_THROW_ON_ERROR));
    }
    logEvent('info', 'dataset_import_completed', $runId, array_merge(
        ['source_count' => $imported], $summary
    ));
} catch (Throwable $exception) {
    logEvent('error', 'dataset_import_failed', $runId, [
        'error_code' => 'import_failed',
        'error_message' => $exception->getMessage(),
    ]);
    exit(1);
}
