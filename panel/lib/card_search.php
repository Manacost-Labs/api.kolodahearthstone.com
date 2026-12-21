<?php
declare(strict_types=1);

require_once __DIR__ . '/catalog_queries.php';

/**
 * `card_search` (E26 R3): one query over every section of the card catalogue.
 *
 * GET next-data.php?action=card_search&q=<text>&limit=<1..10, default 5>, read-only. Matches the Russian and
 * English name, `card_id` and DBF of a card, the same fields as the search of a single section. The response
 * is `{ok, query, total, sections: [{card_type, label, total, items: [{key, name, card_id, dbf, image}]}]}`;
 * `card_type` is the value of the section's `?card_type=` (`""` for the Battlegrounds creatures) and `key`
 * is what `cardHref(card_type, key)` of panel-next expects. The contract is documented in
 * panel-next/README.md; panel-next/lib/card-search.ts is its client.
 */
const CARD_SEARCH_MIN_LENGTH = 2;
const CARD_SEARCH_MAX_LENGTH = 100;
const CARD_SEARCH_DEFAULT_LIMIT = 5;
const CARD_SEARCH_MAX_LIMIT = 10;

/**
 * The sections in the menu order. `names` are the searched and shown name columns (the first non-empty is
 * the title), `images` the thumbnail candidates (cards offer arts only, never a finished card picture), `key` the identifier `?card=` takes (see cardKey in
 * panel-next/lib/card-detail.ts), `where` the section's own condition (the same as its list in panel_data.php).
 *
 * @return list<array{card_type: string, label: string, table: string, names: list<string>, card_id: string, dbf: string, key: string, images: list<string>, where: string, params: array<string, string>}>
 */
function card_search_sections(): array
{
    $section = static fn(string $type, string $label, string $table, array $names, array $images, array $extra = []): array => $extra + [
        'card_type' => $type, 'label' => $label, 'table' => $table, 'names' => $names,
        'card_id' => 'card_id', 'dbf' => 'dbf', 'key' => 'card_id', 'images' => $images, 'where' => '', 'params' => [],
    ];
    $sections = [
        $section('', 'Поля сражений', 'battlegrounds_cards', ['name', 'name_en'], ['art_image'], ['where' => "variant_kind = 'base'"]),
        $section('hero', 'Герой', 'battlegrounds_heroes', ['name_ru', 'name_en'], ['hero_image_url', 'hero_full_art_url']),
        $section('hero_skin', 'Скины героев', 'hero_skins', ['name_en'], ['static_image_url', 'full_art_url'], ['where' => "status IN ('ok', 'partial')"]),
        $section('pet', 'Питомцы', 'hearthstone_pets', ['variant_name', 'pet_name'], ['card_image_url'], [
            'where' => "status IN ('ok', 'partial')",
            'key' => "COALESCE(NULLIF(card_id, ''), CAST(variant_id AS CHAR))",
        ]),
        $section('coin', 'Монетки', 'hearthstone_coins', ['card_name_ru', 'card_name_en', 'coin_name_en'], ['image_url', 'crop_image_url']),
        $section('timewarped', 'Хрономальные', 'battlegrounds_timewarped_cards', ['name_ru', 'name_en'], ['art_image_url'], ['where' => "status = 'ok'"]),
        $section('constructed', 'Стандарт/Вольный', 'constructed_cards', ['name_ru', 'name_en'], ['local_crop_image_url', 'crop_image_url', 'local_wiki_full_art_url'], [
            'where' => 'EXISTS (SELECT 1 FROM constructed_format_cards active_format WHERE active_format.card_id = constructed_cards.card_id AND active_format.in_format = 1)',
        ]),
    ];
    foreach ([
        'anomaly' => 'Аномалии', 'quest' => 'Квесты', 'darkmoon_prize' => 'Призы Ярмарки', 'reward' => 'Награды', 'trinket' => 'Аксессуары',
    ] as $type => $label) {
        $sections[] = $section($type, $label, 'battlegrounds_library_cards', ['name_ru', 'name_en'], ['crop_image_url', 'local_full_art_url'], [
            'where' => 'library = :library', 'params' => ['library' => $type],
        ]);
    }
    return $sections;
}

/** @return array{q: string, limit: int} @throws InvalidArgumentException with a Russian message */
function card_search_request(array $get): array
{
    $q = $get['q'] ?? '';
    $q = is_string($q) ? trim($q) : '';
    if (mb_strlen($q) < CARD_SEARCH_MIN_LENGTH) {
        throw new InvalidArgumentException('Введите не меньше двух символов.');
    }
    $limit = $get['limit'] ?? CARD_SEARCH_DEFAULT_LIMIT;
    $limit = is_string($limit) && preg_match('/^-?\d{1,6}$/', $limit) ? (int)$limit : CARD_SEARCH_DEFAULT_LIMIT;
    return [
        'q' => mb_substr($q, 0, CARD_SEARCH_MAX_LENGTH),
        'limit' => max(1, min(CARD_SEARCH_MAX_LIMIT, $limit)),
    ];
}

