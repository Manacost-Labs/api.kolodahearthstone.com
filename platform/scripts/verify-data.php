#!/usr/bin/env php
<?php
declare(strict_types=1);

require_once __DIR__ . '/sync-context.php';
require_once __DIR__ . '/analytics-verification.php';
require_once __DIR__ . '/raw-datasets-contract.php';
require_once __DIR__ . '/catalog-jobs.php';

const PLATFORM_DIR = __DIR__ . '/..';
const CATALOG_CONFIG = '/etc/api-kolodahearthstone/panel-config.php';
const ANALYTICS_DB = '/srv/hs-data-api/data/hs_parses.db';
const PRIVATE_ANALYTICS_TABLES = [
    'api_tokens', 'api_token_usage_monthly', 'retired_decks', 'archetype_snapshot_metadata',
];

function runProcess(array $command, string $stdin = ''): string
{
    $process = proc_open(
        $command,
        [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes,
        null,
        null,
        ['bypass_shell' => true],
    );
    if (!is_resource($process)) {
        throw new RuntimeException('Unable to start verification process');
    }

    fwrite($pipes[0], $stdin);
    fclose($pipes[0]);
    $stdout = stream_get_contents($pipes[1]);
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    $exitCode = proc_close($process);
    if ($exitCode !== 0) {
        throw new RuntimeException(trim((string)$stderr) ?: 'Verification process failed');
    }

    return trim((string)$stdout);
}

function targetScalar(string $sql): string
{
    $composeDir = PLATFORM_DIR . '/postgres';
    return runProcess(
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
            'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d hs_data -At',
        ],
        $sql . PHP_EOL,
    );
}

function safeIdentifier(string $identifier): string
{
    if (!preg_match('/^[A-Za-z0-9_]+$/', $identifier)) {
        throw new RuntimeException("Unsafe database identifier: {$identifier}");
    }
    return '"' . $identifier . '"';
}

function sqliteScalar(string $sql, string $db = ANALYTICS_DB): string
{
    return runProcess([
        '/usr/bin/sqlite3', '-readonly', '-bail', '-noheader', '-cmd', '.timeout 5000', $db, $sql,
    ]);
}

function combineAnalyticsContracts(array ...$groups): array
{
    $tables = [];
    foreach ($groups as $group) {
        if ($group === [] || !array_is_list($group)) {
            throw new RuntimeException('Invalid analytics synchronization contract');
        }
        foreach ($group as $table) {
            if (!is_string($table) || !preg_match('/^[a-z][a-z0-9_]*$/D', $table)
                || in_array($table, PRIVATE_ANALYTICS_TABLES, true) || isset($tables[$table])) {
                throw new RuntimeException('Invalid or overlapping public analytics contract');
            }
            $tables[$table] = true;
        }
    }
    return array_keys($tables);
}

function incrementalAnalyticsTables(): array
{
    // Radar emits a separate SQL fragment in the same commit, so its rows
    // and primary keys also belong in the post-commit verification.
    $groups = [];
    foreach (['stage-analytics.py', 'radar-shadow.py'] as $script) {
        $list = json_decode(runProcess([
            '/usr/bin/python3', __DIR__ . '/' . $script, '--list-tables',
        ]), true, 512, JSON_THROW_ON_ERROR);
        if (!is_array($list)) {
            throw new RuntimeException('Missing analytics synchronization contract');
        }
        $groups[] = $list;
    }
    return combineAnalyticsContracts(...$groups);
}

function analyticsSourceTables(): array
{
    $tables = array_filter(explode(PHP_EOL, sqliteScalar(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
    )));

    $tables = array_values(array_filter(
        $tables,
        static fn(string $table): bool => !in_array($table, PRIVATE_ANALYTICS_TABLES, true),
    ));
    if (!in_array('--sync-contract', $_SERVER['argv'] ?? [], true)) {
        return $tables;
    }
    // Scheduled incremental synchronization owns an explicit table contract.
    // Full/manual verification still checks every public source table.
    $contract = incrementalAnalyticsTables();
    foreach ($contract as $table) {
        if (!is_string($table) || !in_array($table, $tables, true)) {
            throw new RuntimeException('An analytics contract source table is missing');
        }
    }
    foreach (array_diff($tables, $contract) as $table) {
        fwrite(STDOUT, "WARNING: analytics.{$table}: outside incremental contract; not synchronized" . PHP_EOL);
    }
    return $contract;
}

