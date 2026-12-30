BEGIN;
SET LOCAL lock_timeout = '4s';
-- The Phoenix importer owns this schema and creates it outside these
-- migrations, so a clean database has neither the schema nor the tables.
DO $grants$
BEGIN
    IF to_regclass('phoenix_import.phoenix_meta_members') IS NOT NULL
       AND to_regclass('phoenix_import.archetype_meta') IS NOT NULL THEN
        GRANT USAGE ON SCHEMA phoenix_import TO hs_data_reader;
        GRANT SELECT ON phoenix_import.phoenix_meta_members,
                        phoenix_import.archetype_meta TO hs_data_reader;
    ELSE
        RAISE NOTICE 'phoenix_import meta tables are absent; grants skipped';
    END IF;
END
$grants$;

INSERT INTO platform.schema_migrations (version)
VALUES ('028_phoenix_meta_reader')
ON CONFLICT (version) DO NOTHING;
COMMIT;
