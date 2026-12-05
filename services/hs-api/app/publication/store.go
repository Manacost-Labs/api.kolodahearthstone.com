package publication

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

var (
	// ErrMissingReceipts indicates a candidate cannot be published because one or more
	// expected projection partitions lack a verified receipt.
	ErrMissingReceipts = errors.New("publication: missing expected projection receipts")
	// ErrSuperseded indicates a concurrent publication, writer epoch change, or admin
	// rollback invalidated this attempt's expected generation / attempt_generation.
	ErrSuperseded = errors.New("publication: attempt superseded")
	// ErrRevisionNotFound indicates the requested dataset_id / snapshot_id does not exist.
	ErrRevisionNotFound = errors.New("publication: dataset revision not found")
)

// ExpectedPartition identifies one projection partition that must record a receipt
// before a candidate snapshot may be activated.
type ExpectedPartition struct {
	ProjectionID string `json:"projection_id"`
	PartitionKey string `json:"partition_key"`
}

// Receipt records verified row/key counts and canonical SHA-256 for one partition.
type Receipt struct {
	DatasetID       string
	SnapshotID      uuid.UUID
	ProjectionID    string
	PartitionKey    string
	RowCount        int64
	UniqueKeyCount  int64
	CanonicalSHA256 string
}

// ActiveRevision is the live pointer served by HTTP readers.
type ActiveRevision struct {
	DatasetID   string
	SnapshotID  *uuid.UUID
	Generation  int64
	WriterEpoch int64
	LastAttempt int64
}

// CandidateAttempt records the starting conditions captured before worker processing.
type CandidateAttempt struct {
	DatasetID          string
	SnapshotID         uuid.UUID
	SourcePosition     string
	TransformVersion   string
	AttemptGeneration  int64
	ExpectedGeneration int64
	WriterEpoch        int64
	ExpectedPartitions []ExpectedPartition
}

// OutboxEvent represents one durable cache-invalidation / publication notification event.
type OutboxEvent struct {
	ID         int64
	DatasetID  string
	EventType  string
	SnapshotID uuid.UUID
	Generation int64
	Delivered  bool
}

// Store owns transactional publication pointers, receipts, and outbox events in PostgreSQL.
type Store struct {
	pool *pgxpool.Pool
}

// NewStore wraps a pgxpool.Pool for publication operations.
func NewStore(pool *pgxpool.Pool) *Store {
	return &Store{pool: pool}
}

// EnsureSchema applies the SQL DDL statements idempotently.
func (s *Store) EnsureSchema(ctx context.Context, ddl string) error {
	if _, err := s.pool.Exec(ctx, ddl); err != nil {
		return fmt.Errorf("apply postgres publication schema: %w", err)
	}
	return nil
}

// ActiveSnapshot satisfies battlegrounds.ActiveSnapshotProvider.
func (s *Store) ActiveSnapshot(ctx context.Context, datasetID string) (*uuid.UUID, int64, error) {
	rev, err := s.GetActive(ctx, datasetID)
	if err != nil {
		return nil, 0, err
	}
	return rev.SnapshotID, rev.Generation, nil
}

// GetActive reads the current active_revision row, returning generation=0 and nil SnapshotID
// if the dataset has not been published yet.
func (s *Store) GetActive(ctx context.Context, datasetID string) (ActiveRevision, error) {
	var rev ActiveRevision
	rev.DatasetID = datasetID
	err := s.pool.QueryRow(ctx, `
		SELECT snapshot_id, generation, writer_epoch, last_attempt
		FROM publication.active_revision
		WHERE dataset_id = $1
	`, datasetID).Scan(&rev.SnapshotID, &rev.Generation, &rev.WriterEpoch, &rev.LastAttempt)
	if errors.Is(err, pgx.ErrNoRows) {
		rev.WriterEpoch = 1
		return rev, nil
	}
	if err != nil {
		return ActiveRevision{}, fmt.Errorf("read active_revision for %s: %w", datasetID, err)
	}
	return rev, nil
}

