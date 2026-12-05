package handlers

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"

	"go.laravel.com/web"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/battlegrounds"
	"github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo"
)

// PublicCacheControl matches the current FastAPI public cache policy.
const PublicCacheControl = "public, max-age=300, stale-while-revalidate=600"

// BgMatchesGroupsHandler serves GET /v1/battlegrounds/matches/groups with exact FastAPI
// parity, explicit HEAD 405, and snapshot-consistent conditional ETag handling.
type BgMatchesGroupsHandler struct {
	Store     battlegrounds.GroupsStore
	IsEnabled func() bool
}

// MethodNotAllowedHead rejects HEAD requests on /v1/battlegrounds/matches/groups before
// touching any database or cache, matching FastAPI's 405 + Allow: GET + empty body contract.
func (h *BgMatchesGroupsHandler) MethodNotAllowedHead(_ *web.Request) *web.Response {
	res := web.Abort(http.StatusMethodNotAllowed)
	res.Body = nil
	res.Header.Set("Allow", "GET")
	res.Header.Set("X-HS-Build-ID", buildinfo.BuildID)
	return res
}

// Index handles GET /v1/battlegrounds/matches/groups.
func (h *BgMatchesGroupsHandler) Index(r *web.Request) *web.Response {
	// 1. Check source availability BEFORE any 304/cache decision (Section 4 table row 4).
	if h.IsEnabled != nil && !h.IsEnabled() {
		return jsonDetailError(http.StatusNotFound, "Match library is unavailable")
	}

	// 2. Validate query parameters strictly matching FastAPI's 422 contract.
	q := r.URL.Query()
	filter, err := battlegrounds.ParseGroupsFilter(
		q.Get("day"), q.Get("patch"), q.Get("tribe"),
		q.Has("day"), q.Has("patch"), q.Has("tribe"),
	)
	if err != nil {
		var valErr *battlegrounds.ValidationError
		if errors.As(err, &valErr) {
			return jsonValidationError(valErr.Field, valErr.Message)
		}
		return jsonDetailError(http.StatusUnprocessableEntity, err.Error())
	}

	if h.Store == nil {
		return jsonDetailError(http.StatusServiceUnavailable, "Match groups store is unavailable")
	}

	// 3. Query backend with request context so HTTP timeouts / cancellations propagate to DB driver.
	result, err := h.Store.QueryGroups(r, filter)
	if err != nil {
		if r.Err() != nil {
			return jsonDetailError(http.StatusGatewayTimeout, "Request timed out")
		}
		return jsonDetailError(http.StatusServiceUnavailable, "Match groups backend unavailable")
	}

	groups := result.Groups
	if groups == nil {
		groups = make([]battlegrounds.MatchGroup, 0)
	}
	payload := battlegrounds.GroupsResponse{
		Data: groups,
		Meta: battlegrounds.GroupsMeta{
			Count:    len(groups),
			Timezone: battlegrounds.Timezone,
		},
	}

	// Marshal deterministically using fixed struct field order so bytes match FastAPI exactly
	// (compact JSON, no trailing newline) and ETag is deterministic even past 1 MiB.
	body, err := json.Marshal(payload)
	if err != nil {
		return jsonDetailError(http.StatusInternalServerError, "Failed to encode response")
	}

	sum := sha256.Sum256(append(append([]byte(result.Revision), 0), body...))
	etag := `"` + hex.EncodeToString(sum[:16]) + `"`

	headers := make(http.Header)
	headers.Set("Content-Type", "application/json")
	headers.Set("Cache-Control", PublicCacheControl)
	headers.Set("ETag", etag)
	headers.Set("Vary", "Accept-Encoding")
	headers.Set("X-HS-Build-ID", buildinfo.BuildID)

	res := &web.Response{
		Status: http.StatusOK,
		Header: headers,
		Body:   body,
	}
	return res
}

func jsonDetailError(status int, detail string) *web.Response {
	body, _ := json.Marshal(struct {
		Detail string `json:"detail"`
	}{Detail: detail})
	return &web.Response{
		Status: status,
		Header: http.Header{
			"Content-Type":  []string{"application/json"},
			"Cache-Control": []string{"no-store"},
			"X-HS-Build-ID": []string{buildinfo.BuildID},
		},
		Body: body,
	}
}

func jsonValidationError(field, msg string) *web.Response {
	type detailItem struct {
		Loc  []string `json:"loc"`
		Msg  string   `json:"msg"`
		Type string   `json:"type"`
	}
	body, _ := json.Marshal(struct {
		Detail []detailItem `json:"detail"`
	}{
		Detail: []detailItem{
			{
				Loc:  []string{"query", field},
				Msg:  msg,
				Type: "value_error",
			},
		},
	})
	return &web.Response{
		Status: http.StatusUnprocessableEntity,
		Header: http.Header{
			"Content-Type":  []string{"application/json"},
			"Cache-Control": []string{"no-store"},
			"X-HS-Build-ID": []string{buildinfo.BuildID},
		},
		Body: body,
	}
}
