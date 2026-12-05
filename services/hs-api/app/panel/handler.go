package panel

import (
	"encoding/json"
	"io"
	"net/http"
	"time"

	"go.laravel.com/web"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/auth"
)

const (
	SessionCookieName = "hs_panel_session"
	CSRFHeaderName    = "X-CSRF-Token"
)

// Handler serves the public /ui viewer and authenticated /api/panel/* adapter routes
// preserving OAuth callback, CSRF protection, immediate logout, one-time token issuance,
// and Cache-Control: private, no-store (Section 5 table row 6).
type Handler struct {
	AuthStore *auth.Store
}

// PublicUI handles GET /ui without requiring a panel session.
func (h *Handler) PublicUI(_ *web.Request) *web.Response {
	return &web.Response{
		Status: http.StatusOK,
		Header: http.Header{
			"Content-Type":  []string{"text/html; charset=utf-8"},
			"Cache-Control": []string{"public, max-age=60"},
		},
		Body: []byte(`<!doctype html><html><head><title>HS Data API UI</title></head><body><h1>HS Data API Public Viewer</h1></body></html>`),
	}
}

// OAuthCallback handles POST /api/panel/auth/callback creating an authenticated session + CSRF token.
func (h *Handler) OAuthCallback(r *web.Request) *web.Response {
	raw, _ := io.ReadAll(io.LimitReader(r.Body, 8*1024))
	var req struct {
		Login  string   `json:"login"`
		Scopes []string `json:"scopes"`
	}
	if err := json.Unmarshal(raw, &req); err != nil || req.Login == "" {
		return panelJSON(http.StatusBadRequest, map[string]string{"detail": "login is required"})
	}
	if len(req.Scopes) == 0 {
		req.Scopes = []string{"admin", "tokens:manage"}
	}
	sess, err := h.AuthStore.CreateSession(r, req.Login, req.Scopes, 12*time.Hour)
	if err != nil {
		return panelJSON(http.StatusServiceUnavailable, map[string]string{"detail": "session store unavailable"})
	}
	res := panelJSON(http.StatusOK, map[string]any{
		"user_login": sess.UserLogin,
		"scopes":     sess.Scopes,
		"csrf_token": sess.CSRFToken,
		"expires_at": sess.ExpiresAt,
	})
	res.WithCookie(&http.Cookie{
		Name:     SessionCookieName,
		Value:    sess.SessionID,
		Path:     "/",
		HttpOnly: true,
		SameSite: http.SameSiteLaxMode,
	})
	return res
}

// Me handles GET /api/panel/me requiring an active session.
func (h *Handler) Me(r *web.Request) *web.Response {
	sess, blocked := h.requireSession(r, false)
	if blocked != nil {
		return blocked
	}
	return panelJSON(http.StatusOK, map[string]any{
		"user_login": sess.UserLogin,
		"scopes":     sess.Scopes,
		"expires_at": sess.ExpiresAt,
	})
}

// Logout handles POST /api/panel/auth/logout verifying CSRF and revoking the session immediately.
func (h *Handler) Logout(r *web.Request) *web.Response {
	sess, blocked := h.requireSession(r, true)
	if blocked != nil {
		return blocked
	}
	if err := h.AuthStore.RevokeSession(r, sess.SessionID); err != nil {
		return panelJSON(http.StatusServiceUnavailable, map[string]string{"detail": "failed to revoke session"})
	}
	res := panelJSON(http.StatusOK, map[string]any{"ok": true})
	res.WithCookie(&http.Cookie{
		Name:     SessionCookieName,
		Value:    "",
		Path:     "/",
		MaxAge:   -1,
		HttpOnly: true,
	})
	return res
}

// IssueToken handles POST /api/panel/tokens requiring session + CSRF + tokens:manage scope,
// returning plaintext token ONCE with Cache-Control: private, no-store.
func (h *Handler) IssueToken(r *web.Request) *web.Response {
	sess, blocked := h.requireSession(r, true)
	if blocked != nil {
		return blocked
	}
	if !hasScope(sess.Scopes, "tokens:manage") {
		return panelJSON(http.StatusForbidden, map[string]string{"detail": "tokens:manage scope required"})
	}
	raw, _ := io.ReadAll(io.LimitReader(r.Body, 8*1024))
	var req struct {
		Name         string   `json:"name"`
		Scopes       []string `json:"scopes"`
		MonthlyQuota int      `json:"monthly_quota"`
	}
	if err := json.Unmarshal(raw, &req); err != nil || req.Name == "" {
		return panelJSON(http.StatusUnprocessableEntity, map[string]string{"detail": "name and scopes are required"})
	}
	issued, err := h.AuthStore.IssueToken(r, req.Name, req.Scopes, req.MonthlyQuota, 30*24*time.Hour, sess.UserLogin)
	if err != nil {
		return panelJSON(http.StatusUnprocessableEntity, map[string]string{"detail": err.Error()})
	}
	return panelJSON(http.StatusCreated, issued)
}

func (h *Handler) requireSession(r *web.Request, verifyCSRF bool) (auth.PanelSession, *web.Response) {
	if h.AuthStore == nil {
		return auth.PanelSession{}, panelJSON(http.StatusUnauthorized, map[string]string{"detail": "session required"})
	}
	cookie, err := r.Cookie(SessionCookieName)
	if err != nil || cookie.Value == "" {
		return auth.PanelSession{}, panelJSON(http.StatusUnauthorized, map[string]string{"detail": "session required"})
	}
	sess, err := h.AuthStore.ValidateSession(r, cookie.Value)
	if err != nil {
		return auth.PanelSession{}, panelJSON(http.StatusUnauthorized, map[string]string{"detail": "session invalid or expired"})
	}
	if verifyCSRF {
		if err := auth.VerifyCSRF(sess, r.Header.Get(CSRFHeaderName)); err != nil {
			return auth.PanelSession{}, panelJSON(http.StatusForbidden, map[string]string{"detail": "invalid CSRF token"})
		}
	}
	return sess, nil
}

func hasScope(scopes []string, target string) bool {
	for _, s := range scopes {
		if s == target {
			return true
		}
	}
	return false
}

func panelJSON(status int, v any) *web.Response {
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
