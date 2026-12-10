<?php
declare(strict_types=1);
// Runs the constructed ordering on a real MariaDB. Skipped unless CATALOG_SORT_DSN (and _USER/_PASS) point at a
// throwaway database, e.g. a local mariadb:10.11 container; it only creates and drops a TEMPORARY table.
require __DIR__ . '/../lib/catalog_sort.php';

$dsn = getenv('CATALOG_SORT_DSN');
if ($dsn === false || $dsn === '') {
    echo "SKIP: catalog sort on MariaDB (CATALOG_SORT_DSN is not set)\n";
    return;
}
$pdo = new PDO($dsn, (string)getenv('CATALOG_SORT_USER'), (string)getenv('CATALOG_SORT_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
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
echo "OK: catalog sort on MariaDB, rarity by the shown slug with empty last\n";
