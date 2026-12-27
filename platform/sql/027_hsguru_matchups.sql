BEGIN;

-- HSGuru public matrices are separate from class matchups and from the
-- lightweight slice index in raw.datasets. Times remain the original UTC text.
-- A later failure changes state and last_attempt_at, never last_success_at.
CREATE TABLE IF NOT EXISTS analytics.hsguru_matchup_slices (
    id bigint PRIMARY KEY,
    slice_key text NOT NULL UNIQUE,
    format text NOT NULL,
    rank text NOT NULL,
    period text NOT NULL,
    coin text NOT NULL,
    active bigint NOT NULL CHECK (active IN (0, 1)),
    planned_at text NOT NULL,
    state text NOT NULL,
    last_attempt_at text,
    last_success_at text,
    last_changed_at text,
    total_games bigint,
    archetypes bigint,
    cells bigint,
    content_hash text,
    payload_json jsonb,
    CONSTRAINT complete_hsguru_matchup_payload CHECK ((
        (payload_json IS NULL AND content_hash IS NULL AND last_success_at IS NULL
          AND total_games IS NULL AND archetypes IS NULL AND cells IS NULL)
        OR
        (payload_json IS NOT NULL AND last_success_at IS NOT NULL
          AND content_hash ~ '^[0-9a-f]{64}$'
          AND total_games >= 0 AND archetypes >= 0 AND cells >= 0
          AND jsonb_typeof(payload_json) = 'object'
          AND payload_json -> 'total_games' = to_jsonb(total_games)
          AND jsonb_array_length(payload_json -> 'archetypes') = archetypes
          AND jsonb_array_length(payload_json -> 'cells') = cells)
    ) IS TRUE)
);

CREATE INDEX IF NOT EXISTS hsguru_matchup_dimensions_idx
    ON analytics.hsguru_matchup_slices(format, rank, period, coin) WHERE active = 1;

-- Counters remain useful for budgets and diagnostics. Do not copy the worker's
-- free-text errors, retry state, URLs or stop messages into the public mirror.
CREATE TABLE IF NOT EXISTS analytics.hsguru_matchup_runs (
    id bigint PRIMARY KEY,
    started_at text NOT NULL,
    finished_at text,
    state text NOT NULL,
    slices_planned bigint NOT NULL,
    slices_due bigint NOT NULL,
    attempted bigint NOT NULL,
    changed bigint NOT NULL,
    unchanged bigint NOT NULL,
    unavailable bigint NOT NULL,
    failed bigint NOT NULL,
    pages_free bigint NOT NULL,
    pages_scrape_do bigint NOT NULL,
    scrape_do_credits bigint NOT NULL
);

INSERT INTO platform.schema_migrations (version) VALUES ('027_hsguru_matchups')
ON CONFLICT (version) DO NOTHING;
COMMIT;
