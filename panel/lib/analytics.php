<?php
declare(strict_types=1);

const ANALYTICS_RELIABILITY_STALE_CACHE_MAX_AGE_SECONDS = 300;

/**
 * Read-only integration with the local Hearthstone Data API.
 *
 * New statistics modules belong in analytics_module_registry() and the
 * corresponding normalization branch. Remote paths and query parameters are
 * deliberately allowlisted so this file cannot become a generic HTTP proxy.
 */

function analytics_module_registry(): array
{
    return [
        'overview' => [
            'title' => 'Все источники данных',
            'description' => 'Полный реестр источников: состояние, назначение и время последнего успешного обновления.',
            'path' => '/demo/overview',
            'ttl' => 30,
            'params' => [],
        ],
        'sources' => [
            'title' => 'Источники данных',
            'description' => 'Все источники: откуда берём данные, как часто, один понятный статус, расход за 30 дней и объём хранения.',
            'composite' => true,
            'ttl' => 0,
            'params' => [
                'q' => ['type' => 'string', 'max' => 120],
                'status' => ['type' => 'enum', 'values' => ['all', 'ok', 'degraded', 'provisional', 'waiting', 'stale', 'missing', 'disabled'], 'default' => 'all'],
                'site' => ['type' => 'string', 'max' => 80],
            ],
        ],
        'providers' => [
            'title' => 'Провайдеры',
            'description' => 'Каждый вызов Decodo, Scrape.do, Firecrawl и Scrapfly: успешность, время ответа, трафик и расход по дням (UTC).',
            'composite' => true,
            'ttl' => 0,
            'params' => [
                'provider' => ['type' => 'enum', 'values' => ['all', 'decodo', 'scrape_do', 'firecrawl', 'scrapfly'], 'default' => 'all'],
                'days' => ['type' => 'enum', 'values' => ['7', '30'], 'default' => '30'],
                'source_id' => ['type' => 'token', 'max' => 160],
            ],
        ],
        'meta' => [
            'title' => 'Мета: Стандарт и Вольный',
            'description' => 'Архетипы HSGuru: винрейт, популярность, число игр и скорость подъёма.',
            'path' => '/v1/hsguru/meta',
            'ttl' => 120,
            'params' => [
                'format' => ['type' => 'enum', 'values' => ['standard', 'wild'], 'default' => 'standard'],
                'rank' => ['type' => 'enum', 'values' => ['all', 'bronze_plat', 'diamond', 'diamond_4to1', 'diamond_to_legend', 'legend', 'top_5k', 'top_legend', 'top_500', 'top_100'], 'default' => 'legend'],
                'period' => ['type' => 'token', 'default' => 'past_day', 'max' => 64],
                'min_games' => ['type' => 'enum', 'values' => ['10', '25', '50', '100', '250', '500', '1000', '2500', '5000'], 'default' => '100'],
            ],
        ],
        'archetypes' => [
            'title' => 'Архетипы HSReplay',
            'description' => 'Архетипы рейтинговой игры с долей меты и общей статистикой.',
            'path' => '/v1/constructed/archetypes',
            'ttl' => 120,
            'params' => [
                'q' => ['type' => 'string', 'max' => 120],
                'class_name' => ['type' => 'string', 'max' => 80],
                'rank_range' => ['type' => 'enum', 'values' => ['LEGEND', 'DIAMOND_FOUR_THROUGH_DIAMOND_ONE', 'DIAMOND', 'BRONZE_THROUGH_GOLD'], 'default' => 'LEGEND'],
                'game_type' => ['type' => 'enum', 'values' => ['RANKED_STANDARD', 'RANKED_WILD'], 'default' => 'RANKED_STANDARD'],
                'limit' => ['type' => 'int', 'default' => 100, 'min' => 1, 'max' => 200],
                'offset' => ['type' => 'int', 'default' => 0, 'min' => 0, 'max' => 10000],
            ],
        ],
        'hsguru_archetypes' => [
            'title' => 'Архетипы HSGuru',
            'description' => 'Полный каталог актуальных архетипов Стандарта и Вольного формата со статистикой и доступными сборками.',
            'path' => '/v1/hsguru/archetypes',
            'ttl' => 120,
            'params' => [
                'q' => ['type' => 'string', 'max' => 120],
                'format' => ['type' => 'enum', 'values' => ['standard', 'wild'], 'default' => 'standard'],
                'min_games' => ['type' => 'int', 'default' => 50, 'min' => 50, 'max' => 1000000],
                'sort' => ['type' => 'enum', 'values' => ['games', 'winrate', 'popularity', 'name'], 'default' => 'games'],
                'order' => ['type' => 'enum', 'values' => ['asc', 'desc'], 'default' => 'desc'],
                'limit' => ['type' => 'int', 'default' => 300, 'min' => 1, 'max' => 500],
                'offset' => ['type' => 'int', 'default' => 0, 'min' => 0, 'max' => 10000],
            ],
        ],
        'decks' => [
            'title' => 'Колоды',
            'description' => 'Колоды с сайтов-источников: класс, формат, результат, ссылка и код для импорта в игру.',
            'path' => '/v1/constructed/decks',
            'ttl' => 120,
            'params' => [
                'q' => ['type' => 'string', 'max' => 120],
                'class_name' => ['type' => 'string', 'max' => 80],
                'format_name' => ['type' => 'string', 'max' => 80],
                'source_id' => ['type' => 'enum', 'values' => ['', 'hearthstone_decks', 'metastats_decks', 'vicious_syndicate_radars']],
                'limit' => ['type' => 'int', 'default' => 50, 'min' => 1, 'max' => 100],
                'offset' => ['type' => 'int', 'default' => 0, 'min' => 0, 'max' => 10000],
            ],
        ],
        'bg_heroes' => [
            'title' => 'Герои Полей сражений',
            'description' => 'Герои Полей сражений по срезам рейтинга: выбор, среднее место, первые места и размер выборки.',
            'composite' => true,
            'ttl' => 120,
            'params' => [
                'q' => ['type' => 'string', 'max' => 120],
                'mode' => ['type' => 'enum', 'values' => ['solo', 'duos'], 'default' => 'solo'],
                'rating' => ['type' => 'enum', 'values' => ['100', '50', '25', '10', '1'], 'default' => '50'],
                'limit' => ['type' => 'int', 'default' => 200, 'min' => 1, 'max' => 200],
                'offset' => ['type' => 'int', 'default' => 0, 'min' => 0, 'max' => 10000],
            ],
        ],
        'bg_minions' => [
            'title' => 'Существа Полей сражений',
            'description' => 'Подробная статистика существ: популярность, влияние, винрейт боя, средняя позиция и показатели по раундам.',
            'composite' => true,
            'ttl' => 120,
            'params' => [
                'q' => ['type' => 'string', 'max' => 120],
                'tavern_tier' => ['type' => 'int', 'min' => 1, 'max' => 7],
                'limit' => ['type' => 'int', 'default' => 500, 'min' => 1, 'max' => 500],
                'offset' => ['type' => 'int', 'default' => 0, 'min' => 0, 'max' => 10000],
            ],
        ],
        'arena' => [
            'title' => 'Арена',
            'description' => 'Винрейт, частота выбора и число драфтов по классам.',
            'path' => '/v1/arena/classes',
            'ttl' => 120,
            'params' => [
                'limit' => ['type' => 'int', 'default' => 20, 'min' => 1, 'max' => 100],
                'offset' => ['type' => 'int', 'default' => 0, 'min' => 0, 'max' => 10000],
            ],
        ],
        'arena_cards' => [
            'title' => 'Карты Арены',
            'description' => 'Карты обычной и Подпольной Арены: тир, винрейт, выбор и размер выборки.',
            'composite' => true,
            'ttl' => 120,
            'params' => [
                'q' => ['type' => 'string', 'max' => 120],
                'arena_source' => ['type' => 'enum', 'values' => ['hsreplay', 'firestone', 'underground'], 'default' => 'firestone'],
                'limit' => ['type' => 'int', 'default' => 200, 'min' => 1, 'max' => 500],
            ],
        ],
        'constructed_cards' => [
            'title' => 'Карты: Стандарт и Вольный',
            'description' => 'Статистика карт по формату, рейтингу и периоду: винрейт, популярность, муллиган и игры.',
            'composite' => true,
            'ttl' => 120,
            'params' => [
                'q' => ['type' => 'string', 'max' => 120],
                'format' => ['type' => 'enum', 'values' => ['standard', 'wild'], 'default' => 'standard'],
                'card_rank' => ['type' => 'enum', 'values' => ['platinum', 'diamond', 'diamond_4_1', 'legend'], 'default' => 'legend'],
                'card_period' => ['type' => 'enum', 'values' => ['1d', '3d', '7d', '14d', 'patch'], 'default' => '7d'],
                'limit' => ['type' => 'int', 'default' => 200, 'min' => 1, 'max' => 500],
            ],
        ],
        'patches' => [
            'title' => 'Патчи игры',
            'description' => 'Сопоставление официальных патчей и публикаций HS-Manacost.',
            'path' => '/api/patches',
            'ttl' => 300,
            'params' => [
                'limit' => ['type' => 'int', 'default' => 50, 'min' => 1, 'max' => 100],
                'offset' => ['type' => 'int', 'default' => 0, 'min' => 0, 'max' => 10000],
            ],
        ],
        'card' => [
            'title' => 'Статистика карты',
            'description' => 'Все найденные показатели карты в рейтинге и на Полях сражений.',
            'composite' => true,
            'ttl' => 120,
            'params' => [
                'card_name' => ['type' => 'string', 'required' => true, 'max' => 120],
            ],
        ],
    ];
}

function analytics_safe_query(array $definition, array $input): array
{
    $query = [];
    foreach ($definition['params'] as $name => $rule) {
        $hasValue = array_key_exists($name, $input) && !is_array($input[$name]);
        $raw = $hasValue ? trim((string)$input[$name]) : '';

        if ($raw === '' && array_key_exists('default', $rule)) {
            $raw = (string)$rule['default'];
        }
        if ($raw === '') {
            if (!empty($rule['required'])) {
                throw new InvalidArgumentException('Укажите название карты.');
            }
            continue;
        }

        $type = $rule['type'] ?? 'string';
        if ($type === 'int') {
            if (!preg_match('/^-?\d+$/', $raw)) {
                $raw = array_key_exists('default', $rule) ? (string)$rule['default'] : '';
            }
            if ($raw === '') {
                continue;
            }
            $value = (int)$raw;
            $value = max((int)($rule['min'] ?? PHP_INT_MIN), $value);
            $value = min((int)($rule['max'] ?? PHP_INT_MAX), $value);
            $query[$name] = $value;
            continue;
        }

        if ($type === 'enum') {
            $values = $rule['values'] ?? [];
            if (!in_array($raw, $values, true)) {
                $raw = (string)($rule['default'] ?? '');
            }
            if ($raw !== '') {
                $query[$name] = $raw;
            }
            continue;
        }

        $maxLength = (int)($rule['max'] ?? 120);
        $value = mb_substr($raw, 0, $maxLength, 'UTF-8');
        if ($type === 'token' && !preg_match('/^[A-Za-z0-9_.:-]+$/', $value)) {
            $value = (string)($rule['default'] ?? '');
        }
        if ($value !== '') {
            $query[$name] = $value;
        }
    }

    return $query;
}

function analytics_cache_directory(): string
{
    $processOwner = @fileowner('/proc/self');
    $runtimeOwner = function_exists('posix_geteuid')
        ? (string)posix_geteuid()
        : ($processOwner !== false
            ? (string)$processOwner
            : (function_exists('getmyuid') ? (string)getmyuid() : preg_replace('/[^a-z0-9_-]+/i', '-', PHP_SAPI)));
    $directory = rtrim(sys_get_temp_dir(), DIRECTORY_SEPARATOR) . DIRECTORY_SEPARATOR . 'db-kolodahs-analytics-cache-' . $runtimeOwner;
    if (!is_dir($directory) && !mkdir($directory, 0700, true) && !is_dir($directory)) {
        throw new RuntimeException('Не удалось создать кэш статистики.');
    }

    return $directory;
}

function analytics_decode_json(string $body): array
{
    $payload = json_decode($body, true, 512, JSON_THROW_ON_ERROR);
    if (!is_array($payload)) {
        throw new RuntimeException('API вернул неожиданный формат данных.');
    }

    return $payload;
}

function analytics_fetch_json(string $path, array $query, int $ttl, int $timeout = 10): array
{
    $baseUrl = rtrim((string)(getenv('HS_DATA_API_INTERNAL_URL') ?: 'http://127.0.0.1:18081'), '/');
    $url = $baseUrl . $path . ($query ? '?' . http_build_query($query, '', '&', PHP_QUERY_RFC3986) : '');
    $cacheFile = analytics_cache_directory() . DIRECTORY_SEPARATOR . hash('sha256', $url) . '.json';
    $cachedBody = is_file($cacheFile) ? file_get_contents($cacheFile) : false;
    $cacheAge = is_file($cacheFile) ? max(0, time() - (int)filemtime($cacheFile)) : null;

    if (is_string($cachedBody) && $cacheAge !== null && $cacheAge <= $ttl) {
        return [
            'payload' => analytics_decode_json($cachedBody),
            'cached' => true,
            'stale_cache' => false,
            'cache_age' => $cacheAge,
        ];
    }

    $handle = curl_init($url);
    if ($handle === false) {
        throw new RuntimeException('Не удалось инициализировать запрос к API.');
    }
    curl_setopt_array($handle, [
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_CONNECTTIMEOUT => 2,
        CURLOPT_TIMEOUT => $timeout,
        CURLOPT_HTTPHEADER => ['Accept: application/json'],
        CURLOPT_USERAGENT => 'api.kolodahearthstone.com-analytics/1.0',
    ]);
    $body = curl_exec($handle);
    $status = (int)curl_getinfo($handle, CURLINFO_RESPONSE_CODE);
    $error = curl_error($handle);
    curl_close($handle);

    if (!is_string($body) || $status < 200 || $status >= 300) {
        if (is_string($cachedBody)) {
            return [
                'payload' => analytics_decode_json($cachedBody),
                'cached' => true,
                'stale_cache' => true,
                'cache_age' => $cacheAge,
            ];
        }
        $safeReason = $status > 0 ? 'HTTP ' . $status : ($error !== '' ? $error : 'нет ответа');
        throw new RuntimeException('Сервис статистики недоступен: ' . $safeReason . '.');
    }

    $payload = analytics_decode_json($body);
    $temporary = $cacheFile . '.' . bin2hex(random_bytes(4)) . '.tmp';
    if (file_put_contents($temporary, $body, LOCK_EX) !== false) {
        chmod($temporary, 0600);
        rename($temporary, $cacheFile);
    }

    return [
        'payload' => $payload,
        'cached' => false,
        'stale_cache' => false,
        'cache_age' => 0,
    ];
}

function analytics_column(string $key, string $label, string $type = 'text'): array
{
    return ['key' => $key, 'label' => $label, 'type' => $type];
}

function analytics_meta(array $payload): array
{
    return is_array($payload['meta'] ?? null) ? $payload['meta'] : [];
}

const ANALYTICS_ROLLING_PERIODS = ['past_3_hours', 'past_6_hours', 'past_day', 'past_3_days', 'past_week', 'past_2_weeks', 'past_30_days'];

/** A KPI item: label/value/tone as before, plus a stable key and a value type (date|number|text). */
function analytics_kpi(string $key, string $label, $value, string $type, ?string $tone = null): array
{
    $item = ['key' => $key, 'label' => $label, 'value' => $value, 'type' => $type];
    if ($tone !== null) {
        $item['tone'] = $tone;
    }

    return $item;
}

/** ISO 8601 (UTC) or null when the value is not a parseable timestamp. */
function analytics_iso_datetime($value): ?string
{
    if (!is_string($value) || trim($value) === '') {
        return null;
    }
    $parsed = strtotime($value);

    return $parsed === false ? null : gmdate(DATE_ATOM, $parsed);
}

/** Number from 12.5, "12.5" or "12.50%"; null for anything else. */
function analytics_number($value)
{
    if (is_string($value)) {
        $value = rtrim(trim($value), '%');
    }
    if (!is_numeric($value)) {
        return null;
    }
    $number = $value + 0;

    return is_float($number) && !is_finite($number) ? null : $number;
}

