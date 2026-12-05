-- Stage 4 / Sections 3 & 8: Card catalog in PostgreSQL with locales, BG manual overrides,
-- immutable card version history preserving original IDs/hashes, and MySQL rollback receipts.

CREATE SCHEMA IF NOT EXISTS catalog;

CREATE TABLE IF NOT EXISTS catalog.cards (
    card_id TEXT PRIMARY KEY,
    dbf_id INTEGER UNIQUE,
    game_mode TEXT NOT NULL CHECK (game_mode IN ('battlegrounds', 'constructed')),
    name TEXT NOT NULL,
    attack INTEGER,
    health INTEGER,
    tavern_tier INTEGER,
    source_attack INTEGER,
    source_health INTEGER,
    source_tavern_tier INTEGER,
    localizations JSONB NOT NULL DEFAULT '{}'::jsonb,
    variant_of TEXT,
    media_url TEXT,
    mirror_url TEXT,
    extra JSONB NOT NULL DEFAULT '{}'::jsonb,
    collected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS catalog_cards_mode_name_idx
    ON catalog.cards (game_mode, lower(name));

CREATE TABLE IF NOT EXISTS catalog.bg_card_overrides (
    card_id TEXT NOT NULL REFERENCES catalog.cards(card_id) ON UPDATE CASCADE ON DELETE CASCADE,
    field_name TEXT NOT NULL CHECK (field_name IN ('attack', 'health', 'tavern_tier')),
    source_baseline INTEGER,
    override_value INTEGER NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    resolution_event TEXT CHECK (resolution_event IN ('manual_settled', 'manual_released')),
    updated_by TEXT NOT NULL DEFAULT 'editor',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (card_id, field_name)
);

CREATE TABLE IF NOT EXISTS catalog.catalog_card_versions (
    version_id BIGSERIAL PRIMARY KEY,
    card_id TEXT NOT NULL,
    previous_card_id TEXT,
    game_mode TEXT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    snapshot_hash TEXT NOT NULL,
    previous_hash TEXT,
    event_kind TEXT NOT NULL DEFAULT 'import',
    media_refs JSONB NOT NULL DEFAULT '{}'::jsonb,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS catalog_card_versions_card_idx
    ON catalog.catalog_card_versions (card_id, version_id DESC);

CREATE TABLE IF NOT EXISTS catalog.reverse_sync_receipts (
    mutation_id TEXT PRIMARY KEY,
    payload_sha256 TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
