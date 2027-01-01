<?php
declare(strict_types=1);

require __DIR__ . '/../scripts/verify-data.php';

$tables = incrementalAnalyticsTables();
$radar = [
    'hsguru_deck_radar_snapshots',
    'hsguru_deck_radar_observations',
    'hsguru_deck_radar_events',
];
$matchups = ['hsguru_matchup_runs', 'hsguru_matchup_slices'];
if (array_intersect($tables, PRIVATE_ANALYTICS_TABLES) !== []
    || count($tables) !== count(array_unique($tables))
    || array_diff([...$radar, ...$matchups], $tables) !== []) {
    throw new RuntimeException('Analytics verification must cover public radar and matchup data exactly once');
}
foreach ([
    [$tables, []],
    [$tables, [$tables[0]]],
    [$tables, ['api_tokens']],
    [$tables, ['retired_decks']],
    [$tables, ['archetype_snapshot_metadata']],
    [$tables, ['api_token_usage_monthly']],
    [$tables, [null]],
    [$tables, ['not a table']],
] as [$one, $two]) {
    try {
        combineAnalyticsContracts($one, $two);
    } catch (RuntimeException) {
        continue;
    }
    throw new RuntimeException('Accepted a missing, private, invalid or duplicate analytics contract entry');
}
echo "OK: analytical verification includes the staged matrices and the separate radar mirror.\n";

$job = '89b71ffd-95c3-424f-8c96-28bb1400a436';
$deck = ['table_name' => 'decks', 'source_rows' => 16879];
$report = ['event' => 'analytics_stage_completed', 'generation' => $job, 'tables' => [$deck]];
$argument = analyticsDeckArgument(json_encode($report, JSON_THROW_ON_ERROR));
$plan = analyticsDeckPlan(['verify', '--sync-contract', $argument]);
$target = [
    'counts' => ['decks' => 16879, 'fetch_log' => 9],
    'decks' => ['source' => 16879, 'target' => 16879, 'generation' => $job],
];
$names = ['fetch_log', 'decks'];
if ($plan !== ['generation' => $job, 'rows' => 16879]
    || analyticsTargetCounts($names, $plan, json_encode($target)) !== $target['counts']
    || analyticsDeckPlan(['verify', '--sync-contract']) !== null
    || analyticsDeckPlan(['verify']) !== null
    || !analyticsDeckLag('decks', $plan, 16958, 16879)
    || analyticsDeckLag('decks', $plan, 16879, 16879)
    || analyticsDeckLag('decks', $plan, 16800, 16879)
    || analyticsDeckLag('decks', $plan, 16958, 16878)
    || analyticsDeckLag('decks', null, 16958, 16879)
    || analyticsDeckLag('other', $plan, 16958, 16879)
    || !str_contains(analyticsCountSql($names, true), 'platform.analytics_shadow_state')
    || str_contains(analyticsCountSql($names, false), 'platform.analytics_shadow_state')) {
    throw new RuntimeException('Unexpected scheduled deck verification result');
}
function mustRejectAnalytics(callable $fn): void
{
    try {
        $fn();
    } catch (RuntimeException|InvalidArgumentException|JsonException) {
        return;
    }
    throw new RuntimeException('Incorrectly accepted an unverified analytics checkpoint');
}
foreach ([
    [$argument], ['--sync-contract', $argument, $argument], ['--sync-contract', $argument . "\n"],
    ['--sync-contract', '--analytics-decks'], ['--sync-contract', '--analytics-decks=0:5'],
    ['--sync-contract', "--analytics-decks={$job}:01"], ['--sync-contract', "--analytics-decks={$job}:-1"],
    ['--sync-contract', "--analytics-decks={$job}:999999999999999999999"],
] as $args) {
    mustRejectAnalytics(static fn() => analyticsDeckPlan($args));
}
foreach ([
    ['event' => 'failed'], ['generation' => 'wrong'], ['tables' => []],
    ['tables' => [$deck, $deck]], ['tables' => [$deck, ['table_name' => 'decks']]],
    ['tables' => [['source_rows' => -1] + $deck]], ['tables' => [['source_rows' => true] + $deck]],
    ['tables' => [['source_rows' => '16879'] + $deck]],
] as $change) {
    mustRejectAnalytics(static fn() => analyticsDeckArgument(json_encode($change + $report)));
}
foreach ([
    ['counts' => ['decks' => 16879]], ['counts' => ['decks' => 16880, 'fetch_log' => 9]],
    ['counts' => ['decks' => 16878, 'fetch_log' => 9]], ['counts' => ['decks' => 16879, 'fetch_log' => -1]],
    ['counts' => ['decks' => 16879, 'wrong' => 9]], ['decks' => null], ['decks' => []],
    ['decks' => ['source' => 16878] + $target['decks']],
    ['decks' => ['target' => 16880] + $target['decks']],
    ['decks' => ['generation' => 'old-generation'] + $target['decks']],
] as $change) {
    mustRejectAnalytics(static fn() => analyticsTargetCounts($names, $plan, json_encode($change + $target)));
}
mustRejectAnalytics(static fn() => analyticsTargetCounts($names, $plan, ''));
mustRejectAnalytics(static fn() => analyticsCountSql(['not a table'], false));
mustRejectAnalytics(static fn() => analyticsCountSql(['other'], true));
mustRejectAnalytics(static fn() => analyticsCountSql([], false));
echo "OK: staged 16879 rows, observed 16958 without counting the tail or hiding target drift.\n";
