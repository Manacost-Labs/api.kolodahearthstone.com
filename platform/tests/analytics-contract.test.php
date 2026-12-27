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
