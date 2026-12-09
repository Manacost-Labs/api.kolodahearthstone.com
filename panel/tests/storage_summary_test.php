<?php
declare(strict_types=1);

// Storage totals for «Источники данных»: saved summary file and a stubbed
// information_schema query; no database, no S3 mount.
require dirname(__DIR__) . '/lib/storage_summary.php';

function ss_same($expected, $actual, string $message): void
{
    if ($expected !== $actual) {
        throw new RuntimeException($message . "\nExpected: " . var_export($expected, true) . "\nActual: " . var_export($actual, true));
    }
}

$dir = sys_get_temp_dir() . '/storage-summary-test-' . bin2hex(random_bytes(4));
mkdir($dir, 0700, true);

// Media: file written by platform/scripts/index-media-assets.php.
$file = $dir . '/media-usage.json';
ss_same(null, storage_summary_media($file), 'No file => null');
file_put_contents($file, '{broken');
ss_same(null, storage_summary_media($file), 'Broken JSON => null');
file_put_contents($file, '{"groups":"x","total_bytes":1}');
ss_same(null, storage_summary_media($file), 'Wrong shape => null');
file_put_contents($file, json_encode([
    'measured_at' => '2026-12-09T10:00:00Z',
    'total_bytes' => 135,
    'groups' => [
        ['asset_group' => 'art', 'files' => 2, 'bytes' => 100],
        ['asset_group' => 'golden', 'files' => 3, 'bytes' => 31],
        ['asset_group' => 'mystery', 'files' => 1, 'bytes' => 4],
        ['asset_group' => 7, 'files' => 1, 'bytes' => 4],
    ],
]));
$media = storage_summary_media($file);
ss_same(135, $media['total_bytes'], 'Media total');
ss_same(6, $media['files'], 'Media files are the sum of valid groups');
ss_same(['Арты карт', 'Золотые карты', 'Прочее: mystery'], array_column($media['groups'], 'label'), 'Russian group names; unknown groups are named by folder');
ss_same(135, array_sum(array_column($media['groups'], 'bytes')), 'Groups add up to the total');
ss_same('2026-12-09T10:00:00+00:00', $media['measured_at'], 'Measure date');

// Catalogue sections.
foreach ([
    'catalog_card_versions' => 'history',
    'catalog_card_version_media' => 'history',
    'cards_ru' => 'localization',
    'hearthstone_card_localizations' => 'localization',
    'battlegrounds_wiki_term_translations' => 'localization',
    'battlegrounds_cards' => 'battlegrounds',
    'battlegrounds_card_overrides' => 'battlegrounds',
    'constructed_cards' => 'constructed',
    'cards' => 'constructed',
    'jobs' => 'other',
] as $table => $section) {
    ss_same($section, storage_summary_catalog_section($table), "Section of $table");
}
$tables = [
    ['table_name' => 'catalog_card_versions', 'bytes' => 900],
    ['table_name' => 'battlegrounds_cards', 'bytes' => 300],
    ['table_name' => 'battlegrounds_heroes', 'bytes' => 100],
    ['table_name' => 'cards_ru', 'bytes' => 50],
    ['table_name' => 'jobs', 'bytes' => 7],
];
$catalog = storage_summary_catalog_from_tables($tables, '2026-12-09T10:00:00Z');
ss_same(1357, $catalog['total_bytes'], 'Catalogue total');
ss_same(['История карт', 'Карты Полей сражений', 'Локализации', 'Прочее'], array_column($catalog['sections'], 'label'), 'Sections sorted by size, empty ones hidden');
ss_same($catalog['total_bytes'], array_sum(array_column($catalog['sections'], 'bytes')), 'Sections add up to the total');

// Cache: 10 minutes, a failing query is null and not cached.
$calls = 0;
$query = static function () use (&$calls, $tables): array {
    $calls++;

    return $tables;
};
$first = storage_summary_catalog($query, $dir, 1_000_000);
ss_same(1357, $first['total_bytes'], 'First call queries');
ss_same(1, $calls, 'One query');
touch($dir . '/' . STORAGE_SUMMARY_CATALOG_CACHE_FILE, 1_000_000);
storage_summary_catalog($query, $dir, 1_000_000 + 599);
ss_same(1, $calls, 'Served from the cache within 10 minutes');
storage_summary_catalog($query, $dir, 1_000_000 + 601);
ss_same(2, $calls, 'Re-queried after the cache expires');
ss_same([], glob($dir . '/*.tmp') ?: [], 'No temp files left');

$failDir = $dir . '/fail';
mkdir($failDir, 0700);
ss_same(null, storage_summary_catalog(static function (): array {
    throw new PDOException('Access denied');
}, $failDir, 1_000_000), 'No access to information_schema => null');
ss_same([], glob($failDir . '/*') ?: [], 'A failure is not cached');
ss_same(null, storage_summary_catalog(static fn(): array => throw new RuntimeException('x'), $dir . '/absent', 1_000_000), 'Missing cache dir and failing query => null');
$noDir = storage_summary_catalog($query, $dir . '/absent', 1_000_000);
ss_same(1357, $noDir['total_bytes'], 'An unwritable cache directory does not break the answer');

exec('rm -rf ' . escapeshellarg($dir));
echo 'OK: storage summary' . PHP_EOL;
