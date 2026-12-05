package control

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"reflect"
	"sort"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

var (
	ErrRevisionConflict = errors.New("control: REVISION_CONFLICT")
	ErrValidation       = errors.New("control: VALIDATION_ERROR")
	ErrBudgetExhausted  = errors.New("control: provider daily budget exhausted")
	ErrLeaseHeld        = errors.New("control: source lease held by another scheduler")
)

// SectionExpansion maps logical sectionIds to their underlying source IDs.
var DefaultSections = map[string][]string{
	"battlegrounds": {"hsreplay_battlegrounds_heroes", "hsreplay_battlegrounds_minions", "firestone_bg_perfect_games"},
	"standard":      {"hsreplay_cards_legend_1d", "hsguru_deck_catalog_standard_legend"},
	"arena":         {"hsreplay_arena_cards_advanced", "hsreplay_arena_class_pages_firecrawl"},
}

// OrchestratorRunRequest matches Section 5 line 192 (POST /admin/orchestrator/parser-runs).
type OrchestratorRunRequest struct {
	RequestID          string   `json:"requestId"`
	SourceIDs          []string `json:"sourceIds"`
	SectionIDs         []string `json:"sectionIds"`
	AttemptPurpose     string   `json:"attemptPurpose"`
	OriginOccurrenceID string   `json:"originOccurrenceId"`
	RecoveryChainID    string   `json:"recoveryChainId"`
	Reason             string   `json:"reason"`
}

// ParserRun describes a queued/active/finished parser run.
type ParserRun struct {
	ID                 uuid.UUID `json:"id"`
	Status             string    `json:"status"`
	Sources            []string  `json:"sources"`
	AttemptPurpose     string    `json:"attemptPurpose"`
	OriginOccurrenceID string    `json:"originOccurrenceId"`
	RecoveryChainID    string    `json:"recoveryChainId"`
	Reason             string    `json:"reason"`
}

// OrchestratorRunResponse is returned with HTTP 202.
type OrchestratorRunResponse struct {
	Run          ParserRun `json:"run"`
	Deduplicated bool      `json:"deduplicated"`
}

// PolicySnapshot holds the optimistic-locked parser-control policy.
type PolicySnapshot struct {
	Revision int64           `json:"revision"`
	Policy   json.RawMessage `json:"policy"`
}

// Store owns PostgreSQL scheduler leases, provider budgets, parser policy, and orchestratorRequests.
type Store struct {
	pool     *pgxpool.Pool
	sections map[string][]string
}

func NewStore(pool *pgxpool.Pool) *Store {
	return &Store{pool: pool, sections: DefaultSections}
}

func (s *Store) EnsureSchema(ctx context.Context, ddl string) error {
	_, err := s.pool.Exec(ctx, ddl)
	return err
}

// ExpandSources resolves sourceIds + sectionIds into a deduplicated sorted list.
func (s *Store) ExpandSources(sourceIDs, sectionIDs []string) ([]string, error) {
	set := make(map[string]struct{})
	for _, id := range sourceIDs {
		if id != "" {
			set[id] = struct{}{}
		}
	}
	for _, sec := range sectionIDs {
		members, ok := s.sections[sec]
		if !ok {
			return nil, fmt.Errorf("%w: unknown sectionId %q", ErrValidation, sec)
		}
		for _, m := range members {
			set[m] = struct{}{}
		}
	}
	if len(set) == 0 {
		return nil, fmt.Errorf("%w: at least one sourceId or sectionId is required", ErrValidation)
	}
	out := make([]string, 0, len(set))
	for k := range set {
		out = append(out, k)
	}
	sort.Strings(out)
	return out, nil
}

