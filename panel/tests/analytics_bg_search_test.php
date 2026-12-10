<?php
declare(strict_types=1);

// BG search counts (#149): total and KPI follow the search, on saved responses; no network.
$root = '/tmp/analytics-bg-search-test-' . bin2hex(random_bytes(4));
mkdir($root . '/tmp', 0700, true);
mkdir($root . '/uploads/framed', 0700, true);
mkdir($root . '/uploads/cards', 0700, true);
putenv('TMPDIR=' . $root . '/tmp');
putenv('HS_DATA_API_INTERNAL_URL=http://127.0.0.1:9');
putenv('ANALYTICS_UPLOADS_DIR=' . $root . '/uploads');

require dirname(__DIR__) . '/lib/analytics.php';

function t_same($expected, $actual, string $message): void
{
    if ($expected !== $actual) {
        throw new RuntimeException($message . "\nExpected: " . var_export($expected, true) . "\nActual: " . var_export($actual, true));
    }
}

function t_seed(string $path, array $query, array $payload): void
{
    $url = 'http://127.0.0.1:9' . $path . ($query ? '?' . http_build_query($query, '', '&', PHP_QUERY_RFC3986) : '');
    file_put_contents(analytics_cache_directory() . '/' . hash('sha256', $url) . '.json', json_encode($payload));
}

function t_seed_remote(string $url, array $payload): void
{
    file_put_contents(analytics_cache_directory() . '/remote-' . hash('sha256', $url) . '.json', json_encode($payload));
}

function t_kpi(array $response, string $key)
{
    foreach ($response['summary'] ?? [] as $kpi) {
        if (($kpi['key'] ?? null) === $key) {
            return $kpi['value'];
        }
    }
    throw new RuntimeException('kpi not found: ' . $key);
}

// Battlegrounds search: the count is what the search found (before the page limit), never the size of the catalog (#149).
$minions = [];
foreach (['Imp Mama', 'Imp Gang Boss', 'Impulsive Trickster'] as $i => $name) {
    $minions[] = ['id' => 'BG_IMP' . $i, 'name' => $name, 'tavern_tier' => 2];
}
for ($i = 0; $i < 313; $i++) {
    $minions[] = ['id' => 'BG_OTHER' . $i, 'name' => 'Other ' . $i, 'tavern_tier' => 3];
}
t_seed('/datasets/hsreplay_battlegrounds_minions', [], ['fetched_at' => '2026-11-19T09:00:00+00:00', 'data' => ['structured' => ['minions' => $minions]]]);

$found = analytics_module_response('bg_minions', ['q' => 'Imp', 'limit' => 500]);
t_same(3, count($found['rows']), 'minions: three rows found');
t_same(3, $found['meta']['total'] ?? ($found['meta']['count'] ?? null), 'minions: the total is the found rows');
t_same(3, t_kpi($found, 'rows'), 'minions: KPI is the found rows');

$all = analytics_module_response('bg_minions', ['limit' => 500]);
t_same(316, t_kpi($all, 'rows'), 'minions: without q the number is as before');
t_same(316, count($all['rows']), 'minions: without q all rows');

$page = analytics_module_response('bg_minions', ['limit' => 10, 'offset' => 300]);
t_same(10, count($page['rows']), 'minions: limit still cuts the page');
t_same(316, t_kpi($page, 'rows'), 'minions: the total ignores limit and offset');
$last = analytics_module_response('bg_minions', ['limit' => 10, 'offset' => 310]);
t_same(6, count($last['rows']), 'minions: offset pages the tail');

$none = analytics_module_response('bg_minions', ['q' => 'zzzz']);
t_same(0, count($none['rows']), 'minions: nothing found');
t_same(0, t_kpi($none, 'rows'), 'minions: KPI zero for an empty search');

$byTier = analytics_module_response('bg_minions', ['tavern_tier' => 2, 'q' => 'imp']);
t_same(3, t_kpi($byTier, 'rows'), 'minions: tier and q combine');

