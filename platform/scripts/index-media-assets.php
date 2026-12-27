#!/usr/bin/env php
<?php
declare(strict_types=1);

require_once __DIR__ . '/sync-context.php';

const PLATFORM_DIR = __DIR__ . '/..';
const MEDIA_ROOT = '/srv/api-kolodahearthstone/panel-data/uploads';
// api-uploads-offload replaces verified files with links into this rclone
// mount. Every lookup inside it is an S3 request, so the walk never enters it.
const OFFLOAD_MOUNT = '.s3-storage';
// Offloaded files already in the index keep their recorded size and mtime.
// Only links the index has never seen are stat()ed through the mount.
const REMOTE_STAT_LIMIT = 2000;
// Read by the panel (php-fpm) for the "Источники данных" totals.
const MEDIA_USAGE_PATH = '/srv/api-kolodahearthstone/panel-data/var/media-usage.json';

function copyEscape(string $value): string
{
    return str_replace(
        ["\\", "\t", "\n", "\r"],
        ["\\\\", "\\t", "\\n", "\\r"],
        $value,
    );
}

function copyUnescape(string $value): string
{
    // Match each escape once. Sequential replacement corrupts literal "\n".
    return strtr($value, [
        '\\\\' => '\\', '\t' => "\t", '\n' => "\n", '\r' => "\r",
        '\b' => "\x08", '\f' => "\f", '\v' => "\v",
    ]);
}

function mediaType(string $path): string
{
    return match (strtolower(pathinfo($path, PATHINFO_EXTENSION))) {
        'avif' => 'image/avif',
        'gif' => 'image/gif',
        'jpeg', 'jpg' => 'image/jpeg',
        'png' => 'image/png',
        'svg' => 'image/svg+xml',
        'webp' => 'image/webp',
        default => 'application/octet-stream',
    };
}

/**
 * Yield [relative_path, size|null, mtime|null] without touching the S3 mount
 * for files the index already knows. A null size means "keep the indexed
 * values"; the SQL merge resolves it from platform.media_assets.
 *
 * @param array<string, true> $known relative paths already indexed
 * @param callable(string): (array{0:int,1:int}|null) $remoteStat
 * @param array{remote_stats:int, unresolved:int} $stats
 */
function collectMediaRows(string $root, array $known, callable $remoteStat, array &$stats, int $remoteLimit = REMOTE_STAT_LIMIT): Generator
{
    $mount = $root . '/' . OFFLOAD_MOUNT;
    $directory = new RecursiveDirectoryIterator(
        $root,
        FilesystemIterator::SKIP_DOTS | FilesystemIterator::CURRENT_AS_FILEINFO,
    );
    // Without FOLLOW_SYMLINKS linked directories are leaves; the mount is a
    // real directory and must be pruned explicitly.
    $filter = new RecursiveCallbackFilterIterator(
        $directory,
        static fn(SplFileInfo $file): bool => $file->getPathname() !== $mount,
    );
    $iterator = new RecursiveIteratorIterator($filter, RecursiveIteratorIterator::LEAVES_ONLY);
    foreach ($iterator as $file) {
        $pathname = $file->getPathname();
        $relativePath = str_replace(DIRECTORY_SEPARATOR, '/', substr($pathname, strlen($root) + 1));
        // isLink() uses lstat(); check it before anything that follows links.
        if ($file->isLink()) {
            if (readlink($pathname) !== $mount . '/' . $relativePath) {
                continue;
            }
            if (isset($known[$relativePath])) {
                yield [$relativePath, null, null];
                continue;
            }
            if ($stats['remote_stats'] >= $remoteLimit) {
                $stats['unresolved']++;
                continue;
            }
            $stats['remote_stats']++;
            $remote = $remoteStat($mount . '/' . $relativePath);
            if ($remote === null) {
                $stats['unresolved']++;
                continue;
            }
            yield [$relativePath, $remote[0], $remote[1]];
            continue;
        }
        if (!$file->isFile()) {
            continue;
        }
        yield [$relativePath, $file->getSize(), $file->getMTime()];
    }
}

function psqlCommand(): array
{
    $composeDir = PLATFORM_DIR . '/postgres';
    return [
        '/usr/bin/sudo', '-n', 'docker', 'compose',
        '--project-directory', $composeDir,
        '-f', $composeDir . '/docker-compose.yml',
        'exec', '-e', 'PGAPPNAME=' . syncApplicationName(), '-T', 'postgres', 'sh', '-eu', '-c',
        'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d hs_data',
    ];
}

