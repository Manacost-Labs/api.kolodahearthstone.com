BEGIN;

ALTER TABLE raw.battlegrounds_matches
    ADD COLUMN IF NOT EXISTS played_day date,
    ADD COLUMN IF NOT EXISTS patch text,
    ADD COLUMN IF NOT EXISTS patch_source text,
    ADD COLUMN IF NOT EXISTS final_board jsonb,
    ADD COLUMN IF NOT EXISTS dominant_tribe text;

CREATE INDEX IF NOT EXISTS bg_matches_postgres_day_patch ON raw.battlegrounds_matches(played_day DESC, patch);

CREATE OR REPLACE VIEW hub.battlegrounds_matches AS
SELECT review_id, 'firestone'::text AS source, hero_card_id, build,
       to_timestamp(played_at_ms / 1000.0) AS played_at, duration_seconds, turns, rating,
       catalogue, post_match, replay_sha256, replay_xml_bytes,
       post_match IS NOT NULL AND replay_sha256 IS NOT NULL AS complete,
       updated_at, played_day, patch, patch_source, final_board, dominant_tribe
FROM raw.battlegrounds_matches;

CREATE OR REPLACE VIEW hub.battlegrounds_match_groups AS
SELECT played_day, patch, build, dominant_tribe,
       count(*) AS total,
       count(*) FILTER (WHERE post_match IS NOT NULL AND replay_sha256 IS NOT NULL) AS complete
FROM raw.battlegrounds_matches
GROUP BY played_day, patch, build, dominant_tribe;

INSERT INTO platform.schema_migrations (version) VALUES ('024_firestone_battlegrounds_match_facts')
ON CONFLICT (version) DO NOTHING;
COMMIT;
