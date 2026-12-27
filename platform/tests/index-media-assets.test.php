<?php
declare(strict_types=1);

// The scheduler holds the shared sync lock while this indexer runs, so a walk
// that enters the S3 mount or follows offloaded links blocks every other job.
require __DIR__ . '/../scripts/index-media-assets.php';

function check(bool $condition, string $message): void
{
    if (!$condition) {
        fwrite(STDERR, "FAIL: {$message}" . PHP_EOL);
        exit(1);
    }
}

$base = sys_get_temp_dir() . '/media-index-test-' . bin2hex(random_bytes(4));
mkdir($base . '/uploads/.s3-storage/golden', 0700, true);
mkdir($base . '/uploads/golden', 0700, true);
mkdir($base . '/outside', 0700, true);
$root = realpath($base . '/uploads');
$mount = $root . '/' . OFFLOAD_MOUNT;

file_put_contents($root . '/golden/local.png', str_repeat('x', 7));
touch($root . '/golden/local.png', 1_700_000_000);
// Remote copies exist only behind the mount.
file_put_contents($mount . '/golden/known.png', str_repeat('k', 11));
file_put_contents($mount . '/golden/new.png', str_repeat('n', 13));
symlink($mount . '/golden/known.png', $root . '/golden/known.png');
symlink($mount . '/golden/new.png', $root . '/golden/new.png');
symlink($mount . '/golden/gone.png', $root . '/golden/gone.png');
file_put_contents($base . '/outside/foreign.png', 'f');
symlink($base . '/outside/foreign.png', $root . '/golden/foreign.png');
symlink($base . '/outside', $root . '/linked-dir');

$remoteCalls = [];
$remoteStat = static function (string $path) use (&$remoteCalls): ?array {
    $remoteCalls[] = $path;
    $stat = @stat($path);
    return $stat === false ? null : [(int)$stat['size'], (int)$stat['mtime']];
};

$stats = ['remote_stats' => 0, 'unresolved' => 0];
$rows = [];
foreach (collectMediaRows($root, ['golden/known.png' => true], $remoteStat, $stats) as [$path, $size, $mtime]) {
    $rows[$path] = [$size, $mtime];
}
ksort($rows);

check(array_keys($rows) === ['golden/known.png', 'golden/local.png', 'golden/new.png'], 'unexpected rows: ' . json_encode(array_keys($rows)));
check($rows['golden/local.png'] === [7, 1_700_000_000], 'local files must keep their own size and mtime');
check($rows['golden/known.png'] === [null, null], 'indexed offloaded files must reuse indexed metadata without a remote stat');
check($rows['golden/new.png'][0] === 13, 'unindexed offloaded files are stat()ed once through the mount');
check($remoteCalls === [$mount . '/golden/new.png', $mount . '/golden/gone.png'] || $remoteCalls === [$mount . '/golden/gone.png', $mount . '/golden/new.png'], 'only unknown offloaded links may reach the mount: ' . json_encode($remoteCalls));
check($stats === ['remote_stats' => 2, 'unresolved' => 1], 'a missing remote object is counted, not indexed: ' . json_encode($stats));
foreach (array_keys($rows) as $path) {
    check(!str_starts_with($path, OFFLOAD_MOUNT), 'the S3 mount must never be walked');
}

// gone.png is indexed here, so the two unknown links both exist behind the
// mount: whichever one the directory order yields first is stat()ed, the other
// waits, and the counts do not depend on readdir order.
$limited = ['remote_stats' => 0, 'unresolved' => 0];
$remoteCalls = [];
iterator_to_array(collectMediaRows($root, ['golden/gone.png' => true], $remoteStat, $limited, 1), false);
check(count($remoteCalls) === 1, 'remote stats must respect the per-run limit');
check($limited === ['remote_stats' => 1, 'unresolved' => 1], 'links beyond the limit wait for a later run: ' . json_encode($limited));

// An escaped backslash protects the following letter from a second decoding.
foreach (["a\\new", "a\\tab", "a\\red", "x\\\\", "tab\tline\nfeed\r", "literal\\N", " leading space", "form\fback\x08"] as $path) {
    $escaped = copyEscape($path);
    $reported = mediaUsageSummary($escaped . "\t1\t3\n", "now");
    check($reported['groups'][0]['asset_group'] === $path, 'COPY text must round trip literal slashes');
    check(copyUnescape($escaped) === $path, 'known paths and summary groups must use the same decoder');
}
check(copyUnescape('a\fword\bb\vc') === "a\fword\x08b\vc", 'COPY control escapes');

// Usage summary: group sums equal the sum of the group rows, offloaded links
// never reach the mount for this step (it reads the index lines only).
$remoteCalls = [];
$summary = mediaUsageSummary("golden\t3\t31\nart\t2\t100\nweird\\tname\t1\t4\n\n", '2026-12-09T10:00:00Z');
check($summary['total_bytes'] === 135, 'total is the sum of group bytes: ' . json_encode($summary));
check(array_column($summary['groups'], 'asset_group') === ['art', 'golden', "weird\tname"], 'groups sort by bytes desc and unescape: ' . json_encode($summary['groups']));
check(array_sum(array_column($summary['groups'], 'bytes')) === $summary['total_bytes'], 'group rows add up to the total');
check($summary['groups'][1] === ['asset_group' => 'golden', 'files' => 3, 'bytes' => 31], 'group row shape');
check($remoteCalls === [], 'summary never stats the S3 mount');
check(mediaUsageSummary('', 'x')['groups'] === [], 'empty index gives an empty summary');

$usagePath = $base . '/media-usage.json';
file_put_contents($usagePath, 'old');
writeMediaUsage($usagePath, $summary);
$written = json_decode((string)file_get_contents($usagePath), true);
check($written === $summary, 'summary file round-trips');
check((fileperms($usagePath) & 0777) === 0644, 'summary is world-readable for php-fpm');
check(glob($base . '/media-usage.json.*') === [], 'no temp file is left behind');
$failed = false;
try {
    writeMediaUsage($base . '/missing-dir/media-usage.json', $summary);
} catch (Throwable) {
    $failed = true;
}
check($failed, 'a write failure is reported to the caller, which only logs it');

exec('rm -rf ' . escapeshellarg($base));
echo 'OK: media index skips the S3 mount' . PHP_EOL;
