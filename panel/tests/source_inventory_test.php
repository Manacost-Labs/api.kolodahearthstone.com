<?php
declare(strict_types=1);

// Module `sources` on saved API answers (the loaders are replaced): no network, no token.
$cacheRoot = sys_get_temp_dir() . '/source-inventory-test-' . bin2hex(random_bytes(4));
mkdir($cacheRoot, 0700, true);
putenv('TMPDIR=' . $cacheRoot);
putenv('HS_DATA_API_INTERNAL_URL=http://127.0.0.1:9');

require dirname(__DIR__) . '/lib/analytics.php';
require dirname(__DIR__) . '/lib/source_inventory.php';

function si_same($expected, $actual, string $message): void
{
    if ($expected !== $actual) {
        throw new RuntimeException($message . "\nExpected: " . var_export($expected, true) . "\nActual: " . var_export($actual, true));
    }
}

function si_true($condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

$definition = analytics_module_registry()['sources'];
si_same(true, $definition['composite'], 'The sources module is assembled from several API answers');
si_same(['q', 'status', 'site'], array_keys($definition['params']), 'Module parameters');

// Every combination of the state fields gives exactly one status, in table order.
$cases = [
    // enabled, freshness_state, diagnostics.reason => status
    [false, 'disabled', 'none', 'disabled'],
    [false, 'fresh', 'fetch_error', 'disabled'],
    [true, 'upstream_pending', 'fetch_error', 'waiting'],
    [true, 'missing', 'fetch_error', 'missing'],
    [true, 'stale', 'fetch_error', 'stale'],
    [true, 'stale', 'none', 'stale'],
    [true, 'fresh', 'proxy_payment', 'degraded'],
    [true, 'provisional', 'regression', 'degraded'],
    [true, 'provisional', 'none', 'provisional'],
    [true, 'fresh', 'none', 'ok'],
];
foreach ($cases as [$enabled, $freshness, $reason, $expected]) {
    $result = source_inventory_status(['enabled' => $enabled, 'freshness_state' => $freshness, 'diagnostics' => ['reason' => $reason]]);
    si_same($expected, $result['status'], "status for $freshness/$reason/" . ($enabled ? 'on' : 'off'));
    si_same(SOURCE_INVENTORY_STATUSES[$expected]['label'], $result['status_label'], "label for $expected");
    si_same(SOURCE_INVENTORY_STATUSES[$expected]['tone'], $result['tone'], "tone for $expected");
}
si_same('ok', source_inventory_status(['enabled' => true, 'freshness_state' => 'fresh'])['status'], 'A source without diagnostics is not degraded');
si_same(
    ['disabled' => 'neutral', 'waiting' => 'info', 'missing' => 'bad', 'stale' => 'warning', 'degraded' => 'warning', 'provisional' => 'info', 'ok' => 'good'],
    array_map(static fn(array $item): string => $item['tone'], SOURCE_INVENTORY_STATUSES),
    'Tone table'
);

// Four saved API answers: 9 sources; the rich ones carry the S1 (#188) fields.
function si_source(string $id, string $site, string $category, string $freshness, string $reason = 'none', bool $enabled = true, array $labels = []): array
{
    return [
        'id' => $id,
        'site' => $site,
        'category' => $category,
        'url' => 'https://example.test/' . $id,
        'enabled' => $enabled,
        'freshness_state' => $freshness,
        'stale_after_hours' => 24,
        'last_success_at' => $freshness === 'missing' ? null : '2026-12-09T10:00:00+00:00',
        'next_run_at' => $enabled ? '2026-12-09T13:00:00+00:00' : null,
        'diagnostics' => ['reason' => $reason, 'issue' => null],
    ] + $labels;
}

$labels = static fn(string $title): array => [
    'site_name' => 'HSGuru',
    'site_url' => 'https://www.hsguru.com',
    'group_ru' => 'Мета',
    'title_ru' => $title,
    'description_ru' => 'Описание: ' . $title,
    'schedule_label' => 'Каждый час в :25',
];
$sources = [
    si_source('hsguru_meta_standard_legend', 'hsguru', 'meta', 'fresh', 'none', true, $labels('Мета Standard, Legend')),
    si_source('hsguru_meta_wild_legend', 'hsguru', 'meta', 'fresh', 'fetch_error', true, $labels('Мета Wild, Legend')),
    si_source('hsguru_streamer_decks_legend_1000', 'hsguru', 'streamer_decks', 'provisional', 'none', true, $labels('Колоды стримеров')),
    si_source('hsguru_matchups_x', 'hsguru', 'matchups', 'upstream_pending', 'none', true, $labels('Матчапы')),
    si_source('hsguru_fun_decks', 'hsguru', 'fun_decks', 'stale', 'fetch_error', true, $labels('Весёлые колоды')),
    si_source('hsguru_brawl', 'hsguru', 'brawl', 'missing', 'none', true, $labels('Потасовка')),
    si_source('hsguru_old', 'hsguru', 'meta', 'disabled', 'none', false, $labels('Старый источник')),
    si_source('firestone_bg_heroes_x', 'firestone', 'battlegrounds', 'fresh'),
    si_source('mystery_source', 'unknown_site', 'unknown_category', 'fresh', 'none'),
];
$usage = ['days' => 30, 'by_source' => [
    ['source_id' => 'hsguru_meta_standard_legend', 'total' => 120, 'failed' => 3, 'bytes' => 2048, 'cost_usd' => 0.12],
    ['source_id' => 'hsguru_meta_wild_legend', 'total' => 30, 'failed' => 30, 'bytes' => 1024, 'cost_usd' => 0.03],
    ['source_id' => 'firestone_bg_heroes_x', 'total' => 10, 'failed' => 0, 'bytes' => 4096, 'cost_usd' => 0.5],
    ['source_id' => 'not_in_catalog', 'total' => 999, 'failed' => 0, 'bytes' => 999, 'cost_usd' => 9.0],
]];
$storage = ['total_bytes' => 10_000_000, 'by_source' => [
    ['source_id' => 'hsguru_meta_standard_legend', 'bytes' => 5000, 'files' => 3],
    ['source_id' => 'firestone_bg_heroes_x', 'bytes' => 7000, 'files' => 2],
], 'shared' => [['key' => 'hs_parses', 'label_ru' => 'Разобранные матчи', 'bytes' => 9_988_000, 'files' => 3, 'source_ids' => []]]];
$summary = ['vulnerabilities' => [
    ['source_id' => 'hsguru_meta_standard_legend', 'last_duration_ms' => 4321],
    ['source_id' => 'hsguru_meta_wild_legend', 'last_duration_ms' => null],
]];

$build = static fn(array $query = [], ?array $u = null, ?array $s = null, ?array $d = null, array $w = []): array => source_inventory_build($definition, $query, $sources, func_num_args() >= 2 ? $u : $usage, func_num_args() >= 3 ? $s : $storage, func_num_args() >= 4 ? $d : $summary, $w);
$response = $build();
$rows = $response['rows'];
si_same(count($sources), count($rows), 'One row per source');
si_same(['ok', 'degraded', 'provisional', 'waiting', 'stale', 'missing', 'disabled', 'ok', 'ok'], array_column($rows, 'status'), 'Row statuses');
$contract = ['source_id', 'title', 'site_name', 'site_url', 'url', 'group', 'description', 'schedule', 'last_success_at', 'next_run_at', 'stale_after_hours', 'status', 'status_label', 'tone', 'requests_30d', 'failed_30d', 'traffic_bytes_30d', 'cost_usd_30d', 'storage_bytes', 'last_duration_ms'];
foreach ($rows as $row) {
    foreach ($contract as $field) {
        si_true(array_key_exists($field, $row), "Row {$row['source_id']} has $field");
    }
}
si_same('Мета Standard, Legend', $rows[0]['title'], 'API title is used');
si_same(120, $rows[0]['requests_30d'], 'Requests by source');
si_same(4321, $rows[0]['last_duration_ms'], 'Last run duration by source');
si_same(null, $rows[1]['last_duration_ms'], 'No duration data is null');
si_same(0, $rows[2]['requests_30d'], 'A source without provider calls has 0 requests, not null');
si_same(0.0, $rows[2]['cost_usd_30d'], 'A source without provider calls has 0 cost');
si_same(0, $rows[2]['storage_bytes'], 'A source without files has 0 bytes');
si_same(null, $rows[6]['next_run_at'], 'A disabled source has no next run');
si_same('Отключён', $rows[6]['status_label'], 'Disabled label');

// An old API without the S1 fields: fallback without raw ids.
si_same('HSReplay', source_inventory_row(si_source('x_y', 'hsreplay', 'ranked', 'fresh'), null, null, null)['site_name'], 'Fallback site name');
si_same('Firestone: поля сражений', $rows[7]['title'], 'Fallback title is site + category');
si_same('Рейтинговая игра', source_inventory_row(si_source('x_y', 'hsreplay', 'ranked', 'fresh'), null, null, null)['group'], 'Fallback group');
si_same('Другой сайт', $rows[8]['site_name'], 'Unknown site falls back to a Russian placeholder');
si_same('Прочее', $rows[8]['group'], 'Unknown category falls back to a Russian placeholder');
si_same('Расписание уточняется', $rows[7]['schedule'], 'Missing schedule label');

// Invariants.
$kpi = [];
foreach ($response['summary'] as $item) {
    $kpi[$item['key']] = $item;
}
si_same(count($rows), $kpi['sources']['value'], 'KPI sources');
si_same($kpi['sources']['value'], $kpi['working']['value'] + $kpi['attention']['value'] + $kpi['disabled']['value'], 'working + attention + disabled = sources');
si_same('good', $kpi['working']['tone'], 'Working KPI is always good');
si_same(3, $kpi['working']['value'], 'Working');
si_same(5, $kpi['attention']['value'], 'Attention is everything except ok and disabled');
si_same(1, $kpi['disabled']['value'], 'Disabled');
si_same(array_sum(array_column($rows, 'requests_30d')), $kpi['requests_30d']['raw'], 'Requests are the sum of rows');
si_same(160, $kpi['requests_30d']['raw'], 'Requests exclude sources outside the registry');
si_same(array_sum(array_column($rows, 'traffic_bytes_30d')), $kpi['traffic_30d']['raw'], 'Traffic is the sum of rows');
si_true(abs(array_sum(array_column($rows, 'cost_usd_30d')) - $kpi['cost_30d']['raw']) < 1e-9, 'Cost is the sum of rows');
si_same('$0.65', $kpi['cost_30d']['value'], 'Cost KPI text');
si_same(12000, $kpi['storage']['raw'], 'Storage is the sum of rows');

// Filters keep the summary consistent with the rows.
$filtered = $build(['status' => 'degraded']);
si_same(['hsguru_meta_wild_legend'], array_column($filtered['rows'], 'source_id'), 'Status filter');
si_same(1, $filtered['summary'][0]['value'], 'Summary follows the filter');
si_same(count($sources), $filtered['meta']['total_sources'], 'Meta keeps the unfiltered count');
si_same(['firestone_bg_heroes_x'], array_column($build(['site' => 'firestone'])['rows'], 'source_id'), 'Site filter by id');
si_same(['firestone_bg_heroes_x'], array_column($build(['site' => 'Firestone'])['rows'], 'source_id'), 'Site filter by name');
si_same(['hsguru_brawl'], array_column($build(['q' => 'потасов'])['rows'], 'source_id'), 'Search is case-insensitive over Russian text');

// Failed optional requests leave empty fields, never 0, and a warning.
$bare = $build([], null, null, null, ['w']);
si_same(['w'], $bare['warnings'], 'Warnings are passed through');
si_same(null, $bare['rows'][0]['requests_30d'], 'No usage data => null');
si_same(null, $bare['rows'][0]['storage_bytes'], 'No storage data => null');
si_same(null, $bare['rows'][0]['last_duration_ms'], 'No summary data => null');
$bareKpi = array_column($bare['summary'], null, 'key');
si_same('—', $bareKpi['cost_30d']['value'], 'Unknown cost is a dash');
si_same('—', $bareKpi['storage']['value'], 'Unknown storage is a dash');
si_same(10, count($bare['summary']), 'The KPI set is stable');
si_same('нет замера', $bareKpi['media']['value'], 'No media summary => «нет замера»');
si_same(null, $bareKpi['media']['raw'], 'No media summary => raw null');
si_same('нет замера', $bareKpi['catalog_db']['value'], 'No catalog size => «нет замера»');
si_same(null, $bareKpi['catalog_db']['measured_at'], 'No catalog size => no date');
si_same([], $bare['storage_breakdown'], 'No storage summary => empty breakdown');

// Media and catalogue totals (S11 #198): global KPI with a date, breakdown for the page.
$storageSummary = [
    'media' => ['measured_at' => '2026-12-09T10:00:00+00:00', 'total_bytes' => 3 * 1024 * 1024 * 1024, 'files' => 5, 'groups' => [
        ['label' => 'Арты карт', 'asset_group' => 'art', 'bytes' => 2 * 1024 * 1024 * 1024, 'files' => 3],
        ['label' => 'Золотые карты', 'asset_group' => 'golden', 'bytes' => 1024 * 1024 * 1024, 'files' => 2],
    ]],
    'catalog' => ['measured_at' => '2026-12-09T10:05:00Z', 'total_bytes' => 5120, 'sections' => [
        ['key' => 'history', 'label' => 'История карт', 'bytes' => 5120, 'tables' => 1],
    ]],
];
$withStorage = source_inventory_build($definition, [], $sources, $usage, $storage, $summary, [], $storageSummary);
$storageKpi = array_column($withStorage['summary'], null, 'key');
si_same('Картинки и арты', $storageKpi['media']['label'], 'Media KPI label');
si_same('3,0 ГБ', $storageKpi['media']['value'], 'Media KPI text');
si_same(3 * 1024 * 1024 * 1024, $storageKpi['media']['raw'], 'Media KPI raw');
si_same('2026-12-09T10:00:00+00:00', $storageKpi['media']['measured_at'], 'Media KPI date');
si_same('База каталога', $storageKpi['catalog_db']['label'], 'Catalog KPI label');
si_same('5,0 КБ', $storageKpi['catalog_db']['value'], 'Catalog KPI text');
si_same([
    ['label' => 'Картинки: Арты карт', 'bytes' => 2 * 1024 * 1024 * 1024, 'measured_at' => '2026-12-09T10:00:00+00:00'],
    ['label' => 'Картинки: Золотые карты', 'bytes' => 1024 * 1024 * 1024, 'measured_at' => '2026-12-09T10:00:00+00:00'],
    ['label' => 'База каталога: История карт', 'bytes' => 5120, 'measured_at' => '2026-12-09T10:05:00Z'],
], $withStorage['storage_breakdown'], 'Breakdown lists pictures then the catalogue database');
si_same(array_sum(array_column(array_slice($withStorage['storage_breakdown'], 0, 2), 'bytes')), $storageKpi['media']['raw'], 'Media breakdown adds up to the KPI');
si_same(5120, array_column(source_inventory_build($definition, ['status' => 'degraded'], $sources, $usage, $storage, $summary, [], $storageSummary)['summary'], null, 'key')['catalog_db']['raw'], 'Storage totals ignore the row filter');
$onlyCatalog = array_column(source_inventory_build($definition, [], $sources, $usage, $storage, $summary, [], ['media' => null, 'catalog' => $storageSummary['catalog']])['summary'], null, 'key');
si_same('нет замера', $onlyCatalog['media']['value'], 'Each part degrades on its own');
si_same(5120, $onlyCatalog['catalog_db']['raw'], 'The other part stays');

// Old API: /ops/storage-usage is a 404 => 200 with a warning.
$loaders = [
    'sources' => static fn(): array => ['data' => $sources],
    'usage' => static fn(): array => $usage,
    'storage' => static function (): array {
        throw new RuntimeException('API ещё не отдаёт эти данные.');
    },
    'summary' => static function (): array {
        throw new RuntimeException('Сервис недоступен: HTTP 500.');
    },
    'storage_summary' => static fn(): array => ['media' => null, 'catalog' => null],
];
$partial = analytics_source_inventory($definition, [], $loaders);
si_same(true, $partial['ok'], 'Optional failures keep the module alive');
si_same(2, count($partial['warnings']), 'One warning per failed request');
si_same('нет замера', array_column($partial['summary'], null, 'key')['media']['value'], 'Module survives a missing media summary');
$brokenSummary = analytics_source_inventory($definition, [], ['storage_summary' => static function (): array {
    throw new RuntimeException('boom');
}] + $loaders);
si_same(true, $brokenSummary['ok'], 'A failing storage summary loader never breaks the module');
si_same(2, count($brokenSummary['warnings']), 'The storage summary adds no warning');
si_same(['requests_30d' => 120, 'storage_bytes' => null, 'last_duration_ms' => null], array_intersect_key($partial['rows'][0], ['storage_bytes' => 1, 'last_duration_ms' => 1, 'requests_30d' => 1]), 'Failed requests only empty their own fields');
foreach ($partial['warnings'] as $warning) {
    si_true(preg_match('/[А-Яа-я]/u', $warning) === 1, 'Warnings are in Russian');
}
$usageDown = analytics_source_inventory($definition, [], ['usage' => static function (): array {
    throw new RuntimeException('Служебный токен панели не настроен.');
}] + $loaders);
si_same(3, count($usageDown['warnings']), 'Provider usage failure is a warning too');
si_same(null, $usageDown['rows'][0]['cost_usd_30d'], 'Provider usage failure empties the cost');

// /v1/sources down => an exception with a Russian message (panel/analytics.php answers 502).
foreach ([
    static function (): array {
        throw new RuntimeException('Сервис статистики недоступен: HTTP 500.');
    },
    static fn(): array => ['data' => 'oops'],
] as $broken) {
    try {
        analytics_source_inventory($definition, [], ['sources' => $broken] + $loaders);
        throw new LogicException('Expected the sources failure to propagate');
    } catch (RuntimeException $exception) {
        si_true(str_starts_with($exception->getMessage(), 'Не удалось получить список источников'), 'Russian message on /v1/sources failure');
    }
}

// Visible fields never show raw ids or statuses, with and without the S1 fields.
$raw = '/(?:\b[a-z0-9]+_[a-z0-9_]+\b|fetch_error|TOP_\d|RANKED_|past_(?:day|week)|\bstale\b|\bdegraded\b|\bmissing\b|\bok\b|upstream_pending)/';
$visible = ['title', 'description', 'group', 'schedule', 'status_label', 'site_name'];
foreach ($rows as $row) {
    foreach ($visible as $field) {
        si_true(preg_match($raw, (string)$row[$field]) !== 1, "Field $field of {$row['source_id']} shows a raw id: {$row[$field]}");
    }
}
foreach ($response['summary'] as $item) {
    si_true(preg_match($raw, $item['label'] . ' ' . $item['value']) !== 1, 'KPI shows a raw id: ' . $item['label']);
}
foreach ($response['columns'] as $column) {
    si_true(preg_match($raw, $column['label']) !== 1, 'Column label shows a raw id');
}
foreach (SOURCE_INVENTORY_STATUSES as $item) {
    si_true(preg_match($raw, $item['label']) !== 1, 'Status label shows a raw id');
}

echo "source inventory ok\n";
