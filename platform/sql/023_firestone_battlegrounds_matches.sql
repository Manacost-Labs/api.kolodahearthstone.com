BEGIN;

CREATE TABLE IF NOT EXISTS raw.battlegrounds_matches (
    review_id uuid PRIMARY KEY,
    hero_card_id text NOT NULL,
    build integer NOT NULL,
    played_at_ms bigint NOT NULL,
    duration_seconds integer,
    turns integer,
    rating integer,
    catalogue jsonb NOT NULL,
    post_match jsonb,
    replay_archive bytea,
    replay_sha256 text,
    replay_xml_bytes bigint,
    revision bigint NOT NULL,
    updated_at timestamptz NOT NULL,
    CHECK ((replay_archive IS NULL) = (replay_sha256 IS NULL)),
    CHECK ((replay_archive IS NULL) = (replay_xml_bytes IS NULL))
);

CREATE INDEX IF NOT EXISTS bg_matches_postgres_date ON raw.battlegrounds_matches(played_at_ms DESC, review_id);
CREATE INDEX IF NOT EXISTS bg_matches_postgres_hero ON raw.battlegrounds_matches(hero_card_id, played_at_ms DESC);
CREATE INDEX IF NOT EXISTS bg_matches_postgres_build ON raw.battlegrounds_matches(build, played_at_ms DESC);

CREATE OR REPLACE VIEW hub.battlegrounds_matches AS
SELECT review_id, 'firestone'::text AS source, hero_card_id, build,
       to_timestamp(played_at_ms / 1000.0) AS played_at, duration_seconds, turns, rating,
       catalogue, post_match, replay_sha256, replay_xml_bytes,
       post_match IS NOT NULL AND replay_sha256 IS NOT NULL AS complete,
       updated_at
FROM raw.battlegrounds_matches;

INSERT INTO platform.schema_migrations (version) VALUES ('023_firestone_battlegrounds_matches')
ON CONFLICT (version) DO NOTHING;
COMMIT;