// Solo heroes.
$heroUrl = 'https://static.zerotoheroes.com/api/bgs/hero-stats/mmr-50/past-three/overview-from-hourly.gz.json';
$stats = [];
$names = [];
for ($i = 0; $i < 112; $i++) {
    $id = 'TB_BaconShop_HERO_' . $i;
    $stats[] = ['heroCardId' => $id, 'totalOffered' => 100, 'totalPicked' => 10 + ($i % 7), 'averagePosition' => 4.1, 'dataPoints' => 50];
    $names[] = ['id' => $id, 'hero' => $i === 5 ? 'Marin the Manager' : 'Hero ' . $i, 'tier' => 'B'];
}
t_seed_remote($heroUrl, ['lastUpdateDate' => '2026-11-19T09:00:00Z', 'heroStats' => $stats]);
t_seed('/v1/battlegrounds/heroes', ['mode' => 'solo', 'limit' => 500, 'offset' => 0], ['data' => $names]);

$marin = analytics_module_response('bg_heroes', ['q' => 'Marin']);
t_same(1, count($marin['rows']), 'heroes: one hero found');
t_same(1, t_kpi($marin, 'rows'), 'heroes: KPI is the found rows');
$heroNone = analytics_module_response('bg_heroes', ['q' => 'zzzz']);
t_same(0, count($heroNone['rows']), 'heroes: nothing found');
t_same(0, t_kpi($heroNone, 'rows'), 'heroes: KPI zero, not the catalog size');
$heroAll = analytics_module_response('bg_heroes', []);
t_same(112, t_kpi($heroAll, 'rows'), 'heroes: without q the number is as before');
$heroLimited = analytics_module_response('bg_heroes', ['limit' => 20]);
t_same(20, count($heroLimited['rows']), 'heroes: limit cuts the page');
t_same(112, t_kpi($heroLimited, 'rows'), 'heroes: the total ignores limit');

$heroPage = analytics_module_response('bg_heroes', ['limit' => 20, 'offset' => 100]);
t_same(12, count($heroPage['rows']), 'heroes: offset pages the tail (112 - 100 rows)');
t_same(112, t_kpi($heroPage, 'rows'), 'heroes: the total ignores offset');
$heroFirst = analytics_module_response('bg_heroes', ['limit' => 20, 'offset' => 0]);
t_same(false, array_column($heroPage['rows'], 'card_id') === array_column($heroFirst['rows'], 'card_id'), 'heroes: another offset, other rows');
$heroSearchPage = analytics_module_response('bg_heroes', ['q' => 'Hero 1', 'limit' => 5, 'offset' => 5]);
t_same(5, count($heroSearchPage['rows']), 'heroes: offset applies to the found rows');
t_same(false, array_column($heroSearchPage['rows'], 'card_id') === array_column(analytics_module_response('bg_heroes', ['q' => 'Hero 1', 'limit' => 5])['rows'], 'card_id'), 'heroes: found rows page too');

// analytics_filter_rows keeps its contract and gains an offset.
$rows = [['name' => 'a1'], ['name' => 'b'], ['name' => 'a2'], ['name' => 'a3']];
t_same(['a1', 'a2'], array_column(analytics_filter_rows($rows, 'a', 2), 'name'), 'filter: limit');
t_same(['a2', 'a3'], array_column(analytics_filter_rows($rows, 'a', 2, 1), 'name'), 'filter: offset');
t_same(3, count(analytics_search_rows($rows, 'a')), 'search: no limit');

foreach (glob($root . '/{tmp/*/*,uploads/*/*}', GLOB_BRACE) ?: [] as $file) {
    @unlink($file);
}
foreach (glob($root . '/{tmp/*,uploads/*}', GLOB_BRACE | GLOB_ONLYDIR) ?: [] as $dir) {
    @rmdir($dir);
}
foreach ([$root . '/tmp', $root . '/uploads', $root] as $dir) {
    @rmdir($dir);
}

echo "analytics_bg_search_test.php: ok\n";
