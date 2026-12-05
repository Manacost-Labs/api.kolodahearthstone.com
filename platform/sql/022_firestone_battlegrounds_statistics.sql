BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM platform.schema_migrations
        WHERE version = '022_firestone_battlegrounds_statistics'
    ) THEN
        ALTER TABLE analytics.game_stat_snapshots
            DROP CONSTRAINT IF EXISTS game_stat_snapshots_domain_check,
            ADD CONSTRAINT game_stat_snapshots_domain_check CHECK (domain IN (
                'constructed_meta',
                'constructed_archetypes',
                'constructed_cards',
                'bg_heroes',
                'arena_cards',
                'bg_cards',
                'bg_compositions',
                'bg_trinkets',
                'bg_quests',
                'bg_mmr'
            ));
    END IF;
END
$$;

INSERT INTO platform.schema_migrations (version)
VALUES ('022_firestone_battlegrounds_statistics')
ON CONFLICT (version) DO NOTHING;

COMMIT;