function sourceMysql(): PDO
{
    $config = require CATALOG_CONFIG;
    return new PDO(
        $config['db']['dsn'],
        $config['db']['user'],
        $config['db']['password'],
        [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC],
    );
}

/** Only the shadow scheduler supplies the high water mark taken before staging. */
function versionWatermark(array $args): ?int
{
    $result = null;
    foreach ($args as $arg) {
        if (!str_starts_with($arg, '--catalog-through=')) {
            continue;
        }
        $value = substr($arg, strlen('--catalog-through='));
        if ($result !== null || !in_array('--sync-contract', $args, true)
            || !preg_match('/^(?:0|[1-9][0-9]*)$/D', $value) || (string)(int)$value !== $value) {
            throw new InvalidArgumentException('Invalid catalogue version watermark');
        }
        $result = (int)$value;
    }

    return $result;
}

/**
 * Return the exact length of the new tail, or null for a mismatch.
 * IDs can have gaps. Require an identical ordered prefix, including all
 * snapshot hashes, and the original high water mark on both sides.
 *
 * @param list<string> $live
 * @param list<string> $shadow
 */
function catalogVersionLag(array $live, array $shadow, ?int $start): ?int
{
    $lag = count($live) - count($shadow);
    if ($lag < 0 || ($lag > 0 && ($start === null || $shadow === []))) {
        return null;
    }
    $included = $start === null || $start === 0;
    $last = 0;
    foreach ($live as $position => $row) {
        if (!preg_match('/^([1-9][0-9]*):[a-f0-9]{64}$/D', $row, $parts)
            || (string)(int)$parts[1] !== $parts[1] || (int)$parts[1] <= $last) {
            return null;
        }
        $last = (int)$parts[1];
        if ($position < count($shadow)) {
            if ($shadow[$position] !== $row) {
                return null;
            }
            $included = $included || $start === $last;
        } elseif ($last <= $start) {
            return null;
        }
    }

    return $included ? $lag : null;
}

/** @return array{int, int, ?int} */
function compareCatalogJobs(PDO $mysql, bool $staging): array
{
    $target = $staging ? 'catalog_stage.jobs' : 'catalog.jobs';
    $text = targetScalar("SELECT id FROM {$target} ORDER BY id;");
    $shadow = $text === '' ? [] : explode("\n", $text);
    $live = $mysql->query('SELECT id FROM jobs ORDER BY id')->fetchAll(PDO::FETCH_COLUMN);
    if ($staging && !$live && targetScalar('SELECT EXISTS (SELECT 1 FROM catalog.jobs);') !== 'f') {
        throw new RuntimeException('Unexpected empty catalogue queue before merge');
    }

    return [count($live), count($shadow), catalogJobsLag($live, $shadow)];
}

