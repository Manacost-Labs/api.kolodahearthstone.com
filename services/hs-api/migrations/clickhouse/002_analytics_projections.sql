-- Stage 3 / Section 7: ClickHouse analytics projections for Meta/Winrates & Leaderboards.
-- Meta & winrates always store numerator (wins) and denominator (games) so combined
-- winrates compute sum(wins) / sum(games) rather than averaging percentages.

CREATE DATABASE IF NOT EXISTS analytics;

CREATE TABLE IF NOT EXISTS analytics.meta_winrate_facts
(
    snapshot_id UUID,
    source_id String,
    mode LowCardinality(String),
    format LowCardinality(String),
    patch String,
    rank_bracket LowCardinality(String),
    period LowCardinality(String),
    entity_key String,
    entity_name String,
    wins UInt64,
    games UInt64,
    observed_at DateTime64(3, 'UTC')
)
ENGINE = MergeTree
PARTITION BY (mode, patch)
ORDER BY (snapshot_id, mode, format, patch, rank_bracket, period, entity_key);

CREATE TABLE IF NOT EXISTS analytics.leaderboard_snapshots
(
    snapshot_id UUID,
    region LowCardinality(String),
    season UInt32,
    mode LowCardinality(String),
    observed_at DateTime64(3, 'UTC'),
    rank UInt32,
    account_id String,
    rating Int32
)
ENGINE = MergeTree
PARTITION BY (region, season)
ORDER BY (snapshot_id, region, season, mode, observed_at, rank, account_id);