/**
 * Stable numeric keys for the "top" of a mode screen: share_pct, winrate_pct, games.
 * A missing source field gives null. Rows are ordered by share, then games, descending.
 */
function analytics_with_top_fields(array $rows, ?string $shareField, ?string $winrateField, ?string $gamesField): array
{
    foreach ($rows as &$row) {
        if (!is_array($row)) {
            continue;
        }
        $row['share_pct'] = $shareField !== null ? analytics_number($row[$shareField] ?? null) : null;
        $row['winrate_pct'] = $winrateField !== null ? analytics_number($row[$winrateField] ?? null) : null;
        if ($gamesField !== null) {
            $row['games'] = analytics_number($row[$gamesField] ?? null);
        }
    }
    unset($row);
    usort($rows, static function ($left, $right): int {
        $shareOrder = ($right['share_pct'] ?? -1) <=> ($left['share_pct'] ?? -1);

        return $shareOrder !== 0 ? $shareOrder : (($right['games'] ?? -1) <=> ($left['games'] ?? -1));
    });

    return $rows;
}

/**
 * KPI of a statistics module: data date, sample size (when the rows carry games) and a record count.
 * Selected filters are never repeated here.
 */
function analytics_statistics_summary(array $fetch, array $rows, string $countLabel, ?string $gamesField = null, ?int $total = null, array $extra = []): array
{
    $summary = [];
    $asOf = analytics_iso_datetime(analytics_meta($fetch['payload'])['fetched_at'] ?? null);
    if ($asOf !== null) {
        $summary[] = analytics_kpi('data_as_of', 'Данные на', $asOf, 'date');
    }
    if ($gamesField !== null) {
        $games = 0;
        $seen = false;
        foreach ($rows as $row) {
            $value = is_array($row) ? analytics_number($row[$gamesField] ?? null) : null;
            if ($value !== null) {
                $games += $value;
                $seen = true;
            }
        }
        if ($seen) {
            $summary[] = analytics_kpi('games', 'Игр в выборке', $games, 'number');
        }
    }
    $summary[] = analytics_kpi('rows', $countLabel, $total ?? count($rows), 'number');

    return array_merge($summary, $extra);
}

function analytics_reliability_percentage($value): ?float
{
    if (!is_numeric($value)) {
        return null;
    }
    $number = (float)$value;
    if (!is_finite($number) || $number < 0 || $number > 100) {
        return null;
    }
    return round($number, 2);
}

function analytics_reliability_count($value): int
{
    if (!is_numeric($value)) {
        return 0;
    }
    return max(0, (int)$value);
}

function analytics_reliability_exact_count($value): ?int
{
    if (!is_numeric($value)) {
        return null;
    }
    $number = (float)$value;
    if (!is_finite($number) || $number < 0 || floor($number) !== $number) {
        return null;
    }
    return (int)$number;
}

function analytics_empty_outcome_recovery(): array
{
    $emptyCounts = [
        'events' => null,
        'recovered_to_fresh' => null,
        'reclassified_upstream_pending' => null,
        'unresolved' => null,
    ];
    return [
        'reported' => false,
        'provisional' => $emptyCounts,
        'lkg_served' => $emptyCounts,
    ];
}

function analytics_normalize_outcome_recovery($value, array $counts): array
{
    $empty = analytics_empty_outcome_recovery();
    if (!is_array($value)) {
        return $empty;
    }

    $normalized = ['reported' => true];
    foreach (['provisional', 'lkg_served'] as $outcome) {
        $raw = is_array($value[$outcome] ?? null) ? $value[$outcome] : null;
        if ($raw === null) {
            return $empty;
        }
        $events = analytics_reliability_exact_count($raw['events'] ?? null);
        $recovered = analytics_reliability_exact_count(
            $raw['recovered_to_fresh'] ?? null
        );
        $upstreamPending = analytics_reliability_exact_count(
            $raw['reclassified_upstream_pending'] ?? null
        );
        $unresolved = analytics_reliability_exact_count($raw['unresolved'] ?? null);
        if (
            $events === null
            || $recovered === null
            || $upstreamPending === null
            || $unresolved === null
            || $events !== ($counts[$outcome] ?? null)
            || $events !== $recovered + $upstreamPending + $unresolved
        ) {
            return $empty;
        }
        $normalized[$outcome] = [
            'events' => $events,
            'recovered_to_fresh' => $recovered,
            'reclassified_upstream_pending' => $upstreamPending,
            'unresolved' => $unresolved,
        ];
    }
    return $normalized;
}

function analytics_empty_convergence(): array
{
    return [
        'reported' => false,
        'ledger_status' => 'not_initialized',
        'policy_version' => null,
        'total_chains' => null,
        'affected_sources' => null,
        'chain_states' => [],
        'total_attempts' => null,
        'attempt_states' => [],
        'paid_requests' => null,
        'paid_cost_usd' => null,
        'last_updated_at' => null,
        'planner' => [
            'mode' => 'off',
            'last_run_at' => null,
            'scanned_terminal_events' => null,
            'scanned_missing_slots' => null,
            'planned_chains' => null,
            'planned_sources' => null,
            'skipped_events' => null,
        ],
    ];
}

function analytics_normalize_convergence($value): array
{
    $empty = analytics_empty_convergence();
    if (!is_array($value)) {
        return $empty;
    }
    $ledgerStatus = (string)($value['ledger_status'] ?? '');
    $policyVersion = analytics_reliability_exact_count(
        $value['policy_version'] ?? null
    );
    $totalChains = analytics_reliability_exact_count($value['total_chains'] ?? null);
    $affectedSources = analytics_reliability_exact_count(
        $value['affected_sources'] ?? null
    );
    $totalAttempts = analytics_reliability_exact_count(
        $value['total_attempts'] ?? null
    );
    $paidRequests = analytics_reliability_exact_count($value['paid_requests'] ?? null);
    $paidCost = (string)($value['paid_cost_usd'] ?? '');
    $rawChainStates = is_array($value['chain_states'] ?? null)
        ? $value['chain_states']
        : [];
    $rawAttemptStates = is_array($value['attempt_states'] ?? null)
        ? $value['attempt_states']
        : [];
    $chainStates = [];
    foreach (
        [
            'waiting', 'running', 'fresh', 'upstream_pending', 'paused',
            'quarantined', 'diagnosis_required', 'exhausted', 'cancelled',
        ] as $state
    ) {
        $chainStates[$state] = analytics_reliability_exact_count(
            $rawChainStates[$state] ?? null
        );
    }
    $attemptStates = [];
    foreach (['queued', 'running', 'succeeded', 'failed', 'cancelled'] as $state) {
        $attemptStates[$state] = analytics_reliability_exact_count(
            $rawAttemptStates[$state] ?? null
        );
    }
    $rawPlanner = is_array($value['planner'] ?? null) ? $value['planner'] : [];
    $plannerMode = (string)($rawPlanner['mode'] ?? '');
    $plannerCounts = [];
    foreach (
        [
            'scanned_terminal_events', 'scanned_missing_slots',
            'planned_chains', 'planned_sources', 'skipped_events',
        ] as $key
    ) {
        $plannerCounts[$key] = analytics_reliability_exact_count(
            $rawPlanner[$key] ?? null
        );
    }
    if (
        !in_array($ledgerStatus, ['not_initialized', 'empty', 'observed'], true)
        || $policyVersion === null
        || $policyVersion < 1
        || $totalChains === null
        || $affectedSources === null
        || $totalAttempts === null
        || $paidRequests === null
        || preg_match('/^\d+\.\d{6}$/D', $paidCost) !== 1
        || in_array(null, $chainStates, true)
        || array_sum($chainStates) !== $totalChains
        || in_array(null, $attemptStates, true)
        || array_sum($attemptStates) !== $totalAttempts
        || !in_array($plannerMode, ['off', 'shadow'], true)
        || in_array(null, $plannerCounts, true)
        || ($ledgerStatus !== 'observed' && $totalChains !== 0)
    ) {
        return $empty;
    }
    return [
        'reported' => true,
        'ledger_status' => $ledgerStatus,
        'policy_version' => $policyVersion,
        'total_chains' => $totalChains,
        'affected_sources' => $affectedSources,
        'chain_states' => $chainStates,
        'total_attempts' => $totalAttempts,
        'attempt_states' => $attemptStates,
        'paid_requests' => $paidRequests,
        'paid_cost_usd' => $paidCost,
        'last_updated_at' => isset($value['last_updated_at'])
            ? (string)$value['last_updated_at']
            : null,
        'planner' => [
            'mode' => $plannerMode,
            'last_run_at' => isset($rawPlanner['last_run_at'])
                ? (string)$rawPlanner['last_run_at']
                : null,
            ...$plannerCounts,
        ],
    ];
}

function analytics_empty_reliability_slo(): array
{
    return [
        'reported' => false,
        'target_rate_pct' => 99.0,
        'objective_status' => 'collecting',
        'good_attempts' => null,
        'bad_attempts' => null,
        'allowed_bad_attempts' => null,
        'bad_attempts_over_budget' => null,
        'error_budget_remaining_attempts' => null,
        'error_budget_consumed_pct' => null,
    ];
}

function analytics_normalize_reliability_slo(
    $value,
    int $eligibleAttempts,
    string $measurementStatus,
    bool $staleCache = false
): array {
    $empty = analytics_empty_reliability_slo();
    if (!is_array($value)) {
        return $empty;
    }

    $target = analytics_reliability_percentage($value['target_rate_pct'] ?? null);
    $good = analytics_reliability_exact_count($value['good_attempts'] ?? null);
    $bad = analytics_reliability_exact_count($value['bad_attempts'] ?? null);
    $overBudget = analytics_reliability_exact_count(
        $value['bad_attempts_over_budget'] ?? null
    );
    $allowedBad = is_numeric($value['allowed_bad_attempts'] ?? null)
        ? (float)$value['allowed_bad_attempts']
        : null;
    $remaining = is_numeric($value['error_budget_remaining_attempts'] ?? null)
        ? (float)$value['error_budget_remaining_attempts']
        : null;
    $consumed = is_numeric($value['error_budget_consumed_pct'] ?? null)
        ? (float)$value['error_budget_consumed_pct']
        : null;
    $objective = (string)($value['objective_status'] ?? '');
    if (
        $target === null
        || $good === null
        || $bad === null
        || $overBudget === null
        || $allowedBad === null
        || $remaining === null
        || !is_finite($allowedBad)
        || !is_finite($remaining)
        || $allowedBad < 0.0
        || ($consumed !== null && (!is_finite($consumed) || $consumed < 0.0))
        || !in_array($objective, ['collecting', 'meeting', 'breached'], true)
        || $good + $bad !== $eligibleAttempts
    ) {
        return $empty;
    }

    $expectedAllowed = round($eligibleAttempts * ((100.0 - $target) / 100.0), 2);
    $expectedRemaining = round($expectedAllowed - $bad, 2);
    $expectedOverBudget = max(0, (int)ceil($bad - $expectedAllowed));
    $expectedConsumed = $expectedAllowed > 0.0
        ? round(($bad / $expectedAllowed) * 100.0, 2)
        : null;
    if (
        abs($allowedBad - $expectedAllowed) > 0.011
        || abs($remaining - $expectedRemaining) > 0.011
        || $overBudget !== $expectedOverBudget
        || (($consumed === null) !== ($expectedConsumed === null))
        || (
            $consumed !== null
            && $expectedConsumed !== null
            && abs($consumed - $expectedConsumed) > 0.011
        )
    ) {
        return $empty;
    }

    $presentedObjective = $staleCache || $measurementStatus !== 'observed'
        ? 'collecting'
        : (($eligibleAttempts > 0 && $good / $eligibleAttempts >= $target / 100.0)
            ? 'meeting'
            : 'breached');
    if ($measurementStatus === 'observed' && !$staleCache && $objective !== $presentedObjective) {
        return $empty;
    }

    return [
        'reported' => true,
        'target_rate_pct' => $target,
        'objective_status' => $presentedObjective,
        'good_attempts' => $good,
        'bad_attempts' => $bad,
        'allowed_bad_attempts' => round($allowedBad, 2),
        'bad_attempts_over_budget' => $overBudget,
        'error_budget_remaining_attempts' => round($remaining, 2),
        'error_budget_consumed_pct' => $consumed === null ? null : round($consumed, 2),
    ];
}

function analytics_empty_scheduled_reliability(): array
{
    return [
        'reported' => false,
        'ledger_status' => 'absent',
        'measurement_status' => 'collecting',
        'schedule_coverage_ratio' => 0.0,
        'temporal_coverage_ratio' => 0.0,
        'coverage_started_at' => null,
        'materialized_through' => null,
        'tracked_schedules' => null,
        'catalog_schedules' => null,
        'expected_slots' => null,
        'eligible_slots' => null,
        'excluded_slots' => null,
        'pending_slots' => null,
        'due_slots' => null,
        'on_time_fresh' => null,
        'on_time_upstream_pending' => null,
        'on_time_nonfresh' => null,
        'late' => null,
        'missing' => null,
        'on_time_fresh_rate_pct' => null,
        'parser_eligible_due_slots' => null,
        'parser_on_time_fresh_rate_pct' => null,
        'target_rate_pct' => 99.0,
        'objective_status' => 'collecting',
        'parser_objective_status' => 'collecting',
    ];
}

function analytics_reliability_ratio($value): ?float
{
    if (!is_numeric($value) || is_bool($value)) {
        return null;
    }
    $number = (float)$value;
    if (!is_finite($number) || $number < 0.0 || $number > 1.0) {
        return null;
    }
    return round($number, 4);
}

function analytics_reliability_iso_datetime($value): ?string
{
    if (!is_string($value) || !preg_match(
        '/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/D',
        $value
    )) {
        return null;
    }
    $parts = date_parse($value);
    if (($parts['error_count'] ?? 1) !== 0 || ($parts['warning_count'] ?? 1) !== 0) {
        return null;
    }
    return $value;
}

