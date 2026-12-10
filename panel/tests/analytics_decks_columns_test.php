<?php
declare(strict_types=1);

// «Колоды» columns (#242): a column with no values is not sent, on saved responses; no network.
$root = '/tmp/analytics-decks-columns-test-' . bin2hex(random_bytes(4));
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

// «Колоды»: the columns are those of the whole filtered result, never of one page (E25, #242).
const DECK_SOURCES = ['hearthstone_decks', 'metastats_decks', 'vicious_syndicate_radars'];
function decks_row(string $id, array $extra = []): array
{
    return $extra + ['id' => $id, 'archetype' => 'Deck ' . $id, 'class' => 'MAGE', 'format' => 'standard', 'score' => '7-4', 'source_id' => 'hearthstone_decks', 'deck_code' => 'AAE' . $id];
}
/** One page of the answer; `$total` is meta.count of the whole filtered result. */
function decks_page(array $filters, int $limit, int $offset, array $rows, int $total): void
{
    t_seed('/v1/constructed/decks', $filters + ['limit' => $limit, 'offset' => $offset], ['data' => $rows, 'meta' => ['count' => $total]]);
}
/** The one-row checks of the whole result: rows of each library, rows with a win rate. */
function decks_checks(array $filters, array $perSource, int $withWinRate, ?string $source = null): void
{
    if ($source === null) {
        foreach (DECK_SOURCES as $library) {
            t_seed('/v1/constructed/decks', $filters + ['source_id' => $library, 'limit' => 1, 'offset' => 0], ['data' => [], 'meta' => ['count' => $perSource[$library] ?? 0]]);
        }
    }
    t_seed('/v1/constructed/decks', $filters + ($source !== null ? ['source_id' => $source] : []) + ['min_win_rate' => 0, 'limit' => 1, 'offset' => 0], ['data' => [], 'meta' => ['count' => $withWinRate]]);
}
$keys = static fn(array $response): array => array_column($response['columns'], 'key');
$labels = static fn(array $response): array => array_column($response['columns'], 'label', 'key');
$all = ['archetype', 'class_label', 'format_label', 'score', 'win_rate', 'source_label', 'added_at', 'url', 'deck_code'];

// Two pages with different rows (the first without a win rate) have the same columns.
decks_page([], 25, 0, [decks_row('1'), decks_row('2')], 100);
decks_page([], 25, 25, [decks_row('3', ['win_rate' => 54.2])], 100);
decks_checks([], ['hearthstone_decks' => 60, 'metastats_decks' => 40], 40);
$first = analytics_module_response('decks', ['limit' => 25, 'offset' => 0]);
$second = analytics_module_response('decks', ['limit' => 25, 'offset' => 25]);
t_same($all, $keys($first), 'decks: the whole result has a win rate, the full set on page 1');
t_same($keys($first), $keys($second), 'decks: the same columns on page 2');
t_same('Победы–поражения', $labels($first)['score'] ?? null, 'decks: score header');

// A column empty across the whole filtered result is dropped, on every page.
decks_page(['class_name' => 'Mage'], 25, 0, [decks_row('1', ['win_rate' => 55.0])], 50);
decks_page(['class_name' => 'Mage'], 25, 25, [decks_row('2')], 50);
decks_checks(['class_name' => 'Mage'], ['hearthstone_decks' => 50], 0);
$noRate = ['archetype', 'class_label', 'format_label', 'score', 'source_label', 'added_at', 'url', 'deck_code'];
t_same($noRate, $keys(analytics_module_response('decks', ['class_name' => 'Mage', 'limit' => 25, 'offset' => 0])), 'decks: no win rate in the whole result (page 1 row has one: the result decides)');
t_same($noRate, $keys(analytics_module_response('decks', ['class_name' => 'Mage', 'limit' => 25, 'offset' => 25])), 'decks: the same on page 2');

// Only MetaStats has rows in the filter: no format, no link; the win rate follows the rows.
decks_page(['q' => 'zoo'], 25, 0, [decks_row('1', ['source_id' => 'metastats_decks'])], 7);
decks_checks(['q' => 'zoo'], ['metastats_decks' => 7], 7);
t_same(['archetype', 'class_label', 'score', 'win_rate', 'source_label', 'added_at', 'deck_code'], $keys(analytics_module_response('decks', ['q' => 'zoo', 'limit' => 25, 'offset' => 0])), 'decks: only MetaStats in the filter');

// A library chosen in the filter: its own rule; the win rate is checked in that library.
decks_page(['source_id' => 'metastats_decks'], 25, 0, [decks_row('1')], 30);
decks_checks([], [], 0, 'metastats_decks');
t_same(['archetype', 'class_label', 'score', 'source_label', 'added_at', 'deck_code'], $keys(analytics_module_response('decks', ['source_id' => 'metastats_decks', 'limit' => 25, 'offset' => 0])), 'decks: library MetaStats without any win rate');
decks_page(['source_id' => 'hearthstone_decks'], 25, 0, [decks_row('1')], 30);
t_same(['archetype', 'class_label', 'format_label', 'score', 'source_label', 'added_at', 'url', 'deck_code'], $keys(analytics_module_response('decks', ['source_id' => 'hearthstone_decks', 'limit' => 25, 'offset' => 0])), 'decks: library rule alone, no extra request');

