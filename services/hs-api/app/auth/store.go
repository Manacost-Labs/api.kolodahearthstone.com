package auth

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"sort"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

const TokenPrefix = "khs_v1"

var (
	tokenPattern = regexp.MustCompile(`^khs_v1_([A-Za-z0-9_-]{12})_([A-Za-z0-9_-]{40,64})$`)
	validScopes  = map[string]struct{}{
		"database:read": {},
		"admin":         {},
		"tokens:manage": {},
	}

	ErrInvalidToken   = errors.New("auth: invalid or missing API token")
	ErrTokenRevoked   = errors.New("auth: API token has been revoked")
	ErrTokenExpired   = errors.New("auth: API token has expired")
	ErrInsufficient   = errors.New("auth: insufficient scope")
	ErrQuotaExceeded  = errors.New("auth: monthly API token quota exceeded")
	ErrInvalidScope   = errors.New("auth: unsupported scope")
	ErrSessionInvalid = errors.New("auth: session invalid or expired")
	ErrCSRFInvalid    = errors.New("auth: invalid CSRF token")
)

// Principal represents an authenticated API token identity.
type Principal struct {
	ID                 string
	Name               string
	Scopes             map[string]struct{}
	ExpiresAt          time.Time
	RateLimitPerMinute int
	MonthlyQuota       int
}

func (p Principal) HasScope(scope string) bool {
	_, ok := p.Scopes[scope]
	return ok
}

// IssuedToken is returned ONCE upon creation (plaintext token is never stored).
type IssuedToken struct {
	ID                 string    `json:"id"`
	Name               string    `json:"name"`
	Token              string    `json:"token"`
	Scopes             []string  `json:"scopes"`
	RateLimitPerMinute int       `json:"rate_limit_per_minute"`
	MonthlyQuota       int       `json:"monthly_quota"`
	ExpiresAt          time.Time `json:"expires_at"`
}

// PanelSession holds authenticated OAuth panel session state and CSRF token.
type PanelSession struct {
	SessionID string    `json:"session_id"`
	UserLogin string    `json:"user_login"`
	Scopes    []string  `json:"scopes"`
	CSRFToken string    `json:"csrf_token"`
	ExpiresAt time.Time `json:"expires_at"`
}

// Store owns PostgreSQL API tokens, atomic monthly quotas, and panel sessions.
type Store struct {
	pool  *pgxpool.Pool
	nowFn func() time.Time
}

func NewStore(pool *pgxpool.Pool, nowFn func() time.Time) *Store {
	if nowFn == nil {
		nowFn = func() time.Time { return time.Now().UTC() }
	}
	return &Store{pool: pool, nowFn: nowFn}
}

func (s *Store) EnsureSchema(ctx context.Context, ddl string) error {
	_, err := s.pool.Exec(ctx, ddl)
	return err
}

// DigestToken computes SHA-256 hex digest matching app/api_tokens.py::_digest_token.
func DigestToken(token string) string {
	sum := sha256.Sum256([]byte(token))
	return hex.EncodeToString(sum[:])
}

// ExtractToken reads Bearer Authorization or X-API-Key headers matching FastAPI precedence.
func ExtractToken(r *http.Request) string {
	if authz := strings.TrimSpace(r.Header.Get("Authorization")); authz != "" {
		parts := strings.SplitN(authz, " ", 2)
		if len(parts) == 2 && strings.EqualFold(parts[0], "Bearer") {
			return strings.TrimSpace(parts[1])
		}
	}
	return strings.TrimSpace(r.Header.Get("X-API-Key"))
}

