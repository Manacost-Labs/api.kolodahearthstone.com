package search

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"go.laravel.com/web"
)

// Material represents one searchable document mirroring hub.unified_search.
type Material struct {
	MaterialID       string    `json:"material_id"`
	Title            string    `json:"title"`
	Body             string    `json:"body"`
	CardID           *string   `json:"card_id,omitempty"`
	SourceType       string    `json:"source_type"`
	CatalogUpdatedAt time.Time `json:"catalog_updated_at"`
	UpdatedAt        time.Time `json:"updated_at"`
	Fresh            bool      `json:"fresh"`
}

// Store queries PostgreSQL search.materials with lexical ranking fallback.
type Store struct {
	pool *pgxpool.Pool
}

func NewStore(pool *pgxpool.Pool) *Store {
	return &Store{pool: pool}
}

func (s *Store) UpsertMaterial(ctx context.Context, m Material) error {
	_, err := s.pool.Exec(ctx, `
		INSERT INTO search.materials (material_id, title, body, card_id, source_type, catalog_updated_at, updated_at)
		VALUES ($1,$2,$3,$4,$5,$6,$7)
		ON CONFLICT (material_id) DO UPDATE SET
			title = EXCLUDED.title,
			body = EXCLUDED.body,
			card_id = EXCLUDED.card_id,
			source_type = EXCLUDED.source_type,
			catalog_updated_at = EXCLUDED.catalog_updated_at,
			updated_at = EXCLUDED.updated_at
	`, m.MaterialID, m.Title, m.Body, m.CardID, m.SourceType, m.CatalogUpdatedAt.UTC(), m.UpdatedAt.UTC())
	return err
}

