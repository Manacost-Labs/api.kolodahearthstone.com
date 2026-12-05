package control_test

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/control"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/publication"
)

func TestControlPolicyOrchestratorDedupOverlapAndLeases(t *testing.T) {
	pgURL := os.Getenv("HS_TEST_POSTGRES_URL")
	if pgURL == "" {
		t.Skip("HS_TEST_POSTGRES_URL not set")
	}
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, pgURL)
	if err != nil {
		t.Fatalf("connect postgres: %v", err)
	}
	defer pool.Close()

	ddl, err := os.ReadFile(filepath.Join("..", "..", "migrations", "postgres", "003_scheduler_and_control.sql"))
	if err != nil {
		t.Fatalf("read ddl: %v", err)
	}
	if err := publication.NewStore(pool).EnsureSchema(ctx, string(ddl)); err != nil {
		t.Fatalf("ensure schema: %v", err)
	}

	store := control.NewStore(pool)
	suffix := uuid.NewString()[:8]

	// 1. Optimistic locking on parser-control policy (409 REVISION_CONFLICT on stale expectedRevision)
	pol, err := store.GetPolicy(ctx)
	if err != nil {
		t.Fatalf("GetPolicy: %v", err)
	}
	updated, err := store.UpdatePolicy(ctx, pol.Revision, json.RawMessage(`{"enabled":true,"note":"ok"}`))
	if err != nil || updated.Revision != pol.Revision+1 {
		t.Fatalf("UpdatePolicy = (%+v, %v)", updated, err)
	}
	if _, err := store.UpdatePolicy(ctx, pol.Revision, json.RawMessage(`{"enabled":false}`)); !errors.Is(err, control.ErrRevisionConflict) {
		t.Fatalf("stale expectedRevision = %v, want ErrRevisionConflict", err)
	}

	// 2. OrchestratorRequests deduplication, reason change, post-completion dedup, mismatch 422, partial overlap
	req1 := control.OrchestratorRunRequest{
		RequestID:          "req-1-" + suffix,
		SectionIDs:         []string{"arena"},
		AttemptPurpose:     "scheduled",
		OriginOccurrenceID: "occ-1",
		RecoveryChainID:    "chain-1",
		Reason:             "initial",
	}
	first, err := store.SubmitOrchestratorRequest(ctx, req1)
	if err != nil || first.Deduplicated || len(first.Run.Sources) != 2 {
		t.Fatalf("first submit = (%+v, %v)", first, err)
	}

	// Repeat with same requestId, same expanded sources via explicit sourceIds, different reason -> deduplicated=true
	req1Dup := control.OrchestratorRunRequest{
		RequestID:          req1.RequestID,
		SourceIDs:          []string{"hsreplay_arena_cards_advanced", "hsreplay_arena_class_pages_firecrawl"},
		AttemptPurpose:     "scheduled",
		OriginOccurrenceID: "occ-1",
		RecoveryChainID:    "chain-1",
		Reason:             "retry with changed comment",
	}
	dup, err := store.SubmitOrchestratorRequest(ctx, req1Dup)
	if err != nil || !dup.Deduplicated || dup.Run.ID != first.Run.ID {
		t.Fatalf("dup submit = (%+v, %v), want deduplicated same run", dup, err)
	}

	// Different requestId with partial overlap schedules ONLY the remaining non-active source
	partial, err := store.SubmitOrchestratorRequest(ctx, control.OrchestratorRunRequest{
		RequestID:          "req-partial-" + suffix,
		SourceIDs:          []string{"hsreplay_arena_cards_advanced", "unique_extra_source_" + suffix},
		AttemptPurpose:     "scheduled",
		OriginOccurrenceID: "occ-2",
	})
	if err != nil || partial.Deduplicated || len(partial.Run.Sources) != 1 || partial.Run.Sources[0] != "unique_extra_source_"+suffix {
		t.Fatalf("partial overlap = (%+v, %v), want only remaining source", partial, err)
	}

	// Same requestId with different sources or context -> 422 VALIDATION_ERROR
	if _, err := store.SubmitOrchestratorRequest(ctx, control.OrchestratorRunRequest{
		RequestID:          req1.RequestID,
		SourceIDs:          []string{"hsreplay_arena_cards_advanced"},
		AttemptPurpose:     "scheduled",
		OriginOccurrenceID: "occ-1",
		RecoveryChainID:    "chain-1",
	}); !errors.Is(err, control.ErrValidation) {
		t.Fatalf("mismatched requestId = %v, want ErrValidation", err)
	}

	// Complete first run -> repeat still deduplicates (Section 5 line 192)
	if err := store.CompleteRun(ctx, first.Run.ID, "completed"); err != nil {
		t.Fatalf("CompleteRun: %v", err)
	}
	afterComplete, err := store.SubmitOrchestratorRequest(ctx, req1Dup)
	if err != nil || !afterComplete.Deduplicated || afterComplete.Run.Status != "completed" {
		t.Fatalf("dedup after complete = (%+v, %v)", afterComplete, err)
	}

	// Purge run from history -> same requestId now returns 422 VALIDATION_ERROR
	if err := store.PurgeRun(ctx, first.Run.ID); err != nil {
		t.Fatalf("PurgeRun: %v", err)
	}
	if _, err := store.SubmitOrchestratorRequest(ctx, req1Dup); !errors.Is(err, control.ErrValidation) {
		t.Fatalf("purged run dedup = %v, want ErrValidation", err)
	}

	// 3. Single-owner source lease & daily provider budget
	src := "src_" + suffix
	if err := store.AcquireSourceLease(ctx, src, "scheduler-go-1", 30*time.Second); err != nil {
		t.Fatalf("AcquireSourceLease 1: %v", err)
	}
	if err := store.AcquireSourceLease(ctx, src, "scheduler-python-legacy", 30*time.Second); !errors.Is(err, control.ErrLeaseHeld) {
		t.Fatalf("competing scheduler lease = %v, want ErrLeaseHeld", err)
	}

	if err := store.ConsumeProviderBudget(ctx, src, 2, "2026-12-05"); err != nil {
		t.Fatalf("budget 1: %v", err)
	}
	if err := store.ConsumeProviderBudget(ctx, src, 2, "2026-12-05"); err != nil {
		t.Fatalf("budget 2: %v", err)
	}
	if err := store.ConsumeProviderBudget(ctx, src, 2, "2026-12-05"); !errors.Is(err, control.ErrBudgetExhausted) {
		t.Fatalf("budget 3 = %v, want ErrBudgetExhausted", err)
	}
	// Next UTC day resets budget
	if err := store.ConsumeProviderBudget(ctx, src, 2, "2026-12-06"); err != nil {
		t.Fatalf("next day budget reset: %v", err)
	}
}