// SubmitOrchestratorRequest implements Section 5 line 192:
// - Duplicate requestId with identical expanded sources + attemptPurpose/originOccurrenceId/recoveryChainId
//   returns 202 with original run and deduplicated=true (even if reason changed or run finished).
// - Duplicate requestId with changed sources/context OR missing/purged run returns 422 VALIDATION_ERROR.
// - Different requestId with full overlap attaches to the existing active run.
// - Different requestId with partial overlap schedules only the remaining non-active sources.
func (s *Store) SubmitOrchestratorRequest(ctx context.Context, req OrchestratorRunRequest) (OrchestratorRunResponse, error) {
	if req.RequestID == "" {
		return OrchestratorRunResponse{}, fmt.Errorf("%w: requestId is required", ErrValidation)
	}
	expanded, err := s.ExpandSources(req.SourceIDs, req.SectionIDs)
	if err != nil {
		return OrchestratorRunResponse{}, err
	}
	if req.AttemptPurpose == "" {
		req.AttemptPurpose = "scheduled"
	}

	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return OrchestratorRunResponse{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	// 1. Check existing orchestratorRequests entry by requestId.
	var (
		prevRunID          uuid.UUID
		prevSourcesRaw     []byte
		prevPurpose        string
		prevOrigin         string
		prevRecoveryChain  string
	)
	err = tx.QueryRow(ctx, `
		SELECT run_id, expanded_sources, attempt_purpose, origin_occurrence_id, recovery_chain_id
		FROM control.orchestrator_requests
		WHERE request_id = $1
		FOR UPDATE
	`, req.RequestID).Scan(&prevRunID, &prevSourcesRaw, &prevPurpose, &prevOrigin, &prevRecoveryChain)
	if err == nil {
		var prevSources []string
		_ = json.Unmarshal(prevSourcesRaw, &prevSources)
		if !reflect.DeepEqual(prevSources, expanded) ||
			prevPurpose != req.AttemptPurpose ||
			prevOrigin != req.OriginOccurrenceID ||
			prevRecoveryChain != req.RecoveryChainID {
			return OrchestratorRunResponse{}, fmt.Errorf("%w: requestId reused with different sources or context", ErrValidation)
		}
		// Must still exist in parser_runs history; purged run returns 422 VALIDATION_ERROR.
		run, err := loadRunTx(ctx, tx, prevRunID)
		if errors.Is(err, pgx.ErrNoRows) {
			return OrchestratorRunResponse{}, fmt.Errorf("%w: referenced run %s no longer in history", ErrValidation, prevRunID)
		}
		if err != nil {
			return OrchestratorRunResponse{}, err
		}
		return OrchestratorRunResponse{Run: run, Deduplicated: true}, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return OrchestratorRunResponse{}, err
	}

	// 2. Check active runs for full or partial source overlap.
	activeSources := make(map[string]uuid.UUID)
	rows, err := tx.Query(ctx, `SELECT run_id, sources FROM control.parser_runs WHERE status IN ('queued', 'running') ORDER BY created_at ASC`)
	if err != nil {
		return OrchestratorRunResponse{}, err
	}
	for rows.Next() {
		var (
			rid    uuid.UUID
			srcRaw []byte
		)
		if err := rows.Scan(&rid, &srcRaw); err != nil {
			rows.Close()
			return OrchestratorRunResponse{}, err
		}
		var srcs []string
		_ = json.Unmarshal(srcRaw, &srcs)
		for _, src := range srcs {
			if _, exists := activeSources[src]; !exists {
				activeSources[src] = rid
			}
		}
	}
	rows.Close()

	remaining := make([]string, 0, len(expanded))
	var overlappingRunID *uuid.UUID
	for _, src := range expanded {
		if rid, active := activeSources[src]; active {
			if overlappingRunID == nil {
				c := rid
				overlappingRunID = &c
			}
		} else {
			remaining = append(remaining, src)
		}
	}

	expJSON, _ := json.Marshal(expanded)

	// Full overlap with an existing active run -> bind this requestId to that active run.
	if len(remaining) == 0 && overlappingRunID != nil {
		run, err := loadRunTx(ctx, tx, *overlappingRunID)
		if err != nil {
			return OrchestratorRunResponse{}, err
		}
		_, err = tx.Exec(ctx, `
			INSERT INTO control.orchestrator_requests (
				request_id, run_id, expanded_sources, attempt_purpose,
				origin_occurrence_id, recovery_chain_id, reason
			) VALUES ($1,$2,$3,$4,$5,$6,$7)
		`, req.RequestID, run.ID, expJSON, req.AttemptPurpose, req.OriginOccurrenceID, req.RecoveryChainID, req.Reason)
		if err != nil {
			return OrchestratorRunResponse{}, err
		}
		if err := tx.Commit(ctx); err != nil {
			return OrchestratorRunResponse{}, err
		}
		return OrchestratorRunResponse{Run: run, Deduplicated: true}, nil
	}

	// Create a new run containing only the remaining (non-active) sources.
	newRunID := uuid.New()
	remJSON, _ := json.Marshal(remaining)
	_, err = tx.Exec(ctx, `
		INSERT INTO control.parser_runs (
			run_id, status, sources, attempt_purpose, origin_occurrence_id, recovery_chain_id, reason
		) VALUES ($1, 'queued', $2, $3, $4, $5, $6)
	`, newRunID, remJSON, req.AttemptPurpose, req.OriginOccurrenceID, req.RecoveryChainID, req.Reason)
	if err != nil {
		return OrchestratorRunResponse{}, err
	}
	_, err = tx.Exec(ctx, `
		INSERT INTO control.orchestrator_requests (
			request_id, run_id, expanded_sources, attempt_purpose,
			origin_occurrence_id, recovery_chain_id, reason
		) VALUES ($1,$2,$3,$4,$5,$6,$7)
	`, req.RequestID, newRunID, expJSON, req.AttemptPurpose, req.OriginOccurrenceID, req.RecoveryChainID, req.Reason)
	if err != nil {
		return OrchestratorRunResponse{}, err
	}

	if err := tx.Commit(ctx); err != nil {
		return OrchestratorRunResponse{}, err
	}
	return OrchestratorRunResponse{
		Run: ParserRun{
			ID:                 newRunID,
			Status:             "queued",
			Sources:            remaining,
			AttemptPurpose:     req.AttemptPurpose,
			OriginOccurrenceID: req.OriginOccurrenceID,
			RecoveryChainID:    req.RecoveryChainID,
			Reason:             req.Reason,
		},
		Deduplicated: false,
	}, nil
}

func (s *Store) CompleteRun(ctx context.Context, runID uuid.UUID, status string) error {
	_, err := s.pool.Exec(ctx, `
		UPDATE control.parser_runs SET status = $2, finished_at = NOW() WHERE run_id = $1
	`, runID, status)
	return err
}

func (s *Store) PurgeRun(ctx context.Context, runID uuid.UUID) error {
	_, err := s.pool.Exec(ctx, `DELETE FROM control.parser_runs WHERE run_id = $1`, runID)
	return err
}

// GetPolicy reads the current parser-control policy and revision.
func (s *Store) GetPolicy(ctx context.Context) (PolicySnapshot, error) {
	var p PolicySnapshot
	err := s.pool.QueryRow(ctx, `SELECT revision, policy FROM control.parser_policy WHERE id = 1`).
		Scan(&p.Revision, &p.Policy)
	return p, err
}

// UpdatePolicy enforces optimistic locking with expectedRevision (Section 5: 409 REVISION_CONFLICT).
func (s *Store) UpdatePolicy(ctx context.Context, expectedRevision int64, policy json.RawMessage) (PolicySnapshot, error) {
	var nextRev int64
	err := s.pool.QueryRow(ctx, `
		UPDATE control.parser_policy
		SET revision = revision + 1, policy = $2, updated_at = NOW()
		WHERE id = 1 AND revision = $1
		RETURNING revision
	`, expectedRevision, policy).Scan(&nextRev)
	if errors.Is(err, pgx.ErrNoRows) {
		return PolicySnapshot{}, ErrRevisionConflict
	}
	if err != nil {
		return PolicySnapshot{}, err
	}
	return PolicySnapshot{Revision: nextRev, Policy: policy}, nil
}

// AcquireSourceLease prevents two schedulers from owning the same source simultaneously (Stage 5).
func (s *Store) AcquireSourceLease(ctx context.Context, sourceID, ownerID string, ttl time.Duration) error {
	tag, err := s.pool.Exec(ctx, `
		INSERT INTO control.sources (source_id, owner_lease_id, lease_expires_at, updated_at)
		VALUES ($1, $2, NOW() + $3::interval, NOW())
		ON CONFLICT (source_id) DO UPDATE
		SET owner_lease_id = EXCLUDED.owner_lease_id,
		    lease_expires_at = EXCLUDED.lease_expires_at,
		    updated_at = NOW()
		WHERE control.sources.owner_lease_id IS NULL
		   OR control.sources.owner_lease_id = EXCLUDED.owner_lease_id
		   OR control.sources.lease_expires_at < NOW()
	`, sourceID, ownerID, fmt.Sprintf("%d milliseconds", ttl.Milliseconds()))
	if err != nil {
		return err
	}
	if tag.RowsAffected() == 0 {
		return ErrLeaseHeld
	}
	return nil
}

// ConsumeProviderBudget atomically debits 1 unit of daily provider budget, resetting on UTC day change.
func (s *Store) ConsumeProviderBudget(ctx context.Context, sourceID string, dailyBudget int, utcDay string) error {
	tag, err := s.pool.Exec(ctx, `
		INSERT INTO control.sources (source_id, daily_budget, daily_used, budget_day, updated_at)
		VALUES ($1, $2, 1, $3, NOW())
		ON CONFLICT (source_id) DO UPDATE
		SET daily_budget = $2,
		    daily_used = CASE WHEN control.sources.budget_day = $3 THEN control.sources.daily_used + 1 ELSE 1 END,
		    budget_day = $3,
		    updated_at = NOW()
		WHERE (control.sources.budget_day <> $3 AND $2 >= 1)
		   OR (control.sources.budget_day = $3 AND control.sources.daily_used < $2)
	`, sourceID, dailyBudget, utcDay)
	if err != nil {
		return err
	}
	if tag.RowsAffected() == 0 {
		return ErrBudgetExhausted
	}
	return nil
}

func loadRunTx(ctx context.Context, tx pgx.Tx, runID uuid.UUID) (ParserRun, error) {
	var (
		run    ParserRun
		srcRaw []byte
	)
	err := tx.QueryRow(ctx, `
		SELECT run_id, status, sources, attempt_purpose, origin_occurrence_id, recovery_chain_id, reason
		FROM control.parser_runs
		WHERE run_id = $1
	`, runID).Scan(&run.ID, &run.Status, &srcRaw, &run.AttemptPurpose, &run.OriginOccurrenceID, &run.RecoveryChainID, &run.Reason)
	if err != nil {
		return ParserRun{}, err
	}
	_ = json.Unmarshal(srcRaw, &run.Sources)
	return run, nil
}