func (s *Store) SearchLexical(ctx context.Context, q string, limit int) ([]Material, error) {
	if limit <= 0 || limit > 50 {
		limit = 20
	}
	rows, err := s.pool.Query(ctx, `
		SELECT material_id, title, body, card_id, source_type, catalog_updated_at, updated_at
		FROM search.materials
		WHERE lower(title) LIKE '%' || lower($1) || '%'
		   OR lower(body) LIKE '%' || lower($1) || '%'
		ORDER BY (CASE WHEN lower(title) LIKE '%' || lower($1) || '%' THEN 0 ELSE 1 END), material_id ASC
		LIMIT $2
	`, q, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	out := make([]Material, 0)
	for rows.Next() {
		var m Material
		if err := rows.Scan(&m.MaterialID, &m.Title, &m.Body, &m.CardID, &m.SourceType, &m.CatalogUpdatedAt, &m.UpdatedAt); err != nil {
			return nil, err
		}
		m.Fresh = !m.UpdatedAt.Before(m.CatalogUpdatedAt)
		out = append(out, m)
	}
	return out, rows.Err()
}

func (s *Store) FetchMaterial(ctx context.Context, materialID string) (*Material, error) {
	var m Material
	err := s.pool.QueryRow(ctx, `
		SELECT material_id, title, body, card_id, source_type, catalog_updated_at, updated_at
		FROM search.materials
		WHERE material_id = $1
	`, materialID).Scan(&m.MaterialID, &m.Title, &m.Body, &m.CardID, &m.SourceType, &m.CatalogUpdatedAt, &m.UpdatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	m.Fresh = !m.UpdatedAt.Before(m.CatalogUpdatedAt)
	return &m, nil
}

// Handler serves /v1/search, /v1/materials/{material_id}, and Streamable HTTP POST /v1/mcp/.
type Handler struct {
	Store       *Store
	VectorReady func() bool
}

func (h *Handler) Search(r *web.Request) *web.Response {
	q := strings.TrimSpace(r.URL.Query().Get("q"))
	if q == "" {
		return noStoreJSON(http.StatusUnprocessableEntity, map[string]string{"detail": "q is required"})
	}
	items, err := h.Store.SearchLexical(r, q, 20)
	if err != nil {
		return noStoreJSON(http.StatusServiceUnavailable, map[string]string{"detail": "search backend unavailable"})
	}
	mode := "hybrid"
	var fallbackReason *string
	if h.VectorReady == nil || !h.VectorReady() {
		mode = "lexical"
		r := "vector_index_unavailable"
		fallbackReason = &r
	}
	return noStoreJSON(http.StatusOK, map[string]any{
		"data": items,
		"meta": map[string]any{
			"count":           len(items),
			"mode":            mode,
			"fallback_reason": fallbackReason,
		},
	})
}

func (h *Handler) GetMaterial(r *web.Request) *web.Response {
	id := r.PathValue("material_id")
	m, err := h.Store.FetchMaterial(r, id)
	if err != nil {
		return noStoreJSON(http.StatusServiceUnavailable, map[string]string{"detail": "search backend unavailable"})
	}
	if m == nil {
		return noStoreJSON(http.StatusNotFound, map[string]string{"detail": "Material not found"})
	}
	return noStoreJSON(http.StatusOK, map[string]any{"data": m})
}

// MCP implements Streamable HTTP JSON-RPC 2.0 at POST /v1/mcp/ with search & fetch tools.
func (h *Handler) MCP(r *web.Request) *web.Response {
	raw, err := io.ReadAll(io.LimitReader(r.Body, 64*1024))
	if err != nil {
		return noStoreJSON(http.StatusBadRequest, map[string]any{"error": "invalid body"})
	}
	var rpc struct {
		JSONRPC string          `json:"jsonrpc"`
		ID      any             `json:"id"`
		Method  string          `json:"method"`
		Params  json.RawMessage `json:"params"`
	}
	if err := json.Unmarshal(raw, &rpc); err != nil {
		return noStoreJSON(http.StatusBadRequest, map[string]any{"jsonrpc": "2.0", "error": map[string]any{"code": -32700, "message": "parse error"}})
	}

	switch rpc.Method {
	case "initialize":
		return noStoreJSON(http.StatusOK, map[string]any{
			"jsonrpc": "2.0",
			"id":      rpc.ID,
			"result": map[string]any{
				"protocolVersion": "2025-03-26",
				"serverInfo":      map[string]string{"name": "hs-api-mcp", "version": "1.0.0"},
				"capabilities":    map[string]any{"tools": map[string]any{}},
			},
		})
	case "tools/list":
		return noStoreJSON(http.StatusOK, map[string]any{
			"jsonrpc": "2.0",
			"id":      rpc.ID,
			"result": map[string]any{
				"tools": []map[string]any{
					{"name": "search", "description": "Search Hearthstone materials"},
					{"name": "fetch", "description": "Fetch one material by material_id"},
				},
			},
		})
	case "tools/call":
		var call struct {
			Name      string         `json:"name"`
			Arguments map[string]any `json:"arguments"`
		}
		_ = json.Unmarshal(rpc.Params, &call)
		switch call.Name {
		case "search":
			q, _ := call.Arguments["query"].(string)
			items, err := h.Store.SearchLexical(r, q, 10)
			if err != nil {
				return noStoreJSON(http.StatusOK, map[string]any{"jsonrpc": "2.0", "id": rpc.ID, "error": map[string]any{"code": -32000, "message": err.Error()}})
			}
			txt, _ := json.Marshal(items)
			return noStoreJSON(http.StatusOK, map[string]any{
				"jsonrpc": "2.0", "id": rpc.ID,
				"result": map[string]any{"content": []map[string]string{{"type": "text", "text": string(txt)}}},
			})
		case "fetch":
			id, _ := call.Arguments["id"].(string)
			m, err := h.Store.FetchMaterial(r, id)
			if err != nil || m == nil {
				return noStoreJSON(http.StatusOK, map[string]any{"jsonrpc": "2.0", "id": rpc.ID, "error": map[string]any{"code": -32004, "message": "material not found"}})
			}
			txt, _ := json.Marshal(m)
			return noStoreJSON(http.StatusOK, map[string]any{
				"jsonrpc": "2.0", "id": rpc.ID,
				"result": map[string]any{"content": []map[string]string{{"type": "text", "text": string(txt)}}},
			})
		default:
			return noStoreJSON(http.StatusOK, map[string]any{"jsonrpc": "2.0", "id": rpc.ID, "error": map[string]any{"code": -32601, "message": "unknown tool"}})
		}
	default:
		return noStoreJSON(http.StatusOK, map[string]any{"jsonrpc": "2.0", "id": rpc.ID, "error": map[string]any{"code": -32601, "message": "method not found"}})
	}
}

func noStoreJSON(status int, v any) *web.Response {
	b, _ := json.Marshal(v)
	return &web.Response{
		Status: status,
		Header: http.Header{
			"Content-Type":  []string{"application/json"},
			"Cache-Control": []string{"no-store"},
		},
		Body: b,
	}
}
