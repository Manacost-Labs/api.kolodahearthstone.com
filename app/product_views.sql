CREATE OR REPLACE VIEW hub.archetype_latest AS
SELECT DISTINCT ON (snapshot.archetype_id, snapshot.game_type, snapshot.rank_range, snapshot.region)
    snapshot.id AS snapshot_id,
    snapshot.archetype_id,
    coalesce(m.name, archetype.name) AS name,
    CASE WHEN m.snapshot_id IS NULL THEN archetype.player_class ELSE m.player_class END AS player_class,
    snapshot.game_type,
    snapshot.rank_range,
    snapshot.region,
    snapshot.total_games,
    snapshot.win_rate,
    snapshot.pct_of_class,
    snapshot.pct_of_total,
    snapshot.fetched_at::timestamptz AS fetched_at
FROM analytics.archetype_snapshots AS snapshot
JOIN analytics.hsreplay_archetypes AS archetype
  ON archetype.archetype_id = snapshot.archetype_id
LEFT JOIN product.archetype_snapshot_metadata m ON m.snapshot_id=snapshot.id
JOIN (
    SELECT DISTINCT ON (source, game_type, rank_range) id, source, game_type, rank_range
    FROM product.archetype_refresh_runs
    WHERE state = 'ok'
    ORDER BY source, game_type, rank_range, completed_at DESC NULLS LAST, id DESC
) recent ON recent.id = snapshot.run_id
    AND recent.source = snapshot.source
    AND recent.game_type = snapshot.game_type
    AND recent.rank_range = snapshot.rank_range
ORDER BY
    snapshot.archetype_id,
    snapshot.game_type,
    snapshot.rank_range,
    snapshot.region,
    snapshot.fetched_at::timestamptz DESC,
    snapshot.id DESC;

CREATE OR REPLACE VIEW hub.bg_minion_latest AS
SELECT DISTINCT ON (snapshot.dbf_id, snapshot.mmr_percentile, snapshot.time_range)
    snapshot.id AS snapshot_id,
    snapshot.dbf_id,
    minion.card_id,
    minion.name,
    minion.name_ru,
    snapshot.tavern_tier,
    snapshot.mmr_percentile,
    snapshot.time_range,
    snapshot.impact,
    snapshot.combat_winrate,
    snapshot.popularity,
    snapshot.games_with_minion,
    snapshot.avg_placement_with,
    snapshot.fetched_at::timestamptz AS fetched_at,
    CASE
        WHEN art.local_image_url LIKE 'http%' THEN art.local_image_url
        WHEN art.local_image_url IS NOT NULL THEN
            'https://api.kolodahearthstone.com' || art.local_image_url
            || '?v=' || extract(epoch FROM art.generated_at)::bigint
        ELSE NULL
    END::text AS horizontal_image_url
FROM analytics.bg_minion_snapshots AS snapshot
JOIN analytics.bg_minions AS minion ON minion.dbf_id = snapshot.dbf_id
LEFT JOIN catalog.horizontal_art_assets AS art
  ON art.entity_type = 'battleground_card'
 AND art.entity_id = minion.card_id
 AND art.status = 'ready'
JOIN (
    SELECT DISTINCT ON (source) id, source
    FROM product.bg_minion_refresh_runs
    WHERE state = 'ok'
    ORDER BY source, coalesce(completed_at, started_at) DESC, id DESC
) recent ON recent.id = snapshot.run_id
    AND recent.source = snapshot.source
ORDER BY
    snapshot.dbf_id,
    snapshot.mmr_percentile,
    snapshot.time_range,
    snapshot.fetched_at::timestamptz DESC,
    snapshot.id DESC;
