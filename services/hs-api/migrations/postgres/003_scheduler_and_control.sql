-- Stage 5 / Sections 5 & 7: Source schedules, provider budgets, parser policy optimistic lock,
-- and orchestratorRequests deduplication / partial overlap tracking.

CREATE SCHEMA IF NOT EXISTS control;

CREATE TABLE IF NOT EXISTS control.sources (
    source_id TEXT PRIMARY KEY,
    schedule_cron TEXT NOT NULL DEFAULT '',
    depends_on JSONB NOT NULL DEFAULT '[]'::jsonb,
    provider TEXT NOT NULL DEFAULT 'direct',
    daily_budget INTEGER NOT NULL DEFAULT 1000 CHECK (daily_budget >= 0),
    daily_used INTEGER NOT NULL DEFAULT 0 CHECK (daily_used >= 0),
    budget_day TEXT NOT NULL DEFAULT '',
    stale_hours INTEGER NOT NULL DEFAULT 24,
    quarantined BOOLEAN NOT NULL DEFAULT FALSE,
    quarantine_reason TEXT,
    owner_lease_id TEXT,
    lease_expires_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS control.parser_policy (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    revision BIGINT NOT NULL DEFAULT 1,
    policy JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO control.parser_policy (id, revision, policy)
VALUES (1, 1, '{"enabled":true,"disabledSources":[]}'::jsonb)
ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS control.parser_runs (
    run_id UUID PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    sources JSONB NOT NULL,
    attempt_purpose TEXT NOT NULL DEFAULT 'scheduled',
    origin_occurrence_id TEXT NOT NULL DEFAULT '',
    recovery_chain_id TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS control.orchestrator_requests (
    request_id TEXT PRIMARY KEY,
    run_id UUID NOT NULL,
    expanded_sources JSONB NOT NULL,
    attempt_purpose TEXT NOT NULL DEFAULT 'scheduled',
    origin_occurrence_id TEXT NOT NULL DEFAULT '',
    recovery_chain_id TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
