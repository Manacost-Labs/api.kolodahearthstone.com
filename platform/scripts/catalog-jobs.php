<?php
declare(strict_types=1);

/**
 * A job can leave the queue while staging the 45 analytics tables. Only
 * newly appended IDs may lag. A count alone misses delete/insert pairs.
 * Keys stay local to the verifier. No queue payloads are read or logged.
 *
 * @param list<int|string> $live
 * @param list<int|string> $shadow
 */
function catalogJobsLag(array $live, array $shadow): ?int
{
    $lag = count($live) - count($shadow);
    if ($lag < 0 || ($lag > 0 && !$shadow) || !array_is_list($live) || !array_is_list($shadow)) {
        return null;
    }
    $previous = 0;
    foreach ($live as $position => $id) {
        if ((!is_int($id) && !is_string($id)) || (string)(int)$id !== (string)$id || (int)$id <= $previous) {
            return null;
        }
        $previous = (int)$id;
        if ($position < count($shadow)) {
            $other = $shadow[$position];
            if ((!is_int($other) && !is_string($other)) || (string)$other !== (string)$id) {
                return null;
            }
        }
    }
    return $lag;
}

/** Refresh only the catalogue stage, once, under the existing scheduler lock. */
function ensureStagedCatalogJobs(callable $inspect, callable $reload): void
{
    $state = $inspect();
    if ($state === 'changed') {
        $reload();
        $state = $inspect();
    }
    if ($state !== 'match') {
        throw new RuntimeException('Catalogue queue keys diverged before shadow merge');
    }
}
