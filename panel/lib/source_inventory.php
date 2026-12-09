<?php
declare(strict_types=1);

/**
 * Module `sources` of the statistics panel: one row per data source with the
 * origin, schedule, one status, 30-day provider spend, stored volume and the
 * last run duration. Read-only; all inputs come from the local Data API:
 *
 *   /v1/sources                 (ttl 60)  the row skeleton; failure => RuntimeException (502)
 *   /ops/provider-usage?days=30 (ttl 300) by-source requests, failures, traffic, cost
 *   /ops/storage-usage          (ttl 600) by-source stored bytes (S2 #189)
 *   /ops/summary?since_hours=72 (ttl 300) vulnerabilities[].last_duration_ms
 *   lib/storage_summary.php               pictures/arts (media-usage.json from the media indexer)
 *                                         and the catalogue MySQL size (information_schema), S11 #198
 *
 * A failure of any request except /v1/sources leaves the dependent fields
 * empty and adds a Russian entry to `warnings`. Fields added by S1 #188
 * (site_name, site_url, group_ru, title_ru, description_ru, schedule_label)
 * may be absent on an older API: a fallback without raw ids is used.
 */

const SOURCE_INVENTORY_STATUSES = [
    'disabled' => ['label' => 'Отключён', 'tone' => 'neutral'],
    'waiting' => ['label' => 'Ждём публикацию у источника', 'tone' => 'info'],
    'missing' => ['label' => 'Нет данных', 'tone' => 'bad'],
    'stale' => ['label' => 'Устарело', 'tone' => 'warning'],
    'degraded' => ['label' => 'Данные свежие, последний сбор с ошибкой', 'tone' => 'warning'],
    'provisional' => ['label' => 'Предварительные данные', 'tone' => 'info'],
    'ok' => ['label' => 'Работает', 'tone' => 'good'],
];

const SOURCE_INVENTORY_SITE_FALLBACK = [
    'hsguru' => ['HSGuru', 'https://www.hsguru.com'],
    'hsreplay' => ['HSReplay', 'https://hsreplay.net'],
    'firestone' => ['Firestone', 'https://www.firestoneapp.com'],
    'blizzard' => ['Blizzard', 'https://hearthstone.blizzard.com'],
    'heartharena' => ['HearthArena', 'https://www.heartharena.com'],
    'hearthstone-decks' => ['Hearthstone-Decks', 'https://hearthstone-decks.net'],
    'metastats' => ['Metastats', 'https://metastats.net'],
    'vicious-syndicate' => ['Vicious Syndicate', 'https://www.vicioussyndicate.com'],
];

const SOURCE_INVENTORY_GROUP_FALLBACK = [
    'archetype_analysis' => 'Анализ архетипов',
    'arena' => 'Арена',
    'battlegrounds' => 'Поля сражений',
    'brawl' => 'Потасовка',
    'decks' => 'Колоды',
    'esports' => 'Киберспорт',
    'fun_decks' => 'Весёлые колоды',
    'leaderboards' => 'Таблицы лидеров',
    'matchups' => 'Матчапы',
    'meta' => 'Мета',
    'meta_matrix' => 'Матрица меты',
    'ranked' => 'Рейтинговая игра',
    'ranked_cards' => 'Карты рейтинговой игры',
    'streamer_decks' => 'Колоды стримеров',
];

/**
 * The only place that decides a source status. Conditions run in order; a row
 * is never both "degraded" and "ok".
 *
 * @return array{status: string, status_label: string, tone: string}
 */
function source_inventory_status(array $source): array
{
    $freshness = is_string($source['freshness_state'] ?? null) ? $source['freshness_state'] : '';
    $diagnostics = is_array($source['diagnostics'] ?? null) ? $source['diagnostics'] : [];
    $reason = is_string($diagnostics['reason'] ?? null) ? $diagnostics['reason'] : 'none';
    if (($source['enabled'] ?? true) === false || $freshness === 'disabled') {
        $status = 'disabled';
    } elseif ($freshness === 'upstream_pending') {
        $status = 'waiting';
    } elseif ($freshness === 'missing') {
        $status = 'missing';
    } elseif ($freshness === 'stale') {
        $status = 'stale';
    } elseif ($reason !== 'none' && $reason !== '') {
        $status = 'degraded';
    } elseif ($freshness === 'provisional') {
        $status = 'provisional';
    } else {
        $status = 'ok';
    }

    return ['status' => $status, 'status_label' => SOURCE_INVENTORY_STATUSES[$status]['label'], 'tone' => SOURCE_INVENTORY_STATUSES[$status]['tone']];
}

