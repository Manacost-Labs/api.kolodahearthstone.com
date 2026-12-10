<?php
declare(strict_types=1);

/**
 * Sorting of the catalogue list (`action=list`, parameters `sort` and `dir`).
 *
 * The column is chosen from a fixed whitelist per section: the request value is only a lookup key and never
 * reaches the SQL text; the direction is mapped to the literal ASC or DESC. Empty values (NULL, and an empty
 * string in a text column) always come last, in both directions. The keys are the column keys of
 * panel-next/lib/catalog-columns.ts (`tests/fixtures/catalog-sort-keys.json` keeps the two lists equal).
 */

/**
 * @return array<string, array{0: string, 1: 'text'|'num'}> key => [SQL expression, kind]
 */
function catalog_sort_columns(string $group): array
{
    $updated = ['COALESCE(updated_at, changed_at)', 'num'];
    $name = static fn(string $expression): array => [$expression, 'text'];
    $text = static fn(string $column): array => [$column, 'text'];
    $number = static fn(string $column): array => [$column, 'num'];
    switch ($group) {
        case 'hero':
            return [
                'name' => $name("COALESCE(NULLIF(name_ru, ''), name_en)"),
                'card_id' => $text('card_id'),
                'armor' => $number('armor'),
                'duos_armor' => $number('duos_armor'),
                'updated' => $updated,
            ];
        case 'hero_skin':
            return [
                'name' => $name('name_en'),
                'card_id' => $text('card_id'),
                'class' => $text("COALESCE(NULLIF(class_name_ru, ''), class_name_en)"),
                'character_name' => $text('character_name'),
                'rarity' => $text("COALESCE(NULLIF(rarity_name_ru, ''), rarity_name_en)"),
                'category' => $text("COALESCE(NULLIF(primary_category_ru, ''), primary_category_en)"),
                'release_date' => $number('release_date'),
                'updated' => $updated,
            ];
        case 'pet':
            return [
                'name' => $name("COALESCE(NULLIF(variant_name, ''), pet_name)"),
                'pet_name' => $text('pet_name'),
                'level' => $number('level'),
                'card_id' => $text('card_id'),
                'dbf' => $number('dbf'),
                'release_date' => $number('release_date'),
                'updated' => $updated,
            ];
        case 'coin':
            return [
                'name' => $name("COALESCE(NULLIF(card_name_ru, ''), NULLIF(coin_name_en, ''), card_name_en)"),
                'card_id' => $text('card_id'),
                'name_en' => $text("COALESCE(NULLIF(coin_name_en, ''), card_name_en)"),
                'artist' => $text('artist'),
                'cosmetic_sort_order' => $number('cosmetic_sort_order'),
                'release_date' => $number('release_date'),
                'updated' => $updated,
            ];
        case 'timewarped':
            return [
                'name' => $name("COALESCE(NULLIF(name_ru, ''), name_en)"),
                'card_id' => $text('card_id'),
                'tavern_tier' => $number('tavern_tier'),
                'cost' => $number('cost'),
                'attack' => $number('attack'),
                'health' => $number('health'),
                'updated' => $updated,
            ];
        case 'constructed':
            return [
                'name' => $name("COALESCE(NULLIF(c.name_ru, ''), c.name_en)"),
                'card_id' => $text('c.card_id'),
                'mana_cost' => $number('c.mana_cost'),
                'attack' => $number('c.attack'),
                'health' => $number('c.health'),
                'rarity' => $number(
                    // The cell shows c.rarity (rarity_id is empty on part of the cards): rank the slug, Free first.
                    "CASE WHEN NULLIF(c.rarity, '') IS NULL THEN NULL WHEN UPPER(c.rarity) = 'FREE' THEN 1"
                    . " WHEN UPPER(c.rarity) = 'COMMON' THEN 2 WHEN UPPER(c.rarity) = 'RARE' THEN 3"
                    . " WHEN UPPER(c.rarity) = 'EPIC' THEN 4 WHEN UPPER(c.rarity) = 'LEGENDARY' THEN 5 ELSE 6 END"
                ),
                'card_set' => $text('c.card_set'),
                'updated' => ['COALESCE(c.updated_at, c.changed_at)', 'num'],
            ];
        case 'library':
            return [
                'name' => $name("COALESCE(NULLIF(name_ru, ''), name_en)"),
                'card_id' => $text('card_id'),
                'tier' => $number('tier_value'),
                'group' => $text('group_name_ru'),
                'mana_cost' => $number('mana_cost'),
                'in_pool' => $number('in_pool'),
                'updated' => $updated,
            ];
        default:
            return [
                'name' => $name("COALESCE(NULLIF(name, ''), name_en)"),
                'card_id' => $text('card_id'),
                'tavern_tier' => $number('tavern_tier'),
                'attack' => $number('attack'),
                'health' => $number('health'),
                'in_pool' => $number('in_pool'),
                'duos_only' => $number('duos_only'),
                'updated' => $updated,
            ];
    }
}