/** @return array<string, true> */
function indexedPaths(): array
{
    $process = proc_open(
        psqlCommand(),
        [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes,
        null,
        null,
        ['bypass_shell' => true],
    );
    if (!is_resource($process)) {
        throw new RuntimeException('Unable to read the media index.');
    }
    fwrite($pipes[0], "COPY (SELECT relative_path FROM platform.media_assets) TO STDOUT;\n");
    fclose($pipes[0]);
    $known = [];
    while (($line = fgets($pipes[1])) !== false) {
        $path = rtrim($line, "\n");
        if (str_contains($path, '\\')) {
            $path = copyUnescape($path);
        }
        $known[$path] = true;
    }
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    if (proc_close($process) !== 0) {
        throw new RuntimeException('Unable to read the media index: ' . trim((string)$stderr));
    }
    return $known;
}

/**
 * Run one short statement and return stdout. Used for the usage summary, which
 * must stay a single cheap query while the shared sync lock is held.
 */
function psqlQuery(string $sql): string
{
    $process = proc_open(
        psqlCommand(),
        [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes,
        null,
        null,
        ['bypass_shell' => true],
    );
    if (!is_resource($process)) {
        throw new RuntimeException('Unable to start the media usage query.');
    }
    fwrite($pipes[0], "SET statement_timeout = '5s';\n" . $sql . "\n");
    fclose($pipes[0]);
    $stdout = stream_get_contents($pipes[1]);
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    if (proc_close($process) !== 0) {
        throw new RuntimeException('Media usage query failed: ' . trim((string)$stderr));
    }
    return (string)$stdout;
}

/**
 * Build the summary from "asset_group<TAB>files<TAB>bytes" lines of one
 * GROUP BY over platform.media_assets; totals are sums of the group rows.
 *
 * @return array{measured_at:string,total_bytes:int,groups:list<array{asset_group:string,files:int,bytes:int}>}
 */
function mediaUsageSummary(string $groupLines, string $measuredAt): array
{
    $groups = [];
    $total = 0;
    foreach (explode("\n", rtrim($groupLines, "\n")) as $line) {
        if ($line === '') {
            continue;
        }
        $parts = explode("\t", $line);
        if (count($parts) !== 3) {
            continue;
        }
        $group = copyUnescape($parts[0]);
        $groups[] = ['asset_group' => $group, 'files' => (int)$parts[1], 'bytes' => (int)$parts[2]];
        $total += (int)$parts[2];
    }
    usort($groups, static fn(array $a, array $b): int => [$b['bytes'], $a['asset_group']] <=> [$a['bytes'], $b['asset_group']]);
    return ['measured_at' => $measuredAt, 'total_bytes' => $total, 'groups' => $groups];
}

/** Atomic write (tmp + rename in the same directory), readable by php-fpm. */
function writeMediaUsage(string $path, array $summary): void
{
    $temporary = $path . '.' . bin2hex(random_bytes(4)) . '.tmp';
    $json = json_encode($summary, JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
    if (@file_put_contents($temporary, $json . "\n") === false) {
        throw new RuntimeException('Unable to write the media usage summary.');
    }
    chmod($temporary, 0644);
    if (!rename($temporary, $path)) {
        @unlink($temporary);
        throw new RuntimeException('Unable to publish the media usage summary.');
    }
}

function publishMediaUsage(string $path = MEDIA_USAGE_PATH): void
{
    $lines = psqlQuery('COPY (SELECT asset_group, count(*), COALESCE(sum(size_bytes), 0)::bigint FROM platform.media_assets GROUP BY asset_group) TO STDOUT;');
    writeMediaUsage($path, mediaUsageSummary($lines, gmdate('Y-m-d\TH:i:s\Z')));
}

function main(): int
{
    $root = realpath(MEDIA_ROOT);
    if ($root === false || !is_dir($root)) {
        fwrite(STDERR, 'Media root is unavailable.' . PHP_EOL);
        return 1;
    }
    $known = indexedPaths();

    $process = proc_open(
        psqlCommand(),
        [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes,
        null,
        null,
        ['bypass_shell' => true],
    );
    if (!is_resource($process)) {
        fwrite(STDERR, 'Unable to start PostgreSQL media import.' . PHP_EOL);
        return 1;
    }

    $input = $pipes[0];
    fwrite($input, <<<'SQL'
BEGIN;
CREATE TEMP TABLE media_assets_import (
    relative_path text PRIMARY KEY,
    asset_group text NOT NULL,
    media_type text NOT NULL,
    size_bytes bigint,
    modified_at timestamptz,
    CHECK ((size_bytes IS NULL) = (modified_at IS NULL))
) ON COMMIT DROP;
COPY media_assets_import (relative_path, asset_group, media_type, size_bytes, modified_at)
FROM STDIN;
SQL
    );
    fwrite($input, PHP_EOL);

    $count = 0;
    $offloaded = 0;
    $stats = ['remote_stats' => 0, 'unresolved' => 0];
    $remoteStat = static function (string $path): ?array {
        $stat = @stat($path);
        return $stat === false ? null : [(int)$stat['size'], (int)$stat['mtime']];
    };
    foreach (collectMediaRows($root, $known, $remoteStat, $stats) as [$relativePath, $size, $mtime]) {
        $assetGroup = explode('/', $relativePath, 2)[0];
        fwrite($input, implode("\t", [
            copyEscape($relativePath),
            copyEscape($assetGroup),
            copyEscape(mediaType($relativePath)),
            $size === null ? '\N' : (string)$size,
            $mtime === null ? '\N' : gmdate('Y-m-d\TH:i:s\Z', $mtime),
        ]) . PHP_EOL);
        $count++;
        if ($size === null) {
            $offloaded++;
        }
    }

    fwrite($input, <<<'SQL'
\.
-- The scheduled sync already serializes writers. An ordinary merge lets the
-- daily pg_dump keep reading the preceding version throughout this transaction.
SET LOCAL lock_timeout = '5s';
DO $guard$
BEGIN
    IF EXISTS (SELECT FROM platform.media_assets) AND NOT EXISTS (
        SELECT FROM media_assets_import AS src
         WHERE src.size_bytes IS NOT NULL
            OR EXISTS (SELECT FROM platform.media_assets AS dst WHERE dst.relative_path = src.relative_path)
    ) THEN
        RAISE EXCEPTION 'Refusing to replace a populated media index with an empty scan';
    END IF;
END $guard$;
MERGE INTO platform.media_assets AS dst
USING media_assets_import AS src ON dst.relative_path = src.relative_path
WHEN MATCHED AND (
    dst.asset_group, dst.media_type, dst.size_bytes, dst.modified_at
) IS DISTINCT FROM (
    src.asset_group, src.media_type,
    COALESCE(src.size_bytes, dst.size_bytes), COALESCE(src.modified_at, dst.modified_at)
) THEN UPDATE SET
    asset_group = src.asset_group, media_type = src.media_type,
    size_bytes = COALESCE(src.size_bytes, dst.size_bytes),
    modified_at = COALESCE(src.modified_at, dst.modified_at), indexed_at = now()
WHEN NOT MATCHED BY TARGET AND src.size_bytes IS NOT NULL THEN
    INSERT (relative_path, asset_group, media_type, size_bytes, modified_at)
    VALUES (src.relative_path, src.asset_group, src.media_type, src.size_bytes, src.modified_at)
WHEN NOT MATCHED BY SOURCE THEN DELETE;
COMMIT;
SQL
    );
    fwrite($input, PHP_EOL);
    fclose($input);
    $stdout = stream_get_contents($pipes[1]);
    $stderr = stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    $exitCode = proc_close($process);
    if ($exitCode !== 0) {
        fwrite(STDERR, trim((string)$stderr) . PHP_EOL);
        return $exitCode;
    }
    if (trim((string)$stdout) !== '') {
        fwrite(STDOUT, trim((string)$stdout) . PHP_EOL);
    }

    printf(
        "Indexed media assets: %d files (%d offloaded from index, %d remote stats, %d unresolved)\n",
        $count,
        $offloaded,
        $stats['remote_stats'],
        $stats['unresolved'],
    );
    // A failed summary never fails the sync that already committed the index.
    try {
        publishMediaUsage();
    } catch (Throwable $exception) {
        fwrite(STDERR, 'Media usage summary skipped: ' . $exception->getMessage() . PHP_EOL);
    }
    return 0;
}

if (realpath((string)($_SERVER['SCRIPT_FILENAME'] ?? '')) === __FILE__) {
    exit(main());
}
