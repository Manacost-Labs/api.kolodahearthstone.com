<?php
declare(strict_types=1);
require __DIR__ . '/../lib/card_search.php';

function expect(bool $condition, string $message): void { if (!$condition) throw new RuntimeException($message); }

/** Serves canned rows for the section a statement reads, and remembers what was bound. */
class SearchTestStatement extends PDOStatement
{
    public array $bindings = [];
    public function __construct(public string $sql, private Closure $rows) {}
    public function bindValue(string|int $param, mixed $value, int $type = PDO::PARAM_STR): bool
    {
        $this->bindings[ltrim((string)$param, ':')] = $value;
        return true;
    }
    public function execute(?array $params = null): bool { return true; }
    public function fetch(int $mode = PDO::FETCH_DEFAULT, int $cursorOrientation = PDO::FETCH_ORI_NEXT, int $cursorOffset = 0): mixed
    {
        $section = ($this->rows)($this);
        return ['total' => $section['total'] ?? 0, 'exact_total' => $section['exact'] ?? 0];
    }
    public function fetchAll(int $mode = PDO::FETCH_DEFAULT, mixed ...$args): array { return (($this->rows)($this))['items'] ?? []; }
}
/** `$sections`: `card_type` => ['total', 'exact', 'items'] (the library sections are told apart by `:library`). */
class SearchTestPDO extends PDO
{
    public array $statements = [];
    public function __construct(private array $sections) {}
    public function prepare(string $query, array $options = []): PDOStatement|false
    {
        $statement = new SearchTestStatement($query, function (SearchTestStatement $s): array {
            preg_match('/ FROM (\w+)/', $s->sql, $from);
            $type = $s->bindings['library'] ?? ['battlegrounds_cards' => '', 'battlegrounds_heroes' => 'hero', 'hero_skins' => 'hero_skin',
                'hearthstone_pets' => 'pet', 'hearthstone_coins' => 'coin', 'battlegrounds_timewarped_cards' => 'timewarped',
                'constructed_cards' => 'constructed'][$from[1]];
            return $this->sections[$type] ?? [];
        });
        $this->statements[] = $statement;
        return $statement;
    }
}
$item = static fn(string $key, string $name, int $dbf, string $image = ''): array => [
    'item_key' => $key, 'item_name' => $name, 'item_card_id' => $key, 'item_dbf' => $dbf, 'image_0' => $image,
];

// 1. A request: trimmed, at least two characters, limit clamped to 1..10 with a default of 5.
foreach (['', ' ', 'a', ' a ', null, ['x']] as $bad) {
    try { card_search_request(['q' => $bad]); expect(false, 'a short query must be refused'); }
    catch (InvalidArgumentException $e) { expect($e->getMessage() !== '' && preg_match('/[а-я]/ui', $e->getMessage()) === 1, 'the refusal is in Russian'); }
}
expect(card_search_request(['q' => '  Талнос '])['q'] === 'Талнос', 'the query is trimmed');
expect(card_search_request(['q' => 'ab'])['limit'] === 5, 'the default limit is 5');
foreach ([['99', 10], ['11', 10], ['10', 10], ['3', 3], ['0', 1], ['-4', 1], ['abc', 5], [['1'], 5]] as [$given, $want]) {
    $got = card_search_request(['q' => 'ab', 'limit' => $given])['limit'];
    expect($got === $want, 'limit ' . json_encode($given) . ' must become ' . $want . ', got ' . $got);
}
expect(mb_strlen(card_search_request(['q' => str_repeat('ы', 500)])['q']) === CARD_SEARCH_MAX_LENGTH, 'a long query is cut');

// 2. The same card in two sections is found in both; sections with an exact match come first, then the bigger.
$pdo = new SearchTestPDO([
    '' => ['total' => 4, 'exact' => 0, 'items' => [$item('BG_X_1', 'Талнос-страж', 1, '/uploads/a.png')]],
    'constructed' => ['total' => 2, 'exact' => 1, 'items' => [$item('CORE_EX1_012', 'Маг крови Талнос', 69655, 'https://example.test/t.png')]],
    'hero' => ['total' => 1, 'exact' => 1, 'items' => [$item('TB_H', 'Талнос', 7)]],
    'quest' => ['total' => 3, 'exact' => 0, 'items' => [$item('Q_1', 'Задание Талноса', 9)]],
]);
$result = card_search($pdo, 'Талнос', 5);
expect($result['ok'] === true && $result['query'] === 'Талнос', 'envelope');
expect($result['total'] === 10, 'total is the sum of the sections');
expect(array_column($result['sections'], 'card_type') === ['constructed', 'hero', '', 'quest'], 'order: exact first (bigger first), then by size, got ' . json_encode(array_column($result['sections'], 'card_type')));
expect($result['sections'][0]['label'] === 'Стандарт/Вольный' && $result['sections'][0]['total'] === 2, 'section label and total');
expect($result['sections'][0]['items'][0] === ['key' => 'CORE_EX1_012', 'name' => 'Маг крови Талнос', 'card_id' => 'CORE_EX1_012', 'dbf' => 69655, 'image' => 'https://example.test/t.png'], 'item shape');
expect($result['sections'][2]['items'][0]['image'] === 'https://api.kolodahearthstone.com/uploads/a.png', 'a relative image becomes absolute');
expect($result['sections'][1]['items'][0]['image'] === '', 'no image is an empty string');
$keys = array_merge(...array_map(static fn(array $s): array => array_column($s['items'], 'key'), $result['sections']));
expect(count($keys) === 4, 'one item per section here');

