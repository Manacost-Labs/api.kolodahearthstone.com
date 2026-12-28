<?php
declare(strict_types=1);
// Unit tests are offline. Never execute the verifier's main production routine.
require __DIR__ . '/../scripts/verify-data.php';

function versionRow(int $id, string $value = 'a'): string
{
    return $id . ':' . str_repeat($value, 64);
}

function expectLag(?int $expected, array $live, array $shadow, ?int $start, string $reason): void
{
    $actual = catalogVersionLag($live, $shadow, $start);
    if ($expected !== $actual) {
        throw new RuntimeException('Unexpected version parity for ' . $reason);
    }
}

$base = [versionRow(1), versionRow(3), versionRow(59091)];
$next = [...$base, versionRow(59092), versionRow(59093), versionRow(59094), versionRow(59095)];
expectLag(4, $next, $base, 59091, 'four rows appended after staging began');
expectLag(0, $next, $next, 59091, 'caught up');
expectLag(0, $next, $next, null, 'strict verification');
expectLag(null, $next, $base, null, 'manual check cannot infer a moving source');
expectLag(null, $next, $base, 59092, 'missing a pre-existing version');
expectLag(null, $next, [$base[0], $base[2]], 59091, 'older hole');
expectLag(null, $next, [versionRow(2), $base[1], $base[2]], 59091, 'foreign id at equal count');
expectLag(null, $next, [...$base, $next[4]], 59091, 'hole above watermark');
expectLag(null, $next, [...$base, versionRow(59092, 'b')], 59091, 'changed content');
expectLag(null, $base, $next, 59091, 'extra target rows');
expectLag(null, $base, $base, 59095, 'source lost the original tail');
expectLag(null, $base, $base, 2, 'missing boundary');
expectLag(null, $base, [], 59091, 'empty shadow');
expectLag(null, $base, [], 0, 'unverified empty shadow');
expectLag(0, [], [], 0, 'both empty');
expectLag(null, [...$base, $base[2]], $base, 59091, 'duplicate');
expectLag(null, [$base[1], $base[0]], [$base[1], $base[0]], 3, 'out of order');
expectLag(null, ['1:bad'], ['1:bad'], 1, 'malformed row');
expectLag(null, ['9223372036854775808:' . str_repeat('a', 64)], [], 0, 'overflow');
if (versionWatermark(['v', '--sync-contract', '--catalog-through=59091']) !== 59091
    || versionWatermark(['v']) !== null || versionWatermark(['v', '--sync-contract']) !== null) {
    throw new RuntimeException('Invalid scheduling context');
}
foreach ([
    ['v', '--catalog-through=1'],
    ['v', '--sync-contract', '--catalog-through=-1'],
    ['v', '--sync-contract', '--catalog-through=4x'],
    ['v', '--sync-contract', '--catalog-through=9223372036854775808'],
    ['v', '--sync-contract', '--catalog-through=1', '--catalog-through=2'],
] as $args) {
    try {
        versionWatermark($args);
        throw new RuntimeException('Invalid watermark was accepted');
    } catch (InvalidArgumentException $expected) {
        continue;
    }
}
echo "OK: catalogue version parity, mid-sync growth, strict checks and invalid inputs\n";

// The render jobs queue is mutable. Rows can leave it during the analytics scan.
$priorJobs = range(500, 4291);
$currentJobs = array_merge(array_slice($priorJobs, 0, 100), array_slice($priorJobs, 168));
$jobCases = [
    [[], [], 0],
    [[1, 3, 5], ['1', '3', '5'], 0],
    [['1', '3', 5], [1, 3], 1],
    [$currentJobs, $priorJobs, null],
    [$priorJobs, $currentJobs, null],
    [$currentJobs, $currentJobs, 0],
    [array_merge($currentJobs, range(4300, 4367)), $priorJobs, null],
    [[11], [10], null],
    [[11, 12], [12], null],
    [[11, 12], [], null],
    [[], [10], null],
    [[11, 11], [11], null],
    [[11, 12], [11, 11], null],
    [[11, 10], [11], null],
    [[0], [0], null],
    [[1.0], [1], null],
    [[true], [1], null],
    [[1], [true], null],
    [['01'], ['01'], null],
    [['12a'], ['12a'], null],
    [['9223372036854775808'], ['9223372036854775808'], null],
    [[PHP_INT_MAX], [(string)PHP_INT_MAX], 0],
];
foreach ($jobCases as $case => [$live, $staged, $expected]) {
    if (catalogJobsLag($live, $staged) !== $expected) {
        throw new RuntimeException("Unexpected queue comparison {$case}");
    }
}
foreach ([
    [['match'], 0, true],
    [['changed', 'match'], 1, true],
    [['changed', 'changed'], 1, false],
    [['changed', ''], 1, false],
    [[''], 0, false],
    [['invalid'], 0, false],
    [['match extra'], 0, false],
] as [$replies, $expectedReloads, $success]) {
    $count = 0;
    $ok = false;
    try {
        ensureStagedCatalogJobs(
            static function () use (&$replies): string { return array_shift($replies); },
            static function () use (&$count): void { ++$count; },
        );
        $ok = true;
    } catch (RuntimeException) {
    }
    if ($ok !== $success || $count !== $expectedReloads || $replies) {
        throw new RuntimeException('Unexpected catalogue refresh sequence');
    }
}
$sentinel = new RuntimeException('Source failed');
foreach (['inspect', 'load'] as $point) {
    try {
        ensureStagedCatalogJobs(
            static fn(): string => $point === 'inspect' ? throw $sentinel : 'changed',
            static fn(): never => throw $sentinel,
        );
        throw new RuntimeException('Queue failure was ignored');
    } catch (RuntimeException $exception) {
        if ($exception !== $sentinel) {
            throw $exception;
        }
    }
}
echo "OK: jobs cleanup during synchronization, append-only suffixes and bounded restaging\n";