// IssueToken creates a new khs_v1 token, stores only its SHA-256 hash, and returns plaintext once.
func (s *Store) IssueToken(
	ctx context.Context,
	name string,
	scopes []string,
	monthlyQuota int,
	ttl time.Duration,
	createdBy string,
) (IssuedToken, error) {
	normScopes, err := normalizeScopes(scopes)
	if err != nil {
		return IssuedToken{}, err
	}
	if ttl <= 0 {
		ttl = 30 * 24 * time.Hour
	}
	id := randomURLToken(9)      // 12 base64url chars
	secret := randomURLToken(33) // 44 base64url chars
	plaintext := fmt.Sprintf("%s_%s_%s", TokenPrefix, id, secret)
	hash := DigestToken(plaintext)
	expires := s.nowFn().UTC().Add(ttl)

	_, err = s.pool.Exec(ctx, `
		INSERT INTO auth.api_tokens (id, name, token_hash, scopes, monthly_quota, expires_at, created_by)
		VALUES ($1, $2, $3, $4, $5, $6, $7)
	`, id, name, hash, normScopes, monthlyQuota, expires, createdBy)
	if err != nil {
		return IssuedToken{}, err
	}
	return IssuedToken{
		ID:                 id,
		Name:               name,
		Token:              plaintext,
		Scopes:             normScopes,
		RateLimitPerMinute: 120,
		MonthlyQuota:       monthlyQuota,
		ExpiresAt:          expires,
	}, nil
}

