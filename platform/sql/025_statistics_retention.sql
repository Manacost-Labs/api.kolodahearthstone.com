-- ADR-004: 14 full days of game statistics, then one snapshot per day.
--
-- No BEGIN/COMMIT: DROP INDEX CONCURRENTLY cannot run inside a transaction.
-- Every statement is safe to repeat if the file stops half-way.

-- The single definition of "expired", shared by the routine thinning and the
-- table rewrite (platform/scripts/statistics-retention.py).
--
-- Kept for good, per UTC day, slice and patch: the last snapshot and the last one
-- that has rows (usually the same). Also kept: any snapshot raw.datasets cannot
-- rebuild. The order inside a day matches hub.game_stat_snapshot_latest, so the
-- snapshot served as latest never expires, even an empty one.
CREATE OR REPLACE FUNCTION analytics.expired_game_stat_snapshots(as_of timestamptz DEFAULT now())
RETURNS TABLE (snapshot_id bigint)
LANGUAGE sql STABLE
AS $$
    WITH old AS (
        SELECT id, source_id, dataset_version, fetched_at, imported_at,
               min(id) OVER slice_day AS slice_day, count(*) OVER slice_day AS siblings
          FROM analytics.game_stat_snapshots
         WHERE fetched_at < (date_trunc('day', as_of AT TIME ZONE 'UTC') - interval '14 days')
                            AT TIME ZONE 'UTC'
        WINDOW slice_day AS (
            PARTITION BY source_id, domain, entity_type, format_name, rank_range,
                         period, mode, rating_bracket, patch,
                         (fetched_at AT TIME ZONE 'UTC')::date
        )
    ), crowded AS (
        SELECT old.*, EXISTS (SELECT 1 FROM analytics.game_stat_rows AS stored
                               WHERE stored.snapshot_id = old.id) AS has_rows
          FROM old WHERE siblings > 1
    ), ranked AS (
        SELECT id, source_id, dataset_version, has_rows,
               count(*) OVER newer AS newer_snapshots,
               count(*) FILTER (WHERE has_rows) OVER newer AS newer_with_rows
          FROM crowded
        WINDOW newer AS (
            PARTITION BY slice_day ORDER BY fetched_at DESC, imported_at DESC, id DESC
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        )
    )
    SELECT ranked.id
      FROM ranked
     WHERE ranked.newer_snapshots > 0
       AND (ranked.newer_with_rows > 0 OR NOT ranked.has_rows)
       AND EXISTS (
           SELECT 1 FROM raw.datasets AS source
            WHERE source.source_id = ranked.source_id
              AND source.dataset_version = ranked.dataset_version
       )
$$;

-- No query can use these four: nothing filters metrics or payload with a jsonb
-- operator, and the statistics search ORs in entity_key and card_id, which have
-- no trigram index, so PostgreSQL scans the table anyway.
SET lock_timeout = '10min';
DROP INDEX CONCURRENTLY IF EXISTS analytics.game_stat_rows_metrics_idx;
DROP INDEX CONCURRENTLY IF EXISTS analytics.game_stat_rows_name_trgm_idx;
DROP INDEX CONCURRENTLY IF EXISTS analytics.game_stat_rows_name_ru_trgm_idx;
DROP INDEX CONCURRENTLY IF EXISTS raw.raw_datasets_payload_idx;
RESET lock_timeout;