function analytics_normalize_scheduled_reliability(
    $raw,
    bool $forceCollecting = false
): array
{
    $empty = analytics_empty_scheduled_reliability();
    if (!is_array($raw)) {
        return $empty;
    }

    $ledgerStatus = (string)($raw['ledger_status'] ?? '');
    $measurementStatus = (string)($raw['measurement_status'] ?? '');
    $objectiveStatus = (string)($raw['objective_status'] ?? '');
    $parserObjectiveStatus = (string)($raw['parser_objective_status'] ?? $objectiveStatus);
    $scheduleCoverage = analytics_reliability_ratio($raw['schedule_coverage_ratio'] ?? null);
    $temporalCoverage = analytics_reliability_ratio($raw['temporal_coverage_ratio'] ?? null);
    $target = analytics_reliability_percentage($raw['target_rate_pct'] ?? null);
    if (
        !in_array($ledgerStatus, ['absent', 'partial', 'covered'], true)
        || !in_array($measurementStatus, ['collecting', 'observed'], true)
        || !in_array($objectiveStatus, ['collecting', 'meeting', 'breached'], true)
        || !in_array($parserObjectiveStatus, ['collecting', 'meeting', 'breached'], true)
        || $scheduleCoverage === null
        || $temporalCoverage === null
        || $target === null
    ) {
        return $empty;
    }
    if ($ledgerStatus === 'absent') {
        return $empty;
    }

    $countKeys = [
        'tracked_schedules', 'catalog_schedules', 'expected_slots', 'eligible_slots',
        'excluded_slots', 'pending_slots', 'due_slots', 'on_time_fresh',
        'on_time_nonfresh', 'late', 'missing',
    ];
    $counts = [];
    foreach ($countKeys as $key) {
        $counts[$key] = analytics_reliability_exact_count($raw[$key] ?? null);
        if ($counts[$key] === null) {
            return $empty;
        }
    }
    $counts['on_time_upstream_pending'] = analytics_reliability_exact_count(
        $raw['on_time_upstream_pending'] ?? 0
    );
    $defaultParserEligible = $counts['due_slots'] - $counts['on_time_upstream_pending'];
    $counts['parser_eligible_due_slots'] = analytics_reliability_exact_count(
        $raw['parser_eligible_due_slots'] ?? $defaultParserEligible
    );
    if (
        $counts['on_time_upstream_pending'] === null
        || $counts['parser_eligible_due_slots'] === null
    ) {
        return $empty;
    }

    $coverageStartedAt = analytics_reliability_iso_datetime(
        $raw['coverage_started_at'] ?? null
    );
    $materializedThrough = analytics_reliability_iso_datetime(
        $raw['materialized_through'] ?? null
    );
    if (
        $coverageStartedAt === null
        || $materializedThrough === null
        || new DateTimeImmutable($materializedThrough) < new DateTimeImmutable($coverageStartedAt)
    ) {
        return $empty;
    }

    $expectedScheduleCoverage = $counts['catalog_schedules'] === 0
        ? 0.0
        : round($counts['tracked_schedules'] / $counts['catalog_schedules'], 4);
    $onTimeRate = analytics_reliability_percentage(
        $raw['on_time_fresh_rate_pct'] ?? null
    );
    $expectedOnTimeRate = $counts['due_slots'] === 0
        ? null
        : round($counts['on_time_fresh'] / $counts['due_slots'] * 100, 2);
    $parserOnTimeRate = analytics_reliability_percentage(
        $raw['parser_on_time_fresh_rate_pct'] ?? (
            $counts['parser_eligible_due_slots'] === 0
                ? null
                : round(
                    $counts['on_time_fresh']
                    / $counts['parser_eligible_due_slots'] * 100,
                    2
                )
        )
    );
    $expectedParserOnTimeRate = $counts['parser_eligible_due_slots'] === 0
        ? null
        : round(
            $counts['on_time_fresh'] / $counts['parser_eligible_due_slots'] * 100,
            2
        );
    $covered = $scheduleCoverage === 1.0 && $temporalCoverage === 1.0;
    $expectedObjective = 'collecting';
    if ($measurementStatus === 'observed' && $counts['due_slots'] > 0) {
        $expectedObjective = $counts['on_time_fresh'] * 100
            >= $target * $counts['due_slots']
            ? 'meeting'
            : 'breached';
    }
    $expectedParserObjective = 'collecting';
    if ($measurementStatus === 'observed' && $counts['parser_eligible_due_slots'] > 0) {
        $expectedParserObjective = $counts['on_time_fresh'] * 100
            >= $target * $counts['parser_eligible_due_slots']
            ? 'meeting'
            : 'breached';
    }

    if (
        $counts['tracked_schedules'] === 0
        || $counts['catalog_schedules'] === 0
        || $counts['tracked_schedules'] > $counts['catalog_schedules']
        || abs($scheduleCoverage - $expectedScheduleCoverage) > 0.00011
        || $counts['expected_slots'] !== $counts['eligible_slots'] + $counts['excluded_slots']
        || $counts['eligible_slots'] !== $counts['due_slots'] + $counts['pending_slots']
        || $counts['due_slots'] !== $counts['on_time_fresh']
            + $counts['on_time_upstream_pending'] + $counts['on_time_nonfresh']
            + $counts['late'] + $counts['missing']
        || $counts['parser_eligible_due_slots'] !== $counts['due_slots']
            - $counts['on_time_upstream_pending']
        || ($expectedOnTimeRate === null && $onTimeRate !== null)
        || ($expectedOnTimeRate !== null && (
            $onTimeRate === null || abs($onTimeRate - $expectedOnTimeRate) > 0.011
        ))
        || ($expectedParserOnTimeRate === null && $parserOnTimeRate !== null)
        || ($expectedParserOnTimeRate !== null && (
            $parserOnTimeRate === null
            || abs($parserOnTimeRate - $expectedParserOnTimeRate) > 0.011
        ))
        || ($ledgerStatus === 'covered' && !$covered)
        || ($ledgerStatus === 'partial' && $covered)
        || ($measurementStatus === 'observed' && ($ledgerStatus !== 'covered' || !$covered))
        || ($measurementStatus === 'collecting' && $objectiveStatus !== 'collecting')
        || ($measurementStatus === 'collecting' && $parserObjectiveStatus !== 'collecting')
        || $objectiveStatus !== $expectedObjective
        || $parserObjectiveStatus !== $expectedParserObjective
    ) {
        return $empty;
    }

    return array_merge(
        [
            'reported' => true,
            'ledger_status' => $ledgerStatus,
            'measurement_status' => $forceCollecting ? 'collecting' : $measurementStatus,
            'schedule_coverage_ratio' => $scheduleCoverage,
            'temporal_coverage_ratio' => $temporalCoverage,
            'coverage_started_at' => $coverageStartedAt,
            'materialized_through' => $materializedThrough,
        ],
        $counts,
        [
            'on_time_fresh_rate_pct' => $onTimeRate,
            'parser_on_time_fresh_rate_pct' => $parserOnTimeRate,
            'target_rate_pct' => $target,
            'objective_status' => $forceCollecting ? 'collecting' : $objectiveStatus,
            'parser_objective_status' => $forceCollecting
                ? 'collecting'
                : $parserObjectiveStatus,
        ]
    );
}

function analytics_empty_verified_completeness(): array
{
    return [
        'reported' => false,
        'instrumented_sources' => null,
        'catalog_sources' => null,
        'source_catalog_coverage_pct' => null,
        'observed_instrumented_sources' => null,
        'instrumented_source_observation_coverage_pct' => null,
        'sources_meeting_target' => null,
        'sources_below_target' => null,
        'sources_without_observations' => null,
        'source_target_attainment_pct' => null,
        'macro_complete_fresh_rate_pct' => null,
        'macro_target_met' => null,
        'worst_observed_source_rate_pct' => null,
        'tracked_attempts' => null,
        'complete_fresh' => null,
        'states' => [
            'complete' => null,
            'incomplete' => null,
            'unknown' => null,
        ],
        'coverage_of_all_parser_attempts_pct' => null,
        'complete_fresh_rate_pct' => null,
        'target_rate_pct' => 99.0,
        'objective_status' => 'collecting',
    ];
}

function analytics_empty_parsesunix_rollout(): array
{
    return [
        'reported' => false,
        'observed_attempts' => null,
        'observed_sources' => null,
        'shadow_attempts' => null,
        'active_attempts' => null,
        'transport_checked' => null,
        'transport_validated' => null,
        'transport_validated_rate_pct' => null,
        'candidate_checked' => null,
        'candidate_validated' => null,
        'candidate_validated_rate_pct' => null,
        'publication_checked' => null,
        'publication_validated' => null,
        'publication_validated_rate_pct' => null,
        'http_status_compared' => null,
        'http_status_matches' => null,
        'http_status_match_rate_pct' => null,
        'content_hash_compared' => null,
        'content_hash_matches' => null,
        'content_hash_match_rate_pct' => null,
        'paid_requests_known_attempts' => null,
        'paid_requests' => null,
        'paid_cost_known_attempts' => null,
        'paid_cost_usd' => null,
    ];
}

function analytics_normalize_parsesunix_rollout($raw): array
{
    $empty = analytics_empty_parsesunix_rollout();
    if (!is_array($raw)) {
        return $empty;
    }

    $countKeys = [
        'observed_attempts', 'observed_sources', 'shadow_attempts', 'active_attempts',
        'transport_checked', 'transport_validated', 'candidate_checked',
        'candidate_validated', 'publication_checked', 'publication_validated',
        'http_status_compared', 'http_status_matches', 'content_hash_compared',
        'content_hash_matches', 'paid_requests_known_attempts',
        'paid_cost_known_attempts',
    ];
    $counts = [];
    foreach ($countKeys as $key) {
        $counts[$key] = analytics_reliability_exact_count($raw[$key] ?? null);
        if ($counts[$key] === null) {
            return $empty;
        }
    }

    $ratePairs = [
        'transport_validated_rate_pct' => ['transport_validated', 'transport_checked'],
        'candidate_validated_rate_pct' => ['candidate_validated', 'candidate_checked'],
        'publication_validated_rate_pct' => ['publication_validated', 'publication_checked'],
        'http_status_match_rate_pct' => ['http_status_matches', 'http_status_compared'],
        'content_hash_match_rate_pct' => ['content_hash_matches', 'content_hash_compared'],
    ];
    $rates = [];
    foreach ($ratePairs as $rateKey => [$numeratorKey, $denominatorKey]) {
        $rates[$rateKey] = analytics_reliability_percentage($raw[$rateKey] ?? null);
        $expected = $counts[$denominatorKey] === 0
            ? null
            : round($counts[$numeratorKey] / $counts[$denominatorKey] * 100, 2);
        if (
            ($expected === null && $rates[$rateKey] !== null)
            || ($expected !== null && (
                $rates[$rateKey] === null || abs($rates[$rateKey] - $expected) > 0.011
            ))
        ) {
            return $empty;
        }
    }

    $observedAttempts = $counts['observed_attempts'];
    if (
        $counts['shadow_attempts'] + $counts['active_attempts'] !== $observedAttempts
        || $counts['observed_sources'] > $observedAttempts
        || $counts['transport_checked'] > $observedAttempts
        || $counts['transport_validated'] > $counts['transport_checked']
        || $counts['candidate_checked'] > $counts['transport_validated']
        || $counts['candidate_validated'] > $counts['candidate_checked']
        || $counts['publication_checked'] > $counts['active_attempts']
        || $counts['publication_validated'] > $counts['publication_checked']
        || $counts['http_status_compared'] > $counts['shadow_attempts']
        || $counts['http_status_matches'] > $counts['http_status_compared']
        || $counts['content_hash_compared'] > $counts['shadow_attempts']
        || $counts['content_hash_matches'] > $counts['content_hash_compared']
        || $counts['paid_requests_known_attempts'] > $observedAttempts
        || $counts['paid_cost_known_attempts'] > $observedAttempts
    ) {
        return $empty;
    }

    $paidRequests = null;
    if ($counts['paid_requests_known_attempts'] === $observedAttempts) {
        $paidRequests = analytics_reliability_exact_count($raw['paid_requests'] ?? null);
        if ($paidRequests === null) {
            return $empty;
        }
    } elseif (($raw['paid_requests'] ?? null) !== null) {
        return $empty;
    }

    $paidCost = null;
    if ($counts['paid_cost_known_attempts'] === $observedAttempts) {
        $rawPaidCost = $raw['paid_cost_usd'] ?? null;
        if (!is_string($rawPaidCost) || !preg_match('/^\d+\.\d{6}$/D', $rawPaidCost)) {
            return $empty;
        }
        $paidCost = $rawPaidCost;
    } elseif (($raw['paid_cost_usd'] ?? null) !== null) {
        return $empty;
    }

    return array_merge(
        ['reported' => true],
        $counts,
        $rates,
        [
            'paid_requests' => $paidRequests,
            'paid_cost_usd' => $paidCost,
        ]
    );
}

function analytics_normalize_verified_completeness(
    $raw,
    int $allParserAttempts,
    bool $parentCountsConsistent,
    string $parentMeasurementStatus
): array {
    $empty = analytics_empty_verified_completeness();
    if (!$parentCountsConsistent || !is_array($raw) || !is_array($raw['states'] ?? null)) {
        return $empty;
    }

    $instrumentedSources = analytics_reliability_exact_count(
        $raw['instrumented_sources'] ?? null
    );
    $catalogSources = analytics_reliability_exact_count($raw['catalog_sources'] ?? null);
    $sourceCatalogCoverage = analytics_reliability_percentage(
        $raw['source_catalog_coverage_pct'] ?? null
    );
    $observedInstrumentedSources = analytics_reliability_exact_count(
        $raw['observed_instrumented_sources'] ?? null
    );
    $instrumentedObservationCoverage = analytics_reliability_percentage(
        $raw['instrumented_source_observation_coverage_pct'] ?? null
    );
    $sourcesMeetingTarget = analytics_reliability_exact_count(
        $raw['sources_meeting_target'] ?? null
    );
    $sourcesBelowTarget = analytics_reliability_exact_count(
        $raw['sources_below_target'] ?? null
    );
    $sourcesWithoutObservations = analytics_reliability_exact_count(
        $raw['sources_without_observations'] ?? null
    );
    $sourceTargetAttainment = analytics_reliability_percentage(
        $raw['source_target_attainment_pct'] ?? null
    );
    $macroCompleteFreshRate = analytics_reliability_percentage(
        $raw['macro_complete_fresh_rate_pct'] ?? null
    );
    $macroTargetMet = is_bool($raw['macro_target_met'] ?? null)
        ? $raw['macro_target_met']
        : null;
    $worstObservedSourceRate = analytics_reliability_percentage(
        $raw['worst_observed_source_rate_pct'] ?? null
    );
    $trackedAttempts = analytics_reliability_exact_count($raw['tracked_attempts'] ?? null);
    $completeFresh = analytics_reliability_exact_count($raw['complete_fresh'] ?? null);
    $complete = analytics_reliability_exact_count($raw['states']['complete'] ?? null);
    $incomplete = analytics_reliability_exact_count($raw['states']['incomplete'] ?? null);
    $unknown = analytics_reliability_exact_count($raw['states']['unknown'] ?? null);
    $coverage = analytics_reliability_percentage(
        $raw['coverage_of_all_parser_attempts_pct'] ?? null
    );
    $completeFreshRate = analytics_reliability_percentage(
        $raw['complete_fresh_rate_pct'] ?? null
    );
    $target = analytics_reliability_percentage($raw['target_rate_pct'] ?? null);
    $objective = (string)($raw['objective_status'] ?? '');

    if (
        $instrumentedSources === null
        || $catalogSources === null
        || $observedInstrumentedSources === null
        || $sourcesMeetingTarget === null
        || $sourcesBelowTarget === null
        || $sourcesWithoutObservations === null
        || $macroTargetMet === null
        || $trackedAttempts === null
        || $completeFresh === null
        || $complete === null
        || $incomplete === null
        || $unknown === null
        || $target === null
        || abs($target - 99.0) > 0.001
        || !in_array($objective, ['collecting', 'met', 'miss'], true)
        || !in_array($parentMeasurementStatus, ['collecting', 'observed'], true)
        || $instrumentedSources > $catalogSources
        || $observedInstrumentedSources > $instrumentedSources
        || $sourcesMeetingTarget + $sourcesBelowTarget !== $observedInstrumentedSources
        || $sourcesWithoutObservations !== $instrumentedSources - $observedInstrumentedSources
        || $trackedAttempts > $allParserAttempts
        || $completeFresh > $complete
        || $sourcesMeetingTarget > $completeFresh
        || ($completeFresh === $trackedAttempts && $sourcesBelowTarget > 0)
        || $complete + $incomplete + $unknown !== $trackedAttempts
        || (
            $macroTargetMet
            && ($macroCompleteFreshRate === null || $macroCompleteFreshRate + 0.011 < 99.0)
        )
    ) {
        return $empty;
    }

    if ($catalogSources === 0) {
        if ($instrumentedSources !== 0 || $sourceCatalogCoverage !== null) {
            return $empty;
        }
    } else {
        $expectedCatalogCoverage = round(($instrumentedSources / $catalogSources) * 100, 2);
        if (
            $sourceCatalogCoverage === null
            || abs($sourceCatalogCoverage - $expectedCatalogCoverage) > 0.011
        ) {
            return $empty;
        }
    }

    if ($instrumentedSources === 0) {
        if (
            $observedInstrumentedSources !== 0
            || $instrumentedObservationCoverage !== null
            || $sourceTargetAttainment !== null
            || $macroCompleteFreshRate !== null
        ) {
            return $empty;
        }
    } else {
        $expectedObservationCoverage = round(
            ($observedInstrumentedSources / $instrumentedSources) * 100,
            2
        );
        if (
            $instrumentedObservationCoverage === null
            || abs($instrumentedObservationCoverage - $expectedObservationCoverage) > 0.011
        ) {
            return $empty;
        }
        $expectedTargetAttainment = round(
            ($sourcesMeetingTarget / $instrumentedSources) * 100,
            2
        );
        if (
            $sourceTargetAttainment === null
            || abs($sourceTargetAttainment - $expectedTargetAttainment) > 0.011
            || $macroCompleteFreshRate === null
        ) {
            return $empty;
        }

        $macroLowerBound = ($sourcesMeetingTarget * 99.0) / $instrumentedSources;
        $macroUpperBound = (
            ($sourcesMeetingTarget * 100.0) + ($sourcesBelowTarget * 99.0)
        ) / $instrumentedSources;
        if (
            $macroCompleteFreshRate + 0.011 < $macroLowerBound
            || $macroCompleteFreshRate - 0.011 > $macroUpperBound
            || $macroCompleteFreshRate - 0.011 > $instrumentedObservationCoverage
        ) {
            return $empty;
        }
    }

    if ($observedInstrumentedSources === 0) {
        $expectedEmptyMacro = $instrumentedSources === 0 ? null : 0.0;
        if (
            $worstObservedSourceRate !== null
            || $macroCompleteFreshRate !== $expectedEmptyMacro
        ) {
            return $empty;
        }
    } elseif ($worstObservedSourceRate === null) {
        return $empty;
    } else {
        $observedMean = ($macroCompleteFreshRate * $instrumentedSources)
            / $observedInstrumentedSources;
        if ($worstObservedSourceRate - 0.011 > $observedMean) {
            return $empty;
        }
        if (
            ($sourcesBelowTarget === 0 && $worstObservedSourceRate < 99.0)
            || ($sourcesBelowTarget > 0 && $worstObservedSourceRate > 99.0)
        ) {
            return $empty;
        }
    }

    if ($allParserAttempts === 0) {
        if ($trackedAttempts !== 0 || $coverage !== null) {
            return $empty;
        }
    } else {
        $expectedCoverage = round(($trackedAttempts / $allParserAttempts) * 100, 2);
        if ($coverage === null || abs($coverage - $expectedCoverage) > 0.011) {
            return $empty;
        }
    }

    if ($trackedAttempts === 0) {
        if ($completeFresh !== 0 || $completeFreshRate !== null || $objective !== 'collecting') {
            return $empty;
        }
    } else {
        $expectedRate = round(($completeFresh / $trackedAttempts) * 100, 2);
        if ($completeFreshRate === null || abs($completeFreshRate - $expectedRate) > 0.011) {
            return $empty;
        }
        $allCoverageGatesMet = $catalogSources > 0
            && $instrumentedSources * 100 >= 99 * $catalogSources
            && $instrumentedSources > 0
            && $observedInstrumentedSources * 100 >= 99 * $instrumentedSources
            && $allParserAttempts > 0
            && $trackedAttempts * 100 >= 99 * $allParserAttempts;
        $sourceTargetGateMet = $instrumentedSources > 0
            && $sourcesMeetingTarget * 100 >= 99 * $instrumentedSources;
        $expectedObjective = $parentMeasurementStatus !== 'observed' || !$allCoverageGatesMet
            ? 'collecting'
            : (
                $completeFresh * 100 >= 99 * $trackedAttempts
                    && $sourceTargetGateMet
                    && $macroTargetMet
                    ? 'met'
                    : 'miss'
            );
        if ($objective !== $expectedObjective) {
            return $empty;
        }
    }

    return [
        'reported' => true,
        'instrumented_sources' => $instrumentedSources,
        'catalog_sources' => $catalogSources,
        'source_catalog_coverage_pct' => $sourceCatalogCoverage,
        'observed_instrumented_sources' => $observedInstrumentedSources,
        'instrumented_source_observation_coverage_pct' => $instrumentedObservationCoverage,
        'sources_meeting_target' => $sourcesMeetingTarget,
        'sources_below_target' => $sourcesBelowTarget,
        'sources_without_observations' => $sourcesWithoutObservations,
        'source_target_attainment_pct' => $sourceTargetAttainment,
        'macro_complete_fresh_rate_pct' => $macroCompleteFreshRate,
        'macro_target_met' => $macroTargetMet,
        'worst_observed_source_rate_pct' => $worstObservedSourceRate,
        'tracked_attempts' => $trackedAttempts,
        'complete_fresh' => $completeFresh,
        'states' => [
            'complete' => $complete,
            'incomplete' => $incomplete,
            'unknown' => $unknown,
        ],
        'coverage_of_all_parser_attempts_pct' => $coverage,
        'complete_fresh_rate_pct' => $completeFreshRate,
        'target_rate_pct' => $target,
        'objective_status' => $objective,
    ];
}

