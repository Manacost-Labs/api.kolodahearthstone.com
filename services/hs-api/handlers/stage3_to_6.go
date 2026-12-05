package handlers

import (
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strconv"
	"strings"

	"github.com/google/uuid"
	"go.laravel.com/web"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/auth"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/battlegrounds"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/catalog"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/control"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/datasets"
	"github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo"
)

// BgMatchesHandler serves /v1/battlegrounds/matches, /{review_id}, and /{review_id}/replay.
type BgMatchesHandler struct {
	Store     battlegrounds.MatchLibraryStore
	IsEnabled func() bool
}

func (h *BgMatchesHandler) List(r *web.Request) *web.Response {
	if h.IsEnabled != nil && !h.IsEnabled() {
		return jsonDetailError(http.StatusNotFound, "Match library is unavailable")
	}
	q := r.URL.Query()
	var (
		buildPtr    *int64
		completePtr *bool
		limit       = 50
		offset      = 0
	)
	if q.Has("build") {
		v, err := strconv.ParseInt(q.Get("build"), 10, 64)
		if err != nil {
			return jsonValidationError("build", "must be an integer")
		}
		buildPtr = &v
	}
	if q.Has("complete") {
		v, err := strconv.ParseBool(q.Get("complete"))
		if err != nil {
			return jsonValidationError("complete", "must be a boolean")
		}
		completePtr = &v
	}
	if q.Has("limit") {
		v, err := strconv.Atoi(q.Get("limit"))
		if err != nil {
			return jsonValidationError("limit", "must be an integer")
		}
		limit = v
	}
	if q.Has("offset") {
		v, err := strconv.Atoi(q.Get("offset"))
		if err != nil {
			return jsonValidationError("offset", "must be an integer")
		}
		offset = v
	}
	filter, err := battlegrounds.ParseMatchesFilter(
		q.Get("hero"), q.Get("patch"), q.Get("tribe"), q.Get("archetype"), q.Get("day"),
		q.Has("hero"), q.Has("patch"), q.Has("tribe"), q.Has("archetype"), q.Has("day"),
		buildPtr, completePtr, limit, offset,
	)
	if err != nil {
		var valErr *battlegrounds.ValidationError
		if errors.As(err, &valErr) {
			return jsonValidationError(valErr.Field, valErr.Message)
		}
		return jsonDetailError(http.StatusUnprocessableEntity, err.Error())
	}

	items, total, err := h.Store.ListMatches(r, filter)
	if err != nil {
		return jsonDetailError(http.StatusServiceUnavailable, "Match library backend unavailable")
	}
	body, _ := json.Marshal(map[string]any{
		"data": items,
		"meta": map[string]any{
			"source_id": "firestone_bg_perfect_games",
			"count":     total,
			"limit":     limit,
			"offset":    offset,
		},
	})
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{
			"Content-Type":  []string{"application/json"},
			"Cache-Control": []string{PublicCacheControl},
			"X-HS-Build-ID": []string{buildinfo.BuildID},
		},
		Body: body,
	}
}

func (h *BgMatchesHandler) Detail(r *web.Request) *web.Response {
	if h.IsEnabled != nil && !h.IsEnabled() {
		return jsonDetailError(http.StatusNotFound, "Match library is unavailable")
	}
	id, err := uuid.Parse(r.PathValue("review_id"))
	if err != nil {
		return jsonValidationError("review_id", "must be a valid UUID")
	}
	detail, err := h.Store.GetMatch(r, id.String())
	if err != nil {
		return jsonDetailError(http.StatusServiceUnavailable, "Match library backend unavailable")
	}
	if detail == nil {
		return jsonDetailError(http.StatusNotFound, "Match is not in the library")
	}
	body, _ := json.Marshal(map[string]any{"data": detail})
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{
			"Content-Type":  []string{"application/json"},
			"Cache-Control": []string{PublicCacheControl},
			"X-HS-Build-ID": []string{buildinfo.BuildID},
		},
		Body: body,
	}
}

func (h *BgMatchesHandler) Replay(r *web.Request) *web.Response {
	if h.IsEnabled != nil && !h.IsEnabled() {
		return jsonDetailError(http.StatusNotFound, "Match library is unavailable")
	}
	id, err := uuid.Parse(r.PathValue("review_id"))
	if err != nil {
		return jsonValidationError("review_id", "must be a valid UUID")
	}
	rep, err := h.Store.GetReplay(r, id.String())
	if err != nil {
		return jsonDetailError(http.StatusServiceUnavailable, "Match library backend unavailable")
	}
	if rep == nil {
		return jsonDetailError(http.StatusNotFound, "Replay is not in the library")
	}
	etag := `"` + rep.SHA256 + `"`
	headers := make(http.Header)
	headers.Set("ETag", etag)
	headers.Set("Cache-Control", "public, max-age=3600")
	if matchesIfNoneMatch(r.Header.Get("If-None-Match"), etag) {
		return &web.Response{Status: http.StatusNotModified, Header: headers}
	}
	headers.Set("Content-Type", "application/zip")
	headers.Set("Content-Disposition", `attachment; filename="firestone-`+id.String()+`.zip"`)
	return &web.Response{Status: http.StatusOK, Header: headers, Body: rep.Content}
}