function source_inventory_text($value, int $max = 400): string
{
    return is_string($value) ? mb_substr(trim($value), 0, $max, 'UTF-8') : '';
}

function source_inventory_count($value): int
{
    return is_int($value) && $value >= 0 ? $value : 0;
}

function source_inventory_number($value): ?float
{
    return is_int($value) || is_float($value) ? (float)$value : null;
}

/** First non-empty Russian text of the candidates. */
function source_inventory_pick(string ...$candidates): string
{
    foreach ($candidates as $candidate) {
        if ($candidate !== '') {
            return $candidate;
        }
    }

    return '';
}

/** @return array<string, array{requests: int, failed: int, bytes: int, cost: float}> by source id */
function source_inventory_index_usage(array $payload): array
{
    $items = $payload['by_source'] ?? $payload['sources'] ?? [];
    $index = [];
    foreach (is_array($items) ? $items : [] as $key => $item) {
        if (!is_array($item)) {
            continue;
        }
        $id = is_string($item['source_id'] ?? null) ? $item['source_id'] : (is_string($key) ? $key : '');
        if ($id === '') {
            continue;
        }
        $stats = analytics_provider_stats($item);
        $index[$id] = ['requests' => $stats['total'], 'failed' => $stats['failed'], 'bytes' => $stats['bytes'], 'cost' => (float)$stats['cost_usd']];
    }

    return $index;
}

/** @return array<string, int> bytes by source id */
function source_inventory_index_storage(array $payload): array
{
    $index = [];
    foreach (is_array($payload['by_source'] ?? null) ? $payload['by_source'] : [] as $item) {
        if (is_array($item) && is_string($item['source_id'] ?? null) && is_int($item['bytes'] ?? null) && $item['bytes'] >= 0) {
            $index[$item['source_id']] = $item['bytes'];
        }
    }

    return $index;
}

/** @return array<string, int> last run duration (ms) by source id; sources without a run are absent */
function source_inventory_index_durations(array $payload): array
{
    $index = [];
    foreach (is_array($payload['vulnerabilities'] ?? null) ? $payload['vulnerabilities'] : [] as $item) {
        if (is_array($item) && is_string($item['source_id'] ?? null) && (is_int($item['last_duration_ms'] ?? null) || is_float($item['last_duration_ms'] ?? null)) && $item['last_duration_ms'] >= 0) {
            $index[$item['source_id']] = (int)round($item['last_duration_ms']);
        }
    }

    return $index;
}

/**
 * One inventory row. $usage/$storage/$durations are null when their request
 * failed (fields stay empty), arrays otherwise (a source without calls is 0).
 */
function source_inventory_row(array $source, ?array $usage, ?array $storage, ?array $durations): ?array
{
    $id = source_inventory_text($source['id'] ?? null, 160);
    if ($id === '') {
        return null;
    }
    $siteId = source_inventory_text($source['site'] ?? null, 80);
    $category = source_inventory_text($source['category'] ?? null, 80);
    $siteFallback = SOURCE_INVENTORY_SITE_FALLBACK[$siteId] ?? null;
    $siteName = source_inventory_pick(source_inventory_text($source['site_name'] ?? null, 120), $siteFallback[0] ?? '', 'Другой сайт');
    $group = source_inventory_pick(source_inventory_text($source['group_ru'] ?? null, 120), SOURCE_INVENTORY_GROUP_FALLBACK[$category] ?? '', 'Прочее');
    $status = source_inventory_status($source);
    $usageRow = $usage === null ? null : ($usage[$id] ?? ['requests' => 0, 'failed' => 0, 'bytes' => 0, 'cost' => 0.0]);

    return [
        'source_id' => $id,
        'title' => source_inventory_pick(source_inventory_text($source['title_ru'] ?? null, 200), $siteName . ': ' . mb_strtolower($group, 'UTF-8')),
        'site' => $siteId,
        'site_name' => $siteName,
        'site_url' => source_inventory_pick(source_inventory_text($source['site_url'] ?? null, 300), $siteFallback[1] ?? ''),
        'url' => source_inventory_text($source['url'] ?? null, 500),
        'group' => $group,
        'description' => source_inventory_pick(source_inventory_text($source['description_ru'] ?? null, 500), 'Данные сайта ' . $siteName . ', раздел «' . $group . '».'),
        'schedule' => source_inventory_pick(
            source_inventory_text($source['schedule_label'] ?? null, 300),
            $status['status'] === 'disabled' ? 'Отключён' : 'Расписание уточняется'
        ),
        'last_success_at' => analytics_iso_datetime($source['last_success_at'] ?? null),
        'next_run_at' => $status['status'] === 'disabled' ? null : analytics_iso_datetime($source['next_run_at'] ?? null),
        'stale_after_hours' => source_inventory_number($source['stale_after_hours'] ?? null),
        'status' => $status['status'],
        'status_label' => $status['status_label'],
        'tone' => $status['tone'],
        'requests_30d' => $usageRow['requests'] ?? null,
        'failed_30d' => $usageRow['failed'] ?? null,
        'traffic_bytes_30d' => $usageRow['bytes'] ?? null,
        'cost_usd_30d' => $usageRow === null ? null : round($usageRow['cost'], 6),
        'storage_bytes' => $storage === null ? null : ($storage[$id] ?? 0),
        'last_duration_ms' => $durations[$id] ?? null,
    ];
}