function analytics_normalize_parsing_reliability(
    ?array $envelope,
    bool $cached = false,
    bool $staleCache = false,
    ?int $cacheAge = null
): array {
    $collecting = [
        'state' => 'collecting',
        'message' => 'Накапливаем статистику',
        'default_window' => '24h',
        'generated_at' => null,
        'coverage_started_at' => null,
        'methodology' => null,
        'cached' => $cached,
        'stale_cache' => $staleCache,
        'cache_age' => $cacheAge,
        'convergence' => analytics_empty_convergence(),
        'windows' => [],
    ];
    if (
        $staleCache
        && ($cacheAge === null || $cacheAge > ANALYTICS_RELIABILITY_STALE_CACHE_MAX_AGE_SECONDS)
    ) {
        $collecting['message'] = 'Сохранённый отчёт устарел; ждём свежую телеметрию.';
        return $collecting;
    }
    if ($envelope === null || !is_array($envelope['data'] ?? null)) {
        return $collecting;
    }

    $data = $envelope['data'];
    $methodology = is_array($data['methodology'] ?? null) ? $data['methodology'] : null;
    $rawWindows = is_array($data['windows'] ?? null) ? $data['windows'] : null;
    $limitations = is_array($methodology['limitations'] ?? null)
        ? array_values(array_filter($methodology['limitations'], 'is_string'))
        : [];
    $eligibleOutcomes = is_array($methodology['eligible_outcomes'] ?? null)
        ? array_values(array_filter($methodology['eligible_outcomes'], 'is_string'))
        : [];
    $excludedOutcomes = is_array($methodology['excluded_outcomes'] ?? null)
        ? array_values(array_filter($methodology['excluded_outcomes'], 'is_string'))
        : [];
    $requiredEligibleOutcomes = ['fresh_published', 'provisional', 'lkg_served', 'failed', 'timed_out'];
    $combinedSloReadiness = (string)($methodology['combined_slo_readiness'] ?? '');
    if (
        $methodology === null
        || $rawWindows === null
        || trim((string)($methodology['version'] ?? '')) === ''
        || ($methodology['scope'] ?? '') !== 'observed_scrape_and_pipeline_sources'
        || ($methodology['completeness'] ?? '') !== 'observed_attempts_plus_recorded_run_deficits'
        || !in_array('entirely_missing_scheduled_runs_not_detectable_until_ledger', $limitations, true)
        || !in_array('best_effort_write_gaps_not_detectable', $limitations, true)
        || ($methodology['missing_terminal_method'] ?? '') !== 'sum_positive_expected_minus_distinct_terminal_rows_per_recorded_logical_refresh'
        || ($methodology['coverage_method'] ?? '') !== 'complete_generic_refresh_per_24h_bucket'
        || ($methodology['coverage_scope'] ?? '') !== 'generic_scrape_sources_only'
        || ($methodology['coverage_cohort_method'] ?? '') !== 'current_canonical_scrape_registry_hash'
        || !in_array($combinedSloReadiness, ['collecting_pipeline_schedule_ledger', 'ready'], true)
        || array_diff($requiredEligibleOutcomes, $eligibleOutcomes) !== []
        || !in_array('skipped', $excludedOutcomes, true)
    ) {
        return $collecting;
    }

    $allowedWindows = ['24h', '7d', '30d'];
    $countKeys = ['fresh_published', 'provisional', 'lkg_served', 'failed', 'timed_out', 'skipped'];
    $windows = [];
    $seen = [];
    foreach ($rawWindows as $rawWindow) {
        if (!is_array($rawWindow)) {
            continue;
        }
        $window = (string)($rawWindow['window'] ?? '');
        if (!in_array($window, $allowedWindows, true) || isset($seen[$window])) {
            continue;
        }
        $seen[$window] = true;

        $counts = [];
        $rawCounts = is_array($rawWindow['counts'] ?? null) ? $rawWindow['counts'] : [];
        foreach ($countKeys as $key) {
            $counts[$key] = analytics_reliability_count($rawCounts[$key] ?? 0);
        }
        $totalAttempts = analytics_reliability_count($rawWindow['total_attempts'] ?? 0);
        $observedEligibleAttempts = analytics_reliability_count(
            $rawWindow['observed_eligible_attempts'] ?? 0
        );
        $missingTerminalWindows = analytics_reliability_count(
            $rawWindow['missing_terminal_windows'] ?? 0
        );
        $eligibleAttempts = analytics_reliability_count($rawWindow['eligible_attempts'] ?? 0);
        $upstreamPendingAttempts = analytics_reliability_count(
            $rawWindow['upstream_pending_attempts'] ?? 0
        );
        $endToEndAttempts = analytics_reliability_count(
            $rawWindow['end_to_end_attempts']
                ?? ($eligibleAttempts + $upstreamPendingAttempts)
        );
        $countedTotal = array_sum($counts);
        $countedEligible = $countedTotal - $counts['skipped'];
        $countsConsistent = $totalAttempts === $countedTotal
            && $observedEligibleAttempts === $countedEligible
            && $eligibleAttempts === $observedEligibleAttempts + $missingTerminalWindows
            && $upstreamPendingAttempts <= $counts['skipped']
            && $endToEndAttempts === $eligibleAttempts + $upstreamPendingAttempts;
        $outcomeRecovery = analytics_normalize_outcome_recovery(
            $rawWindow['outcome_recovery'] ?? null,
            $counts
        );

        $coverageRatio = is_numeric($rawWindow['coverage_ratio'] ?? null)
            ? (float)$rawWindow['coverage_ratio']
            : 0.0;
        if (!is_finite($coverageRatio)) {
            $coverageRatio = 0.0;
        }
        $coverageRatio = round(max(0.0, min(1.0, $coverageRatio)), 4);
        $rawMeasurementStatus = (string)($rawWindow['measurement_status'] ?? '');
        $measurementStatusValid = in_array($rawMeasurementStatus, ['collecting', 'observed'], true);
        $measurementStatus = !$staleCache
            && $rawMeasurementStatus === 'observed'
            && $combinedSloReadiness === 'ready'
            ? 'observed'
            : 'collecting';
        $fullFresh = analytics_reliability_percentage($rawWindow['full_fresh_rate_pct'] ?? null);
        $endToEndFresh = analytics_reliability_percentage(
            $rawWindow['end_to_end_fresh_rate_pct'] ?? $fullFresh
        );
        $expectedEndToEndFresh = $endToEndAttempts === 0
            ? null
            : round($counts['fresh_published'] / $endToEndAttempts * 100, 2);
        $acceptedFresh = analytics_reliability_percentage($rawWindow['accepted_fresh_rate_pct'] ?? null);
        $dataAvailable = analytics_reliability_percentage($rawWindow['data_available_rate_pct'] ?? null);
        $ratesAvailable = $measurementStatusValid
            && $eligibleAttempts > 0
            && $countsConsistent
            && $fullFresh !== null
            && $endToEndFresh !== null
            && $expectedEndToEndFresh !== null
            && abs($endToEndFresh - $expectedEndToEndFresh) <= 0.011
            && $acceptedFresh !== null
            && $dataAvailable !== null;
        $ratesObserved = $measurementStatus === 'observed' && $ratesAvailable;

        $freshnessSlo = analytics_normalize_reliability_slo(
            $rawWindow['freshness_slo'] ?? null,
            $eligibleAttempts,
            $measurementStatus,
            $staleCache
        );
        $endToEndFreshnessSlo = analytics_normalize_reliability_slo(
            $rawWindow['end_to_end_freshness_slo'] ?? null,
            $endToEndAttempts,
            $measurementStatus,
            $staleCache
        );

        $verifiedCompleteness = analytics_normalize_verified_completeness(
            $rawWindow['verified_completeness'] ?? null,
            $eligibleAttempts,
            $countsConsistent && $measurementStatusValid,
            $measurementStatus
        );

        $windows[] = [
            'window' => $window,
            'from_at' => isset($rawWindow['from_at']) ? (string)$rawWindow['from_at'] : null,
            'to_at' => isset($rawWindow['to_at']) ? (string)$rawWindow['to_at'] : null,
            'measurement_status' => $measurementStatus,
            'coverage_ratio' => $coverageRatio,
            'total_attempts' => $totalAttempts,
            'observed_eligible_attempts' => $observedEligibleAttempts,
            'missing_terminal_windows' => $missingTerminalWindows,
            'eligible_attempts' => $eligibleAttempts,
            'upstream_pending_attempts' => $upstreamPendingAttempts,
            'end_to_end_attempts' => $endToEndAttempts,
            'counts' => $counts,
            'outcome_recovery' => $outcomeRecovery,
            'full_fresh_rate_pct' => $fullFresh,
            'end_to_end_fresh_rate_pct' => $endToEndFresh,
            'accepted_fresh_rate_pct' => $acceptedFresh,
            'data_available_rate_pct' => $dataAvailable,
            'rates_available' => $ratesAvailable,
            'rates_observed' => $ratesObserved,
            'freshness_slo' => $freshnessSlo,
            'end_to_end_freshness_slo' => $endToEndFreshnessSlo,
            'parsesunix_rollout' => analytics_normalize_parsesunix_rollout(
                $rawWindow['parsesunix_rollout'] ?? null
            ),
            'verified_completeness' => $verifiedCompleteness,
            'scheduled_reliability' => analytics_normalize_scheduled_reliability(
                $rawWindow['scheduled_reliability'] ?? null,
                $staleCache
            ),
        ];
    }

    if ($windows === []) {
        return $collecting;
    }

    $availableWindowKeys = array_column($windows, 'window');
    return [
        'state' => 'available',
        'message' => null,
        'default_window' => in_array('24h', $availableWindowKeys, true) ? '24h' : $availableWindowKeys[0],
        'generated_at' => isset($data['generated_at']) ? (string)$data['generated_at'] : null,
        'coverage_started_at' => isset($data['coverage_started_at']) ? (string)$data['coverage_started_at'] : null,
        'methodology' => [
            'version' => (string)$methodology['version'],
            'unit' => (string)($methodology['unit'] ?? ''),
            'scope' => (string)$methodology['scope'],
            'completeness' => (string)$methodology['completeness'],
            'limitations' => $limitations,
            'coverage_method' => (string)$methodology['coverage_method'],
            'coverage_scope' => (string)$methodology['coverage_scope'],
            'coverage_cohort_method' => (string)$methodology['coverage_cohort_method'],
            'combined_slo_readiness' => $combinedSloReadiness,
            'eligible_outcomes' => $eligibleOutcomes,
            'excluded_outcomes' => $excludedOutcomes,
            'missing_terminal_method' => (string)$methodology['missing_terminal_method'],
        ],
        'cached' => $cached,
        'stale_cache' => $staleCache,
        'cache_age' => $cacheAge,
        'convergence' => analytics_normalize_convergence(
            $data['convergence'] ?? null
        ),
        'windows' => $windows,
    ];
}

function analytics_attach_parsing_reliability(array $overview): array
{
    try {
        $fetch = analytics_fetch_json('/v1/system/parsing-reliability', [], 60);
        $overview['parsing_reliability'] = analytics_normalize_parsing_reliability(
            $fetch['payload'],
            (bool)$fetch['cached'],
            (bool)$fetch['stale_cache'],
            isset($fetch['cache_age']) ? (int)$fetch['cache_age'] : null
        );
    } catch (Throwable $ignored) {
        $overview['parsing_reliability'] = analytics_normalize_parsing_reliability(null);
    }
    return $overview;
}

function analytics_result_shell(string $module, array $definition, array $fetch, array $summary, array $columns, array $rows, array $extra = []): array
{
    $remoteMeta = analytics_meta($fetch['payload']);
    return array_merge([
        'ok' => true,
        'module' => $module,
        'title' => $definition['title'],
        'description' => $definition['description'],
        'summary' => $summary,
        'columns' => $columns,
        'rows' => $rows,
        'meta' => [
            'total' => $remoteMeta['count'] ?? count($rows),
            'updated_at' => $remoteMeta['fetched_at'] ?? null,
            'source_id' => $remoteMeta['source_id'] ?? null,
            'stale' => (bool)($remoteMeta['stale'] ?? false),
            'cached' => (bool)$fetch['cached'],
            'stale_cache' => (bool)$fetch['stale_cache'],
            'cache_age' => $fetch['cache_age'],
        ],
    ], $extra);
}

function analytics_source_age_label(?string $timestamp): array
{
    if ($timestamp === null || $timestamp === '') {
        return ['label' => 'Нет отметки времени', 'seconds' => null, 'tone' => 'bad'];
    }
    $parsed = strtotime($timestamp);
    if ($parsed === false) {
        return ['label' => 'Неизвестно', 'seconds' => null, 'tone' => 'warning'];
    }
    $seconds = max(0, time() - $parsed);
    if ($seconds < 3600) {
        $minutes = max(1, (int)floor($seconds / 60));
        return ['label' => $minutes . ' мин назад', 'seconds' => $seconds, 'tone' => 'good'];
    }
    if ($seconds < 86400) {
        return ['label' => (int)floor($seconds / 3600) . ' ч назад', 'seconds' => $seconds, 'tone' => 'good'];
    }
    $days = (int)floor($seconds / 86400);
    return ['label' => $days . ' дн назад', 'seconds' => $seconds, 'tone' => $days >= 3 ? 'warning' : 'neutral'];
}