// RawDatasetsHandler serves GET/HEAD /datasets/{source_id}, /health, and /v1/health.
type RawDatasetsHandler struct {
	Store *datasets.Store
}

func (h *RawDatasetsHandler) GetOrHead(r *web.Request) *web.Response {
	sourceID := r.PathValue("source_id")
	res := h.Store.Get(sourceID)
	if !res.Found {
		return jsonDetailError(http.StatusNotFound, "Dataset not found")
	}
	if res.Unavailable {
		out := jsonDetailError(http.StatusServiceUnavailable, res.Reason)
		out.Header.Set("Retry-After", "60")
		out.Header.Set("Cache-Control", "no-store")
		if r.Method == http.MethodHead {
			out.Body = nil
		}
		return out
	}
	headers := make(http.Header)
	headers.Set("Content-Type", "application/json")
	headers.Set("Cache-Control", PublicCacheControl)
	headers.Set("ETag", res.ETag)
	headers.Set("Vary", "Accept-Encoding")
	if matchesIfNoneMatch(r.Header.Get("If-None-Match"), res.ETag) {
		return &web.Response{Status: http.StatusNotModified, Header: headers}
	}
	body := res.Body
	if r.Method == http.MethodHead {
		body = nil
	}
	return &web.Response{Status: http.StatusOK, Header: headers, Body: body}
}

func (h *RawDatasetsHandler) ProcessHealth(_ *web.Request) *web.Response {
	body, _ := json.Marshal(map[string]any{"status": "ok", "serving_ok": true, "build_id": buildinfo.BuildID})
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{"Content-Type": []string{"application/json"}, "Cache-Control": []string{"no-store"}},
		Body:   body,
	}
}

func (h *RawDatasetsHandler) V1Health(_ *web.Request) *web.Response {
	body, ageSec, _ := h.Store.HealthSnapshot()
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{
			"Content-Type":          []string{"application/json"},
			"Cache-Control":         []string{"no-store"},
			"X-Health-Snapshot-Age": []string{strconv.Itoa(ageSec)},
		},
		Body: body,
	}
}

// CatalogHandler serves /api/v1/cards, /api/v1/cards/{card_id}, /{card_id}/history, and admin override writes.
type CatalogHandler struct {
	Store     *catalog.Store
	AuthStore *auth.Store
}

func (h *CatalogHandler) List(r *web.Request) *web.Response {
	q := r.URL.Query().Get("q")
	mode := r.URL.Query().Get("mode")
	cards, err := h.Store.ListCards(r, q, mode, 100)
	if err != nil {
		return jsonDetailError(http.StatusServiceUnavailable, "Catalog backend unavailable")
	}
	body, _ := json.Marshal(map[string]any{"data": cards, "count": len(cards)})
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{"Content-Type": []string{"application/json"}, "Cache-Control": []string{PublicCacheControl}},
		Body:   body,
	}
}

func (h *CatalogHandler) History(r *web.Request) *web.Response {
	cardID := r.PathValue("card_id")
	versions, err := h.Store.GetCardHistory(r, cardID)
	if err != nil {
		return jsonDetailError(http.StatusServiceUnavailable, "Catalog backend unavailable")
	}
	body, _ := json.Marshal(map[string]any{"card_id": cardID, "versions": versions, "count": len(versions)})
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{"Content-Type": []string{"application/json"}, "Cache-Control": []string{PublicCacheControl}},
		Body:   body,
	}
}

func (h *CatalogHandler) ApplyOverride(r *web.Request) *web.Response {
	if h.AuthStore == nil {
		return jsonDetailError(http.StatusUnauthorized, "admin authentication required")
	}
	principal, err := h.AuthStore.AuthenticateAndDebit(r, auth.ExtractToken(r.Request), "admin")
	if err != nil {
		return authErrResponse(err)
	}
	cardID := r.PathValue("card_id")
	raw, _ := io.ReadAll(io.LimitReader(r.Body, 4096))
	var req struct {
		Field string `json:"field"`
		Value int    `json:"value"`
	}
	if err := json.Unmarshal(raw, &req); err != nil || req.Field == "" {
		return jsonDetailError(http.StatusUnprocessableEntity, "field and integer value required")
	}
	card, err := h.Store.ApplyManualOverride(r, cardID, req.Field, req.Value, principal.Name)
	if errors.Is(err, catalog.ErrCardNotFound) {
		return jsonDetailError(http.StatusNotFound, "Card not found")
	}
	if err != nil {
		return jsonDetailError(http.StatusUnprocessableEntity, err.Error())
	}
	body, _ := json.Marshal(map[string]any{"data": card})
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{"Content-Type": []string{"application/json"}, "Cache-Control": []string{"private, no-store"}},
		Body:   body,
	}
}

