-- Stage 6 & 7 / Sections 3, 5, 8: API tokens, atomic monthly quotas, panel OAuth sessions,
-- isolated Meta Lab schema, unified search corpus, and durable critical-change journal.

CREATE SCHEMA IF NOT EXISTS auth;
CREATE SCHEMA IF NOT EXISTS metalab;
CREATE SCHEMA IF NOT EXISTS search;

CREATE TABLE IF NOT EXISTS auth.api_tokens (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    scopes TEXT[] NOT NULL,
    rate_limit_per_minute INTEGER NOT NULL DEFAULT 120 CHECK (rate_limit_per_minute >= 0),
    monthly_quota INTEGER NOT NULL DEFAULT 100000 CHECK (monthly_quota >= 0),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by TEXT NOT NULL DEFAULT 'system',
    revoked_by TEXT,
    last_used_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS auth.api_token_usage_monthly (
    token_id TEXT NOT NULL REFERENCES auth.api_tokens(id) ON DELETE CASCADE,
    month_utc TEXT NOT NULL,
    request_count BIGINT NOT NULL DEFAULT 0 CHECK (request_count >= 0),
    error_count BIGINT NOT NULL DEFAULT 0 CHECK (error_count >= 0),
    response_bytes BIGINT NOT NULL DEFAULT 0 CHECK (response_bytes >= 0),
    last_request_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (token_id, month_utc)
);

CREATE TABLE IF NOT EXISTS auth.panel_sessions (
    session_id TEXT PRIMARY KEY,
    user_login TEXT NOT NULL,
    scopes TEXT[] NOT NULL,
    csrf_token TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS metalab.snapshots (
    id BIGSERIAL PRIMARY KEY,
    source_id TEXT NOT NULL,
    format TEXT NOT NULL,
    rank TEXT NOT NULL,
    period TEXT NOT NULL,
    patch TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    payload JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS metalab.observations (
    id BIGSERIAL PRIMARY KEY,
    snapshot_id BIGINT NOT NULL REFERENCES metalab.snapshots(id) ON DELETE CASCADE,
    archetype TEXT NOT NULL,
    winrate DOUBLE PRECISION NOT NULL,
    games INTEGER NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS search.materials (
    material_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    card_id TEXT,
    source_type TEXT NOT NULL DEFAULT 'card',
    catalog_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Durable journal surviving node loss for Section 8 disaster recovery drill.
CREATE TABLE IF NOT EXISTS publication.critical_journal (
    seq BIGSERIAL PRIMARY KEY,
    event_type TEXT NOT NULL CHECK (event_type IN ('token_revoked', 'match_visibility_revoked', 'catalog_override_applied', 'session_revoked')),
    entity_id TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
