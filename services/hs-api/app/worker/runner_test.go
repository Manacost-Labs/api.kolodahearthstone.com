package worker_test

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/publication"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/worker"
)

func TestRunnerIdempotencyRetryAndGracefulShutdown(t *testing.T) {
	store := worker.NewMemoryExecutionStore()
	runner := worker.NewRunner(store, 2)

	var executions atomic.Int32
	var shouldFail atomic.Bool
	shouldFail.Store(true)

	runner.Register("sync", func(ctx context.Context, _ json.RawMessage) (json.RawMessage, error) {
		executions.Add(1)
		if shouldFail.Load() {
			return nil, errors.New("transient failure")
		}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(15 * time.Millisecond):
			return json.RawMessage(`{"ok":true}`), nil
		}
	})

	job := worker.Job{RunID: "run-1", Step: "load", Name: "sync"}

	// 1. Failure does not mark step completed -> retry succeeds
	if _, err := runner.RunOnce(context.Background(), job); err == nil {
		t.Fatal("expected first attempt to fail")
	}
	shouldFail.Store(false)
	executed, err := runner.RunOnce(context.Background(), job)
	if err != nil || !executed {
		t.Fatalf("retry RunOnce = (%v, %v), want (true, nil)", executed, err)
	}

	// 2. Duplicate delivery is a no-op
	executed, err = runner.RunOnce(context.Background(), job)
	if err != nil || executed {
		t.Fatalf("duplicate RunOnce = (%v, %v), want (false, nil)", executed, err)
	}
	if executions.Load() != 2 {
		t.Fatalf("handler invocations = %d, want 2 (1 failed + 1 succeeded)", executions.Load())
	}

	// 3. Graceful shutdown cancels in-flight context and drains cleanly
	ctx, cancel := context.WithCancel(context.Background())
	ch := make(chan worker.Job, 1)
	var gotErr atomic.Value
	done := make(chan struct{})
	go func() {
		defer close(done)
		runner.RunLoop(ctx, ch, func(_ worker.Job, err error) {
			gotErr.Store(err)
		})
	}()
	ch <- worker.Job{RunID: "run-shutdown", Step: "load", Name: "sync"}
	time.Sleep(5 * time.Millisecond)
	cancel()
	<-done
	if v := gotErr.Load(); v != nil && !errors.Is(v.(error), context.Canceled) {
		t.Fatalf("unexpected shutdown error: %v", v)
	}
}

func TestPostgresWorkerCompetingRedelivery(t *testing.T) {
	pgURL := os.Getenv("HS_TEST_POSTGRES_URL")
	if pgURL == "" {
		t.Skip("HS_TEST_POSTGRES_URL not set; skipping PostgreSQL worker integration test")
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
	if err := publication.NewStore(pool).EnsureSchema(ctx, string(ddl)); err != nil {
		t.Fatalf("ensure schema: %v", err)
	}

	store := worker.NewPostgresExecutionStore(pool)
	runner := worker.NewRunner(store, 2)
	var runs atomic.Int32
	runner.Register("publish", func(_ context.Context, _ json.RawMessage) (json.RawMessage, error) {
		runs.Add(1)
		time.Sleep(25 * time.Millisecond)
		return json.RawMessage(`{"done":true}`), nil
	})

	job := worker.Job{RunID: "pg-" + uuid.NewString(), Step: "step-1", Name: "publish"}

	// Two workers race on the exact same (run_id, step) delivery
	var wg sync.WaitGroup
	var winners atomic.Int32
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			exec, err := runner.RunOnce(ctx, job)
			if err != nil {
				t.Errorf("RunOnce err: %v", err)
				return
			}
			if exec {
				winners.Add(1)
			}
		}()
	}
	wg.Wait()

	if winners.Load() != 1 || runs.Load() != 1 {
		t.Fatalf("competing workers: winners=%d runs=%d, want 1 and 1", winners.Load(), runs.Load())
	}
}
