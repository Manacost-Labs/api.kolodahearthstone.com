# ADR-004: Thin game statistics after 14 days

## Status

Accepted by the owner on 2026-12-24. Amends ADR-003, which kept every
normalized snapshot forever.

## Context

On 2026-12-24 `hs_data` took 138 GB, 92 GB of it in `analytics.game_stat_rows`
(about 92 million rows), and grew by almost 40 GB a month on `/data`, which had
181 GB free and is shared with other services. Sources are collected up to eight times a day, and in the four sources
checked 25-36% of snapshots repeated the previous one exactly. The table holds
no data of its own: `raw.datasets` keeps the original payloads, and
re-normalizing 128 sampled snapshots (every source family, September to
December) reproduced their stored rows without a single difference.

## Decision

- Keep every snapshot of the last 14 full UTC days.
- Before that, keep the last snapshot of each UTC day per slice (source, domain,
  entity type, format, rank, period, mode, rating bracket) and per patch, so a
  patch day still has a final value for both patches. If that snapshot is empty,
  also keep the last one with rows.
- Never remove a snapshot whose payload is missing from `raw.datasets`.
- `analytics.expired_game_stat_snapshots()` is the only definition of this rule.
  Every import ends with `statistics-retention.py thin`.
- Drop four indexes no query can use: three GIN indexes on `game_stat_rows`
  and the one on `raw.datasets.payload`.

## Consequences

- `statisticHistory` returns one point per day for dates older than 14 days.
- Latest values do not change. `compareStatisticPatches` reads the last stored
  value of each patch; it can come from an earlier day when the last snapshot of
  a day lacks an entity that an earlier one had (rare: low-sample entities).
- `raw.datasets` is now the only full history. It must not be thinned before
  its payloads are archived elsewhere.
- A removed snapshot can be rebuilt by running `normalize_statistics_dataset()`
  on its `raw.datasets` payload.
- Deleting rows does not shrink the file. After a change of the rule, run the
  rewrite described in [OPERATIONS.md](../OPERATIONS.md).
