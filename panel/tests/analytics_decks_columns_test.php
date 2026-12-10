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

// «Колоды»: a column with no value in any row is not shown (#242); the result header says what it is.
function decks_row(string $id, array $extra = []): array
{
    return $extra + ['id' => $id, 'archetype' => 'Deck ' . $id, 'class' => 'MAGE', 'format' => 'standard', 'score' => '7-4', 'source_id' => 'hearthstone_decks', 'deck_code' => 'AAE' . $id];
}
$keys = static fn(array $response): array => array_column($response['columns'], 'key');
$labels = static fn(array $response): array => array_column($response['columns'], 'label', 'key');

t_seed('/v1/constructed/decks', ['limit' => 50, 'offset' => 0], ['data' => [decks_row('1'), decks_row('2', ['win_rate' => null]), decks_row('3', ['win_rate' => ''])]]);
$empty = analytics_module_response('decks', []);
t_same(false, in_array('win_rate', $keys($empty), true), 'decks: no win rate anywhere, no column');
t_same(true, in_array('archetype', $keys($empty), true), 'decks: the filled columns stay');
t_same('Победы–поражения', $labels($empty)['score'] ?? null, 'decks: score header');
t_same(false, in_array('url', $keys($empty), true), 'decks: another empty column is dropped too');

t_seed('/v1/constructed/decks', ['limit' => 50, 'offset' => 0], ['data' => [decks_row('1'), decks_row('2', ['win_rate' => 0]), decks_row('3', ['win_rate' => 54.2])]]);
$filled = analytics_module_response('decks', []);
t_same(true, in_array('win_rate', $keys($filled), true), 'decks: a win rate in some row brings the column back');

t_seed('/v1/constructed/decks', ['limit' => 50, 'offset' => 0], ['data' => [decks_row('1', ['win_rate' => 0])]]);
t_same(true, in_array('win_rate', $keys(analytics_module_response('decks', [])), true), 'decks: zero is a value');

t_seed('/v1/constructed/decks', ['limit' => 50, 'offset' => 0], ['data' => []]);
t_same(9, count(analytics_module_response('decks', [])['columns']), 'decks: no rows, the header stays');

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
