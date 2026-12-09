<?php
declare(strict_types=1);

/**
 * Storage totals for the «Источники данных» page, beyond the API `data/`
 * directory: pictures/arts and the catalogue database. Read-only and cheap:
 *
 *   media   - platform/scripts/index-media-assets.php writes var/media-usage.json
 *             after each index run (one GROUP BY over platform.media_assets).
 *             The panel never walks uploads/ and never touches the S3 mount
 *             (a cold stat there is an S3 request).
 *   catalog - information_schema.TABLES of the panel MySQL schema, grouped into
 *             sections; cached for 10 minutes in the panel var directory.
 *
 * Every part is optional: a missing file or an unreadable schema gives null
 * for that part, never an exception.
 */

const STORAGE_SUMMARY_MEDIA_FILE = 'media-usage.json';
const STORAGE_SUMMARY_CATALOG_CACHE_FILE = 'catalog-db-usage.json';
const STORAGE_SUMMARY_CATALOG_TTL = 600;

const STORAGE_SUMMARY_MEDIA_LABELS = [
    'art' => 'Арты карт',
    'card-history-media' => 'Картинки истории карт',
    'card-renders' => 'Рендеры карт',
    'card-tiles' => 'Плитки карт',
    'cards' => 'Картинки карт',
    'constructed-crops' => 'Арты конструкта (обрезки)',
    'constructed-golden' => 'Золотые карты конструкта',
    'constructed-related' => 'Связанные карты конструкта',
    'constructed-related-art' => 'Арты связанных карт конструкта',
    'constructed-related-wiki-full-art' => 'Полные арты связанных карт',
    'framed' => 'Карты в рамке',
    'golden' => 'Золотые карты',
    'hero-skins' => 'Образы героев',
    'horizontal-art' => 'Горизонтальные арты',
    'library-full-art' => 'Полные арты библиотеки',
    'pets' => 'Питомцы',
    'uploads' => 'Загруженные файлы',
];

const STORAGE_SUMMARY_CATALOG_SECTIONS = [
    'history' => 'История карт',
    'localization' => 'Локализации',
    'battlegrounds' => 'Карты Полей сражений',
    'constructed' => 'Конструкт',
    'other' => 'Прочее',
];

function storage_summary_var_directory(): string
{
    return dirname(__DIR__) . '/var';
}

function storage_summary_iso($value): ?string
{
    if (!is_string($value) || $value === '') {
        return null;
    }
    $time = date_create_immutable($value);

    return $time === false ? null : $time->setTimezone(new DateTimeZone('UTC'))->format(DATE_ATOM);
}

/**
 * Media totals from the indexer's summary file.
 *
 * @return array{measured_at:?string,total_bytes:int,files:int,groups:list<array{label:string,asset_group:string,bytes:int,files:int}>}|null
 */
function storage_summary_media(?string $path = null): ?array
{
    $path ??= storage_summary_var_directory() . '/' . STORAGE_SUMMARY_MEDIA_FILE;
    $body = is_file($path) ? @file_get_contents($path) : false;
    if (!is_string($body)) {
        return null;
    }
    try {
        $data = json_decode($body, true, 16, JSON_THROW_ON_ERROR);
    } catch (Throwable) {
        return null;
    }
    if (!is_array($data) || !is_array($data['groups'] ?? null) || !is_int($data['total_bytes'] ?? null)) {
        return null;
    }
    $groups = [];
    $files = 0;
    foreach ($data['groups'] as $group) {
        if (!is_array($group) || !is_string($group['asset_group'] ?? null) || !is_int($group['bytes'] ?? null)) {
            continue;
        }
        $name = $group['asset_group'];
        $groups[] = [
            'label' => STORAGE_SUMMARY_MEDIA_LABELS[$name] ?? 'Прочее: ' . $name,
            'asset_group' => $name,
            'bytes' => max(0, $group['bytes']),
            'files' => is_int($group['files'] ?? null) ? max(0, $group['files']) : 0,
        ];
        $files += end($groups)['files'];
    }

    return [
        'measured_at' => storage_summary_iso($data['measured_at'] ?? null),
        'total_bytes' => max(0, $data['total_bytes']),
        'files' => $files,
        'groups' => $groups,
    ];
}

