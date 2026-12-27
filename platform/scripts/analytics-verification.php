<?php
declare(strict_types=1);

const ANALYTICS_GENERATION_PATTERN = '/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/D';

function analyticsDeckArgument(string $report): string
{
    $stage = json_decode($report, true, 32, JSON_THROW_ON_ERROR);
    $generation = $stage['generation'] ?? null;
    if (($stage['event'] ?? null) !== 'analytics_stage_completed' || !is_array($stage['tables'] ?? null)
        || !is_string($generation) || !preg_match(ANALYTICS_GENERATION_PATTERN, $generation)) {
        throw new RuntimeException('Missing analytics staging generation');
    }
    $decks = array_values(array_filter(
        $stage['tables'], static fn($table) => ($table['table_name'] ?? null) === 'decks',
    ));
    $rows = $decks[0]['source_rows'] ?? null;
    if (count($decks) !== 1 || !is_int($rows) || $rows < 0) {
        throw new RuntimeException('Missing analytics decks staging count');
    }
    return '--analytics-decks=' . $generation . ':' . $rows;
}

/** Bind the deck count to this merge's staging snapshot, never to an older checkpoint. */
function analyticsDeckPlan(array $args): ?array
{
    $plan = null;
    foreach ($args as $arg) {
        if (!str_starts_with($arg, '--analytics-decks')) {
            continue;
        }
        if ($plan !== null || !in_array('--sync-contract', $args, true)
            || !preg_match('/^--analytics-decks=([^:]+):(0|[1-9][0-9]*)$/D', $arg, $match)
            || !preg_match(ANALYTICS_GENERATION_PATTERN, $match[1])
            || (string)(int)$match[2] !== $match[2]) {
            throw new InvalidArgumentException('Invalid analytics deck watermark');
        }
        $plan = ['generation' => $match[1], 'rows' => (int)$match[2]];
    }
    return $plan;
}

function analyticsCountSql(array $tables, bool $withPlan): string
{
    $queries = [];
    foreach ($tables as $table) {
        if (!is_string($table) || !preg_match('/^[a-zA-Z_][a-zA-Z0-9_]*$/D', $table)) {
            throw new InvalidArgumentException('Invalid analytics table name');
        }
        $quoted = '"' . $table . '"';
        $queries[] = "SELECT '{$table}' AS name, count(*) AS n FROM analytics.{$quoted}";
    }
    if ($queries === [] || ($withPlan && !in_array('decks', $tables, true))) {
        throw new RuntimeException('Missing analytics count contract');
    }
    $checkpoint = $withPlan ? <<<'SQL'
(SELECT json_build_object('generation', generation, 'source', source_rows, 'target', target_rows)
 FROM platform.analytics_shadow_state
 WHERE table_name='decks' AND target_oid='analytics.decks'::regclass::oid::bigint
   AND target_relfilenode=pg_relation_filenode('analytics.decks'::regclass)::bigint)
SQL
        : 'NULL::json';
    // One PostgreSQL snapshot and one Docker invocation for all analytical counts.
    return "SELECT json_build_object('counts', json_object_agg(name, n), 'decks', {$checkpoint}) FROM ("
        . implode("\nUNION ALL\n", $queries) . ') AS observed;';
}

function analyticsTargetCounts(array $tables, ?array $plan, string $report): array
{
    $payload = json_decode($report, true, 16, JSON_THROW_ON_ERROR);
    $counts = $payload['counts'] ?? null;
    if (!is_array($counts) || count($counts) !== count($tables)) {
        throw new RuntimeException('Incomplete analytics target counts');
    }
    foreach ($tables as $table) {
        if (!is_int($counts[$table] ?? null) || $counts[$table] < 0) {
            throw new RuntimeException('Invalid analytics target count');
        }
    }
    if ($plan !== null) {
        $stored = $payload['decks'] ?? null;
        if (($stored['generation'] ?? null) !== $plan['generation']
            || ($stored['source'] ?? null) !== $plan['rows']
            || ($stored['target'] ?? null) !== $plan['rows']
            || ($counts['decks'] ?? null) !== $plan['rows']) {
            throw new RuntimeException('Analytics decks differ from committed staging snapshot');
        }
    }
    return $counts;
}

function analyticsDeckLag(string $table, ?array $plan, int $source, int $target): bool
{
    // A scheduled import can finish between staging and verification.
    // Contraction, target drift and an unbound manual check still fail.
    return $table === 'decks' && $plan !== null && $plan['rows'] === $target && $source > $target;
}