function compareSchemaCounts(PDO $mysql, ?int $versionStart = null): array
{
    $mismatches = [];
    $warnings = [];
    $appendOnlyTables = [
        'battlegrounds_card_changes',
        'battlegrounds_card_import_runs',
        'constructed_import_runs',
    ];
    $sourceTotal = 0;
    $targetTotal = 0;
    $tables = $mysql->query(
        "SELECT table_name FROM information_schema.tables " .
        "WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE' ORDER BY table_name"
    )->fetchAll(PDO::FETCH_COLUMN);

    if ($versionStart !== null && !in_array('catalog_card_versions', $tables, true)) {
        $mismatches[] = 'catalog.catalog_card_versions: source table disappeared during sync';
    }
    foreach ($tables as $table) {
        if ($table === 'jobs') {
            [$liveJobs, $shadowJobs, $lag] = compareCatalogJobs($mysql, false);
            $sourceTotal += $liveJobs;
            $targetTotal += $shadowJobs;
            if ($lag === null) {
                $mismatches[] = "catalog.jobs: source={$liveJobs}, target={$shadowJobs}, queue key mismatch";
            } elseif ($lag > 0) {
                $warnings[] = "catalog.jobs: shadow lag={$lag}";
            }
            continue;
        }
        if ($table === 'catalog_card_versions') {
            // Compare keys and the immutable snapshots in one read on each side.
            // Avoid pulling card documents into PHP or writing them into logs.
            $live = $mysql->query(
                "SELECT CONCAT(id, ':', snapshot_hash) FROM catalog_card_versions ORDER BY id"
            )->fetchAll(PDO::FETCH_COLUMN);
            $text = targetScalar(
                "SELECT id::text || ':' || snapshot_hash::text FROM catalog.catalog_card_versions ORDER BY id;"
            );
            $shadow = $text === '' ? [] : explode("\n", $text);
            $sourceTotal += count($live);
            $targetTotal += count($shadow);
            $lag = catalogVersionLag($live, $shadow, $versionStart);
            if ($lag === null) {
                $mismatches[] = sprintf(
                    'catalog.catalog_card_versions: source=%d, target=%d, version prefix mismatch',
                    count($live), count($shadow),
                );
            } elseif ($lag > 0) {
                $warnings[] = "catalog.catalog_card_versions: {$lag} versions appended during sync";
            }
            unset($live, $text, $shadow);
            continue;
        }
        $quotedMysql = '`' . str_replace('`', '``', (string)$table) . '`';
        $sourceCount = (int)$mysql->query("SELECT COUNT(*) FROM {$quotedMysql}")->fetchColumn();
        $targetCount = (int)targetScalar(
            'SELECT COUNT(*) FROM catalog.' . safeIdentifier((string)$table) . ';'
        );
        $sourceTotal += $sourceCount;
        $targetTotal += $targetCount;
        if ($sourceCount !== $targetCount) {
            if (in_array((string)$table, $appendOnlyTables, true) && $targetCount <= $sourceCount) {
                $warnings[] = "catalog.{$table}: shadow lag=" . ($sourceCount - $targetCount);
            } else {
                $mismatches[] = "catalog.{$table}: source={$sourceCount}, target={$targetCount}";
            }
        }
    }

    return [$mismatches, $warnings, $sourceTotal, $targetTotal, count($tables)];
}

function analyticsSourceCount(string $table): int
{
    $value = sqliteScalar('SELECT COUNT(*) FROM ' . safeIdentifier($table) . ';');
    if (!preg_match('/^(?:0|[1-9][0-9]*)$/D', $value) || (string)(int)$value !== $value) {
        throw new RuntimeException('Missing SQLite row count');
    }
    return (int)$value;
}