function source_inventory_matches(array $row, string $q, string $status, string $site): bool
{
    if ($status !== '' && $status !== 'all' && $row['status'] !== $status) {
        return false;
    }
    if ($site !== '' && mb_strtolower($row['site'], 'UTF-8') !== mb_strtolower($site, 'UTF-8') && mb_strtolower($row['site_name'], 'UTF-8') !== mb_strtolower($site, 'UTF-8')) {
        return false;
    }
    if ($q === '') {
        return true;
    }
    foreach (['title', 'site_name', 'group', 'description', 'schedule', 'source_id'] as $field) {
        if (mb_stripos((string)$row[$field], $q, 0, 'UTF-8') !== false) {
            return true;
        }
    }

    return false;
}

/** KPI totals computed from the returned rows, so they always add up. */
function source_inventory_summary(array $rows, ?array $storageSummary = null): array
{
    $total = count($rows);
    $count = static fn(string $status): int => count(array_filter($rows, static fn(array $row): bool => $row['status'] === $status));
    $working = $count('ok');
    $disabled = $count('disabled');
    $known = static function (string $field) use ($rows): ?float {
        $sum = 0.0;
        foreach ($rows as $row) {
            if ($row[$field] === null) {
                return null;
            }
            $sum += $row[$field];
        }

        return $sum;
    };
    $requests = $known('requests_30d');
    $traffic = $known('traffic_bytes_30d');
    $cost = $known('cost_usd_30d');
    $storage = $known('storage_bytes');
    $number = static fn(int $value): string => number_format($value, 0, ',', ' ');

    return [
        analytics_kpi('sources', 'Источников', $total, 'number'),
        analytics_kpi('working', 'Работают', $working, 'number', 'good'),
        analytics_kpi('attention', 'Требуют внимания', $total - $working - $disabled, 'number', $total - $working - $disabled > 0 ? 'warning' : 'neutral'),
        analytics_kpi('disabled', 'Отключены', $disabled, 'number', 'neutral'),
        analytics_kpi('requests_30d', 'Запросов за 30 дней', $requests === null ? '—' : $number((int)$requests), 'text') + ['raw' => $requests === null ? null : (int)$requests],
        analytics_kpi('traffic_30d', 'Трафик за 30 дней', $traffic === null ? '—' : analytics_format_bytes((int)$traffic), 'text') + ['raw' => $traffic === null ? null : (int)$traffic],
        analytics_kpi('cost_30d', 'Расход за 30 дней, $', $cost === null ? '—' : analytics_format_usd($cost), 'text') + ['raw' => $cost],
        analytics_kpi('storage', 'Объём данных', $storage === null ? '—' : analytics_format_bytes((int)$storage), 'text') + ['raw' => $storage === null ? null : (int)$storage],
        source_inventory_storage_kpi('media', 'Картинки и арты', $storageSummary['media'] ?? null),
        source_inventory_storage_kpi('catalog_db', 'База каталога', $storageSummary['catalog'] ?? null),
    ];
}

/** Totals of the storage summary are global (not filtered); no data => «нет замера». */
function source_inventory_storage_kpi(string $key, string $label, ?array $part): array
{
    $bytes = is_array($part) && is_int($part['total_bytes'] ?? null) ? $part['total_bytes'] : null;
    $measuredAt = $bytes === null ? null : ($part['measured_at'] ?? null);

    return analytics_kpi($key, $label, $bytes === null ? 'нет замера' : analytics_format_bytes($bytes), 'text')
        + ['raw' => $bytes, 'measured_at' => is_string($measuredAt) ? $measuredAt : null];
}

