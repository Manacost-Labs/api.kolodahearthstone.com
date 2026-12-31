BEGIN;
SET LOCAL lock_timeout = '4s';
DO $grants$
BEGIN
    IF to_regclass('phoenix_import.deck_listing_snapshots') IS NOT NULL
       AND to_regclass('phoenix_import.deck_listing') IS NOT NULL THEN
        GRANT USAGE ON SCHEMA phoenix_import TO hs_data_reader;
        GRANT SELECT ON phoenix_import.deck_listing_snapshots,
                        phoenix_import.deck_listing TO hs_data_reader;
        IF to_regclass('phoenix_import.decks') IS NOT NULL THEN
            GRANT SELECT (code, format, hero_class, cards, sideboard, hsguru_id, first_seen_at, last_seen_at) ON phoenix_import.decks TO hs_data_reader;
        END IF;
    ELSE
        RAISE NOTICE 'Phoenix deck tables are absent; grants skipped';
    END IF;
END
$grants$;
INSERT INTO platform.schema_migrations (version)
VALUES ('029_phoenix_deck_reader')
ON CONFLICT (version) DO NOTHING;
COMMIT;