// RevokeToken immediately revokes a token and writes a durable critical_journal event.
func (s *Store) RevokeToken(ctx context.Context, tokenID, revokedBy string) error {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	tag, err := tx.Exec(ctx, `
		UPDATE auth.api_tokens
		SET revoked_at = $2, revoked_by = $3
		WHERE id = $1 AND revoked_at IS NULL
	`, tokenID, s.nowFn().UTC(), revokedBy)
	if err != nil {
		return err
	}
	if tag.RowsAffected() == 0 {
		return ErrInvalidToken
	}

	payload, _ := json.Marshal(map[string]string{"revoked_by": revokedBy})
	if _, err := tx.Exec(ctx, `
		INSERT INTO publication.critical_journal (event_type, entity_id, payload)
		VALUES ('token_revoked', $1, $2)
	`, tokenID, payload); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

// AuthenticateAndDebit validates token format, hash, revocation, expiry, required scope,
// and atomically debits 1 call from auth.api_token_usage_monthly for the current UTC month.
// Under concurrency on the final allowed request, strictly one goroutine succeeds and the other
// receives ErrQuotaExceeded.
func (s *Store) AuthenticateAndDebit(ctx context.Context, rawToken, requiredScope string) (Principal, error) {
	if !tokenPattern.MatchString(rawToken) {
		return Principal{}, ErrInvalidToken
	}
	now := s.nowFn().UTC()
	hash := DigestToken(rawToken)

	var (
		p         Principal
		scopesArr []string
		revokedAt *time.Time
	)
	err := s.pool.QueryRow(ctx, `
		SELECT id, name, scopes, expires_at, revoked_at, rate_limit_per_minute, monthly_quota
		FROM auth.api_tokens
		WHERE token_hash = $1
	`, hash).Scan(&p.ID, &p.Name, &scopesArr, &p.ExpiresAt, &revokedAt, &p.RateLimitPerMinute, &p.MonthlyQuota)
	if errors.Is(err, pgx.ErrNoRows) {
		return Principal{}, ErrInvalidToken
	}
	if err != nil {
		return Principal{}, err
	}
	if revokedAt != nil {
		return Principal{}, ErrTokenRevoked
	}
	if !p.ExpiresAt.After(now) {
		return Principal{}, ErrTokenExpired
	}

	p.Scopes = make(map[string]struct{}, len(scopesArr))
	for _, sc := range scopesArr {
		p.Scopes[sc] = struct{}{}
	}
	if requiredScope != "" && !p.HasScope(requiredScope) {
		return Principal{}, ErrInsufficient
	}

	// Atomic UTC-month quota debit (0 means unlimited).
	monthUTC := now.Format("2006-01")
	if p.MonthlyQuota > 0 {
		tag, err := s.pool.Exec(ctx, `
			INSERT INTO auth.api_token_usage_monthly (token_id, month_utc, request_count, last_request_at)
			VALUES ($1, $2, 1, $3)
			ON CONFLICT (token_id, month_utc) DO UPDATE
			SET request_count = auth.api_token_usage_monthly.request_count + 1,
			    last_request_at = EXCLUDED.last_request_at
			WHERE auth.api_token_usage_monthly.request_count < $4
		`, p.ID, monthUTC, now, p.MonthlyQuota)
		if err != nil {
			return Principal{}, err
		}
		if tag.RowsAffected() == 0 {
			return Principal{}, ErrQuotaExceeded
		}
	}
	return p, nil
}

// CreateSession issues a new panel OAuth session with a cryptographically random CSRF token.
func (s *Store) CreateSession(ctx context.Context, userLogin string, scopes []string, ttl time.Duration) (PanelSession, error) {
	if ttl <= 0 {
		ttl = 12 * time.Hour
	}
	sess := PanelSession{
		SessionID: randomURLToken(24),
		UserLogin: userLogin,
		Scopes:    scopes,
		CSRFToken: randomURLToken(24),
		ExpiresAt: s.nowFn().UTC().Add(ttl),
	}
	_, err := s.pool.Exec(ctx, `
		INSERT INTO auth.panel_sessions (session_id, user_login, scopes, csrf_token, expires_at)
		VALUES ($1, $2, $3, $4, $5)
	`, sess.SessionID, sess.UserLogin, sess.Scopes, sess.CSRFToken, sess.ExpiresAt)
	if err != nil {
		return PanelSession{}, err
	}
	return sess, nil
}

// ValidateSession verifies session existence, non-revocation, and expiry.
func (s *Store) ValidateSession(ctx context.Context, sessionID string) (PanelSession, error) {
	if sessionID == "" {
		return PanelSession{}, ErrSessionInvalid
	}
	var (
		sess      PanelSession
		revokedAt *time.Time
	)
	err := s.pool.QueryRow(ctx, `
		SELECT session_id, user_login, scopes, csrf_token, expires_at, revoked_at
		FROM auth.panel_sessions
		WHERE session_id = $1
	`, sessionID).Scan(&sess.SessionID, &sess.UserLogin, &sess.Scopes, &sess.CSRFToken, &sess.ExpiresAt, &revokedAt)
	if errors.Is(err, pgx.ErrNoRows) || err != nil {
		return PanelSession{}, ErrSessionInvalid
	}
	if revokedAt != nil || !sess.ExpiresAt.After(s.nowFn().UTC()) {
		return PanelSession{}, ErrSessionInvalid
	}
	return sess, nil
}

// VerifyCSRF compares the supplied CSRF header in constant time against the session CSRF token.
func VerifyCSRF(sess PanelSession, supplied string) error {
	if supplied == "" || subtle.ConstantTimeCompare([]byte(sess.CSRFToken), []byte(supplied)) != 1 {
		return ErrCSRFInvalid
	}
	return nil
}

// RevokeSession immediately logs out a session and records a durable critical_journal event.
func (s *Store) RevokeSession(ctx context.Context, sessionID string) error {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	_, err = tx.Exec(ctx, `
		UPDATE auth.panel_sessions SET revoked_at = $2 WHERE session_id = $1 AND revoked_at IS NULL
	`, sessionID, s.nowFn().UTC())
	if err != nil {
		return err
	}
	_, _ = tx.Exec(ctx, `
		INSERT INTO publication.critical_journal (event_type, entity_id, payload)
		VALUES ('session_revoked', $1, '{}'::jsonb)
	`, sessionID)
	return tx.Commit(ctx)
}

func normalizeScopes(scopes []string) ([]string, error) {
	set := make(map[string]struct{})
	for _, s := range scopes {
		s = strings.TrimSpace(s)
		if s == "" {
			continue
		}
		if _, ok := validScopes[s]; !ok {
			return nil, fmt.Errorf("%w: %s", ErrInvalidScope, s)
		}
		set[s] = struct{}{}
	}
	if len(set) == 0 {
		return nil, ErrInvalidScope
	}
	out := make([]string, 0, len(set))
	for s := range set {
		out = append(out, s)
	}
	sort.Strings(out)
	return out, nil
}

func randomURLToken(numBytes int) string {
	b := make([]byte, numBytes)
	_, _ = rand.Read(b)
	return base64.RawURLEncoding.EncodeToString(b)
}