/**
 * Sections of the storage totals for the page: [{label, bytes, measured_at}],
 * pictures first, then the catalogue database. Empty when nothing is measured.
 *
 * @return list<array{label:string,bytes:int,measured_at:?string}>
 */
function source_inventory_storage_breakdown(?array $storageSummary): array
{
    $items = [];
    $media = $storageSummary['media'] ?? null;
    foreach (is_array($media) ? ($media['groups'] ?? []) : [] as $group) {
        $items[] = ['label' => 'Картинки: ' . $group['label'], 'bytes' => $group['bytes'], 'measured_at' => $media['measured_at'] ?? null];
    }
    $catalog = $storageSummary['catalog'] ?? null;
    foreach (is_array($catalog) ? ($catalog['sections'] ?? []) : [] as $section) {
        $items[] = ['label' => 'База каталога: ' . $section['label'], 'bytes' => $section['bytes'], 'measured_at' => $catalog['measured_at'] ?? null];
    }

    return $items;
}

/**
 * Pure assembly from the four API answers (payload arrays, or null when the
 * request failed). $warnings are texts of failed optional requests.
 */
function source_inventory_build(array $definition, array $query, array $sources, ?array $usage, ?array $storage, ?array $summary, array $warnings = [], ?array $storageSummary = null): array
{
    $usageIndex = $usage === null ? null : source_inventory_index_usage($usage);
    $storageIndex = $storage === null ? null : source_inventory_index_storage($storage);
    $durations = $summary === null ? null : source_inventory_index_durations($summary);
    $all = [];
    foreach ($sources as $source) {
        $row = is_array($source) ? source_inventory_row($source, $usageIndex, $storageIndex, $durations) : null;
        if ($row !== null) {
            $all[] = $row;
        }
    }
    $q = trim((string)($query['q'] ?? ''));
    $status = (string)($query['status'] ?? 'all');
    $site = trim((string)($query['site'] ?? ''));
    $rows = array_values(array_filter($all, static fn(array $row): bool => source_inventory_matches($row, $q, $status, $site)));

    return [
        'ok' => true,
        'module' => 'sources',
        'title' => $definition['title'],
        'description' => $definition['description'],
        'summary' => source_inventory_summary($rows, $storageSummary),
        'storage_breakdown' => source_inventory_storage_breakdown($storageSummary),
        'columns' => [
            analytics_column('title', 'Источник'),
            analytics_column('site_name', 'Сайт'),
            analytics_column('group', 'Раздел'),
            analytics_column('schedule', 'Как часто'),
            analytics_column('last_success_at', 'Последний успех', 'date'),
            analytics_column('next_run_at', 'Следующий запуск', 'date'),
            analytics_column('status_label', 'Статус'),
            analytics_column('requests_30d', 'Запросов за 30 дней', 'number'),
            analytics_column('failed_30d', 'Неудачных', 'number'),
            analytics_column('traffic_bytes_30d', 'Трафик, байт', 'number'),
            analytics_column('cost_usd_30d', 'Расход, $', 'number'),
            analytics_column('storage_bytes', 'Объём, байт', 'number'),
            analytics_column('last_duration_ms', 'Длительность, мс', 'number'),
        ],
        'rows' => $rows,
        'warnings' => array_values($warnings),
        'meta' => [
            'total' => count($rows),
            'total_sources' => count($all),
            'updated_at' => gmdate(DATE_ATOM),
            'source_id' => 'source_inventory',
            'stale' => false,
            'cached' => false,
            'stale_cache' => false,
            'cache_age' => null,
            'storage_total_bytes' => is_array($storage) && is_int($storage['total_bytes'] ?? null) ? $storage['total_bytes'] : null,
            'storage_partial' => is_array($storage) ? ($storage['partial'] ?? false) === true : null,
        ],
    ];
}

/**
 * Admin-only GET of one fixed path with the panel's scoped service token and a
 * small disk cache (private temp dir, 0600). Falls back to a stale copy.
 */
