package worker

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sync"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Job represents one unit of work delivered by the queue/outbox dispatcher.
type Job struct {
	RunID   string
	Step    string
	Name    string
	Payload json.RawMessage
}

// ExecutionStore records idempotent (run_id, step) completion inside a transaction.
type ExecutionStore interface {
	ExecuteIdempotent(ctx context.Context, job Job, fn func(ctx context.Context) (json.RawMessage, error)) (executed bool, err error)
}

// PostgresExecutionStore implements Section 2's transactional (run_id, step) deduplication:
// even if two workers pick up a redelivered job, only one commits the state change.
type PostgresExecutionStore struct {
	pool *pgxpool.Pool
}

func NewPostgresExecutionStore(pool *pgxpool.Pool) *PostgresExecutionStore {
	return &PostgresExecutionStore{pool: pool}
}

func (s *PostgresExecutionStore) ExecuteIdempotent(
	ctx context.Context,
	job Job,
	fn func(ctx context.Context) (json.RawMessage, error),
) (bool, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	// Claim unique (run_id, step) atomically; a concurrent duplicate blocks on the PK
	// and observes ON CONFLICT DO NOTHING once the winner commits.
	tag, err := tx.Exec(ctx, `
		INSERT INTO publication.worker_job_executions (run_id, step, job_name, status)
		VALUES ($1, $2, $3, 'completed')
		ON CONFLICT (run_id, step) DO NOTHING
	`, job.RunID, job.Step, job.Name)
	if err != nil {
		return false, fmt.Errorf("claim worker execution (%s,%s): %w", job.RunID, job.Step, err)
	}
	if tag.RowsAffected() == 0 {
		// Already completed by another delivery / worker.
		return false, nil
	}

	result, err := fn(ctx)
	if err != nil {
		// Roll back the claim so the job can be safely retried after transient failure or shutdown.
		return false, err
	}
	if len(result) == 0 {
		result = json.RawMessage(`{}`)
	}

	if _, err := tx.Exec(ctx, `
		UPDATE publication.worker_job_executions
		SET result_payload = $3, completed_at = NOW()
		WHERE run_id = $1 AND step = $2
	`, job.RunID, job.Step, result); err != nil {
		return false, err
	}

	if err := tx.Commit(ctx); err != nil {
		if errors.Is(err, pgx.ErrTxClosed) {
			return false, context.Canceled
		}
		return false, err
	}
	return true, nil
}

// MemoryExecutionStore provides an in-memory ExecutionStore for unit tests without PostgreSQL.
type MemoryExecutionStore struct {
	mu   sync.Mutex
	done map[string]struct{}
}

func NewMemoryExecutionStore() *MemoryExecutionStore {
	return &MemoryExecutionStore{done: make(map[string]struct{})}
}

func (m *MemoryExecutionStore) ExecuteIdempotent(
	ctx context.Context,
	job Job,
	fn func(ctx context.Context) (json.RawMessage, error),
) (bool, error) {
	key := job.RunID + ":" + job.Step
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, exists := m.done[key]; exists {
		return false, nil
	}
	if err := ctx.Err(); err != nil {
		return false, err
	}
	if _, err := fn(ctx); err != nil {
		return false, err
	}
	m.done[key] = struct{}{}
	return true, nil
}

// Runner processes jobs with bounded concurrency and graceful shutdown.
type Runner struct {
	store       ExecutionStore
	concurrency int
	handlers    map[string]func(ctx context.Context, payload json.RawMessage) (json.RawMessage, error)
}

func NewRunner(store ExecutionStore, concurrency int) *Runner {
	if concurrency < 1 {
		concurrency = 1
	}
	return &Runner{
		store:       store,
		concurrency: concurrency,
		handlers:    make(map[string]func(ctx context.Context, payload json.RawMessage) (json.RawMessage, error)),
	}
}

func (r *Runner) Register(jobName string, handler func(ctx context.Context, payload json.RawMessage) (json.RawMessage, error)) {
	r.handlers[jobName] = handler
}

// RunOnce executes a single job idempotently, respecting context cancellation.
func (r *Runner) RunOnce(ctx context.Context, job Job) (bool, error) {
	handler, ok := r.handlers[job.Name]
	if !ok {
		return false, fmt.Errorf("worker: unknown job %q", job.Name)
	}
	return r.store.ExecuteIdempotent(ctx, job, func(execCtx context.Context) (json.RawMessage, error) {
		return handler(execCtx, job.Payload)
	})
}

// RunLoop consumes jobs from ch until ctx is cancelled or ch closes, draining in-flight jobs cleanly.
func (r *Runner) RunLoop(ctx context.Context, ch <-chan Job, onErr func(Job, error)) {
	var wg sync.WaitGroup
	for i := 0; i < r.concurrency; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				select {
				case <-ctx.Done():
					return
				case job, ok := <-ch:
					if !ok {
						return
					}
					if _, err := r.RunOnce(ctx, job); err != nil && onErr != nil {
						onErr(job, err)
					}
				}
			}
		}()
	}
	wg.Wait()
}
