<?php
declare(strict_types=1);
require __DIR__ . '/../lib/catalog_sort.php';

function catalog_sort_assert(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

// The whitelist is the contract with panel-next/lib/catalog-columns.ts: the same keys per section.
$expected = json_decode((string)file_get_contents(__DIR__ . '/fixtures/catalog-sort-keys.json'), true, 512, JSON_THROW_ON_ERROR);
catalog_sort_assert(catalog_sort_groups() === $expected, 'Sortable column keys differ from fixtures/catalog-sort-keys.json');

foreach (catalog_sort_groups() as $group => $keys) {
    catalog_sort_assert($keys[0] === 'name', "$group: the first column must be sortable by name");
    foreach ($keys as $key) {
        $spec = catalog_sort_spec($group, $key, 'desc');
        catalog_sort_assert($spec !== null && $spec['dir'] === 'DESC', "$group/$key: a whitelisted column must sort");
        // Empty values lead the key list in the ascending direction only: «empty last» holds for both directions.
        $order = catalog_order_by($spec, 'x ASC');
        catalog_sort_assert(str_starts_with($order, $spec['empty'] . ' ASC, ' . $spec['value'] . ' DESC, x ASC'), "$group/$key: empty values must sort last");
        catalog_sort_assert(str_contains($spec['empty'], 'IS NULL'), "$group/$key: no IS NULL key");
    }
}

// Direction: only «desc» (any case) is descending; everything else is ascending.
foreach ([['asc', 'ASC'], ['DESC', 'DESC'], ['desc', 'DESC'], ['sideways', 'ASC'], [null, 'ASC'], [['desc'], 'ASC']] as [$dir, $want]) {
    $spec = catalog_sort_spec('battleground', 'name', $dir);
    catalog_sort_assert($spec !== null && $spec['dir'] === $want, 'Direction ' . json_encode($dir) . ' must give ' . $want);
}

// An unknown, empty or non-string `sort` keeps the section's own order; the default string comes back untouched.
$default = 'in_pool DESC, name ASC';
foreach ([null, '', 'nope', 'NAME', 'name ', ['name'], 5, "name'; DROP TABLE battlegrounds_cards; --", "x' OR '1'='1", 'name) --', 'c.card_id'] as $sort) {
    $spec = catalog_sort_spec('battleground', $sort, 'asc');
    catalog_sort_assert($spec === null, 'Unknown sort ' . json_encode($sort) . ' must not be accepted');
    catalog_sort_assert(catalog_order_by($spec, $default) === $default, 'Unknown sort must keep the default order');
}

// A quote in `sort` never reaches the query text, whatever the section.
$hostile = "name' OR 1=1 -- \"";
foreach (array_keys(catalog_sort_groups()) as $group) {
    $spec = catalog_sort_spec($group, $hostile, $hostile);
    catalog_sort_assert($spec === null, "$group: a hostile sort must be dropped");
    catalog_sort_assert(!str_contains(catalog_order_by($spec, $default), "'1'"), "$group: hostile text reached the SQL");
}

// The expressions themselves are trusted constants: no request value is ever concatenated into them.
$spec = catalog_sort_spec('constructed', 'name', 'desc');
catalog_sort_assert($spec['value'] === "COALESCE(NULLIF(c.name_ru, ''), c.name_en)", 'Constructed names sort by the shown name');
catalog_sort_assert(
    catalog_order_by($spec, 'p.x ASC', 'page.sort_empty', 'page.sort_value') === 'page.sort_empty ASC, page.sort_value DESC, p.x ASC',
    'The outer query of the constructed list orders by the carried columns'
);
// «Редкость» ranks the shown slug (rarity), not rarity_id, which is empty on part of the cards; Free before Common.
$rarity = catalog_sort_spec('constructed', 'rarity', 'asc');
catalog_sort_assert(!str_contains($rarity['value'], 'rarity_id'), 'Rarity must not sort by rarity_id');
$positions = array_map(static fn(string $slug): int|false => strpos($rarity['value'], "'$slug'"), ['FREE', 'COMMON', 'RARE', 'EPIC', 'LEGENDARY']);
catalog_sort_assert($positions === array_values(array_filter($positions, 'is_int')) && $positions === (static function (array $p): array { sort($p); return $p; })($positions), 'Rarity slugs must rank Free, Common, Rare, Epic, Legendary');
catalog_sort_assert(str_contains($rarity['value'], 'UPPER(c.rarity)') && $rarity['empty'] === '(' . $rarity['value'] . ' IS NULL)', 'Rarity is matched case-insensitively and empty last');
// A number column is never compared with an empty string (0 = '' is true in MariaDB).
$spec = catalog_sort_spec('battleground', 'tavern_tier', 'asc');
catalog_sort_assert($spec['empty'] === '(tavern_tier IS NULL)', 'A number column is empty only when NULL');
$spec = catalog_sort_spec('battleground', 'card_id', 'asc');
catalog_sort_assert($spec['empty'] === "(card_id IS NULL OR card_id = '')", 'A text column is empty when NULL or blank');

// Every default order ends with the table's primary key (read from the schema, not from the code under test).
$schema = (string)file_get_contents(__DIR__ . '/../sql/schema.mysql.sql');
$tableOf = ['battleground' => 'battlegrounds_cards', 'hero' => 'battlegrounds_heroes', 'hero_skin' => 'hero_skins', 'pet' => 'hearthstone_pets',
    'coin' => 'hearthstone_coins', 'timewarped' => 'battlegrounds_timewarped_cards', 'constructed' => 'constructed_cards',
    'constructed_outer' => 'constructed_cards', 'library' => 'battlegrounds_library_cards'];
foreach ($tableOf as $group => $table) {
    catalog_sort_assert(preg_match('/CREATE TABLE `' . $table . '` \\(.*?PRIMARY KEY \\(([^)]*)\\)/s', $schema, $match) === 1, "$table: no primary key in the schema");
    $prefix = ['constructed' => 'c.', 'constructed_outer' => 'page.'][$group] ?? '';
    $tail = implode(', ', array_map(static fn(string $c): string => $prefix . trim($c, '` ') . ' ASC', explode(',', $match[1])));
    catalog_sort_assert(str_ends_with(catalog_default_order($group), $tail), "$group: the default order must end with the primary key ($tail)");
}

// SECURITY GUARD (a deliberate exception to testing behaviour only): panel_data.php is a script that cannot run
// without a session and a database, so this reads its text to pin the one rule that keeps the catalogue safe:
// `sort` and `dir` are read exactly once each, go straight into catalog_sort_spec(), and no request value is
// ever concatenated into an ORDER BY.
$source = (string)file_get_contents(__DIR__ . '/../lib/panel_data.php');
catalog_sort_assert(preg_match_all('/\$_(GET|POST|REQUEST)\[\'sort\'\]/', $source) === 1, 'sort must be read exactly once');
catalog_sort_assert(preg_match_all('/\$_(GET|POST|REQUEST)\[\'dir\'\]/', $source) === 1, 'dir must be read exactly once');
catalog_sort_assert(preg_match('/catalog_sort_spec\([^;]*\$_GET\[\'sort\'\][^;]*\$_GET\[\'dir\'\]/', $source) === 1, 'sort and dir must go to catalog_sort_spec');
catalog_sort_assert(!preg_match('/ORDER BY[^;]*\$_(GET|POST|REQUEST)/', $source), 'A request value is concatenated into an ORDER BY');
catalog_sort_assert(!preg_match('/catalog_order_by\([^;]*\$_(GET|POST|REQUEST)/', $source), 'A request value is passed to catalog_order_by');
catalog_sort_assert(substr_count($source, 'catalog_order_by(') === 9, 'Every list query orders through catalog_order_by');

echo "OK: catalog list sorting whitelist, empty last, no injection\n";
