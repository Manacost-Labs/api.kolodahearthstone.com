<?php
declare(strict_types=1);

/** Native PDO prepares require a different placeholder for every occurrence. */
function constructed_search_filter(string $query): array
{
    $clauses = [];
    $parameters = [];
    foreach (['name_ru','name_en','card_id','dbf','text_ru','text_en','flavor_ru','flavor_en'] as $column) {
        $parameter = 'q_' . $column;
        $clauses[] = 'c.' . $column . ' LIKE :' . $parameter;
        $parameters[$parameter] = '%' . $query . '%';
    }
    return ['where'=>'(' . implode(' OR ', $clauses) . ')','parameters'=>$parameters];
}

/**
 * LIKE pattern for a literal user string: `%` and `_` typed by the user match themselves
 * (the escape character is `|`, so `ESCAPE '|'` must follow the LIKE).
 */
function catalog_like_pattern(string $query): string
{
    return '%' . str_replace(['|', '%', '_'], ['||', '|%', '|_'], $query) . '%';
}

/**
 * `(col LIKE :p_col OR …)` over the given columns, bound as data. Every occurrence gets its own
 * placeholder (native PDO prepares). `$prefix` keeps the names apart when a statement holds several filters.
 *
 * @param list<string> $columns SQL column expressions, trusted (never user input)
 * @return array{where: string, parameters: array<string, string>}
 */
function catalog_columns_filter(array $columns, string $query, string $prefix = 'q'): array
{
    $clauses = [];
    $parameters = [];
    foreach (array_values($columns) as $index => $column) {
        $name = $prefix . '_' . $index;
        $clauses[] = $column . " LIKE :" . $name . " ESCAPE '|'";
        $parameters[$name] = catalog_like_pattern($query);
    }
    return ['where' => '(' . implode(' OR ', $clauses) . ')', 'parameters' => $parameters];
}