function compareSqliteCounts(?array $deckPlan = null): array
{
    $mismatches = [];
    $warnings = [];
    $appendOnlyTables = [
        'archetype_deck_cards',
        'archetype_decks',
        'archetype_matchups',
        'archetype_mulligan',
        'archetype_refresh_runs',
        'archetype_snapshots',
        'archetype_time_series',
        'bg_minion_refresh_runs',
        'bg_minion_round_stats',
        'bg_minion_snapshots',
        'card_popularity_history',
        'fetch_log',
        'hsguru_archetype_history',
        // New runs, slice IDs or radar results may arrive after the read
        // snapshot. A target with more rows still fails verification.
        'hsguru_matchup_runs',
        'hsguru_matchup_slices',
        'hsguru_deck_radar_snapshots',
        'hsguru_deck_radar_observations',
        'hsguru_deck_radar_events',
    ];
    // The daily minion-statistics writer can add a snapshot or prune expired
    // detail rows between staging and this check. Either direction converges
    // on the next incremental run, so a difference is lag, not a mismatch.
    $retentionTables = [
        'bg_minion_stat_medians',
        'bg_minion_stat_positions',
        'bg_minion_stat_purchases',
        'bg_minion_stat_rounds',
        'bg_minion_stat_snapshots',
        'bg_minion_stat_summaries',
        // The HSGuru mulligan writer runs every three hours and prunes old
        // snapshots, so the same lag argument applies to its tables.
        'hsguru_class_matchups',
        'hsguru_mulligan_cards',
        'hsguru_stat_runs',
        'hsguru_stat_snapshots',
        'hsguru_stat_targets',
        // The HSReplay mulligan writer runs every three hours, re-lists its
        // deck pool daily and prunes old snapshots: same lag argument.
        'hsreplay_mulligan_cards',
        'hsreplay_mulligan_decks',
        'hsreplay_mulligan_groups',
        'hsreplay_mulligan_runs',
        'hsreplay_mulligan_snapshots',
        'hsreplay_mulligan_targets',
        // HSReplay card choices: a daily writer that prunes old snapshots.
        'hsreplay_card_choice_rows',
        'hsreplay_card_choice_runs',
        'hsreplay_card_choice_snapshots',
        'hsreplay_card_choice_targets',
        // The HSGuru streamers writer runs every five minutes, replaces the
        // live table and prunes old VODs and runs.
        'hsguru_streamer_decks',
        'hsguru_streamer_live',
        'hsguru_streamer_runs',
        'hsguru_streamer_vods',
        'hsguru_streamers',
    ];
    $sourceTotal = 0;
    $targetTotal = 0;
    $tables = analyticsSourceTables();
    $report = targetScalar(
        "BEGIN READ ONLY; SET LOCAL max_parallel_workers_per_gather=0;\n"
        . analyticsCountSql($tables, $deckPlan !== null) . "\nCOMMIT;",
    );
    $counts = analyticsTargetCounts($tables, $deckPlan, $report);
    foreach ($tables as $table) {
        $sourceCount = analyticsSourceCount($table);
        $targetCount = $counts[$table];
        $sourceTotal += $sourceCount;
        $targetTotal += $targetCount;
        if ($sourceCount !== $targetCount) {
            if (in_array($table, $retentionTables, true)
                || analyticsDeckLag($table, $deckPlan, $sourceCount, $targetCount)) {
                $warnings[] = "analytics.{$table}: shadow lag=" . ($sourceCount - $targetCount);
            } elseif (in_array($table, $appendOnlyTables, true) && $targetCount <= $sourceCount) {
                $warnings[] = "analytics.{$table}: shadow lag=" . ($sourceCount - $targetCount);
            } else {
                $mismatches[] = "analytics.{$table}: source={$sourceCount}, target={$targetCount}";
            }
        }
    }

    return [$mismatches, $warnings, $sourceTotal, $targetTotal, count($tables)];
}

function verifyPrimaryKeys(PDO $mysql, bool $native = false): array
{
    $mismatches = [];
    $sourceKeys = $mysql->query(
        "SELECT DISTINCT table_name FROM information_schema.key_column_usage " .
        "WHERE table_schema = DATABASE() AND constraint_name = 'PRIMARY'"
    )->fetchAll(PDO::FETCH_COLUMN);
    foreach ($sourceKeys as $table) {
        $exists = targetScalar(sprintf(
            "SELECT EXISTS (SELECT 1 FROM pg_constraint c " .
            "JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n ON n.oid = t.relnamespace " .
            "WHERE c.contype = 'p' AND n.nspname = 'catalog' AND t.relname = '%s');",
            str_replace("'", "''", (string)$table),
        ));
        if ($exists !== 't') {
            $mismatches[] = "catalog.{$table}: missing primary key";
        }
    }

    if ($native) {
        return $mismatches;
    }
    $sqliteTables = analyticsSourceTables();
    foreach ($sqliteTables as $table) {
        $sourceHasKey = (int)sqliteScalar(
            "SELECT COUNT(*) FROM pragma_table_info('" . str_replace("'", "''", $table) . "') WHERE pk > 0;"
        ) > 0;
        if (!$sourceHasKey) {
            continue;
        }
        $exists = targetScalar(sprintf(
            "SELECT EXISTS (SELECT 1 FROM pg_constraint c " .
            "JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n ON n.oid = t.relnamespace " .
            "WHERE c.contype = 'p' AND n.nspname = 'analytics' AND t.relname = '%s');",
            str_replace("'", "''", $table),
        ));
        if ($exists !== 't') {
            $mismatches[] = "analytics.{$table}: missing primary key";
        }
    }

    return $mismatches;
}

if (realpath($_SERVER['SCRIPT_FILENAME'] ?? '') !== __FILE__) {
    return;
}

