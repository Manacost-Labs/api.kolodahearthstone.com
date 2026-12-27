<?php
declare(strict_types=1);

const STREAMER_ID = 'hsreplay_streamer_decks';
const STREAMER_MAX_BYTES = 8 * 1024 * 1024;

/** The publisher emits UTC ISO 8601, with microseconds unless zero. */
function streamerObserved(mixed $value): ?DateTimeImmutable
{
    if (!is_string($value) ||
        preg_match('/\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00\z/', $value) !== 1) {
        return null;
    }
    $format = str_contains($value, '.') ? 'Y-m-d\TH:i:s.uP' : 'Y-m-d\TH:i:sP';
    $observed = DateTimeImmutable::createFromFormat('!' . $format, $value);
    return $observed && $observed->format($format) === $value ? $observed : null;
}

/** Recovery is restricted to the publisher's full Phoenix results. */
function isFullStreamerPublication(array $doc): bool
{
    $data = $doc['data']['structured'] ?? null;
    if (($doc['source_id'] ?? null) !== STREAMER_ID || ($doc['state'] ?? null) !== 'ok' ||
        ($doc['backend'] ?? null) !== 'phoenix' || ($doc['http_status'] ?? null) !== 200 ||
        array_key_exists('dataset_version', $doc) || ($data['type'] ?? null) !== STREAMER_ID ||
        ($data['fetched_at'] ?? null) !== ($doc['fetched_at'] ?? null) ||
        ($data['provisional'] ?? false) !== false ||
        !is_array($data['formats'] ?? null) || count($data['formats']) !== 3 ||
        !is_array($data['rows'] ?? null) || !array_is_list($data['rows'])) {
        return false;
    }
    $counts = ['standard' => 0, 'wild' => 0, 'brawl' => 0];
    foreach ($data['rows'] as $row) {
        $key = $row['format'] ?? null;
        if (!is_string($key) || !isset($counts[$key])) {
            return false;
        }
        ++$counts[$key];
    }
    foreach (['standard' => 'FT_STANDARD', 'wild' => 'FT_WILD', 'brawl' => 'TAVERN_BRAWL'] as $key => $type) {
        $info = $data['formats'][$key] ?? null;
        if (($info['state'] ?? null) !== 'ok' || ($info['format_type'] ?? null) !== $type ||
            ($info['fetched_at'] ?? null) !== $doc['fetched_at'] || ($info['kept_previous'] ?? false) !== false ||
            ($info['rows'] ?? null) !== $counts[$key] || !empty($info['stop_reason'])) {
            return false;
        }
    }
    return $counts['standard'] > 0;
}

/** Return only versions strictly older than the current file read by this transaction.
 * Missing, concurrently pruned or damaged history must not fail the live import.
 */
function streamerHistory(string $root, array $live): Generator
{
    $end = streamerObserved($live['fetched_at'] ?? null);
    $parent = $root . '/.phoenix';
    $folder = $parent . '/streamer-history';
    if (!$end || !isFullStreamerPublication($live) || is_link($parent) || is_link($folder) ||
        !is_dir($folder)) {
        return;
    }
    $start = $end->modify('-2 hours');
    $seen = [];
    $paths = glob($folder . '/*.json') ?: [];
    rsort($paths, SORT_STRING);
    foreach (array_slice($paths, 0, 8) as $path) {
        if (!preg_match('/\A([0-9]{8}T[0-9]{12}Z)\.([0-9a-f]{64})\.json\z/', basename($path), $matches)
            || is_link($path) || !is_file($path) || $matches[1] >= $end->format('Ymd\THisu\Z')) {
            continue;
        }
        $json = @file_get_contents($path, false, null, 0, STREAMER_MAX_BYTES + 1);
        if (!is_string($json) || strlen($json) > STREAMER_MAX_BYTES ||
            hash('sha256', $json) !== $matches[2] || str_contains($json, '\\u0000')) {
            continue;
        }
        $doc = json_decode($json, true, 64);
        if (!is_array($doc) || !($at = streamerObserved($doc['fetched_at'] ?? null)) ||
            $at < $start || $at >= $end || $at->format('Ymd\THisu\Z') !== $matches[1] ||
            isset($seen[$matches[1]]) || !isFullStreamerPublication($doc)) {
            continue;
        }
        $seen[$matches[1]] = true;
        yield [STREAMER_ID, $matches[2], $doc['fetched_at'], 'ok', $json, 't'];
    }
}