/** Every group and its sortable column keys, in the order the client lists them. */
function catalog_sort_groups(): array
{
    $keys = [];
    foreach (['battleground', 'hero', 'hero_skin', 'pet', 'coin', 'timewarped', 'constructed', 'library'] as $group) {
        $keys[$group] = array_keys(catalog_sort_columns($group));
    }
    return $keys;
}

/**
 * The ordering asked for, or null for the section's own order (no or unknown `sort`, anything but a string).
 *
 * @param mixed $sort raw `sort` request value
 * @param mixed $dir raw `dir` request value
 * @return array{key: string, empty: string, value: string, dir: 'ASC'|'DESC'}|null
 */
function catalog_sort_spec(string $group, $sort, $dir): ?array
{
    if (!is_string($sort) || $sort === '') {
        return null;
    }
    $columns = catalog_sort_columns($group);
    if (!array_key_exists($sort, $columns)) {
        return null;
    }
    [$expression, $kind] = $columns[$sort];
    return [
        'key' => $sort,
        // Text columns hold both NULL and '' for «no value»; a number compared with '' would read as 0.
        'empty' => $kind === 'text' ? "($expression IS NULL OR $expression = '')" : "($expression IS NULL)",
        'value' => $expression,
        'dir' => is_string($dir) && strtolower($dir) === 'desc' ? 'DESC' : 'ASC',
    ];
}

/**
 * `ORDER BY` body (no keyword): the requested column with empty values last, then the section's own order,
 * so equal values keep a stable position from page to page (the caller's default ends in the primary key,
 * which makes the whole order unique and the pages free of repeats and gaps).
 *
 * @param array{empty: string, value: string, dir: string}|null $spec
 */
function catalog_order_by(?array $spec, string $default, string $emptyAs = '', string $valueAs = ''): string
{
    if ($spec === null) {
        return $default;
    }
    return ($emptyAs !== '' ? $emptyAs : $spec['empty']) . ' ASC, '
        . ($valueAs !== '' ? $valueAs : $spec['value']) . ' ' . $spec['dir'] . ', ' . $default;
}

/**
 * The section's own order (no `sort`). Each ends in the table's primary key, so the whole order is unique and
 * pages never repeat or skip a row. `constructed_outer` is the same order over the page subquery alias.
 */
function catalog_default_order(string $group): string
{
    $orders = [
        'battleground' => 'in_pool DESC, tavern_tier IS NULL, tavern_tier ASC, name ASC, id ASC',
        'hero' => 'name_en ASC, card_id ASC',
        'hero_skin' => 'class_name_en IS NULL, class_name_en ASC, name_en ASC, card_id ASC',
        'pet' => 'pet_id ASC, level IS NULL, level ASC, variant_id ASC',
        'coin' => 'cosmetic_sort_order IS NULL, cosmetic_sort_order ASC, coin_name_en ASC, card_id ASC',
        'timewarped' => 'tavern_tier IS NULL, tavern_tier ASC, card_type ASC, name_en ASC, card_id ASC',
        'constructed' => 'c.name_ru IS NULL, c.name_ru ASC, c.name_en ASC, c.card_id ASC',
        'constructed_outer' => 'page.name_ru IS NULL, page.name_ru ASC, page.name_en ASC, page.card_id ASC',
        'library' => 'in_pool DESC, sort_order IS NULL, sort_order ASC, name_ru ASC, library ASC, card_id ASC',
    ];
    return $orders[$group];
}