const ANALYTICS_SITE_NAMES = [
    'hsguru' => 'HSGuru',
    'hsreplay' => 'HSReplay',
    'firestone' => 'Firestone',
    'blizzard' => 'Blizzard',
    'heartharena' => 'HearthArena',
    'hearthstone-decks' => 'Hearthstone-Decks',
    'metastats' => 'MetaStats',
    'vicious-syndicate' => 'Vicious Syndicate',
];

const ANALYTICS_CLASS_NAMES_RU = [
    'deathknight' => 'Рыцарь смерти',
    'demonhunter' => 'Охотник на демонов',
    'druid' => 'Друид',
    'hunter' => 'Охотник',
    'mage' => 'Маг',
    'paladin' => 'Паладин',
    'priest' => 'Жрец',
    'rogue' => 'Разбойник',
    'shaman' => 'Шаман',
    'warlock' => 'Чернокнижник',
    'warrior' => 'Воин',
];

/**
 * Site name by source id from /v1/sources (`site_name`, S1 #188), cached for a minute by
 * analytics_fetch_json. An unreachable or older API gives an empty map: the fallback by the id's
 * site prefix is used instead.
 *
 * @return array<string, string>
 */
function analytics_source_site_names(): array
{
    $names = [];
    try {
        $payload = analytics_fetch_json('/v1/sources', [], 60)['payload'];
    } catch (Throwable $exception) {
        return $names;
    }
    foreach (is_array($payload['data'] ?? null) ? $payload['data'] : [] as $source) {
        $id = is_array($source) ? ($source['id'] ?? null) : null;
        $name = is_array($source) ? ($source['site_name'] ?? null) : null;
        if (is_string($id) && is_string($name) && trim($name) !== '') {
            $names[$id] = trim($name);
        }
    }

    return $names;
}

/** The site a source id belongs to ("hsreplay_card_trends" -> HSReplay); "Другой сайт" for an unknown one. */
/** @param array<string, string> $names analytics_source_site_names(), read once per answer */
function analytics_source_site_name(string $sourceId, array $names): string
{
    $known = $names[$sourceId] ?? '';
    if ($known !== '') {
        return $known;
    }
    $normalized = str_replace('_', '-', strtolower($sourceId));
    $best = '';
    foreach (ANALYTICS_SITE_NAMES as $site => $name) {
        if (($normalized === $site || str_starts_with($normalized, $site . '-')) && strlen($site) > strlen($best)) {
            $best = $site;
        }
    }

    return $best !== '' ? ANALYTICS_SITE_NAMES[$best] : 'Другой сайт';
}

/**
 * Fields a deck library never fills (checked on the live data, 2026-12-09): the column would be all
 * dashes. The rule for the columns of «Колоды»: a column is shown iff at least one row of the WHOLE
 * filtered result (library, class, format and search; limit and offset ignored) has a value for it,
 * never by the rows of one page, so the set of columns does not change while the user pages.
 * `analytics_deck_visible_columns` decides it: this table is the fast path (the chosen library, or the
 * libraries that have rows in the filter), and the win rate is checked with `min_win_rate=0&limit=1`.
 */
const ANALYTICS_DECK_SOURCE_NO_FIELDS = [
    'hearthstone_decks' => ['win_rate'],
    'metastats_decks' => ['format_label', 'url'],
    'vicious_syndicate_radars' => ['win_rate'],
];

/** @return list<array> the deck columns that the chosen library can fill */
function analytics_deck_columns(array $columns, string $sourceId): array
{
    $skip = ANALYTICS_DECK_SOURCE_NO_FIELDS[$sourceId] ?? [];

    return array_values(array_filter($columns, static fn(array $column): bool => !in_array($column['key'], $skip, true)));
}

/**
 * Rows of the whole filtered result (limit and offset ignored), by the `meta.count` of a one-row request.
 * A page must not wait on a column check: 2 s at most, and a failed check (also an answer without
 * `meta.count`) is not retried for 60 s. The caller keeps the column when this throws.
 */
function analytics_deck_filtered_count(array $query, array $extra, int $ttl): int
{
    $params = array_filter(array_intersect_key($query, array_flip(['q', 'class_name', 'format_name'])), static fn($v): bool => $v !== '' && $v !== null);
    $params = $params + $extra + ['limit' => 1, 'offset' => 0];
    $marker = analytics_cache_directory() . DIRECTORY_SEPARATOR . 'probe-failed-' . hash('sha256', http_build_query($params)) . '.flag';
    if (is_file($marker) && time() - (int)filemtime($marker) < 60) {
        throw new RuntimeException('Проверка колонок недавно не удалась.');
    }
    try {
        $count = analytics_meta(analytics_fetch_json('/v1/constructed/decks', $params, $ttl, 2)['payload'])['count'] ?? null;
        if (!is_int($count) && !(is_string($count) && ctype_digit($count))) {
            throw new RuntimeException('Ответ без meta.count.');
        }
    } catch (Throwable $exception) {
        @touch($marker);
        throw $exception;
    }

    return (int)$count;
}

/**
 * The deck columns of the whole filtered result, not of one page (E25: the set does not change while
 * paging). A column goes when no row of the result can have a value: the libraries that have rows in the
 * filter all never fill it (ANALYTICS_DECK_SOURCE_NO_FIELDS), or, for the win rate, no row has one
 * (`min_win_rate=0` keeps only rows with a value). An empty result keeps the columns of the library rule.
 * A failed check keeps the column: the answer still renders.
 */
function analytics_deck_visible_columns(array $columns, array $query, int $total, int $ttl): array
{
    $sourceId = (string)($query['source_id'] ?? '');
    $columns = analytics_deck_columns($columns, $sourceId);
    if ($total <= 0) {
        return $columns;
    }
    $drop = [];
    try {
        if ($sourceId === '') {
            $libraries = array_keys(ANALYTICS_DECK_SOURCE_NO_FIELDS);
            $present = [];
            $counted = 0;
            foreach ($libraries as $library) {
                $count = analytics_deck_filtered_count($query, ['source_id' => $library], $ttl);
                $counted += $count;
                if ($count > 0) {
                    $present[] = $library;
                }
            }
            // Rows of other libraries fill every column.
            $fillsAll = $counted < $total;
            $drop = $fillsAll || $present === [] ? [] : array_values(array_intersect(...array_map(
                static fn(string $library): array => ANALYTICS_DECK_SOURCE_NO_FIELDS[$library],
                $present,
            )));
        }
        if (!in_array('win_rate', $drop, true) && !in_array('win_rate', ANALYTICS_DECK_SOURCE_NO_FIELDS[$sourceId] ?? [], true)) {
            $extra = ($sourceId !== '' ? ['source_id' => $sourceId] : []) + ['min_win_rate' => 0];
            if (analytics_deck_filtered_count($query, $extra, $ttl) === 0) {
                $drop[] = 'win_rate';
            }
        }
    } catch (Throwable $exception) {
        return $columns;
    }

    return array_values(array_filter($columns, static fn(array $column): bool => !in_array($column['key'], $drop, true)));
}

/** Deck rows as the table shows them: Russian class, format and site name; the raw fields stay for the class icon. */
function analytics_deck_rows(array $rows): array
{
    $formats = ['standard' => 'Стандарт', 'wild' => 'Вольный'];
    $names = analytics_source_site_names();
    foreach ($rows as &$row) {
        if (!is_array($row)) {
            continue;
        }
        $slug = analytics_class_slug($row);
        $row['class_label'] = $slug !== '' ? ANALYTICS_CLASS_NAMES_RU[$slug] : '';
        $format = strtolower(trim((string)($row['format'] ?? '')));
        $row['format_label'] = $formats[$format] ?? '';
        $row['source_label'] = analytics_source_site_name((string)($row['source_id'] ?? ''), $names);
        if (trim((string)($row['archetype'] ?? '')) === '') {
            $row['archetype'] = (string)($row['title'] ?? '');
        }
    }
    unset($row);

    return $rows;
}

function analytics_normalize(string $module, array $definition, array $fetch): array
{
    $payload = $fetch['payload'];

    if ($module === 'overview') {
        $sources = is_array($payload['sources'] ?? null) ? $payload['sources'] : [];
        $rows = [];
        $staleCount = 0;
        foreach ($sources as $source) {
            $status = is_array($source['status'] ?? null) ? $source['status'] : [];
            $cached = !empty($source['serving_cached_dataset'])
                || !empty($status['serving_cached_dataset']);
            $operationallyEnabled = !array_key_exists('operationally_enabled', $source)
                || !empty($source['operationally_enabled']);
            $fetchedAt = isset($source['fetched_at']) ? (string)$source['fetched_at'] : null;
            $age = analytics_source_age_label($fetchedAt);
            $hasCanonicalStale = array_key_exists('stale', $source);
            $isStale = $operationallyEnabled && (
                $hasCanonicalStale
                    ? !empty($source['stale'])
                    : ($age['seconds'] === null || $age['seconds'] >= 259200)
            );
            $staleCount += $isStale ? 1 : 0;
            $state = $operationallyEnabled
                ? ($status['effective_state'] ?? $source['state'] ?? 'unknown')
                : 'disabled';
            if (!$operationallyEnabled) {
                $ageLabel = 'Отключён политикой';
                $ageTone = 'neutral';
            } elseif ($isStale) {
                $ageLabel = 'Устарело · ' . $age['label'];
                $ageTone = 'warning';
            } elseif ($age['seconds'] === null) {
                $ageLabel = 'Актуальность подтверждена';
                $ageTone = 'neutral';
            } else {
                $ageLabel = 'Актуально · ' . $age['label'];
                $ageTone = $age['tone'] === 'good' ? 'good' : 'neutral';
            }
            $rows[] = [
                'source' => $source['source_id'] ?? '',
                'site' => $source['site'] ?? '',
                'category' => $source['category'] ?? '',
                'description' => $source['description'] ?? '',
                'state' => $state,
                'fetched_at' => $fetchedAt,
                'age' => $ageLabel,
                'age_tone' => $ageTone,
                'dataset' => !empty($source['has_dataset']) ? 'Опубликован' : 'Нет набора',
                'cache' => $cached ? 'Последний успешный набор' : 'Актуальный набор',
            ];
        }
        usort($rows, static function (array $left, array $right): int {
            $leftOk = strtolower((string)($left['state'] ?? '')) === 'ok';
            $rightOk = strtolower((string)($right['state'] ?? '')) === 'ok';
            if ($leftOk !== $rightOk) {
                return $leftOk ? 1 : -1;
            }
            $leftTime = strtotime((string)($left['fetched_at'] ?? '')) ?: 0;
            $rightTime = strtotime((string)($right['fetched_at'] ?? '')) ?: 0;
            return $leftTime <=> $rightTime;
        });
        $total = (int)($payload['total'] ?? count($sources));
        $operationalTotal = (int)($payload['operational_total'] ?? $total);
        $ok = (int)($payload['ok_count'] ?? 0);
        $problemCount = max(0, $operationalTotal - $ok);
        return analytics_result_shell($module, $definition, $fetch, [
            ['label' => 'Источников', 'value' => $total],
            ['label' => 'Работают', 'value' => $ok, 'tone' => $ok === $operationalTotal ? 'good' : 'warning'],
            ['label' => 'Проблемных', 'value' => $problemCount, 'tone' => $problemCount === 0 ? 'good' : 'bad'],
            ['label' => 'Устарели', 'value' => $staleCount, 'tone' => $staleCount > 0 ? 'warning' : 'good'],
        ], [
            analytics_column('source', 'Источник', 'code'),
            analytics_column('site', 'Сайт'),
            analytics_column('category', 'Категория'),
            analytics_column('description', 'Что загружается'),
            analytics_column('state', 'Состояние', 'status'),
            analytics_column('fetched_at', 'Обновлено', 'date'),
            analytics_column('age', 'Свежесть', 'status'),
        ], $rows);
    }

    if ($module === 'meta') {
        $data = is_array($payload['data'] ?? null) ? $payload['data'] : [];
        $rows = is_array($data['items'] ?? null) ? $data['items'] : [];
        $classes = is_array($fetch['class_catalog'] ?? null) ? $fetch['class_catalog'] : [];
        foreach ($rows as &$row) {
            $name = mb_strtolower(trim((string)($row['archetype'] ?? '')), 'UTF-8');
            $row['class_name'] = ($classes[$name] ?? '') !== '' ? $classes[$name] : null;
        }
        unset($row);
        $rows = analytics_with_top_fields($rows, 'popularity', 'winrate', 'games');
        $periods = analytics_meta_period_options(analytics_meta($payload));
        return analytics_result_shell($module, $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Архетипов', 'games'), [
            analytics_column('archetype', 'Архетип'),
            analytics_column('winrate', 'Винрейт', 'percent'),
            analytics_column('popularity', 'Популярность', 'percent'),
            analytics_column('games', 'Игры', 'number'),
            analytics_column('turns', 'Ходы', 'number'),
            analytics_column('duration_minutes', 'Минуты', 'number'),
            analytics_column('climbing_speed', 'Скорость подъёма', 'number'),
        ], $rows, [
            'options' => ['period' => $periods['values']],
            'option_hints' => ['period' => $periods['hints']],
        ] + (($fetch['warnings'] ?? []) !== [] ? ['warnings' => $fetch['warnings']] : []));
    }

    if ($module === 'archetypes') {
        $rows = is_array($payload['data'] ?? null) ? $payload['data'] : [];
        $rows = analytics_with_top_fields($rows, 'pct_of_total', 'win_rate', 'total_games');
        $total = analytics_number(analytics_meta($payload)['count'] ?? null);
        return analytics_result_shell($module, $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Архетипов', 'games', $total === null ? null : (int)$total), [
            analytics_column('name', 'Архетип'),
            analytics_column('class_name', 'Класс'),
            analytics_column('win_rate', 'Винрейт', 'percent'),
            analytics_column('pct_of_total', 'Доля меты', 'percent'),
            analytics_column('pct_of_class', 'Доля класса', 'percent'),
            analytics_column('total_games', 'Игры', 'number'),
            analytics_column('as_of_popularity', 'Срез', 'date'),
            analytics_column('url', 'Источник', 'link'),
        ], $rows);
    }

    if ($module === 'hsguru_archetypes') {
        $rows = is_array($payload['data'] ?? null) ? $payload['data'] : [];
        foreach ($rows as &$row) {
            $decks = is_array($row['decks'] ?? null) ? $row['decks'] : [];
            $row['class_name'] = $decks[0]['class'] ?? '';
            $row['has_decks_label'] = !empty($row['has_decks']) ? 'Есть' : 'Нет';
            $row['top_deck_win_rate'] = $decks[0]['win_rate'] ?? null;
        }
        unset($row);
        $rows = analytics_with_top_fields($rows, 'popularity_pct', 'winrate', 'games');
        $withDecks = count(array_filter($rows, static fn(array $row): bool => !empty($row['has_decks'])));
        return analytics_result_shell($module, $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Архетипов', 'games', null, [
            analytics_kpi('with_decks', 'Со сборками', $withDecks, 'number'),
        ]), [
            analytics_column('archetype', 'Архетип'),
            analytics_column('class_name', 'Класс'),
            analytics_column('winrate', 'Винрейт', 'percent'),
            analytics_column('popularity_pct', 'Доля меты', 'percent'),
            analytics_column('games', 'Игры', 'number'),
            analytics_column('deck_count', 'Сборки', 'number'),
            analytics_column('has_decks_label', 'Колоды', 'status'),
            analytics_column('top_deck_win_rate', 'Лучшая сборка', 'percent'),
            analytics_column('archetype_url', 'HSGuru', 'link'),
        ], $rows);
    }

    if ($module === 'decks') {
        $rows = is_array($payload['data'] ?? null) ? $payload['data'] : [];
        $total = analytics_number(analytics_meta($payload)['count'] ?? null);
        return analytics_result_shell($module, $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Колод', null, $total === null ? null : (int)$total), [
            analytics_column('archetype', 'Колода'),
            analytics_column('class_label', 'Класс'),
            analytics_column('format_label', 'Формат'),
            analytics_column('score', 'Победы–поражения'),
            analytics_column('win_rate', 'Винрейт', 'percent'),
            analytics_column('source_label', 'Источник'),
            analytics_column('added_at', 'Добавлена', 'date'),
            analytics_column('url', 'Ссылка', 'link'),
            analytics_column('deck_code', 'Код', 'deck_code'),
        ], analytics_deck_rows($rows));
    }

    if ($module === 'bg_heroes') {
        $rows = is_array($payload['data'] ?? null) ? $payload['data'] : [];
        foreach ($rows as &$row) {
            $row['best_composition_name'] = $row['best_composition']['name'] ?? '';
            $row['image_url'] = analytics_bg_hero_image_url((string)($row['id'] ?? $row['card_id'] ?? ''));
            $row['image_kind'] = 'hero_portrait';
        }
        unset($row);
        $rows = analytics_bg_hero_top_rows($rows);
        $total = analytics_number(analytics_meta($payload)['count'] ?? null);
        return analytics_result_shell($module, $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Героев', 'games', $total === null ? null : (int)$total), [
            analytics_column('image_url', 'Арт', 'image'),
            analytics_column('hero', 'Герой'),
            analytics_column('tier', 'Тир', 'status'),
            analytics_column('pick_rate_value', 'Выбор', 'percent'),
            analytics_column('avg_placement', 'Среднее место', 'number'),
            analytics_column('best_composition_name', 'Лучший состав'),
            analytics_column('dbfId', 'Код DBF', 'code'),
        ], $rows);
    }

    if ($module === 'bg_minions') {
        $rows = is_array($payload['data'] ?? null) ? $payload['data'] : [];
        return analytics_result_shell($module, $definition, $fetch, [
            ['label' => 'Существ', 'value' => count($rows)],
            ['label' => 'Всего', 'value' => analytics_meta($payload)['count'] ?? count($rows)],
        ], [
            analytics_column('name_ru', 'Карта'),
            analytics_column('name', 'Название EN'),
            analytics_column('tavern_tier', 'Таверна', 'number'),
            analytics_column('popularity', 'Популярность', 'percent'),
            analytics_column('combat_winrate', 'Винрейт боя', 'percent'),
            analytics_column('impact', 'Влияние', 'number'),
            analytics_column('avg_placement_with', 'Среднее место', 'number'),
            analytics_column('games_with_minion', 'Игры', 'number'),
            analytics_column('card_id', 'ID карты', 'code'),
            analytics_column('dbf_id', 'Код DBF', 'code'),
        ], $rows);
    }

    if ($module === 'arena') {
        $rows = is_array($payload['data'] ?? null) ? $payload['data'] : [];
        foreach ($rows as &$row) {
            if (is_array($row)) {
                $row['class_slug'] = analytics_class_slug($row);
            }
        }
        unset($row);
        return analytics_result_shell($module, $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Классов'), [
            analytics_column('class_ru', 'Класс'),
            analytics_column('win_rate', 'Винрейт', 'percent'),
            analytics_column('pick_rate', 'Выбор', 'percent'),
            analytics_column('pct_7_plus', '7+ побед', 'percent'),
            analytics_column('num_drafts', 'Драфты', 'number'),
            analytics_column('url', 'Источник', 'link'),
        ], $rows);
    }

    if ($module === 'patches') {
        $rows = is_array($payload['patches'] ?? null) ? $payload['patches'] : [];
        $fetch['payload']['meta'] = [
            'count' => $payload['total'] ?? count($rows),
            'fetched_at' => $rows[0]['fetched_at'] ?? null,
            'source_id' => 'hs_manacost_patches',
            'stale' => false,
        ];
        return analytics_result_shell($module, $definition, $fetch, [
            ['label' => 'Показано', 'value' => count($rows)],
            ['label' => 'Всего', 'value' => $payload['total'] ?? count($rows)],
            ['label' => 'Сопоставлено', 'value' => $payload['matched_total'] ?? 0],
        ], [
            analytics_column('version', 'Версия', 'code'),
            analytics_column('title', 'Публикация'),
            analytics_column('published_at', 'Опубликовано', 'date'),
            analytics_column('match_state', 'Сопоставление', 'status'),
            analytics_column('source_url', 'Статья', 'link'),
            analytics_column('wiki_url', 'Wiki', 'link'),
        ], $rows);
    }

    throw new RuntimeException('Неизвестный формат модуля статистики.');
}

