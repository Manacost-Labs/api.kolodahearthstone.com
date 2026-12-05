-- Stage 2 / Section 4: ClickHouse MergeTree projection for public Battlegrounds match facts.
-- Missing played_day uses partition_month = 0 and played_day_sort = '' in physical keys
-- while remaining NULL in the API column `played_day`.

CREATE DATABASE IF NOT EXISTS analytics;

CREATE TABLE IF NOT EXISTS analytics.bg_public_match_facts
(
    snapshot_id UUID,
    review_id String,
    played_day Nullable(String),
    played_day_sort String,
    partition_month UInt32,
    patch Nullable(String),
    build Int64,
    dominant_tribe Nullable(String),
    tribes Array(String),
    has_post_match UInt8,
    has_replay UInt8,
    archive_revision Int64
)
ENGINE = MergeTree
PARTITION BY partition_month
ORDER BY (snapshot_id, played_day_sort, build, review_id)
SETTINGS index_granularity = 8192;