// 3. Nothing found.
$empty = card_search(new SearchTestPDO([]), 'zzzz', 5);
expect($empty === ['ok' => true, 'query' => 'zzzz', 'total' => 0, 'sections' => []], 'nothing found: total 0 and no sections');

// 4. SQL: the query is data, every placeholder is unique per statement, the limit is bound.
$hostile = "x') OR 1=1 -- Талнос 100% _";
$pdo = new SearchTestPDO(['constructed' => ['total' => 1, 'exact' => 0, 'items' => [$item('A', 'A', 1)]]]);
card_search($pdo, $hostile, 3);
expect(count($pdo->statements) >= 13, 'every section is counted');
foreach ($pdo->statements as $statement) {
    expect(strpos($statement->sql, 'OR 1=1') === false && strpos($statement->sql, 'Талнос') === false, 'the query text must not be in the SQL');
    preg_match_all('/:([a-z_0-9]+)/', $statement->sql, $used);
    expect(count($used[1]) === count(array_unique($used[1])), 'placeholders are unique (native prepares): ' . $statement->sql);
    foreach ($used[1] as $name) {
        if ($name !== 'limit') expect(array_key_exists($name, $statement->bindings), 'unbound placeholder :' . $name);
    }
    expect(array_diff(array_keys($statement->bindings), $used[1]) === [], 'bound but unused placeholder');
}
$likes = array_filter($pdo->statements[0]->bindings, static fn($v, $k) => str_starts_with($k, 'q_'), ARRAY_FILTER_USE_BOTH);
expect($likes !== [] && array_values(array_unique($likes)) === ['%' . str_replace(['%', '_'], ['|%', '|_'], $hostile) . '%'], 'wildcards of the query are escaped');
$withList = array_values(array_filter($pdo->statements, static fn($s) => strpos($s->sql, 'LIMIT :limit') !== false));
expect($withList !== [] && $withList[0]->bindings['limit'] === 3, 'the limit is bound');
expect(count($withList) === 1, 'the items are read only for sections with a match');

// 5. Every section reads its own table with its own condition; the library sections share one table.
$sql = implode("\n", array_map(static fn($s) => $s->sql, $pdo->statements));
foreach (['battlegrounds_cards', 'battlegrounds_heroes', 'hero_skins', 'hearthstone_pets', 'hearthstone_coins', 'battlegrounds_timewarped_cards', 'constructed_cards', 'battlegrounds_library_cards'] as $table) {
    expect(strpos($sql, 'FROM ' . $table) !== false, 'section table ' . $table);
}
expect(strpos($sql, "variant_kind = 'base'") !== false, 'Battlegrounds golden variants are not separate cards');
expect(array_column(card_search_sections(), 'card_type') === ['', 'hero', 'hero_skin', 'pet', 'coin', 'timewarped', 'constructed', 'anomaly', 'quest', 'darkmoon_prize', 'reward', 'trinket'], 'section list and order');
expect(array_values(array_unique(array_column(card_search_sections(), 'label'))) === array_column(card_search_sections(), 'label'), 'labels are unique');
$images = array_column(card_search_sections(), 'images', 'card_type');
foreach (['', 'timewarped', 'constructed', 'anomaly', 'quest', 'darkmoon_prize', 'reward', 'trinket'] as $type) {
    foreach ($images[$type] as $column) {
        expect(preg_match('/(^|_)art(_|$)|crop/', $column) === 1, 'a card offers its arts, not a finished card: ' . $type . ' ' . $column);
    }
}
expect($images['hero'][0] === 'hero_image_url' && $images['hero_skin'][0] === 'static_image_url' && $images['pet'] === ['card_image_url'] && $images['coin'][0] === 'image_url', 'heroes, skins, pets and coins keep their pictures');

// 6. A DBF is also an exact match; text that is not a number never reaches the DBF comparison.
$pdo = new SearchTestPDO([]);
card_search($pdo, '69655', 5);
expect(strpos($pdo->statements[0]->sql, 'dbf = :c_edbf') !== false, 'a numeric query is compared with the DBF');
$pdo = new SearchTestPDO([]);
card_search($pdo, 'Талнос', 5);
expect(strpos($pdo->statements[0]->sql, 'dbf = :') === false, 'a name is not compared with the DBF');

echo "OK: card_search contract\n";
