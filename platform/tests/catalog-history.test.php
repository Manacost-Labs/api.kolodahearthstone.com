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