function analytics_fetch_absolute_json(string $url, int $ttl): array
{
    $parts = parse_url($url);
    if (($parts['scheme'] ?? '') !== 'https' || ($parts['host'] ?? '') !== 'static.zerotoheroes.com') {
        throw new InvalidArgumentException('Внешний источник статистики не разрешён.');
    }
    $cacheFile = analytics_cache_directory() . DIRECTORY_SEPARATOR . 'remote-' . hash('sha256', $url) . '.json';
    $cachedBody = is_file($cacheFile) ? file_get_contents($cacheFile) : false;
    $cacheAge = is_file($cacheFile) ? max(0, time() - (int)filemtime($cacheFile)) : null;
    if (is_string($cachedBody) && $cacheAge !== null && $cacheAge <= $ttl) {
        return ['payload' => analytics_decode_json($cachedBody), 'cached' => true, 'stale_cache' => false, 'cache_age' => $cacheAge];
    }

    $handle = curl_init($url);
    if ($handle === false) {
        throw new RuntimeException('Не удалось инициализировать запрос к источнику.');
    }
    curl_setopt_array($handle, [
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_CONNECTTIMEOUT => 3,
        CURLOPT_TIMEOUT => 12,
        CURLOPT_ENCODING => '',
        CURLOPT_HTTPHEADER => ['Accept: application/json'],
        CURLOPT_USERAGENT => 'api.kolodahearthstone.com-analytics/1.0',
    ]);
    $body = curl_exec($handle);
    $status = (int)curl_getinfo($handle, CURLINFO_RESPONSE_CODE);
    $error = curl_error($handle);
    curl_close($handle);
    if (!is_string($body) || $status < 200 || $status >= 300) {
        if (is_string($cachedBody)) {
            return ['payload' => analytics_decode_json($cachedBody), 'cached' => true, 'stale_cache' => true, 'cache_age' => $cacheAge];
        }
        $reason = $status > 0 ? 'HTTP ' . $status : ($error !== '' ? $error : 'нет ответа');
        throw new RuntimeException('Источник статистики недоступен: ' . $reason . '.');
    }
    $payload = analytics_decode_json($body);
    $temporary = $cacheFile . '.' . bin2hex(random_bytes(4)) . '.tmp';
    if (file_put_contents($temporary, $body, LOCK_EX) !== false) {
        chmod($temporary, 0600);
        rename($temporary, $cacheFile);
    }
    return ['payload' => $payload, 'cached' => false, 'stale_cache' => false, 'cache_age' => 0];
}

function analytics_fetch_local_dataset(string $sourceId): array
{
    if (!preg_match('/^hsreplay_cards_(?:wild_)?(?:platinum|diamond|diamond_4_1|legend)_(?:1d|3d|7d|14d|patch)$/', $sourceId)) {
        throw new InvalidArgumentException('Неизвестный срез статистики карт.');
    }
    $directory = '/srv/hs-data-api/data/datasets';
    $path = realpath($directory . DIRECTORY_SEPARATOR . $sourceId . '.json');
    $root = realpath($directory);
    if ($path === false || $root === false || strpos($path, $root . DIRECTORY_SEPARATOR) !== 0 || !is_readable($path)) {
        throw new RuntimeException('Срез статистики карт пока не опубликован.');
    }
    $body = file_get_contents($path);
    if (!is_string($body)) {
        throw new RuntimeException('Не удалось прочитать срез статистики карт.');
    }
    return [
        'payload' => analytics_decode_json($body),
        'cached' => false,
        'stale_cache' => false,
        'cache_age' => max(0, time() - (int)filemtime($path)),
    ];
}

/** Rows that match the search text, before any limit or offset: the count of what was found. */
function analytics_search_rows(array $rows, string $query): array
{
    if ($query !== '') {
        $needle = mb_strtolower($query, 'UTF-8');
        $rows = array_values(array_filter($rows, static function (array $row) use ($needle): bool {
            $haystack = mb_strtolower(implode(' ', array_filter([
                $row['name'] ?? '',
                $row['name_ru'] ?? '',
                $row['hero'] ?? '',
                $row['archetype'] ?? '',
                $row['id'] ?? '',
                $row['card_id'] ?? '',
                $row['cardClass'] ?? '',
                $row['class_name'] ?? '',
            ], static fn($value): bool => is_scalar($value))), 'UTF-8');
            return mb_strpos($haystack, $needle, 0, 'UTF-8') !== false;
        }));
    }
    return $rows;
}

function analytics_filter_rows(array $rows, string $query, int $limit, int $offset = 0): array
{
    return array_slice(analytics_search_rows($rows, $query), max(0, $offset), max(1, $limit));
}

/**
 * «Контекст» of a card trend: the class in Russian (DRUID gives «Друид», NEUTRAL «Нейтральная»; an
 * unknown value stays as it is) and the archetype of the source.
 */
function analytics_card_trend_context(array $trend): string
{
    $class = trim((string)($trend['class'] ?? ''));
    $slug = preg_replace('/[^a-z]/', '', strtolower($class)) ?? '';
    if ($slug === 'neutral') {
        $class = 'Нейтральная';
    } elseif (isset(ANALYTICS_CLASS_NAMES_RU[$slug])) {
        $class = ANALYTICS_CLASS_NAMES_RU[$slug];
    }

    return implode(' · ', array_filter([$class, trim((string)($trend['archetype'] ?? ''))]));
}

const ANALYTICS_MEDIA_ORIGIN = 'https://api.kolodahearthstone.com';
/** Names of HeartPulse public/class_icon/ui/<slug>-64.webp: a class_slug is always one of these or ''. */
const ANALYTICS_CLASS_SLUGS = ['deathknight', 'demonhunter', 'druid', 'hunter', 'mage', 'paladin', 'priest', 'rogue', 'shaman', 'warlock', 'warrior'];

/**
 * Icon slug of a class row: the first of the given fields that names one of the 11 classes
 * (case, spaces and dashes ignored: "Demon Hunter" and DEMONHUNTER both give demonhunter).
 * Neutral, unknown or missing values give '' so the client draws no class icon.
 */
function analytics_class_slug(array $row, array $fields = ['slug', 'class', 'class_name', 'cardClass']): string
{
    foreach ($fields as $field) {
        $value = $row[$field] ?? null;
        if (!is_string($value)) {
            continue;
        }
        $slug = preg_replace('/[^a-z]/', '', strtolower($value)) ?? '';
        if (in_array($slug, ANALYTICS_CLASS_SLUGS, true)) {
            return $slug;
        }
    }

    return '';
}

/**
 * Image of a Battlegrounds minion from the same files the catalog serves: framed art first, then
 * the raw card. No file gives '' (the panel draws a placeholder). The URL is absolute, because
 * the panel may be served from another host.
 *
 * On production uploads/framed|cards/<id>.png are symlinks into uploads/.s3-storage, an rclone
 * FUSE mount of S3. is_file()/filesize() follow the link and read S3 (7 s cold for 275 ids, and
 * the module result is not cached), so the entry itself is checked with lstat (is_link): the
 * directory is local, and an offloaded file is trusted without touching its target. Only a
 * regular local file is checked for being non-empty.
 * Without an uploads directory (a developer machine) nothing can be checked, so the framed URL
 * is returned as is.
 */
function analytics_bg_card_image_url(string $cardId): string
{
    if ($cardId === '' || !preg_match('/^[A-Za-z0-9_.-]+$/', $cardId) || strpos($cardId, '..') !== false) {
        return '';
    }
    $configured = getenv('ANALYTICS_UPLOADS_DIR');
    $directory = is_string($configured) && $configured !== '' ? $configured : dirname(__DIR__) . '/uploads';
    if (!is_dir($directory)) {
        return ANALYTICS_MEDIA_ORIGIN . '/uploads/framed/' . rawurlencode($cardId) . '.png';
    }
    foreach (['framed', 'cards'] as $kind) {
        $path = $directory . '/' . $kind . '/' . $cardId . '.png';
        if (is_link($path) || (is_file($path) && (int)@filesize($path) > 0)) {
            return ANALYTICS_MEDIA_ORIGIN . '/uploads/' . $kind . '/' . rawurlencode($cardId) . '.png';
        }
    }

    return '';
}

/** Hero portrait (square, 256 px) for a Battlegrounds hero card id. */
function analytics_bg_hero_image_url(string $cardId): string
{
    return $cardId !== '' && preg_match('/^[A-Za-z0-9_.-]+$/', $cardId)
        ? 'https://art.hearthstonejson.com/v1/256x/' . rawurlencode($cardId) . '.jpg'
        : '';
}

function analytics_constructed_cards(array $definition, array $query): array
{
    $format = (string)($query['format'] ?? 'standard');
    $rank = (string)($query['card_rank'] ?? 'legend');
    $period = (string)($query['card_period'] ?? '7d');
    $sourceId = 'hsreplay_cards_' . ($format === 'wild' ? 'wild_' : '') . $rank . '_' . $period;
    $fetch = analytics_fetch_local_dataset($sourceId);
    $structured = is_array($fetch['payload']['data']['structured'] ?? null) ? $fetch['payload']['data']['structured'] : [];
    $rows = is_array($structured['cards'] ?? null) ? $structured['cards'] : [];
    foreach ($rows as &$row) {
        $cardId = (string)($row['id'] ?? $row['card_id'] ?? '');
        $row['card_id'] = $cardId;
        $row['image_url'] = $cardId !== '' ? 'https://art.hearthstonejson.com/v1/render/latest/ruRU/256x/' . rawurlencode($cardId) . '.png' : '';
    }
    unset($row);
    $total = count($rows);
    $rows = analytics_filter_rows($rows, (string)($query['q'] ?? ''), (int)($query['limit'] ?? 200));
    $fetch['payload']['meta'] = [
        'count' => $total,
        'fetched_at' => $fetch['payload']['fetched_at'] ?? null,
        'source_id' => $sourceId,
        'stale' => false,
    ];
    return analytics_result_shell('constructed_cards', $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Карт', null, $total), [
        analytics_column('image_url', 'Арт', 'image'),
        analytics_column('name', 'Карта'),
        analytics_column('cardClass', 'Класс'),
        analytics_column('cost', 'Мана', 'number'),
        analytics_column('deck_winrate', 'Винрейт колод', 'percent'),
        analytics_column('deck_popularity', 'Популярность', 'percent'),
        analytics_column('opening_hand_winrate', 'Стартовая рука', 'percent'),
        analytics_column('keep_percentage', 'Оставляют', 'percent'),
        analytics_column('winrate_when_drawn', 'При доборе', 'percent'),
        analytics_column('times_played', 'Игры', 'number'),
        analytics_column('card_id', 'ID карты', 'code'),
    ], $rows);
}