try {
    $mysql = sourceMysql();
    if (array_slice($argv, 1) === ['--catalog-stage-jobs']) {
        [, , $lag] = compareCatalogJobs($mysql, true);
        echo $lag === null ? 'changed' : 'match', PHP_EOL;
        exit(0);
    }
    if (array_slice($argv, 1) === ['--catalog-version-boundary']) {
        $high = $mysql->query('SELECT COALESCE(MAX(id), 0) FROM catalog_card_versions')->fetchColumn();
        if ($high === false || (string)(int)$high !== (string)$high || (int)$high < 0) {
            throw new RuntimeException('Invalid catalogue version boundary');
        }
        echo $high, PHP_EOL;
        exit(0);
    }
    [$catalogMismatches, $warnings, $catalogSource, $catalogTarget, $catalogTables] = compareSchemaCounts(
        $mysql, versionWatermark($argv),
    );
    $native = targetScalar('SELECT EXISTS(SELECT FROM product.cutover);') === 't';
    if ($native) {
        $analyticsMismatches = [];
        foreach (incrementalAnalyticsTables() as $name) {
            $table = safeIdentifier($name);
            $verified = targetScalar("SELECT EXISTS (
                SELECT FROM information_schema.view_table_usage
                WHERE view_schema = 'analytics' AND view_name = '$name'
                  AND table_schema = 'product' AND table_name = '$name'
            ) AND EXISTS (
                SELECT FROM pg_constraint WHERE conrelid='product.$table'::regclass AND contype='p'
            );");
            if ($verified !== 't') {
                $analyticsMismatches[] = "Unverified product projection $name";
            }
        }
    } else {
        [$analyticsMismatches, $analyticsWarnings, $analyticsSource, $analyticsTarget, $analyticsTables] = compareSqliteCounts(analyticsDeckPlan($argv));
        $warnings = array_merge($warnings, $analyticsWarnings);
    }
    $keyMismatches = verifyPrimaryKeys($mysql, $native);

    $jsonTypeErrors = (int)targetScalar(
        "SELECT COUNT(*) FROM information_schema.columns " .
        "WHERE table_schema IN ('catalog', 'analytics') " .
        "AND (column_name LIKE '%\\_json' ESCAPE '\\' " .
        "OR column_name IN ('raw_json', 'raw_card_json', 'raw_deck_list', 'raw_deck_sideboard')) " .
        "AND data_type <> 'jsonb';"
    );
    $hubRows = (int)targetScalar('SELECT COUNT(*) FROM hub.card_catalog;');
    $rawSourceIds = array_values(array_filter(explode(PHP_EOL, targetScalar(
        "SELECT string_agg(DISTINCT source_id, E'\\n' ORDER BY source_id) FROM raw.datasets;"
    ))));
    $fileSourceIds = datasetFileSources('/srv/hs-data-api/data/datasets');
    $rawSources = count($rawSourceIds);
    $datasetFiles = count($fileSourceIds);
    [$rawErrors, $rawWarnings] = compareRawDatasets($fileSourceIds, $rawSourceIds);
    $warnings = array_merge($warnings, $rawWarnings);

    $errors = array_merge($catalogMismatches, $analyticsMismatches, $keyMismatches);
    if ($jsonTypeErrors > 0) {
        $errors[] = "{$jsonTypeErrors} JSON columns are not JSONB";
    }
    if ($hubRows <= 0) {
        $errors[] = 'hub.card_catalog is empty';
    }
    $errors = array_merge($errors, $rawErrors);

    printf("Catalog: %d tables, %d/%d rows\n", $catalogTables, $catalogTarget, $catalogSource);
    if ($native) {
        echo "Analytics: native PostgreSQL views", PHP_EOL;
    } else {
        printf("Analytics: %d tables, %d/%d rows\n", $analyticsTables, $analyticsTarget, $analyticsSource);
    }
    printf("Unified card catalogue: %d rows\n", $hubRows);
    printf("Raw parser datasets: %d/%d sources\n", $rawSources, $datasetFiles);
    foreach ($warnings as $warning) {
        fwrite(STDOUT, "WARNING: {$warning}" . PHP_EOL);
    }

    if ($errors !== []) {
        foreach ($errors as $error) {
            fwrite(STDERR, "ERROR: {$error}" . PHP_EOL);
        }
        exit(1);
    }

    fwrite(STDOUT, 'Data verification passed.' . PHP_EOL);
} catch (Throwable $exception) {
    fwrite(STDERR, 'Verification failed: ' . $exception->getMessage() . PHP_EOL);
    exit(1);
}
