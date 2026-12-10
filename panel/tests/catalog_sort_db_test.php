<?php
declare(strict_types=1);
// Runs the catalogue ordering on a real MariaDB. Skipped unless CATALOG_SORT_DSN (and _USER/_PASS) point at a
// throwaway database with panel/sql/schema.mysql.sql loaded, e.g. a local mariadb:10.11 container.
// Safety: it refuses any database whose name does not end in `_test` (or is listed in CATALOG_SORT_ALLOW_DB), and
// it never changes a real table: every table it reads is first shadowed by a TEMPORARY table of the same name
// (visible to this session only), so all inserts and deletes land in the shadow. No DELETE/TRUNCATE/DROP of a
// non-temporary table anywhere in this file.
require __DIR__ . '/../lib/catalog_sort.php';

$dsn = getenv('CATALOG_SORT_DSN');
if ($dsn === false || $dsn === '') {
    echo "SKIP: catalog sort on MariaDB (CATALOG_SORT_DSN is not set)\n";
    return;
}
$pdo = new PDO($dsn, (string)getenv('CATALOG_SORT_USER'), (string)getenv('CATALOG_SORT_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$database = (string)$pdo->query('SELECT DATABASE()')->fetchColumn();
$allowed = array_filter(explode(',', (string)getenv('CATALOG_SORT_ALLOW_DB')));
if (!str_ends_with($database, '_test') && !in_array($database, $allowed, true)) {
    throw new RuntimeException("Refusing to run on database '$database': its name must end in _test (or be in CATALOG_SORT_ALLOW_DB)");
}
$pdo->exec('CREATE TEMPORARY TABLE c (card_id VARCHAR(20) PRIMARY KEY, name_ru VARCHAR(40) NULL, name_en VARCHAR(40) NULL, rarity VARCHAR(20) NULL, rarity_id SMALLINT NULL)');
// A visible rarity with an empty rarity_id (1577 of 9951 cards on production) must not fall into the empty tail.
$rows = [
    ['A_LEG', 'Легенда', 'Leg', 'LEGENDARY', null], ['B_FREE', 'Бесплатная', 'Free', 'free', null],
    ['C_COM', 'Обычная', 'Com', 'COMMON', 1], ['D_NONE', 'Без', 'None', null, null], ['E_BLANK', 'Пустая', 'Blank', '', null],
    ['F_EPIC', 'Эпик', 'Epic', 'Epic', null], ['G_RARE', 'Редкая', 'Rare', 'RARE', 3], ['H_ODD', 'Иная', 'Odd', 'MYTHIC', null],
];
$insert = $pdo->prepare('INSERT INTO c VALUES (?, ?, ?, ?, ?)');
foreach ($rows as $row) {
    $insert->execute($row);
}
$order = static function (string $dir) use ($pdo): array {
    $spec = catalog_sort_spec('constructed', 'rarity', $dir);
    $sql = 'SELECT card_id FROM c ORDER BY ' . catalog_order_by($spec, 'c.name_ru IS NULL, c.name_ru ASC, c.card_id ASC');
    return $pdo->query($sql)->fetchAll(PDO::FETCH_COLUMN);
};
$ascending = $order('asc');
$expected = ['B_FREE', 'C_COM', 'G_RARE', 'F_EPIC', 'A_LEG', 'H_ODD'];
if (array_slice($ascending, 0, 6) !== $expected || !in_array($ascending[6], ['D_NONE', 'E_BLANK'], true)) {
    throw new RuntimeException('Rarity ascending: ' . implode(',', $ascending));
}
$descending = $order('desc');
if (array_slice($descending, 0, 6) !== array_reverse($expected) || !in_array($descending[6], ['D_NONE', 'E_BLANK'], true)) {
    throw new RuntimeException('Rarity descending: ' . implode(',', $descending));
}


// Pages: with every sort key (and the default order) over rows that tie on every visible value, consecutive pages
// of two rows hold each row exactly once, because each order ends in the table's primary key.
$tables = [
    'battleground' => 'battlegrounds_cards', 'hero' => 'battlegrounds_heroes', 'hero_skin' => 'hero_skins',
    'pet' => 'hearthstone_pets', 'coin' => 'hearthstone_coins', 'timewarped' => 'battlegrounds_timewarped_cards',
    'library' => 'battlegrounds_library_cards',
];
$pdo->exec("SET SESSION sql_mode=''");
$checked = 0;
foreach ($tables as $group => $table) {
    // `CREATE TEMPORARY TABLE t LIKE t` fails in MariaDB (1066); the real DDL, made temporary, shadows the table.
    $ddl = (string)$pdo->query("SHOW CREATE TABLE $table")->fetch(PDO::FETCH_NUM)[1];
    $ddl = preg_replace('/^CREATE TABLE/', 'CREATE TEMPORARY TABLE', $ddl);
    $ddl = preg_replace('/,\s*CONSTRAINT [^\n]*FOREIGN KEY[^\n]*/', '', $ddl); // temporary tables take no foreign keys
    $pdo->exec($ddl);
    $meta = $pdo->query("SHOW COLUMNS FROM $table")->fetchAll(PDO::FETCH_ASSOC);
    $pdo->exec("DELETE FROM $table");
    for ($i = 1; $i <= 9; $i++) {
        $row = [];
        foreach ($meta as $column) {
            $name = $column['Field'];
            $type = $column['Type'];
            $unique = preg_match('/(^|_)(dbf|id)$/', $name) === 1 && str_contains($type, 'int');
            if (str_ends_with($name, '_json')) {
                $row[$name] = '{}';
            } elseif ($name === 'card_id') {
                $row[$name] = "C$i";
            } elseif ($name === 'library') {
                $row[$name] = 'quest';
            } elseif ($name === 'status') {
                $row[$name] = 'ok';
            } elseif ($unique) {
                $row[$name] = $i * 1000 + crc32($name) % 900;
            } elseif (preg_match('/int|decimal/', $type)) {
                $row[$name] = 1; // every visible number ties
            } elseif (preg_match('/date|timestamp/', $type)) {
                $row[$name] = '2026-01-01 00:00:00';
            } else {
                $row[$name] = 'same'; // every visible text ties
            }
        }
        $names = implode(',', array_map(static fn(string $c): string => "`$c`", array_keys($row)));
        $pdo->prepare("INSERT INTO $table ($names) VALUES (" . implode(',', array_fill(0, count($row), '?')) . ')')->execute(array_values($row));
    }
    $primary = array_column(array_filter($meta, static fn(array $c): bool => $c['Key'] === 'PRI'), 'Field');
    $keyList = implode(', ', $primary);
    foreach (array_merge([null], array_keys(catalog_sort_columns($group))) as $key) {
        foreach (['asc', 'desc'] as $dir) {
            $spec = $key === null ? null : catalog_sort_spec($group, $key, $dir);
            $order = catalog_order_by($spec, catalog_default_order($group));
            $seen = [];
            for ($offset = 0; $offset < 10; $offset += 2) {
                $rows = $pdo->query("SELECT CONCAT_WS('|', $keyList) FROM $table ORDER BY $order LIMIT 2 OFFSET $offset")->fetchAll(PDO::FETCH_COLUMN);
                array_push($seen, ...$rows);
            }
            if (count($seen) !== 9 || count(array_unique($seen)) !== 9) {
                throw new RuntimeException("$group/" . ($key ?? 'default') . "/$dir: pages repeat or skip rows: " . implode(',', $seen));
            }
            $checked++;
        }
    }
}
echo "OK: catalog sort on MariaDB, rarity by the shown slug with empty last; $checked tied orders page without repeats or gaps\n";