function analytics_arena_cards(array $definition, array $query): array
{
    $sourceKey = (string)($query['arena_source'] ?? 'firestone');
    $sources = [
        'hsreplay' => 'hsreplay_arena_cards_advanced',
        'firestone' => 'firestone_arena_cards_normal',
        'underground' => 'firestone_arena_cards_underground',
    ];
    $sourceId = $sources[$sourceKey] ?? $sources['firestone'];
    $fetch = analytics_fetch_json('/datasets/' . $sourceId, [], (int)$definition['ttl']);
    $structured = is_array($fetch['payload']['data']['structured'] ?? null) ? $fetch['payload']['data']['structured'] : [];
    $rows = is_array($structured['cards'] ?? null) ? $structured['cards'] : [];
    foreach ($rows as &$row) {
        $cardId = (string)($row['card_id'] ?? $row['id'] ?? '');
        $row['card_id'] = $cardId;
        // The source's own image_url (.../v1/256x/<id>.png) is a 404: the render URL is used, as in
        // constructed_cards; the source value only stands in for a row without card_id.
        $sourceUrl = is_string($row['image_url'] ?? null) && preg_match('~^https://[^\s]+$~', $row['image_url']) ? $row['image_url'] : '';
        $row['image_url'] = $cardId !== ''
            ? 'https://art.hearthstonejson.com/v1/render/latest/ruRU/256x/' . rawurlencode($cardId) . '.png'
            : $sourceUrl;
        $row['class_slug'] = analytics_class_slug($row, ['cardClass']);
    }
    unset($row);
    $total = count($rows);
    $rows = analytics_filter_rows($rows, (string)($query['q'] ?? ''), (int)($query['limit'] ?? 200));
    $fetch['payload']['meta'] = [
        'count' => $total,
        'fetched_at' => $fetch['payload']['fetched_at'] ?? $structured['last_update_date'] ?? null,
        'source_id' => $sourceId,
        'stale' => false,
    ];
    return analytics_result_shell('arena_cards', $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Карт', null, $total), [
        analytics_column('image_url', 'Арт', 'image'),
        analytics_column('name', 'Карта'),
        analytics_column('cardClass', 'Класс'),
        analytics_column('tier', 'Тир', 'status'),
        analytics_column('win_rate', 'Винрейт', 'percent'),
        analytics_column('pick_rate', 'Выбор', 'percent'),
        analytics_column('drawn_winrate', 'При доборе', 'percent'),
        analytics_column('mulligan_winrate', 'После муллигана', 'percent'),
        analytics_column('times_played', 'Игры', 'number'),
        analytics_column('card_id', 'ID карты', 'code'),
    ], $rows);
}

function analytics_bg_minions(array $definition, array $query): array
{
    $sourceId = 'hsreplay_battlegrounds_minions';
    $fetch = analytics_fetch_json('/datasets/' . $sourceId, [], (int)$definition['ttl']);
    $structured = is_array($fetch['payload']['data']['structured'] ?? null) ? $fetch['payload']['data']['structured'] : [];
    $source = is_array($structured['source'] ?? null) ? $structured['source'] : [];
    $rows = is_array($structured['minions'] ?? null) ? $structured['minions'] : [];
    foreach ($rows as &$row) {
        $cardId = (string)($row['id'] ?? $row['card_id'] ?? '');
        $row['card_id'] = $cardId;
        $row['dbf_id'] = $row['dbfId'] ?? $row['dbf_id'] ?? null;
        $row['name_ru'] = $row['name_ru'] ?? $row['name'] ?? $cardId;
        $row['image_url'] = analytics_bg_card_image_url($cardId);
        $row['image_kind'] = 'card';
        $row['source_url'] = $source['url'] ?? null;
    }
    unset($row);

    if (!empty($query['tavern_tier'])) {
        $tier = (int)$query['tavern_tier'];
        $rows = array_values(array_filter($rows, static fn(array $row): bool => (int)($row['tavern_tier'] ?? 0) === $tier));
    }
    // The count is what the search found, before the page limit: it must agree with the table.
    $rows = analytics_search_rows($rows, (string)($query['q'] ?? ''));
    $total = count($rows);
    $rows = array_slice($rows, max(0, (int)($query['offset'] ?? 0)), max(1, (int)($query['limit'] ?? $total)));
    $fetch['payload']['meta'] = [
        'count' => $total,
        'fetched_at' => $fetch['payload']['fetched_at'] ?? null,
        'source_id' => $sourceId,
        'stale' => false,
    ];

    return analytics_result_shell('bg_minions', $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Существ', null, $total), [
        analytics_column('image_url', 'Карта', 'image'),
        analytics_column('name', 'Существо'),
        analytics_column('tavern_tier', 'Таверна', 'number'),
        analytics_column('popularity', 'Популярность', 'percent'),
        analytics_column('combat_winrate', 'Винрейт боя', 'percent'),
        analytics_column('impact', 'Влияние', 'number'),
        analytics_column('avg_placement_with', 'Среднее место', 'number'),
        analytics_column('games_with_minion', 'Игры', 'number'),
        analytics_column('card_id', 'ID карты', 'code'),
    ], $rows);
}

/**
 * Battlegrounds heroes have no win rate: share_pct is the pick rate, winrate_pct stays null,
 * avg_placement_value and first_place_pct carry the result. Most picked first.
 */
function analytics_bg_hero_top_rows(array $rows): array
{
    foreach ($rows as &$row) {
        $row['avg_placement_value'] = analytics_number($row['avg_placement'] ?? null);
        $row['first_place_pct'] = analytics_number($row['first_place'] ?? null);
    }
    unset($row);

    return analytics_with_top_fields($rows, 'pick_rate_value', null, array_key_exists('games', $rows[0] ?? []) ? 'games' : null);
}

/**
 * Periods the HSGuru meta accepts. The values are the raw strings of the API; a hint says which
 * of them is the current patch (and the current window), because the raw value alone does not.
 */
function analytics_meta_period_options(array $remoteMeta): array
{
    $values = [];
    foreach (is_array($remoteMeta['available_periods'] ?? null) ? $remoteMeta['available_periods'] : [] as $period) {
        if (is_string($period) && $period !== '' && !in_array($period, $values, true)) {
            $values[] = $period;
        }
    }
    $patch = is_string($remoteMeta['current_patch_period'] ?? null) && $remoteMeta['current_patch_period'] !== ''
        ? $remoteMeta['current_patch_period']
        : null;
    $current = is_string($remoteMeta['current_period'] ?? null) && $remoteMeta['current_period'] !== ''
        ? $remoteMeta['current_period']
        : null;
    if ($values === []) {
        $values = ANALYTICS_ROLLING_PERIODS;
    }
    foreach ([$patch, $current] as $required) {
        if ($required !== null && !in_array($required, $values, true)) {
            $values[] = $required;
        }
    }

    return [
        'values' => $values,
        'hints' => ['default' => 'past_day', 'current' => $current, 'current_patch' => $patch],
    ];
}

function analytics_bg_heroes_ratings(array $definition, array $query): array
{
    $mode = (string)($query['mode'] ?? 'solo');
    if ($mode === 'duos') {
        // The API answers 422 to an empty optional parameter (q=), so empty ones are not sent.
        $params = array_filter([
            'mode' => 'duos',
            'q' => $query['q'] ?? '',
            'limit' => $query['limit'] ?? 200,
            'offset' => $query['offset'] ?? 0,
        ], static fn($value): bool => $value !== '' && $value !== null);
        $fetch = analytics_fetch_json('/v1/battlegrounds/heroes', $params, (int)$definition['ttl']);
        return analytics_normalize('bg_heroes', $definition, $fetch);
    }

    $rating = (string)($query['rating'] ?? '50');
    $url = 'https://static.zerotoheroes.com/api/bgs/hero-stats/mmr-' . $rating . '/past-three/overview-from-hourly.gz.json';
    $fetch = analytics_fetch_absolute_json($url, (int)$definition['ttl']);
    $namesFetch = analytics_fetch_json('/v1/battlegrounds/heroes', ['mode' => 'solo', 'limit' => 500, 'offset' => 0], (int)$definition['ttl']);
    $names = [];
    foreach (($namesFetch['payload']['data'] ?? []) as $hero) {
        if (is_array($hero) && !empty($hero['id'])) {
            $names[(string)$hero['id']] = $hero;
        }
    }
    $rows = [];
    foreach (($fetch['payload']['heroStats'] ?? []) as $hero) {
        if (!is_array($hero) || empty($hero['heroCardId'])) {
            continue;
        }
        $cardId = (string)$hero['heroCardId'];
        $known = $names[$cardId] ?? [];
        $offered = is_numeric($hero['totalOffered'] ?? null) ? (float)$hero['totalOffered'] : 0.0;
        $picked = is_numeric($hero['totalPicked'] ?? null) ? (float)$hero['totalPicked'] : 0.0;
        $placements = is_array($hero['placementDistribution'] ?? null) ? $hero['placementDistribution'] : [];
        $firstPlace = null;
        foreach ($placements as $placement) {
            if ((int)($placement['rank'] ?? 0) === 1) {
                $firstPlace = $placement['percentage'] ?? null;
                break;
            }
        }
        $rows[] = [
            'image_url' => analytics_bg_hero_image_url($cardId),
            'image_kind' => 'hero_portrait',
            'hero' => $known['hero'] ?? $cardId,
            'tier' => $known['tier'] ?? '',
            'pick_rate_value' => $offered > 0 ? round(100 * $picked / $offered, 2) : null,
            'avg_placement' => $hero['averagePosition'] ?? null,
            'first_place' => $firstPlace,
            'games' => $hero['dataPoints'] ?? null,
            'card_id' => $cardId,
            'dbfId' => $known['dbfId'] ?? null,
        ];
    }
    $rows = analytics_bg_hero_top_rows($rows);
    $rows = analytics_search_rows($rows, (string)($query['q'] ?? ''));
    $total = count($rows);
    $rows = array_slice($rows, max(0, (int)($query['offset'] ?? 0)), max(1, (int)($query['limit'] ?? 200)));
    $fetch['payload']['meta'] = [
        'count' => $total,
        'fetched_at' => $fetch['payload']['lastUpdateDate'] ?? null,
        'source_id' => 'firestone_bg_heroes_mmr_' . $rating,
        'stale' => false,
    ];
    return analytics_result_shell('bg_heroes', $definition, $fetch, analytics_statistics_summary($fetch, $rows, 'Героев', 'games', $total), [
        analytics_column('image_url', 'Арт', 'image'),
        analytics_column('hero', 'Герой'),
        analytics_column('tier', 'Тир', 'status'),
        analytics_column('avg_placement', 'Среднее место', 'number'),
        analytics_column('first_place', '1-е место', 'percent'),
        analytics_column('pick_rate_value', 'Выбор', 'percent'),
        analytics_column('games', 'Игры', 'number'),
        analytics_column('card_id', 'ID карты', 'code'),
    ], $rows);
}

function analytics_card_statistics(array $definition, array $query): array
{
    $name = (string)$query['card_name'];
    $requests = [
        'trends' => ['/api/db/cards/trends', ['card_name' => $name, 'limit' => 100]],
        'minions' => ['/datasets/hsreplay_battlegrounds_minions', []],
        'heroes' => ['/v1/battlegrounds/heroes', ['q' => $name, 'limit' => 20]],
    ];
    $responses = [];
    $warnings = [];
    foreach ($requests as $key => [$path, $params]) {
        try {
            $responses[$key] = analytics_fetch_json($path, $params, (int)$definition['ttl']);
        } catch (Throwable $exception) {
            $warnings[] = $exception->getMessage();
        }
    }
    if (!$responses) {
        throw new RuntimeException('Не удалось получить статистику карты.');
    }

    $rows = [];
    foreach (($responses['trends']['payload']['trends'] ?? []) as $trend) {
        $rows[] = [
            'dataset' => 'Динамика карты',
            'source' => $trend['source_id'] ?? '',
            'context' => analytics_card_trend_context($trend),
            'recorded_at' => $trend['recorded_at'] ?? '',
            'popularity' => $trend['popularity'] ?? null,
            'winrate' => $trend['winrate'] ?? $trend['win_rate'] ?? null,
            'avg_placement' => null,
            'impact' => null,
            'games' => $trend['games'] ?? null,
            'card_id' => $trend['card_id'] ?? '',
            'dbf_id' => $trend['dbf_id'] ?? '',
        ];
    }
    $minionRows = $responses['minions']['payload']['data']['structured']['minions'] ?? [];
    $minionNeedle = mb_strtolower($name, 'UTF-8');
    $minionRows = array_slice(array_values(array_filter(is_array($minionRows) ? $minionRows : [], static function (array $minion) use ($minionNeedle): bool {
        $haystack = mb_strtolower(implode(' ', [
            (string)($minion['name'] ?? ''),
            (string)($minion['id'] ?? ''),
            (string)($minion['dbfId'] ?? ''),
        ]), 'UTF-8');
        return mb_strpos($haystack, $minionNeedle, 0, 'UTF-8') !== false;
    })), 0, 20);
    foreach ($minionRows as $minion) {
        $rows[] = [
            'dataset' => 'BG существо',
            'source' => $responses['minions']['payload']['source_id'] ?? 'hsreplay_battlegrounds_minions',
            'context' => 'Таверна ' . ($minion['tavern_tier'] ?? '—'),
            'recorded_at' => $responses['minions']['payload']['fetched_at'] ?? '',
            'popularity' => $minion['popularity'] ?? null,
            'winrate' => $minion['combat_winrate'] ?? null,
            'avg_placement' => $minion['avg_placement_with'] ?? null,
            'impact' => $minion['impact'] ?? null,
            'games' => $minion['games_with_minion'] ?? null,
            'card_id' => $minion['id'] ?? '',
            'dbf_id' => $minion['dbfId'] ?? '',
        ];
    }
    foreach (($responses['heroes']['payload']['data'] ?? []) as $hero) {
        $rows[] = [
            'dataset' => 'BG герой',
            'source' => analytics_meta($responses['heroes']['payload'])['source_id'] ?? 'hsreplay',
            'context' => implode(' · ', array_filter([$hero['tier'] ?? '', $hero['best_composition']['name'] ?? ''])),
            'recorded_at' => analytics_meta($responses['heroes']['payload'])['fetched_at'] ?? '',
            'popularity' => $hero['pick_rate_value'] ?? null,
            'winrate' => null,
            'avg_placement' => $hero['avg_placement'] ?? null,
            'impact' => null,
            'games' => null,
            'card_id' => $hero['id'] ?? '',
            'dbf_id' => $hero['dbfId'] ?? '',
        ];
    }

    $sources = [];
    foreach ($rows as $row) {
        if ($row['source'] !== '') {
            $sources[$row['source']] = true;
        }
    }
    $siteNames = analytics_source_site_names();
    foreach ($rows as &$row) {
        $row['source'] = $row['source'] === '' ? '' : analytics_source_site_name((string)$row['source'], $siteNames);
    }
    unset($row);
    $asOf = null;
    foreach ($rows as $row) {
        $recorded = analytics_iso_datetime($row['recorded_at'] ?? null);
        if ($recorded !== null && ($asOf === null || $recorded > $asOf)) {
            $asOf = $recorded;
        }
    }
    $cached = $responses && count(array_filter($responses, static fn(array $response): bool => !empty($response['cached']))) === count($responses);
    $staleCache = count(array_filter($responses, static fn(array $response): bool => !empty($response['stale_cache']))) > 0;

    return [
        'ok' => true,
        'module' => 'card',
        'title' => $definition['title'] . ': ' . $name,
        'description' => $definition['description'],
        'summary' => array_values(array_filter([
            $asOf !== null ? analytics_kpi('data_as_of', 'Данные на', $asOf, 'date') : null,
            analytics_kpi('rows', 'Записей', count($rows), 'number'),
            analytics_kpi('sources', 'Источников', count($sources), 'number'),
        ])),
        'columns' => [
            analytics_column('dataset', 'Набор'),
            analytics_column('source', 'Источник'),
            analytics_column('context', 'Контекст'),
            analytics_column('recorded_at', 'Срез', 'date'),
            analytics_column('popularity', 'Популярность / выбор', 'percent'),
            analytics_column('winrate', 'Винрейт', 'percent'),
            analytics_column('avg_placement', 'Среднее место', 'number'),
            analytics_column('impact', 'Влияние', 'number'),
            analytics_column('games', 'Игры', 'number'),
            analytics_column('card_id', 'ID карты', 'code'),
            analytics_column('dbf_id', 'Код DBF', 'code'),
        ],
        'rows' => $rows,
        'warnings' => array_values(array_unique($warnings)),
        'meta' => [
            'total' => count($rows),
            'updated_at' => gmdate(DATE_ATOM),
            'source_id' => implode(', ', array_keys($sources)),
            'stale' => false,
            'cached' => $cached,
            'stale_cache' => $staleCache,
            'cache_age' => null,
        ],
    ];
}

const ANALYTICS_PROVIDER_LABELS = [
    'decodo' => 'Decodo',
    'scrape_do' => 'Scrape.do',
    'firecrawl' => 'Firecrawl',
    'scrapfly' => 'Scrapfly',
];

/** Provider usage cannot be read; `reason` is a stable code the panel turns into Russian (no secrets in it). */
final class AnalyticsProviderUsageUnavailable extends RuntimeException
{
    public string $reason;

    public function __construct(string $reason, string $message)
    {
        parent::__construct($message);
        $this->reason = $reason;
    }
}

/**
 * The provider ledger is admin-only: it is fetched with the panel's scoped
 * service token from one fixed path and is never cached on disk.
 */
