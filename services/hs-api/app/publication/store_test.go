package publication_test

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/publication"
)

func TestPostgresPublicationLifecycleAndSupersededRace(t *testing.T) {
	pgURL := os.Getenv("HS_TEST_POSTGRES_URL")
	if pgURL == "" {
		t.Skip("HS_TEST_POSTGRES_URL not set; skipping PostgreSQL publication integration test")
	}
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, pgURL)
	if err != nil {
		t.Fatalf("connect postgres: %v", err)
	}
	defer pool.Close()

	ddl, err := os.ReadFile(filepath.Join("..", "..", "migrations", "postgres", "001_publication_core.sql"))
	if err != nil {
		t.Fatalf("read postgres ddl: %v", err)
	}
	store := publication.NewStore(pool)
	if err := store.EnsureSchema(ctx, string(ddl)); err != nil {
		t.Fatalf("ensure schema: %v", err)
	}

	datasetID := "standard_test_" + uuid.NewString()[:8]
	part := publication.ExpectedPartition{
		ProjectionID: "clickhouse:analytics.bg_public_match_facts:v1",
		PartitionKey: "full",
	}

	// 1. Missing receipt must block publish
	snapA := uuid.New()
	if _, err := store.BeginAttempt(ctx, datasetID, snapA, "pos-1", "v1", []publication.ExpectedPartition{part}); err != nil {
		t.Fatalf("BeginAttempt A: %v", err)
	}
	if _, err := store.Publish(ctx, datasetID, snapA, true); !errors.Is(err, publication.ErrMissingReceipts) {
		t.Fatalf("Publish without receipt = %v, want ErrMissingReceipts", err)
	}

	// 2. Record valid receipt (even 0-row empty partition works) and publish A -> gen=1
	if err := store.RecordReceipt(ctx, publication.Receipt{
		DatasetID: datasetID, SnapshotID: snapA,
		ProjectionID: part.ProjectionID, PartitionKey: part.PartitionKey,
		RowCount: 0, UniqueKeyCount: 0, CanonicalSHA256: "e3b0c44298fc1c149afbf4c8996fb924",
	}); err != nil {
		t.Fatalf("RecordReceipt A: %v", err)
	}
	genA, err := store.Publish(ctx, datasetID, snapA, true)
	if err != nil || genA != 1 {
		t.Fatalf("Publish A = (%d, %v), want (1, nil)", genA, err)
	}

	// 3. Publish B -> gen=2
	snapB := uuid.New()
	if _, err := store.BeginAttempt(ctx, datasetID, snapB, "pos-2", "v1", []publication.ExpectedPartition{part}); err != nil {
		t.Fatalf("BeginAttempt B: %v", err)
	}
	if err := store.RecordReceipt(ctx, publication.Receipt{
		DatasetID: datasetID, SnapshotID: snapB,
		ProjectionID: part.ProjectionID, PartitionKey: part.PartitionKey,
		RowCount: 2, UniqueKeyCount: 2, CanonicalSHA256: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
	}); err != nil {
		t.Fatalf("RecordReceipt B: %v", err)
	}
	genB, err := store.Publish(ctx, datasetID, snapB, true)
	if err != nil || genB != 2 {
		t.Fatalf("Publish B = (%d, %v), want (2, nil)", genB, err)
	}

	// 4. Reproduce Section 3's Standard race:
	// Worker starts attempt C while B is active; admin rolls back B -> A before C commits.
	snapC := uuid.New()
	if _, err := store.BeginAttempt(ctx, datasetID, snapC, "pos-3", "v1", []publication.ExpectedPartition{part}); err != nil {
		t.Fatalf("BeginAttempt C: %v", err)
	}
	if err := store.RecordReceipt(ctx, publication.Receipt{
		DatasetID: datasetID, SnapshotID: snapC,
		ProjectionID: part.ProjectionID, PartitionKey: part.PartitionKey,
		RowCount: 3, UniqueKeyCount: 3, CanonicalSHA256: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
	}); err != nil {
		t.Fatalf("RecordReceipt C: %v", err)
	}

	// Admin rolls back B -> A (gen=2 -> gen=3, last_attempt incremented)
	genRollback, err := store.Rollback(ctx, datasetID, snapA, genB)
	if err != nil || genRollback != 3 {
		t.Fatalf("Rollback B->A = (%d, %v), want (3, nil)", genRollback, err)
	}

	// Late worker attempts to publish C -> must fail with ErrSuperseded
	if _, err := store.Publish(ctx, datasetID, snapC, true); !errors.Is(err, publication.ErrSuperseded) {
		t.Fatalf("Publish stale C = %v, want ErrSuperseded", err)
	}

	// Active revision must still be A (gen=3), C marked 'superseded', and outbox has 1 rolled_back event
	active, err := store.GetActive(ctx, datasetID)
	if err != nil || active.SnapshotID == nil || *active.SnapshotID != snapA || active.Generation != 3 {
		t.Fatalf("active after race = (%+v, %v), want snapA gen=3", active, err)
	}
	status, reason, err := store.RevisionStatus(ctx, datasetID, snapC)
	if err != nil || status != "superseded" || reason != "superseded" {
		t.Fatalf("C status = (%q, %q, %v), want (superseded, superseded, nil)", status, reason, err)
	}

	events, err := store.ListOutboxEvents(ctx, datasetID)
	if err != nil {
		t.Fatalf("ListOutboxEvents: %v", err)
	}
	rollbacks := 0
	for _, e := range events {
		if e.EventType == "rolled_back" {
			rollbacks++
		}
	}
	if rollbacks != 1 || len(events) != 3 {
		t.Fatalf("outbox events = %+v, want 3 total (2 published, 1 rolled_back)", events)
	}
}
