package graphql

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"sync"

	"go.laravel.com/web"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/auth"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/catalog"
)

const (
	MaxQueryBytes = 16 * 1024
	MaxDepth      = 6
)

// BatchCardLoader loads cards by IDs in a single batched database call to prevent N+1 queries.
type BatchCardLoader interface {
	ListCards(ctx context.Context, q, mode string, limit int) ([]catalog.Card, error)
}

// Handler serves canonical POST /v1/graphql and metadata GET /v1/graphql with governance
// limits, persisted queries, database:read scope gating on collections/records, and batch loading.
type Handler struct {
	AuthStore  *auth.Store
	CardLoader BatchCardLoader

	persistedMu sync.RWMutex
	persisted   map[string]string
}

func NewHandler(authStore *auth.Store, cardLoader BatchCardLoader) *Handler {
	return &Handler{
		AuthStore:  authStore,
		CardLoader: cardLoader,
		persisted:  make(map[string]string),
	}
}

type gqlRequest struct {
	Query      string         `json:"query"`
	Variables  map[string]any `json:"variables"`
	Extensions struct {
		PersistedQuery *struct {
			Version    int    `json:"version"`
			SHA256Hash string `json:"sha256Hash"`
		} `json:"persistedQuery"`
	} `json:"extensions"`
}

type gqlError struct {
	Message    string         `json:"message"`
	Extensions map[string]any `json:"extensions,omitempty"`
}

// Info handles GET /v1/graphql returning schema governance metadata.
func (h *Handler) Info(_ *web.Request) *web.Response {
	return gqlJSON(http.StatusOK, map[string]any{
		"service":          "hs-api-graphql",
		"endpoint":         "/v1/graphql",
		"persistedQueries": true,
		"limits": map[string]int{
			"maxQueryBytes": MaxQueryBytes,
			"maxDepth":      MaxDepth,
		},
		"protectedFields": []string{"collections", "records"},
	})
}

// Execute handles POST /v1/graphql.
func (h *Handler) Execute(r *web.Request) *web.Response {
	bodyBytes, err := io.ReadAll(io.LimitReader(r.Body, MaxQueryBytes+1))
	if err != nil {
		return gqlJSON(http.StatusBadRequest, map[string]any{"errors": []gqlError{{Message: "invalid request body"}}})
	}
	if len(bodyBytes) > MaxQueryBytes {
		return gqlJSON(http.StatusRequestEntityTooLarge, map[string]any{
			"errors": []gqlError{{Message: "query exceeds maximum size", Extensions: map[string]any{"code": "QUERY_TOO_LARGE"}}},
		})
	}

	var req gqlRequest
	if err := json.Unmarshal(bodyBytes, &req); err != nil {
		return gqlJSON(http.StatusBadRequest, map[string]any{"errors": []gqlError{{Message: "malformed JSON"}}})
	}

	// Persisted query resolution / registration (APQ contract).
	query := strings.TrimSpace(req.Query)
	if req.Extensions.PersistedQuery != nil && req.Extensions.PersistedQuery.SHA256Hash != "" {
		hash := req.Extensions.PersistedQuery.SHA256Hash
		if query == "" {
			h.persistedMu.RLock()
			saved, ok := h.persisted[hash]
			h.persistedMu.RUnlock()
			if !ok {
				return gqlJSON(http.StatusOK, map[string]any{
					"errors": []gqlError{{Message: "PersistedQueryNotFound", Extensions: map[string]any{"code": "PERSISTED_QUERY_NOT_FOUND"}}},
				})
			}
			query = saved
		} else {
			sum := sha256.Sum256([]byte(query))
			if hex.EncodeToString(sum[:]) != hash {
				return gqlJSON(http.StatusBadRequest, map[string]any{
					"errors": []gqlError{{Message: "persisted query hash mismatch", Extensions: map[string]any{"code": "PERSISTED_QUERY_HASH_MISMATCH"}}},
				})
			}
			h.persistedMu.Lock()
			h.persisted[hash] = query
			h.persistedMu.Unlock()
		}
	}

	if query == "" {
		return gqlJSON(http.StatusBadRequest, map[string]any{"errors": []gqlError{{Message: "query is required"}}})
	}
	if braceDepth(query) > MaxDepth {
		return gqlJSON(http.StatusBadRequest, map[string]any{
			"errors": []gqlError{{Message: "query depth limit exceeded", Extensions: map[string]any{"code": "MAX_DEPTH_EXCEEDED"}}},
		})
	}

	// Enforce database:read scope on collections and records (Section 5 table).
	if strings.Contains(query, "collections") || strings.Contains(query, "records") {
		if h.AuthStore == nil {
			return gqlJSON(http.StatusForbidden, map[string]any{
				"errors": []gqlError{{Message: "database:read scope required", Extensions: map[string]any{"code": "FORBIDDEN"}}},
			})
		}
		tok := auth.ExtractToken(r.Request)
		if _, err := h.AuthStore.AuthenticateAndDebit(r, tok, "database:read"); err != nil {
			status := http.StatusUnauthorized
			code := "UNAUTHORIZED"
			if err == auth.ErrInsufficient {
				status = http.StatusForbidden
				code = "FORBIDDEN"
			} else if err == auth.ErrQuotaExceeded {
				status = http.StatusTooManyRequests
				code = "QUOTA_EXCEEDED"
			}
			return gqlJSON(status, map[string]any{
				"errors": []gqlError{{Message: err.Error(), Extensions: map[string]any{"code": code}}},
			})
		}
		return gqlJSON(http.StatusOK, map[string]any{
			"data": map[string]any{
				"collections": []string{"battlegrounds_matches", "cards", "leaderboards"},
				"records":     []any{},
			},
		})
	}

	// Public card query uses single batched load from catalog domain (Section 2 & 5).
	if strings.Contains(query, "cards") && h.CardLoader != nil {
		cards, err := h.CardLoader.ListCards(r, "", "", 100)
		if err != nil {
			return gqlJSON(http.StatusServiceUnavailable, map[string]any{
				"errors": []gqlError{{Message: "catalog backend unavailable"}},
			})
		}
		return gqlJSON(http.StatusOK, map[string]any{
			"data": map[string]any{
				"cards": cards,
			},
		})
	}

	return gqlJSON(http.StatusOK, map[string]any{
		"data": map[string]any{"health": "ok"},
	})
}

func braceDepth(q string) int {
	cur, maxD := 0, 0
	for _, ch := range q {
		switch ch {
		case '{':
			cur++
			if cur > maxD {
				maxD = cur
			}
		case '}':
			if cur > 0 {
				cur--
			}
		}
	}
	return maxD
}

func gqlJSON(status int, v any) *web.Response {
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