// ControlHandler serves /admin/parser-control/policy and /admin/orchestrator/parser-runs.
type ControlHandler struct {
	Store           *control.Store
	AuthStore       *auth.Store
	OrchestratorKey string
}

func (h *ControlHandler) UpdatePolicy(r *web.Request) *web.Response {
	if h.AuthStore == nil {
		return jsonDetailError(http.StatusUnauthorized, "admin authentication required")
	}
	if _, err := h.AuthStore.AuthenticateAndDebit(r, auth.ExtractToken(r.Request), "admin"); err != nil {
		return authErrResponse(err)
	}
	raw, _ := io.ReadAll(io.LimitReader(r.Body, 32*1024))
	var req struct {
		ExpectedRevision int64           `json:"expectedRevision"`
		Policy           json.RawMessage `json:"policy"`
	}
	if err := json.Unmarshal(raw, &req); err != nil || req.ExpectedRevision <= 0 || len(req.Policy) == 0 {
		return jsonDetailError(http.StatusUnprocessableEntity, "expectedRevision and policy are required")
	}
	snap, err := h.Store.UpdatePolicy(r, req.ExpectedRevision, req.Policy)
	if errors.Is(err, control.ErrRevisionConflict) {
		body, _ := json.Marshal(map[string]string{"code": "REVISION_CONFLICT", "detail": "expectedRevision is stale"})
		return &web.Response{
			Status: http.StatusConflict,
			Header: http.Header{"Content-Type": []string{"application/json"}, "Cache-Control": []string{"no-store"}},
			Body:   body,
		}
	}
	if err != nil {
		return jsonDetailError(http.StatusServiceUnavailable, err.Error())
	}
	body, _ := json.Marshal(snap)
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{"Content-Type": []string{"application/json"}, "Cache-Control": []string{"private, no-store"}},
		Body:   body,
	}
}

func (h *ControlHandler) SubmitOrchestratorRun(r *web.Request) *web.Response {
	if !h.validOrchestratorKey(r.Request) {
		return jsonDetailError(http.StatusUnauthorized, "orchestrator key required")
	}
	raw, _ := io.ReadAll(io.LimitReader(r.Body, 32*1024))
	var req control.OrchestratorRunRequest
	if err := json.Unmarshal(raw, &req); err != nil {
		return jsonDetailError(http.StatusUnprocessableEntity, "malformed JSON")
	}
	resp, err := h.Store.SubmitOrchestratorRequest(r, req)
	if errors.Is(err, control.ErrValidation) {
		body, _ := json.Marshal(map[string]string{"code": "VALIDATION_ERROR", "detail": err.Error()})
		return &web.Response{
			Status: http.StatusUnprocessableEntity,
			Header: http.Header{"Content-Type": []string{"application/json"}, "Cache-Control": []string{"no-store"}},
			Body:   body,
		}
	}
	if err != nil {
		return jsonDetailError(http.StatusServiceUnavailable, err.Error())
	}
	body, _ := json.Marshal(resp)
	return &web.Response{
		Status: http.StatusAccepted,
		Header: http.Header{"Content-Type": []string{"application/json"}, "Cache-Control": []string{"private, no-store"}},
		Body:   body,
	}
}

func (h *ControlHandler) validOrchestratorKey(r *http.Request) bool {
	if h.OrchestratorKey == "" {
		return false
	}
	supplied := auth.ExtractToken(r)
	return len(supplied) == len(h.OrchestratorKey) &&
		subtle.ConstantTimeCompare([]byte(supplied), []byte(h.OrchestratorKey)) == 1
}

func authErrResponse(err error) *web.Response {
	switch {
	case errors.Is(err, auth.ErrInsufficient):
		return jsonDetailError(http.StatusForbidden, err.Error())
	case errors.Is(err, auth.ErrQuotaExceeded):
		return jsonDetailError(http.StatusTooManyRequests, err.Error())
	default:
		return jsonDetailError(http.StatusUnauthorized, err.Error())
	}
}

func matchesIfNoneMatch(header, etag string) bool {
	if header == "" {
		return false
	}
	norm := strings.TrimPrefix(etag, "W/")
	for _, part := range strings.Split(header, ",") {
		c := strings.TrimPrefix(strings.TrimSpace(part), "W/")
		if c == "*" || c == norm {
			return true
		}
	}
	return false
}