function source_inventory_admin_fetch(string $path, array $query, int $ttl): array
{
    require_once __DIR__ . '/parser_control.php';
    $config = panel_parser_control_config();
    if ($config === null) {
        throw new RuntimeException('Служебный токен панели не настроен.');
    }
    $baseUrl = rtrim((string)(getenv('HS_DATA_API_INTERNAL_URL') ?: PANEL_PARSER_CONTROL_BASE_URL), '/');
    $url = $baseUrl . $path . ($query ? '?' . http_build_query($query, '', '&', PHP_QUERY_RFC3986) : '');
    $cacheFile = analytics_cache_directory() . DIRECTORY_SEPARATOR . 'admin-' . hash('sha256', $url) . '.json';
    $cached = is_file($cacheFile) ? file_get_contents($cacheFile) : false;
    if (is_string($cached) && time() - (int)filemtime($cacheFile) <= $ttl) {
        return analytics_decode_json($cached);
    }
    $handle = curl_init($url);
    if ($handle === false) {
        throw new RuntimeException('Не удалось инициализировать запрос к API.');
    }
    curl_setopt_array($handle, [
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_CONNECTTIMEOUT => 2,
        CURLOPT_TIMEOUT => 10,
        CURLOPT_NOSIGNAL => true,
        CURLOPT_PROTOCOLS => CURLPROTO_HTTP | CURLPROTO_HTTPS,
        CURLOPT_HTTPHEADER => ['Accept: application/json', 'Authorization: Bearer ' . $config['token']],
        CURLOPT_USERAGENT => 'api.kolodahearthstone.com-analytics/1.0',
    ]);
    $body = curl_exec($handle);
    $status = (int)curl_getinfo($handle, CURLINFO_RESPONSE_CODE);
    curl_close($handle);
    if (!is_string($body) || strlen($body) > PANEL_PARSER_CONTROL_MAX_RESPONSE_BYTES || $status < 200 || $status >= 300) {
        if (is_string($cached)) {
            return analytics_decode_json($cached);
        }
        throw new RuntimeException($status === 401 || $status === 403
            ? 'Служебный токен панели не имеет доступа.'
            : ($status === 404 ? 'API ещё не отдаёт эти данные.' : 'Сервис недоступен' . ($status > 0 ? ': HTTP ' . $status : '') . '.'));
    }
    $payload = analytics_decode_json($body);
    $temporary = $cacheFile . '.' . bin2hex(random_bytes(4)) . '.tmp';
    if (file_put_contents($temporary, $body, LOCK_EX) !== false) {
        chmod($temporary, 0600);
        rename($temporary, $cacheFile);
    }

    return $payload;
}

/**
 * @param array<string, callable> $loaders test seam: sources|usage|storage|summary => fn(): array payload,
 *        storage_summary => fn(): array{media:?array,catalog:?array}
 */
function analytics_source_inventory(array $definition, array $query, array $loaders = []): array
{
    $loaders += [
        'sources' => static fn(): array => analytics_fetch_json('/v1/sources', [], 60)['payload'],
        'usage' => static fn(): array => source_inventory_admin_fetch('/ops/provider-usage', ['days' => 30], 300),
        'storage' => static fn(): array => source_inventory_admin_fetch('/ops/storage-usage', [], 600),
        'summary' => static fn(): array => source_inventory_admin_fetch('/ops/summary', ['since_hours' => 72], 300),
        'storage_summary' => static function (): array {
            require_once __DIR__ . '/storage_summary.php';

            return storage_summary_load();
        },
    ];
    try {
        $payload = $loaders['sources']();
    } catch (Throwable $exception) {
        throw new RuntimeException('Не удалось получить список источников: ' . $exception->getMessage());
    }
    $sources = $payload['data'] ?? null;
    if (!is_array($sources)) {
        throw new RuntimeException('Не удалось получить список источников: API вернул неожиданный формат.');
    }
    $warnings = [];
    $optional = static function (string $key, string $what) use ($loaders, &$warnings): ?array {
        try {
            return $loaders[$key]();
        } catch (Throwable $exception) {
            $warnings[] = $what . ' недоступны: ' . $exception->getMessage();

            return null;
        }
    };
    $usage = $optional('usage', 'Данные о расходе провайдеров');
    $storage = $optional('storage', 'Данные об объёме хранения');
    $summary = $optional('summary', 'Данные о длительности последних прогонов');

    // Pictures/DB totals are best effort: no warning, the KPI says «нет замера».
    try {
        $storageSummary = $loaders['storage_summary']();
    } catch (Throwable) {
        $storageSummary = null;
    }

    return source_inventory_build($definition, $query, $sources, $usage, $storage, $summary, $warnings, $storageSummary);
}