// BeginAttempt atomically allocates a monotonic attempt_generation for datasetID,
// captures the current generation and writer_epoch, and registers the candidate revision.
func (s *Store) BeginAttempt(
	ctx context.Context,
	datasetID string,
	snapshotID uuid.UUID,
	sourcePosition string,
	transformVersion string,
	expectedPartitions []ExpectedPartition,
) (CandidateAttempt, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return CandidateAttempt{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	// Ensure active_revision row exists and increment last_attempt monotonically.
	var (
		expectedGen int64
		writerEpoch int64
		attemptGen  int64
	)
	err = tx.QueryRow(ctx, `
		INSERT INTO publication.active_revision (dataset_id, snapshot_id, generation, writer_epoch, last_attempt)
		VALUES ($1, NULL, 0, 1, 1)
		ON CONFLICT (dataset_id) DO UPDATE
		SET last_attempt = publication.active_revision.last_attempt + 1,
		    updated_at = NOW()
		RETURNING generation, writer_epoch, last_attempt
	`, datasetID).Scan(&expectedGen, &writerEpoch, &attemptGen)
	if err != nil {
		return CandidateAttempt{}, fmt.Errorf("allocate attempt_generation: %w", err)
	}

	if expectedPartitions == nil {
		expectedPartitions = []ExpectedPartition{}
	}
	partsJSON, err := json.Marshal(expectedPartitions)
	if err != nil {
		return CandidateAttempt{}, fmt.Errorf("marshal expected_partitions: %w", err)
	}

	_, err = tx.Exec(ctx, `
		INSERT INTO publication.dataset_revision (
			dataset_id, snapshot_id, source_position, transform_version,
			attempt_generation, expected_generation, writer_epoch,
			expected_partitions, status
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'candidate')
		ON CONFLICT (dataset_id, snapshot_id) DO NOTHING
	`, datasetID, snapshotID, sourcePosition, transformVersion, attemptGen, expectedGen, writerEpoch, partsJSON)
	if err != nil {
		return CandidateAttempt{}, fmt.Errorf("insert dataset_revision: %w", err)
	}

	if err := tx.Commit(ctx); err != nil {
		return CandidateAttempt{}, err
	}

	return CandidateAttempt{
		DatasetID:          datasetID,
		SnapshotID:         snapshotID,
		SourcePosition:     sourcePosition,
		TransformVersion:   transformVersion,
		AttemptGeneration:  attemptGen,
		ExpectedGeneration: expectedGen,
		WriterEpoch:        writerEpoch,
		ExpectedPartitions: expectedPartitions,
	}, nil
}

// RecordReceipt persists a verified projection receipt (including valid 0-row empty partitions).
func (s *Store) RecordReceipt(ctx context.Context, r Receipt) error {
	_, err := s.pool.Exec(ctx, `
		INSERT INTO publication.projection_receipt (
			dataset_id, snapshot_id, projection_id, partition_key,
			row_count, unique_key_count, canonical_sha256
		) VALUES ($1, $2, $3, $4, $5, $6, $7)
		ON CONFLICT (dataset_id, snapshot_id, projection_id, partition_key) DO UPDATE
		SET row_count = EXCLUDED.row_count,
		    unique_key_count = EXCLUDED.unique_key_count,
		    canonical_sha256 = EXCLUDED.canonical_sha256,
		    verified_at = NOW()
	`, r.DatasetID, r.SnapshotID, r.ProjectionID, r.PartitionKey, r.RowCount, r.UniqueKeyCount, r.CanonicalSHA256)
	if err != nil {
		return fmt.Errorf("record projection_receipt: %w", err)
	}
	return nil
}

// Quarantine marks a defective candidate without altering the active publication pointer.
func (s *Store) Quarantine(ctx context.Context, datasetID string, snapshotID uuid.UUID, reason string) error {
	tag, err := s.pool.Exec(ctx, `
		UPDATE publication.dataset_revision
		SET status = 'quarantined',
		    quarantine_reason = $3,
		    updated_at = NOW()
		WHERE dataset_id = $1 AND snapshot_id = $2
	`, datasetID, snapshotID, reason)
	if err != nil {
		return err
	}
	if tag.RowsAffected() == 0 {
		return ErrRevisionNotFound
	}
	return nil
}

// Publish atomically validates receipts, writer_epoch, expected_generation, and (when
// enforceAttemptOrder is true, e.g. Standard datasets) attempt_generation == last_attempt.
// If the conditional pointer update affects 0 rows, the candidate is recorded as 'superseded'
// without mutating active_revision or emitting an outbox event.
func (s *Store) Publish(ctx context.Context, datasetID string, snapshotID uuid.UUID, enforceAttemptOrder bool) (int64, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var (
		expectedGen int64
		attemptGen  int64
		writerEpoch int64
		partsRaw    []byte
		status      string
	)
	err = tx.QueryRow(ctx, `
		SELECT expected_generation, attempt_generation, writer_epoch, expected_partitions, status
		FROM publication.dataset_revision
		WHERE dataset_id = $1 AND snapshot_id = $2
		FOR UPDATE
	`, datasetID, snapshotID).Scan(&expectedGen, &attemptGen, &writerEpoch, &partsRaw, &status)
	if errors.Is(err, pgx.ErrNoRows) {
		return 0, ErrRevisionNotFound
	}
	if err != nil {
		return 0, fmt.Errorf("lock dataset_revision: %w", err)
	}

	// Idempotent redelivery: if already published, return the active generation if still matching.
	if status == "published" {
		var currentGen int64
		var currentSnap *uuid.UUID
		if err := tx.QueryRow(ctx, `SELECT snapshot_id, generation FROM publication.active_revision WHERE dataset_id = $1`, datasetID).
			Scan(&currentSnap, &currentGen); err == nil && currentSnap != nil && *currentSnap == snapshotID {
			return currentGen, nil
		}
	}

	var expectedParts []ExpectedPartition
	if err := json.Unmarshal(partsRaw, &expectedParts); err != nil {
		return 0, fmt.Errorf("decode expected_partitions: %w", err)
	}

	// Verify every expected partition has a receipt.
	for _, ep := range expectedParts {
		var present int
		err := tx.QueryRow(ctx, `
			SELECT 1
			FROM publication.projection_receipt
			WHERE dataset_id = $1 AND snapshot_id = $2
			  AND projection_id = $3 AND partition_key = $4
		`, datasetID, snapshotID, ep.ProjectionID, ep.PartitionKey).Scan(&present)
		if errors.Is(err, pgx.ErrNoRows) {
			return 0, fmt.Errorf("%w: %s/%s", ErrMissingReceipts, ep.ProjectionID, ep.PartitionKey)
		}
		if err != nil {
			return 0, fmt.Errorf("verify receipt %s/%s: %w", ep.ProjectionID, ep.PartitionKey, err)
		}
	}

	// Conditional pointer update guarded by writer_epoch, expected_generation,
	// and optionally attempt_generation == last_attempt (Section 3 step 4).
	var newGen int64
	query := `
		UPDATE publication.active_revision
		SET snapshot_id = $2,
		    generation = generation + 1,
		    updated_at = NOW()
		WHERE dataset_id = $1
		  AND writer_epoch = $3
		  AND generation = $4
	`
	args := []any{datasetID, snapshotID, writerEpoch, expectedGen}
	if enforceAttemptOrder {
		query += ` AND last_attempt = $5`
		args = append(args, attemptGen)
	}
	query += ` RETURNING generation`

	err = tx.QueryRow(ctx, query, args...).Scan(&newGen)
	if errors.Is(err, pgx.ErrNoRows) {
		// Record superseded status in the same transaction so the stale worker cannot replay it.
		if _, uErr := tx.Exec(ctx, `
			UPDATE publication.dataset_revision
			SET status = 'superseded',
			    quarantine_reason = 'superseded',
			    updated_at = NOW()
			WHERE dataset_id = $1 AND snapshot_id = $2
		`, datasetID, snapshotID); uErr != nil {
			return 0, fmt.Errorf("mark superseded: %w", uErr)
		}
		if err := tx.Commit(ctx); err != nil {
			return 0, err
		}
		return 0, ErrSuperseded
	}
	if err != nil {
		return 0, fmt.Errorf("update active_revision: %w", err)
	}

	if _, err := tx.Exec(ctx, `
		UPDATE publication.dataset_revision
		SET status = 'published', updated_at = NOW()
		WHERE dataset_id = $1 AND snapshot_id = $2
	`, datasetID, snapshotID); err != nil {
		return 0, fmt.Errorf("mark revision published: %w", err)
	}

	if _, err := tx.Exec(ctx, `
		INSERT INTO publication.publication_outbox (dataset_id, event_type, snapshot_id, generation, payload)
		VALUES ($1, 'published', $2, $3, '{}'::jsonb)
	`, datasetID, snapshotID, newGen); err != nil {
		return 0, fmt.Errorf("insert publication outbox event: %w", err)
	}

	if err := tx.Commit(ctx); err != nil {
		return 0, err
	}
	return newGen, nil
}

// Rollback switches active_revision to an explicit verified targetSnapshotID, increments both
// generation and last_attempt (so in-flight stale workers are automatically superseded),
// and records one 'rolled_back' outbox event.
func (s *Store) Rollback(ctx context.Context, datasetID string, targetSnapshotID uuid.UUID, expectedCurrentGen int64) (int64, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return 0, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	// Confirm target snapshot exists and has all expected receipts.
	var partsRaw []byte
	err = tx.QueryRow(ctx, `
		SELECT expected_partitions
		FROM publication.dataset_revision
		WHERE dataset_id = $1 AND snapshot_id = $2 AND status <> 'quarantined'
	`, datasetID, targetSnapshotID).Scan(&partsRaw)
	if errors.Is(err, pgx.ErrNoRows) {
		return 0, ErrRevisionNotFound
	}
	if err != nil {
		return 0, err
	}

	var expectedParts []ExpectedPartition
	if err := json.Unmarshal(partsRaw, &expectedParts); err != nil {
		return 0, err
	}
	for _, ep := range expectedParts {
		var present int
		err := tx.QueryRow(ctx, `
			SELECT 1 FROM publication.projection_receipt
			WHERE dataset_id = $1 AND snapshot_id = $2
			  AND projection_id = $3 AND partition_key = $4
		`, datasetID, targetSnapshotID, ep.ProjectionID, ep.PartitionKey).Scan(&present)
		if errors.Is(err, pgx.ErrNoRows) {
			return 0, fmt.Errorf("%w: %s/%s", ErrMissingReceipts, ep.ProjectionID, ep.PartitionKey)
		}
		if err != nil {
			return 0, err
		}
	}

	var newGen int64
	err = tx.QueryRow(ctx, `
		UPDATE publication.active_revision
		SET snapshot_id = $2,
		    generation = generation + 1,
		    last_attempt = last_attempt + 1,
		    updated_at = NOW()
		WHERE dataset_id = $1
		  AND generation = $3
		RETURNING generation
	`, datasetID, targetSnapshotID, expectedCurrentGen).Scan(&newGen)
	if errors.Is(err, pgx.ErrNoRows) {
		return 0, ErrSuperseded
	}
	if err != nil {
		return 0, fmt.Errorf("rollback active_revision: %w", err)
	}

	if _, err := tx.Exec(ctx, `
		INSERT INTO publication.publication_outbox (dataset_id, event_type, snapshot_id, generation, payload)
		VALUES ($1, 'rolled_back', $2, $3, '{}'::jsonb)
	`, datasetID, targetSnapshotID, newGen); err != nil {
		return 0, fmt.Errorf("insert rollback outbox event: %w", err)
	}

	if err := tx.Commit(ctx); err != nil {
		return 0, err
	}
	return newGen, nil
}

// ListOutboxEvents returns all outbox events for a dataset ordered by id ascending.
func (s *Store) ListOutboxEvents(ctx context.Context, datasetID string) ([]OutboxEvent, error) {
	rows, err := s.pool.Query(ctx, `
		SELECT id, dataset_id, event_type, snapshot_id, generation, delivered_at IS NOT NULL
		FROM publication.publication_outbox
		WHERE dataset_id = $1
		ORDER BY id ASC
	`, datasetID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	events := make([]OutboxEvent, 0)
	for rows.Next() {
		var e OutboxEvent
		if err := rows.Scan(&e.ID, &e.DatasetID, &e.EventType, &e.SnapshotID, &e.Generation, &e.Delivered); err != nil {
			return nil, err
		}
		events = append(events, e)
	}
	return events, rows.Err()
}

// RevisionStatus reads the current status of a dataset_revision row.
func (s *Store) RevisionStatus(ctx context.Context, datasetID string, snapshotID uuid.UUID) (status string, reason string, err error) {
	var reasonPtr *string
	err = s.pool.QueryRow(ctx, `
		SELECT status, quarantine_reason
		FROM publication.dataset_revision
		WHERE dataset_id = $1 AND snapshot_id = $2
	`, datasetID, snapshotID).Scan(&status, &reasonPtr)
	if err != nil {
		return "", "", err
	}
	if reasonPtr != nil {
		reason = strings.TrimSpace(*reasonPtr)
	}
	return status, reason, nil
}
