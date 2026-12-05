package metalab

import (
	"context"
	"encoding/json"
	"net/http"

	"github.com/jackc/pgx/v5/pgxpool"
	"go.laravel.com/web"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/auth"
)

// Observation is a private research row in metalab.observations (never exposed publicly).
type Observation struct {
	Archetype string  `json:"archetype"`
	Winrate   float64 `json:"winrate"`
	Games     int     `json:"games"`
}

// Handler serves /v1/meta-intelligence/* strictly gated by feature flag + admin scope,
// always private/no-store with no public ETag, and strictly read-only.
type Handler struct {
	Pool      *pgxpool.Pool
	AuthStore *auth.Store
	Enabled   func() bool
}

func (h *Handler) guard(r *web.Request) *web.Response {
	if h.Enabled != nil && !h.Enabled() {
		return privateJSON(http.StatusServiceUnavailable, map[string]string{"detail": "Meta Intelligence Lab is disabled"})
	}
	if h.AuthStore == nil {
		return privateJSON(http.StatusUnauthorized, map[string]string{"detail": "admin authentication required"})
	}
	tok := auth.ExtractToken(r.Request)
	if _, err := h.AuthStore.AuthenticateAndDebit(r, tok, "admin"); err != nil {
		status := http.StatusUnauthorized
		if err == auth.ErrInsufficient {
			status = http.StatusForbidden
		} else if err == auth.ErrQuotaExceeded {
			status = http.StatusTooManyRequests
		}
		return privateJSON(status, map[string]string{"detail": err.Error()})
	}
	return nil
}

// Health handles GET /v1/meta-intelligence/health (read-only; never triggers collection).
func (h *Handler) Health(r *web.Request) *web.Response {
	if blocked := h.guard(r); blocked != nil {
		return blocked
	}
	var count int
	if h.Pool != nil {
		_ = h.Pool.QueryRow(r, `SELECT count(*) FROM metalab.snapshots`).Scan(&count)
	}
	state := "incomplete"
	if count > 0 {
		state = "ok"
	}
	return privateJSON(http.StatusOK, map[string]any{
		"state":          state,
		"snapshot_count": count,
		"mode":           "internal_preview",
		"schema_version": 1,
	})
}

// Archetypes handles GET /v1/meta-intelligence/archetypes.
func (h *Handler) Archetypes(r *web.Request) *web.Response {
	if blocked := h.guard(r); blocked != nil {
		return blocked
	}
	rows, err := h.Pool.Query(r, `
		SELECT archetype, winrate, games
		FROM metalab.observations
		ORDER BY games DESC, archetype ASC
		LIMIT 100
	`)
	if err != nil {
		return privateJSON(http.StatusServiceUnavailable, map[string]string{"detail": "metalab storage unavailable"})
	}
	defer rows.Close()

	data := make([]Observation, 0)
	for rows.Next() {
		var o Observation
		if err := rows.Scan(&o.Archetype, &o.Winrate, &o.Games); err != nil {
			return privateJSON(http.StatusServiceUnavailable, map[string]string{"detail": "scan error"})
		}
		data = append(data, o)
	}
	return privateJSON(http.StatusOK, map[string]any{
		"data":  data,
		"total": len(data),
	})
}

// SeedObservation inserts a private research observation for integration tests.
func SeedObservation(ctx context.Context, pool *pgxpool.Pool, format, rank, period, patch, archetype string, winrate float64, games int) error {
	var snapID int64
	err := pool.QueryRow(ctx, `
		INSERT INTO metalab.snapshots (source_id, format, rank, period, patch)
		VALUES ('metalab_fixture', $1, $2, $3, $4)
		RETURNING id
	`, format, rank, period, patch).Scan(&snapID)
	if err != nil {
		return err
	}
	_, err = pool.Exec(ctx, `
		INSERT INTO metalab.observations (snapshot_id, archetype, winrate, games)
		VALUES ($1, $2, $3, $4)
	`, snapID, archetype, winrate, games)
	return err
}

func privateJSON(status int, v any) *web.Response {
	b, _ := json.Marshal(v)
	return &web.Response{
		Status: status,
		Header: http.Header{
			"Content-Type":  []string{"application/json"},
			"Cache-Control": []string{"private, no-store"},
		},
		Body: b,
	}
}