// Rows of another library (the three do not cover the total) fill every column.
decks_page(['format_name' => 'wild'], 25, 0, [decks_row('1')], 20);
decks_checks(['format_name' => 'wild'], ['metastats_decks' => 5], 5);
t_same($all, $keys(analytics_module_response('decks', ['format_name' => 'wild', 'limit' => 25, 'offset' => 0])), 'decks: other libraries keep every column');

// A failed check keeps the column; no rows keep the header.
decks_page(['q' => 'nothing-seeded'], 25, 0, [decks_row('1')], 9);
t_same($all, $keys(analytics_module_response('decks', ['q' => 'nothing-seeded', 'limit' => 25, 'offset' => 0])), 'decks: a failed check keeps the full set');
decks_page(['q' => 'none'], 25, 0, [], 0);
t_same($all, $keys(analytics_module_response('decks', ['q' => 'none', 'limit' => 25, 'offset' => 0])), 'decks: no rows, the header stays');

// An answer without meta.count is a failed check, not zero rows: the column stays.
decks_page(['q' => 'nocount'], 25, 0, [decks_row('1')], 9);
foreach (DECK_SOURCES as $library) {
    t_seed('/v1/constructed/decks', ['q' => 'nocount', 'source_id' => $library, 'limit' => 1, 'offset' => 0], ['data' => [], 'meta' => ['count' => $library === 'hearthstone_decks' ? 5 : ($library === 'metastats_decks' ? 4 : 0)]]);
}
t_seed('/v1/constructed/decks', ['q' => 'nocount', 'min_win_rate' => 0, 'limit' => 1, 'offset' => 0], ['data' => []]);
t_same($all, $keys(analytics_module_response('decks', ['q' => 'nocount', 'limit' => 25, 'offset' => 0])), 'decks: no meta.count, the win rate stays');

// A failed check is not retried for 60 s: the answer that appears later is not used until the flag expires.
decks_page(['q' => 'outage'], 25, 0, [decks_row('1')], 9);
t_same($all, $keys(analytics_module_response('decks', ['q' => 'outage', 'limit' => 25, 'offset' => 0])), 'decks: the outage keeps the full set');
decks_checks(['q' => 'outage'], ['hearthstone_decks' => 9], 0);
t_same($all, $keys(analytics_module_response('decks', ['q' => 'outage', 'limit' => 25, 'offset' => 0])), 'decks: the failed check is remembered');
foreach (glob(analytics_cache_directory() . '/probe-failed-*.flag') ?: [] as $flag) {
    touch($flag, time() - 120);
}
t_same($noRate, $keys(analytics_module_response('decks', ['q' => 'outage', 'limit' => 25, 'offset' => 0])), 'decks: after 60 s the check runs again');

// An empty result makes no check at all, even where one would drop columns.
decks_page(['q' => 'empty'], 25, 0, [], 0);
decks_checks(['q' => 'empty'], ['hearthstone_decks' => 5], 0);
t_same($all, $keys(analytics_module_response('decks', ['q' => 'empty', 'limit' => 25, 'offset' => 0])), 'decks: no rows, no check, the full header');

// A slow answer costs at most about 2 s (the shared timeout is 10 s).
$slow = '/tmp/analytics-decks-slow-' . bin2hex(random_bytes(4)) . '.php';
file_put_contents($slow, '<?php sleep(6); echo "{}";');
$server = proc_open(['php', '-S', '127.0.0.1:19091', $slow], [1 => ['file', '/dev/null', 'w'], 2 => ['file', '/dev/null', 'w']], $pipes);
usleep(500000);
putenv('HS_DATA_API_INTERNAL_URL=http://127.0.0.1:19091');
$startedAt = microtime(true);
try {
    analytics_deck_filtered_count(['q' => 'slow'], ['source_id' => 'metastats_decks'], 120);
    $failed = false;
} catch (RuntimeException $exception) {
    $failed = true;
}
$elapsed = microtime(true) - $startedAt;
putenv('HS_DATA_API_INTERNAL_URL=http://127.0.0.1:9');
proc_terminate($server);
proc_close($server);
@unlink($slow);
t_same(true, $failed, 'decks: a slow check fails');
t_same(true, $elapsed < 4.0, 'decks: a slow check is cut at about 2 s, took ' . round($elapsed, 1));

foreach (glob($root . '/{tmp/*/*,uploads/*/*}', GLOB_BRACE) ?: [] as $file) {
    @unlink($file);
}
foreach (glob($root . '/{tmp/*,uploads/*}', GLOB_BRACE | GLOB_ONLYDIR) ?: [] as $dir) {
    @rmdir($dir);
}
foreach ([$root . '/tmp', $root . '/uploads', $root] as $dir) {
    @rmdir($dir);
}

echo "analytics_decks_columns_test.php: ok\n";
