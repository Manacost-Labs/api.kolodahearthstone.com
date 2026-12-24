-- ADR-004: 14 full days of game statistics, then one snapshot per day.
--
-- No BEGIN/COMMIT: DROP INDEX CONCURRENTLY cannot run inside a transaction.
-- Every statement is safe to repeat if the file stops half-way.

-- The single definition of "expired", shared by the routine thinning and the
-- table rewrite (platform/scripts/statistics-retention.py).
--
-- Kept for good: the last snapshot of every UTC day per slice and patch, and
-- any snapshot raw.datasets cannot rebuild. The order inside a day matches
-- hub.game_stat_snapshot_latest, so the snapshot served as latest never expires.
CREATE OR REPLACE FUNCTION analytics.expired_game_stat_snapshots(as_of timestamptz DEFAULT now())
RETURNS TABLE (snapshot_id bigint)
LANGUAGE sql STABLE
AS $$
    SELECT ranked.id
      FROM (
        SELECT id, source_id, dataset_version,
               row_number() OVER (
                   PARTITION BY source_id, domain, entity_type, format_name, rank_range,
                                period, mode, rating_bracket, patch,
                                (fetched_at AT TIME ZONE 'UTC')::date
                   ORDER BY fetched_at DESC, imported_at DESC, id DESC
               ) AS newest_first
          FROM analytics.game_stat_snapshots
         WHERE fetched_at < (date_trunc('day', as_of AT TIME ZONE 'UTC') - interval '14 days')
                            AT TIME ZONE 'UTC'
      ) AS ranked
     WHERE ranked.newest_first > 1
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