function analytics_provider_usage_fetch(array $query): array
{
    require_once __DIR__ . '/parser_control.php';
    $config = panel_parser_control_config();
    if ($config === null) {
        throw new AnalyticsProviderUsageUnavailable('not_configured', 'Служебный токен панели не настроен.');
    }
    $remote = ['days' => (int)($query['days'] ?? 30)];
    if (($query['provider'] ?? 'all') !== 'all') {
        $remote['provider'] = (string)$query['provider'];
    }
    if (($query['source_id'] ?? '') !== '') {
        $remote['source_id'] = (string)$query['source_id'];
    }
    $baseUrl = rtrim((string)(getenv('HS_DATA_API_INTERNAL_URL') ?: PANEL_PARSER_CONTROL_BASE_URL), '/');
    $handle = curl_init($baseUrl . '/ops/provider-usage?' . http_build_query($remote, '', '&', PHP_QUERY_RFC3986));
    if ($handle === false) {
        throw new AnalyticsProviderUsageUnavailable('no_response', 'Не удалось инициализировать запрос к API.');
    }
    curl_setopt_array($handle, [
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_CONNECTTIMEOUT => 2,
        CURLOPT_TIMEOUT => 10,
        CURLOPT_NOSIGNAL => true,
        CURLOPT_PROTOCOLS => CURLPROTO_HTTP | CURLPROTO_HTTPS,
        CURLOPT_HTTPHEADER => [
            'Accept: application/json',
            'Authorization: Bearer ' . $config['token'],
        ],
        CURLOPT_USERAGENT => 'api.kolodahearthstone.com-analytics/1.0',
    ]);
    $body = curl_exec($handle);
    $status = (int)curl_getinfo($handle, CURLINFO_RESPONSE_CODE);
    curl_close($handle);
    if (!is_string($body) || strlen($body) > PANEL_PARSER_CONTROL_MAX_RESPONSE_BYTES) {
        throw new AnalyticsProviderUsageUnavailable('no_response', 'Сервис учёта провайдеров не ответил.');
    }
    if ($status === 401 || $status === 403) {
        throw new AnalyticsProviderUsageUnavailable('forbidden', 'Служебный токен панели не имеет доступа к учёту провайдеров.');
    }
    if ($status < 200 || $status >= 300) {
        throw new AnalyticsProviderUsageUnavailable('http_error', 'Сервис учёта провайдеров недоступен: HTTP ' . $status . '.');
    }

    return analytics_decode_json($body);
}

function analytics_provider_number($value): ?float
{
    return is_int($value) || is_float($value) ? (float)$value : null;
}

/**
 * Figures of one line of the usage ledger with nothing invented: a field the API did not send is null
 * (unknown), a real zero stays 0. `analytics_provider_stats` below keeps the zero defaults the source list relies on.
 */
function analytics_provider_figures($raw): array
{
    $raw = is_array($raw) ? $raw : [];
    $count = static fn($value): ?int => is_int($value) && $value >= 0 ? $value : null;
    return [
        'total' => $count($raw['total'] ?? null),
        'success' => $count($raw['success'] ?? null),
        'failed' => $count($raw['failed'] ?? null),
        'success_rate' => analytics_provider_number($raw['success_rate'] ?? null),
        'avg_ms' => analytics_provider_number($raw['avg_ms'] ?? null),
        'p95_ms' => analytics_provider_number($raw['p95_ms'] ?? null),
        'bytes' => $count($raw['bytes'] ?? null),
        'cost_units' => analytics_provider_number($raw['cost_units'] ?? null),
        'cost_usd' => analytics_provider_number($raw['cost_usd'] ?? null),
        'usd_per_1k_success' => analytics_provider_number($raw['usd_per_1k_success'] ?? null),
    ];
}

function analytics_provider_stats($raw): array
{
    $raw = is_array($raw) ? $raw : [];
    $count = static fn($value): int => is_int($value) && $value >= 0 ? $value : 0;
    return [
        'total' => $count($raw['total'] ?? null),
        'success' => $count($raw['success'] ?? null),
        'failed' => $count($raw['failed'] ?? null),
        'success_rate' => analytics_provider_number($raw['success_rate'] ?? null),
        'avg_ms' => analytics_provider_number($raw['avg_ms'] ?? null),
        'p95_ms' => analytics_provider_number($raw['p95_ms'] ?? null),
        'bytes' => $count($raw['bytes'] ?? null),
        'cost_units' => analytics_provider_number($raw['cost_units'] ?? null),
        'cost_usd' => analytics_provider_number($raw['cost_usd'] ?? null) ?? 0.0,
        'usd_per_1k_success' => analytics_provider_number($raw['usd_per_1k_success'] ?? null),
    ];
}

function analytics_provider_key($value): ?string
{
    return is_string($value) && isset(ANALYTICS_PROVIDER_LABELS[$value]) ? $value : null;
}

function analytics_normalize_provider_usage(array $payload): array
{
    $providers = [];
    foreach (is_array($payload['providers'] ?? null) ? $payload['providers'] : [] as $item) {
        $key = analytics_provider_key($item['provider'] ?? null);
        if ($key !== null) {
            $providers[] = ['provider' => $key, 'label' => ANALYTICS_PROVIDER_LABELS[$key], 'cost_unit' => (string)($item['cost_unit'] ?? '')] + analytics_provider_figures($item);
        }
    }
    $daily = [];
    foreach (is_array($payload['daily'] ?? null) ? $payload['daily'] : [] as $item) {
        $key = analytics_provider_key($item['provider'] ?? null);
        $day = $item['day'] ?? null;
        if ($key !== null && is_string($day) && preg_match('/^\d{4}-\d{2}-\d{2}$/D', $day) === 1) {
            $daily[] = ['day' => $day, 'provider' => $key] + analytics_provider_figures($item);
        }
    }
    $reasons = [];
    foreach (is_array($payload['failure_reasons'] ?? null) ? $payload['failure_reasons'] : [] as $item) {
        $key = analytics_provider_key($item['provider'] ?? null);
        if ($key !== null && is_string($item['reason'] ?? null) && is_int($item['count'] ?? null)) {
            $reasons[] = ['provider' => $key, 'reason' => mb_substr($item['reason'], 0, 64, 'UTF-8'), 'count' => $item['count']];
        }
    }
    $sources = [];
    foreach (is_array($payload['sources'] ?? null) ? $payload['sources'] : [] as $item) {
        $sourceId = $item['source_id'] ?? null;
        $sources[] = ['source_id' => is_string($sourceId) ? mb_substr($sourceId, 0, 160, 'UTF-8') : null] + analytics_provider_figures($item);
    }
    $pricing = [];
    foreach (is_array($payload['pricing'] ?? null) ? $payload['pricing'] : [] as $key => $item) {
        if (analytics_provider_key($key) !== null && is_array($item)) {
            $pricing[$key] = [
                'unit' => (string)($item['unit'] ?? ''),
                'usd_per_unit' => analytics_provider_number($item['usd_per_unit'] ?? null),
                'basis' => ($item['basis'] ?? '') === 'configured' ? 'configured' : 'default',
            ];
        }
    }
    $date = static fn($value): ?string => is_string($value) && preg_match('/^\d{4}-\d{2}-\d{2}/', $value) === 1 ? $value : null;

    return [
        'days' => is_int($payload['days'] ?? null) ? $payload['days'] : null,
        'from' => $date($payload['from'] ?? null),
        'to' => $date($payload['to'] ?? null),
        'generated_at' => $date($payload['generated_at'] ?? null),
        'first_recorded_at' => $date($payload['first_recorded_at'] ?? null),
        'retention_days' => is_int($payload['retention_days'] ?? null) ? $payload['retention_days'] : null,
        'totals' => analytics_provider_figures($payload['totals'] ?? null),
        'providers' => $providers,
        'daily' => $daily,
        'failure_reasons' => $reasons,
        'sources' => $sources,
        'pricing' => $pricing,
    ];
}

function analytics_format_bytes(?int $bytes): string
{
    if ($bytes === null) {
        return '—';
    }
    $units = ['Б', 'КБ', 'МБ', 'ГБ'];
    $value = (float)$bytes;
    $unit = 0;
    while ($value >= 1024 && $unit < count($units) - 1) {
        $value /= 1024;
        $unit++;
    }
    return ($unit === 0 ? (string)$bytes : number_format($value, 1, ',', ' ')) . ' ' . $units[$unit];
}

function analytics_format_usd(?float $value): string
{
    return $value === null ? '—' : '$' . number_format($value, $value > 0 && $value < 0.1 ? 4 : 2, '.', ' ');
}

function analytics_provider_usage(array $definition, array $query): array
{
    $error = null;
    $errorCode = null;
    try {
        $usage = analytics_normalize_provider_usage(analytics_provider_usage_fetch($query));
    } catch (Throwable $exception) {
        $error = $exception->getMessage();
        $errorCode = $exception instanceof AnalyticsProviderUsageUnavailable ? $exception->reason : 'unknown';
        $usage = analytics_normalize_provider_usage([]);
    }
    $totals = $usage['totals'];
    $number = static fn(?int $value) => $value ?? '—';
    $rows = [];
    foreach (array_reverse($usage['daily']) as $item) {
        $rows[] = [
            'day' => $item['day'],
            'provider' => ANALYTICS_PROVIDER_LABELS[$item['provider']],
            'total' => $item['total'],
            'success' => $item['success'],
            'failed' => $item['failed'],
            'success_rate' => $item['success_rate'],
            'avg_ms' => $item['avg_ms'],
            'p95_ms' => $item['p95_ms'],
            'traffic' => analytics_format_bytes($item['bytes']),
            'cost_units' => $item['cost_units'],
            'cost_usd' => analytics_format_usd($item['cost_usd']),
        ];
    }

    return [
        'ok' => true,
        'module' => 'providers',
        'title' => $definition['title'],
        'description' => $definition['description'],
        'summary' => [
            ['label' => 'Всего запросов', 'value' => $number($totals['total'])],
            ['label' => 'Успешных', 'value' => $number($totals['success']), 'tone' => 'good'],
            ['label' => 'Неудачных', 'value' => $number($totals['failed']), 'tone' => ($totals['failed'] ?? 0) > 0 ? 'bad' : 'neutral'],
            ['label' => 'Успешность', 'value' => $totals['success_rate'] === null ? '—' : number_format($totals['success_rate'], 1, ',', ' ') . ' %'],
            ['label' => 'Среднее время ответа', 'value' => $totals['avg_ms'] === null ? '—' : number_format($totals['avg_ms'] / 1000, 2, ',', ' ') . ' с'],
            ['label' => 'Трафик', 'value' => analytics_format_bytes($totals['bytes'])],
            ['label' => 'Расход', 'value' => analytics_format_usd($totals['cost_usd'])],
            ['label' => '1000 успешных', 'value' => analytics_format_usd($totals['usd_per_1k_success'])],
        ],
        'columns' => [
            analytics_column('day', 'День (UTC)'),
            analytics_column('provider', 'Провайдер'),
            analytics_column('total', 'Всего', 'number'),
            analytics_column('success', 'Успешных', 'number'),
            analytics_column('failed', 'Неудачных', 'number'),
            analytics_column('success_rate', 'Успешность', 'percent'),
            analytics_column('avg_ms', 'Среднее, мс', 'number'),
            analytics_column('p95_ms', 'p95, мс', 'number'),
            analytics_column('traffic', 'Трафик'),
            analytics_column('cost_units', 'Расход, ед.', 'number'),
            analytics_column('cost_usd', 'Расход, $'),
        ],
        'rows' => $rows,
        'provider_usage' => $usage + ['available' => $error === null, 'error' => $error, 'error_code' => $errorCode],
        'meta' => [
            'total' => count($rows),
            'updated_at' => $usage['generated_at'] ?? gmdate(DATE_ATOM),
            'source_id' => 'provider_usage',
            // No usage is «нет данных», not a fallback copy of older data.
            'stale' => false,
            'cached' => false,
            'stale_cache' => false,
            'cache_age' => null,
        ],
    ];
}

/** options: {param: [raw values]} for every enum parameter; dynamic lists (meta.period) come from the response. */
function analytics_attach_options(array $definition, array $response): array
{
    $options = is_array($response['options'] ?? null) ? $response['options'] : [];
    foreach ($definition['params'] as $name => $rule) {
        if (($rule['type'] ?? '') === 'enum' && !isset($options[$name])) {
            $options[$name] = array_values($rule['values'] ?? []);
        }
    }
    if ($options !== []) {
        $response['options'] = $options;
    }

    return $response;
}

/** Archetype name (lower case) => class as the HSGuru catalog gives it; null when the catalog is unavailable. */
function analytics_hsguru_class_catalog(string $format, int $ttl): ?array
{
    try {
        $fetch = analytics_fetch_json('/v1/hsguru/archetypes', ['format' => $format, 'limit' => 500], $ttl);
    } catch (Throwable $ignored) {
        return null;
    }
    $classes = [];
    foreach (is_array($fetch['payload']['data'] ?? null) ? $fetch['payload']['data'] : [] as $archetype) {
        if (!is_array($archetype)) {
            continue;
        }
        $name = mb_strtolower(trim((string)($archetype['archetype'] ?? '')), 'UTF-8');
        foreach (is_array($archetype['decks'] ?? null) ? $archetype['decks'] : [] as $deck) {
            $class = is_array($deck) && is_string($deck['class'] ?? null) ? trim($deck['class']) : '';
            if ($name !== '' && $class !== '') {
                $classes[$name] = $class;
                break;
            }
        }
    }

    return $classes;
}

function analytics_meta_module(array $definition, array $query): array
{
    $ttl = (int)$definition['ttl'];
    $path = (string)$definition['path'];
    $default = (string)$definition['params']['period']['default'];
    $warnings = [];
    $fetch = null;
    $period = (string)($query['period'] ?? $default);
    if ($period !== $default) {
        // An unknown period would be a 422 from the API: fall back to the default one instead.
        try {
            $fetch = analytics_fetch_json($path, array_merge($query, ['period' => $default]), $ttl);
            $known = analytics_meta($fetch['payload'])['available_periods'] ?? null;
            if (is_array($known) && $known !== [] && !in_array($period, $known, true)) {
                $warnings[] = 'Период «' . $period . '» недоступен, показан ' . $default . '.';
                $query['period'] = $default;
            } else {
                $fetch = null;
            }
        } catch (Throwable $ignored) {
            $fetch = null;
        }
    }
    $fetch ??= analytics_fetch_json($path, $query, $ttl);
    $fetch['warnings'] = $warnings;
    $fetch['class_catalog'] = analytics_hsguru_class_catalog((string)($query['format'] ?? 'standard'), $ttl);

    return analytics_normalize('meta', $definition, $fetch);
}

function analytics_module_response(string $module, array $input): array
{
    $registry = analytics_module_registry();
    if (!isset($registry[$module])) {
        throw new InvalidArgumentException('Неизвестный раздел статистики.');
    }
    $definition = $registry[$module];
    return analytics_attach_options($definition, analytics_module_payload($module, $definition, analytics_safe_query($definition, $input)));
}

function analytics_module_payload(string $module, array $definition, array $query): array
{
    if (!empty($definition['composite'])) {
        if ($module === 'constructed_cards') {
            return analytics_constructed_cards($definition, $query);
        }
        if ($module === 'arena_cards') {
            return analytics_arena_cards($definition, $query);
        }
        if ($module === 'bg_heroes') {
            return analytics_bg_heroes_ratings($definition, $query);
        }
        if ($module === 'bg_minions') {
            return analytics_bg_minions($definition, $query);
        }
        if ($module === 'providers') {
            return analytics_provider_usage($definition, $query);
        }
        if ($module === 'sources') {
            require_once __DIR__ . '/source_inventory.php';
            return analytics_source_inventory($definition, $query);
        }
        return analytics_card_statistics($definition, $query);
    }
    if ($module === 'meta') {
        return analytics_meta_module($definition, $query);
    }

    $fetch = analytics_fetch_json((string)$definition['path'], $query, (int)$definition['ttl']);
    $response = analytics_normalize($module, $definition, $fetch);
    if ($module === 'decks') {
        $total = (int)(analytics_meta($fetch['payload'])['count'] ?? count($response['rows'] ?? []));
        $response['columns'] = analytics_deck_visible_columns($response['columns'], $query, $total, (int)$definition['ttl']);
    }
    return $module === 'overview'
        ? analytics_attach_parsing_reliability($response)
        : $response;
}