function card_search_image_url(mixed $value): string
{
    $value = trim((string)$value);
    if ($value === '') return '';
    return preg_match('~^https?://~i', $value) ? $value : 'https://api.kolodahearthstone.com/' . ltrim($value, '/');
}

/** "Exact" is the whole name, the `card_id` or the DBF equal to the query (not a substring of it). */
function card_search_exact(array $section, string $q, array &$params, string $prefix): string
{
    $clauses = [];
    $columns = array_merge($section['names'], [$section['card_id']]);
    foreach ($columns as $index => $column) {
        $name = $prefix . '_e' . $index;
        $clauses[] = 'LOWER(' . $column . ') = LOWER(:' . $name . ')';
        $params[$name] = $q;
    }
    if (ctype_digit($q)) {
        $params[$prefix . '_edbf'] = $q;
        $clauses[] = $section['dbf'] . ' = :' . $prefix . '_edbf';
    }
    return '(' . implode(' OR ', $clauses) . ')';
}

/**
 * Sections with a match, the ones with an exact match first, then the larger ones.
 *
 * @return array{ok: true, query: string, total: int, sections: list<array<string, mixed>>}
 * @throws PDOException
 */
function card_search(PDO $pdo, string $q, int $limit): array
{
    $found = [];
    foreach (card_search_sections() as $position => $section) {
        $match = catalog_columns_filter(array_merge($section['names'], [$section['card_id'], $section['dbf']]), $q, 'q');
        $where = [$match['where']];
        $params = $match['parameters'];
        if ($section['where'] !== '') {
            $where[] = $section['where'];
            $params += $section['params'];
        }
        $whereSql = ' WHERE ' . implode(' AND ', $where);
        $from = ' FROM ' . $section['table'];

        $countParams = $params;
        $exact = card_search_exact($section, $q, $countParams, 'c');
        $count = $pdo->prepare('SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN ' . $exact . ' THEN 1 ELSE 0 END), 0) AS exact_total' . $from . $whereSql);
        card_search_bind($count, $countParams);
        $count->execute();
        $counts = $count->fetch() ?: [];
        $total = (int)($counts['total'] ?? 0);
        if ($total === 0) continue;

        $listParams = $params;
        $order = card_search_exact($section, $q, $listParams, 'o');
        $title = 'COALESCE(' . implode(', ', array_map(static fn(string $c): string => "NULLIF($c, '')", $section['names'])) . ')';
        $select = $section['key'] . ' AS item_key, ' . $title . ' AS item_name, ' . $section['card_id'] . ' AS item_card_id, ' . $section['dbf'] . ' AS item_dbf';
        foreach ($section['images'] as $index => $column) {
            $select .= ', ' . $column . ' AS image_' . $index;
        }
        $list = $pdo->prepare('SELECT ' . $select . $from . $whereSql . ' ORDER BY ' . $order . ' DESC, item_name ASC, item_card_id ASC LIMIT :limit');
        card_search_bind($list, $listParams);
        $list->bindValue(':limit', $limit, PDO::PARAM_INT);
        $list->execute();
        $items = [];
        foreach ($list->fetchAll() as $row) {
            $image = '';
            foreach (array_keys($section['images']) as $index) {
                $image = card_search_image_url($row['image_' . $index] ?? '');
                if ($image !== '') break;
            }
            $items[] = [
                'key' => (string)($row['item_key'] ?? ''),
                'name' => (string)($row['item_name'] ?? ''),
                'card_id' => (string)($row['item_card_id'] ?? ''),
                'dbf' => ($row['item_dbf'] ?? null) === null ? null : (int)$row['item_dbf'],
                'image' => $image,
            ];
        }
        $found[] = [
            'position' => $position, 'exact' => (int)($counts['exact_total'] ?? 0) > 0,
            'section' => ['card_type' => $section['card_type'], 'label' => $section['label'], 'total' => $total, 'items' => $items],
        ];
    }
    usort($found, static fn(array $a, array $b): int => [(int)$b['exact'], $b['section']['total'], $a['position']] <=> [(int)$a['exact'], $a['section']['total'], $b['position']]);
    $sections = array_column($found, 'section');
    return ['ok' => true, 'query' => $q, 'total' => array_sum(array_column($sections, 'total')), 'sections' => $sections];
}

function card_search_bind(PDOStatement $statement, array $params): void
{
    foreach ($params as $name => $value) {
        $statement->bindValue(':' . $name, $value, PDO::PARAM_STR);
    }
}
