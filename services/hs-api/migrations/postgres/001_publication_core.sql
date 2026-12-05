-- Stage 1 / Section 3: Core publication state machine and worker idempotency tables.
-- Separate from application/catalog tables; applied by release migration step.

CREATE SCHEMA IF NOT EXISTS publication;

CREATE TABLE IF NOT EXISTS publication.dataset_revision (
    dataset_id TEXT NOT NULL,
    snapshot_id UUID NOT NULL,
    source_position TEXT NOT NULL,
    transform_version TEXT NOT NULL,
    attempt_generation BIGINT NOT NULL DEFAULT 0,
    expected_generation BIGINT NOT NULL DEFAULT 0,
    writer_epoch BIGINT NOT NULL DEFAULT 1,
    expected_partitions JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL CHECK (status IN ('candidate', 'verified', 'published', 'quarantined', 'superseded')),
    quarantine_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, snapshot_id)
);

CREATE TABLE IF NOT EXISTS publication.projection_receipt (
    dataset_id TEXT NOT NULL,
    snapshot_id UUID NOT NULL,
    projection_id TEXT NOT NULL,
    partition_key TEXT NOT NULL,
    row_count BIGINT NOT NULL CHECK (row_count >= 0),
    unique_key_count BIGINT NOT NULL CHECK (unique_key_count >= 0),
    canonical_sha256 TEXT NOT NULL,
    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (dataset_id, snapshot_id, projection_id, partition_key),
    FOREIGN KEY (dataset_id, snapshot_id)
        REFERENCES publication.dataset_revision (dataset_id, snapshot_id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS publication.active_revision (
    dataset_id TEXT PRIMARY KEY,
    snapshot_id UUID,
    generation BIGINT NOT NULL DEFAULT 0 CHECK (generation >= 0),
    writer_epoch BIGINT NOT NULL DEFAULT 1 CHECK (writer_epoch >= 1),
    last_attempt BIGINT NOT NULL DEFAULT 0 CHECK (last_attempt >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS publication.publication_outbox (
    id BIGSERIAL PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('published', 'rolled_back')),
    snapshot_id UUID NOT NULL,
    generation BIGINT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS publication_outbox_undelivered_idx
    ON publication.publication_outbox (id)
    WHERE delivered_at IS NULL;

CREATE TABLE IF NOT EXISTS publication.worker_job_executions (
    run_id TEXT NOT NULL,
    step TEXT NOT NULL,
    job_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'failed')),
    result_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    completed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (run_id, step)
);