function storage_summary_catalog_section(string $table): string
{
    $table = strtolower($table);
    if (str_starts_with($table, 'catalog_card_version')) {
        return 'history';
    }
    if (preg_match('/^cards_[a-z]{2}$/', $table) === 1 || str_contains($table, 'localization') || str_contains($table, 'translation')) {
        return 'localization';
    }
    if (str_starts_with($table, 'battlegrounds_')) {
        return 'battlegrounds';
    }
    if (str_starts_with($table, 'constructed_') || in_array($table, ['cards', 'corecard', 'hearthstone_card_catalog'], true)) {
        return 'constructed';
    }

    return 'other';
}

/**
 * @param list<array{table_name:string,bytes:int}> $tables
 * @return array{measured_at:string,total_bytes:int,sections:list<array{key:string,label:string,bytes:int,tables:int}>}
 */
function storage_summary_catalog_from_tables(array $tables, string $measuredAt): array
{
    $sections = [];
    foreach (STORAGE_SUMMARY_CATALOG_SECTIONS as $key => $label) {
        $sections[$key] = ['key' => $key, 'label' => $label, 'bytes' => 0, 'tables' => 0];
    }
    $total = 0;
    foreach ($tables as $table) {
        $bytes = max(0, (int)$table['bytes']);
        $key = storage_summary_catalog_section((string)$table['table_name']);
        $sections[$key]['bytes'] += $bytes;
        $sections[$key]['tables']++;
        $total += $bytes;
    }
    $sections = array_values(array_filter($sections, static fn(array $section): bool => $section['tables'] > 0));
    usort($sections, static fn(array $a, array $b): int => $b['bytes'] <=> $a['bytes']);

    return ['measured_at' => $measuredAt, 'total_bytes' => $total, 'sections' => $sections];
}

/** @return list<array{table_name:string,bytes:int}> */
function storage_summary_catalog_query(): array
{
    $configFile = dirname(__DIR__) . '/config.php';
    if (!is_file($configFile)) {
        throw new RuntimeException('Panel database config is missing.');
    }
    $config = require $configFile;
    $pdo = new PDO($config['db']['dsn'], $config['db']['user'], $config['db']['password'], [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
        PDO::ATTR_TIMEOUT => 3,
    ]);
    $rows = $pdo->query(
        'SELECT TABLE_NAME AS table_name, COALESCE(DATA_LENGTH, 0) + COALESCE(INDEX_LENGTH, 0) AS bytes '
        . "FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'"
    )->fetchAll();

    return array_map(static fn(array $row): array => ['table_name' => (string)$row['table_name'], 'bytes' => (int)$row['bytes']], $rows);
}

/**
 * Catalogue database size by section, cached for 10 minutes.
 *
 * @param (callable(): list<array{table_name:string,bytes:int}>)|null $query test seam
 */
function storage_summary_catalog(?callable $query = null, ?string $cacheDirectory = null, ?int $now = null): ?array
{
    $now ??= time();
    $cacheFile = ($cacheDirectory ?? storage_summary_var_directory()) . '/' . STORAGE_SUMMARY_CATALOG_CACHE_FILE;
    $cached = is_file($cacheFile) ? @file_get_contents($cacheFile) : false;
    if (is_string($cached) && $now - (int)@filemtime($cacheFile) <= STORAGE_SUMMARY_CATALOG_TTL) {
        $data = json_decode($cached, true);
        if (is_array($data) && is_array($data['sections'] ?? null) && is_int($data['total_bytes'] ?? null)) {
            return $data;
        }
    }
    try {
        $summary = storage_summary_catalog_from_tables(($query ?? 'storage_summary_catalog_query')(), gmdate('Y-m-d\TH:i:s\Z', $now));
    } catch (Throwable) {
        return null;
    }
    $temporary = $cacheFile . '.' . bin2hex(random_bytes(4)) . '.tmp';
    if (is_dir(dirname($cacheFile)) && @file_put_contents($temporary, json_encode($summary, JSON_UNESCAPED_UNICODE)) !== false) {
        @chmod($temporary, 0600);
        if (!@rename($temporary, $cacheFile)) {
            @unlink($temporary);
        }
    }

    return $summary;
}

/** @return array{media:?array,catalog:?array} */
function storage_summary_load(): array
{
    return ['media' => storage_summary_media(), 'catalog' => storage_summary_catalog()];
}
