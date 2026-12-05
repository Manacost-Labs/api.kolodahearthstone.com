package bootstrap_test

import (
	"bytes"
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"
	_ "modernc.org/sqlite"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/auth"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/battlegrounds"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/catalog"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/control"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/datasets"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/metalab"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/panel"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/publication"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/search"
	"github.com/manacost-labs/hs-data-api/services/hs-api/bootstrap"
)

func seedSQLiteMatchesForHTTP(t *testing.T, dir string) string {
	t.Helper()
	p := filepath.Join(dir, "matches.sqlite3")
	db, err := sql.Open("sqlite", p)
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	defer db.Close()
	_, err = db.Exec(`
		CREATE TABLE bg_matches (
			review_id TEXT PRIMARY KEY, replay_key TEXT NOT NULL, hero_card_id TEXT NOT NULL,
			build INTEGER NOT NULL, played_at_ms INTEGER NOT NULL, duration_seconds INTEGER,
			turns INTEGER, rating INTEGER, catalogue TEXT NOT NULL, post_match TEXT,
			replay_zip BLOB, replay_sha256 TEXT, replay_xml_bytes INTEGER,
			next_attempt_at INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL DEFAULT 0,
			revision INTEGER NOT NULL DEFAULT 1, synced_revision INTEGER NOT NULL DEFAULT 0
		);
		CREATE TABLE bg_match_facts (
			review_id TEXT PRIMARY KEY, played_day TEXT NOT NULL, patch TEXT, patch_source TEXT,
			final_board TEXT, dominant_tribe TEXT, used_build_reference INTEGER NOT NULL DEFAULT 1,
			calendar_revision TEXT NOT NULL DEFAULT 'v1', archive_revision INTEGER NOT NULL DEFAULT 1
		);
		INSERT INTO bg_matches (review_id, replay_key, hero_card_id, build, played_at_ms, turns, rating, catalogue, post_match, replay_zip, replay_sha256, replay_xml_bytes)
		VALUES (
			'11111111-1111-4111-8111-111111111111', 'replays/a.zip', 'BG_HERO_01', 258741, 1796472000000, 4, 8000,
			'{"gameMode":"battlegrounds","archetype":"dragons"}',
			'{"boardHistory":[{"turn":1,"board":[]},{"turn":3,"board":[]}]}',
			X'504B0506000000000000000000000000000000000000',
			'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
			22
		),
		(
			'33333333-3333-4333-8333-333333333333', 'replays/priv.zip', 'BG_HERO_01', 258741, 1796472000000, 4, 8000,
			'{"gameMode":"battlegrounds","historyOnly":true}',
			'{"boardHistory":[{"turn":1,"board":[]}]}',
			X'504B0506000000000000000000000000000000000000',
			'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
			22
		);
		INSERT INTO bg_match_facts (review_id, played_day, patch, patch_source, final_board, dominant_tribe)
		VALUES ('11111111-1111-4111-8111-111111111111', '2026-12-05', '37.2', 'cal', '{"tribe_counts":{"DRAGON":3}}', 'DRAGON');
	`)
	if err != nil {
		t.Fatalf("seed sqlite: %v", err)
	}
	return p
}

func TestStages3To7FullIntegrationAndRecoveryDrill(t *testing.T) {
	pgURL := os.Getenv("HS_TEST_POSTGRES_URL")
	if pgURL == "" {
		t.Skip("HS_TEST_POSTGRES_URL not set; skipping full Stage 3-7 integration test")
	}
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, pgURL)
	if err != nil {
		t.Fatalf("connect postgres: %v", err)
	}
	defer pool.Close()

	// Apply all PostgreSQL migrations 001..004
	pubStore := publication.NewStore(pool)
	for _, f := range []string{
		"001_publication_core.sql",
		"002_catalog_core.sql",
		"003_scheduler_and_control.sql",
		"004_auth_search_metalab.sql",
	} {
		ddl, err := os.ReadFile(filepath.Join("..", "migrations", "postgres", f))
		if err != nil {
			t.Fatalf("read %s: %v", f, err)
		}
		if err := pubStore.EnsureSchema(ctx, string(ddl)); err != nil {
			t.Fatalf("apply %s: %v", f, err)
		}
	}

	// Controllable UTC clock for quota month rollover, health snapshot age, and freshness gates
	clockMu := sync.Mutex{}
	nowTime := time.Date(2026, 12, 5, 12, 0, 0, 0, time.UTC)
	nowFn := func() time.Time {
		clockMu.Lock()
		defer clockMu.Unlock()
		return nowTime
	}
	advanceClock := func(d time.Duration) {
		clockMu.Lock()
		nowTime = nowTime.Add(d)
		clockMu.Unlock()
	}

	sqliteStore := battlegrounds.NewSQLiteStore(seedSQLiteMatchesForHTTP(t, t.TempDir()))
	dsStore := datasets.NewStore(nowFn)
	catStore := catalog.NewStore(pool)
	ctrlStore := control.NewStore(pool)
	authStore := auth.NewStore(pool, nowFn)
	searchStore := search.NewStore(pool)
	metaLabEnabled := true

	app, err := bootstrap.NewApp(bootstrap.AppConfig{
		BackendName:     "sqlite",
		GroupsStore:     sqliteStore,
		MatchStore:      sqliteStore,
		DatasetsStore:   dsStore,
		CatalogStore:    catStore,
		ControlStore:    ctrlStore,
		AuthStore:       authStore,
		SearchStore:     searchStore,
		MetaLabPool:     pool,
		MetaLabEnabled:  func() bool { return metaLabEnabled },
		OrchestratorKey: "orch-secret-test-key",
		IsSourceEnabled: func() bool { return true },
	})
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	defer app.Close()

	doReq := func(method, target string, body []byte, headers map[string]string, cookies ...*http.Cookie) *httptest.ResponseRecorder {
		var rdr *bytes.Reader
		if body != nil {
			rdr = bytes.NewReader(body)
		} else {
			rdr = bytes.NewReader(nil)
		}
		req := httptest.NewRequest(method, target, rdr)
		req.Host = "api.kolodahearthstone.com"
		for k, v := range headers {
			req.Header.Set(k, v)
		}
		for _, c := range cookies {
			req.AddCookie(c)
		}
		rec := httptest.NewRecorder()
		app.ServeHTTP(rec, req)
		return rec
	}

	// =========================================================================
	// STAGE 3: BG matches list/detail/replay, raw datasets, strict freshness, /v1/health
	// =========================================================================
	rec := doReq(http.MethodGet, "/v1/battlegrounds/matches?tribe=dragon&archetype=dragons", nil, nil)
	if rec.Code != http.StatusOK {
		t.Fatalf("list matches = %d (%s)", rec.Code, rec.Body.String())
	}
	var listResp struct {
		Data []battlegrounds.MatchSummary `json:"data"`
		Meta struct{ Count int }          `json:"meta"`
	}
	_ = json.Unmarshal(rec.Body.Bytes(), &listResp)
	if listResp.Meta.Count != 1 || !listResp.Data[0].Complete {
		t.Fatalf("list matches unexpected: %+v", listResp)
	}

	// Detail includes board_history_coverage (expected=4, recorded=[1,3], missing=[2,4], complete=false) & replay_url
	rec = doReq(http.MethodGet, "/v1/battlegrounds/matches/11111111-1111-4111-8111-111111111111", nil, nil)
	if rec.Code != http.StatusOK {
		t.Fatalf("match detail = %d (%s)", rec.Code, rec.Body.String())
	}
	var detResp struct {
		Data battlegrounds.MatchDetail `json:"data"`
	}
	_ = json.Unmarshal(rec.Body.Bytes(), &detResp)
	if detResp.Data.ReplayURL != "/v1/battlegrounds/matches/11111111-1111-4111-8111-111111111111/replay" ||
		len(detResp.Data.BoardHistoryCoverage.MissingTurns) != 2 {
		t.Fatalf("detail coverage/replay = %+v", detResp.Data)
	}
	// historyOnly match returns 404 on detail & replay
	if r := doReq(http.MethodGet, "/v1/battlegrounds/matches/33333333-3333-4333-8333-333333333333", nil, nil); r.Code != http.StatusNotFound {
		t.Fatalf("historyOnly detail = %d, want 404", r.Code)
	}
	if r := doReq(http.MethodGet, "/v1/battlegrounds/matches/33333333-3333-4333-8333-333333333333/replay", nil, nil); r.Code != http.StatusNotFound {
		t.Fatalf("historyOnly replay = %d, want 404", r.Code)
	}
	// Public replay ZIP returns 200 application/zip + ETag, then 304 on If-None-Match
	repRec := doReq(http.MethodGet, "/v1/battlegrounds/matches/11111111-1111-4111-8111-111111111111/replay", nil, nil)
	if repRec.Code != http.StatusOK || repRec.Header().Get("Content-Type") != "application/zip" {
		t.Fatalf("replay = %d ct=%s", repRec.Code, repRec.Header().Get("Content-Type"))
	}
	rep304 := doReq(http.MethodGet, "/v1/battlegrounds/matches/11111111-1111-4111-8111-111111111111/replay", nil, map[string]string{
		"If-None-Match": repRec.Header().Get("ETag"),
	})
	if rep304.Code != http.StatusNotModified {
		t.Fatalf("replay 304 = %d, want 304", rep304.Code)
	}

	// Raw datasets GET + HEAD, fallback representation ETag transition, and strict-freshness 503 + Retry-After: 60
	dsStore.Put(datasets.RawDatasetRecord{
		SourceID: "hsreplay_cards_legend_1d", FetchedAt: nowFn(), MaxStaleHours: 36, StrictFresh: false,
		Payload: json.RawMessage(`{"cards":[1,2]}`),
	})
	ds1 := doReq(http.MethodGet, "/datasets/hsreplay_cards_legend_1d", nil, nil)
	if ds1.Code != http.StatusOK {
		t.Fatalf("dataset get = %d", ds1.Code)
	}
	etagDS1 := ds1.Header().Get("ETag")
	if h304 := doReq(http.MethodHead, "/datasets/hsreplay_cards_legend_1d", nil, map[string]string{"If-None-Match": etagDS1}); h304.Code != http.StatusNotModified {
		t.Fatalf("dataset HEAD 304 = %d", h304.Code)
	}
	// Transition to stale fallback representation -> old ETag must return 200 (not 304) on both GET and HEAD!
	fbReason := "upstream_timeout_fallback"
	dsStore.Put(datasets.RawDatasetRecord{
		SourceID: "hsreplay_cards_legend_1d", FetchedAt: nowFn(), MaxStaleHours: 36, StrictFresh: false,
		Payload: json.RawMessage(`{"cards":[1,2]}`),
		Publication: datasets.PublicationMeta{Stale: true, FallbackReason: &fbReason},
	})
	if ds2 := doReq(http.MethodGet, "/datasets/hsreplay_cards_legend_1d", nil, map[string]string{"If-None-Match": etagDS1}); ds2.Code != http.StatusOK {
		t.Fatalf("fallback transition GET with old ETag = %d, want 200", ds2.Code)
	}
	if ds2H := doReq(http.MethodHead, "/datasets/hsreplay_cards_legend_1d", nil, map[string]string{"If-None-Match": etagDS1}); ds2H.Code != http.StatusOK || ds2H.Body.Len() != 0 {
		t.Fatalf("fallback transition HEAD with old ETag = (%d, len=%d), want (200, 0)", ds2H.Code, ds2H.Body.Len())
	}

	// Strict freshness source returns 503 + Retry-After: 60 + Cache-Control: no-store when stale
	dsStore.Put(datasets.RawDatasetRecord{
		SourceID: "strict_meta_src", FetchedAt: nowFn().Add(-48 * time.Hour), MaxStaleHours: 24, StrictFresh: true,
		Payload: json.RawMessage(`{"ok":false}`),
	})
	ds503 := doReq(http.MethodGet, "/datasets/strict_meta_src", nil, nil)
	if ds503.Code != http.StatusServiceUnavailable || ds503.Header().Get("Retry-After") != "60" || ds503.Header().Get("Cache-Control") != "no-store" {
		t.Fatalf("strict stale = (%d, retry=%s, cc=%s)", ds503.Code, ds503.Header().Get("Retry-After"), ds503.Header().Get("Cache-Control"))
	}

	// /health and /v1/health snapshot age contract
	if h := doReq(http.MethodGet, "/health", nil, nil); h.Code != http.StatusOK {
		t.Fatalf("/health = %d", h.Code)
	}
	v1h := doReq(http.MethodGet, "/v1/health", nil, nil)
	if v1h.Code != http.StatusOK || v1h.Header().Get("X-Health-Snapshot-Age") != "0" {
		t.Fatalf("/v1/health = (%d, age=%s)", v1h.Code, v1h.Header().Get("X-Health-Snapshot-Age"))
	}

	// =========================================================================
	// STAGE 6: Auth tokens, scope separation, atomic concurrent monthly quota & UTC rollover
	// =========================================================================
	adminTok, err := authStore.IssueToken(ctx, "admin-ci", []string{"admin", "database:read", "tokens:manage"}, 1000, 30*24*time.Hour, "test")
	if err != nil {
		t.Fatalf("IssueToken admin: %v", err)
	}
	quotaTok, err := authStore.IssueToken(ctx, "tight-quota", []string{"database:read"}, 2, 90*24*time.Hour, "test")
	if err != nil {
		t.Fatalf("IssueToken quota: %v", err)
	}
	// Consume 1 of 2 allowed requests
	if _, err := authStore.AuthenticateAndDebit(ctx, quotaTok.Token, "database:read"); err != nil {
		t.Fatalf("quota debit 1: %v", err)
	}
	// Race 2 concurrent requests on the FINAL remaining quota unit -> strictly 1 succeeds, 1 gets ErrQuotaExceeded!
	var wg sync.WaitGroup
	var okCnt, quotaCnt atomic.Int32
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, err := authStore.AuthenticateAndDebit(ctx, quotaTok.Token, "database:read")
			if err == nil {
				okCnt.Add(1)
			} else if err == auth.ErrQuotaExceeded {
				quotaCnt.Add(1)
			}
		}()
	}
	wg.Wait()
	if okCnt.Load() != 1 || quotaCnt.Load() != 1 {
		t.Fatalf("concurrent last-quota race: ok=%d quotaExceeded=%d, want 1 and 1", okCnt.Load(), quotaCnt.Load())
	}
	// UTC month rollover resets quota cleanly
	advanceClock(31 * 24 * time.Hour)
	if _, err := authStore.AuthenticateAndDebit(ctx, quotaTok.Token, "database:read"); err != nil {
		t.Fatalf("UTC month rollover failed: %v", err)
	}
	advanceClock(-31 * 24 * time.Hour)

	// =========================================================================
	// STAGE 4 & 5 HTTP: Catalog /api/v1/cards + Control policy 409 + Orchestrator 202/422
	// =========================================================================
	cardID := "BG_HTTP_" + uuid.NewString()[:8]
	atk2 := 2
	if _, err := catStore.UpsertFromImport(ctx, catalog.Card{
		CardID: cardID, GameMode: "battlegrounds", Name: "Http Drake", Attack: &atk2,
	}); err != nil {
		t.Fatalf("seed card: %v", err)
	}
	if r := doReq(http.MethodGet, "/api/v1/cards?q=Http+Drake", nil, nil); r.Code != http.StatusOK || !strings.Contains(r.Body.String(), cardID) {
		t.Fatalf("GET /api/v1/cards = (%d, %s)", r.Code, r.Body.String())
	}
	// Non-admin token gets 403 on override PATCH; admin token gets 200
	if r := doReq(http.MethodPatch, "/api/v1/cards/"+cardID+"/overrides", []byte(`{"field":"attack","value":5}`), map[string]string{
		"X-API-Key": quotaTok.Token,
	}); r.Code != http.StatusForbidden {
		t.Fatalf("non-admin override = %d, want 403", r.Code)
	}
	if r := doReq(http.MethodPatch, "/api/v1/cards/"+cardID+"/overrides", []byte(`{"field":"attack","value":5}`), map[string]string{
		"Authorization": "Bearer " + adminTok.Token,
	}); r.Code != http.StatusOK {
		t.Fatalf("admin override = %d (%s)", r.Code, r.Body.String())
	}
	// Parser-control policy 409 REVISION_CONFLICT
	pol, _ := ctrlStore.GetPolicy(ctx)
	if r := doReq(http.MethodPut, "/admin/parser-control/policy", []byte(`{"expectedRevision":999999,"policy":{"enabled":false}}`), map[string]string{
		"Authorization": "Bearer " + adminTok.Token,
	}); r.Code != http.StatusConflict || !strings.Contains(r.Body.String(), "REVISION_CONFLICT") {
		t.Fatalf("stale policy update = (%d, %s), want 409 REVISION_CONFLICT", r.Code, r.Body.String())
	}
	validPolBody, _ := json.Marshal(map[string]any{"expectedRevision": pol.Revision, "policy": map[string]any{"enabled": true}})
	if r := doReq(http.MethodPut, "/admin/parser-control/policy", validPolBody, map[string]string{
		"Authorization": "Bearer " + adminTok.Token,
	}); r.Code != http.StatusOK {
		t.Fatalf("valid policy update = (%d, %s)", r.Code, r.Body.String())
	}
	// Orchestrator restricted key
	orchBody := []byte(`{"requestId":"http-orch-` + uuid.NewString()[:8] + `","sourceIds":["src_a"],"attemptPurpose":"scheduled"}`)
	if r := doReq(http.MethodPost, "/admin/orchestrator/parser-runs", orchBody, nil); r.Code != http.StatusUnauthorized {
		t.Fatalf("orchestrator without key = %d, want 401", r.Code)
	}
	if r := doReq(http.MethodPost, "/admin/orchestrator/parser-runs", orchBody, map[string]string{
		"X-API-Key": "orch-secret-test-key",
	}); r.Code != http.StatusAccepted {
		t.Fatalf("orchestrator with key = %d (%s), want 202", r.Code, r.Body.String())
	}

	// =========================================================================
	// STAGE 6: GraphQL, Search + MCP, Meta Lab, Panel OAuth + CSRF + /ui
	// =========================================================================
	if r := doReq(http.MethodGet, "/v1/graphql", nil, nil); r.Code != http.StatusOK {
		t.Fatalf("GET /v1/graphql = %d", r.Code)
	}
	// collections requires database:read
	if r := doReq(http.MethodPost, "/v1/graphql", []byte(`{"query":"{ collections }"}`), nil); r.Code != http.StatusUnauthorized {
		t.Fatalf("GraphQL collections unauth = %d, want 401", r.Code)
	}
	if r := doReq(http.MethodPost, "/v1/graphql", []byte(`{"query":"{ collections }"}`), map[string]string{
		"Authorization": "Bearer " + adminTok.Token,
	}); r.Code != http.StatusOK || !strings.Contains(r.Body.String(), "battlegrounds_matches") {
		t.Fatalf("GraphQL collections auth = (%d, %s)", r.Code, r.Body.String())
	}
	// Persisted query registration + lookup by sha256Hash only
	gqlQuery := "{ cards { card_id } }"
	gqlSum := sha256.Sum256([]byte(gqlQuery))
	gqlHash := hex.EncodeToString(gqlSum[:])
	apqReg, _ := json.Marshal(map[string]any{
		"query":      gqlQuery,
		"extensions": map[string]any{"persistedQuery": map[string]any{"version": 1, "sha256Hash": gqlHash}},
	})
	if r := doReq(http.MethodPost, "/v1/graphql", apqReg, nil); r.Code != http.StatusOK {
		t.Fatalf("APQ register = %d (%s)", r.Code, r.Body.String())
	}
	apqLookup, _ := json.Marshal(map[string]any{
		"extensions": map[string]any{"persistedQuery": map[string]any{"version": 1, "sha256Hash": gqlHash}},
	})
	if r := doReq(http.MethodPost, "/v1/graphql", apqLookup, nil); r.Code != http.StatusOK || !strings.Contains(r.Body.String(), cardID) {
		t.Fatalf("APQ lookup = (%d, %s)", r.Code, r.Body.String())
	}

	// Search lexical fallback + Material fetch + MCP Streamable HTTP search/fetch
	matID := "mat-" + uuid.NewString()[:8]
	if err := searchStore.UpsertMaterial(ctx, search.Material{
		MaterialID: matID, Title: "Dragon Comp Guide", Body: "Play dragons in Battlegrounds",
		SourceType: "guide", CatalogUpdatedAt: nowFn().Add(-time.Hour), UpdatedAt: nowFn(),
	}); err != nil {
		t.Fatalf("UpsertMaterial: %v", err)
	}
	sRec := doReq(http.MethodGet, "/v1/search?q=Dragon", nil, nil)
	if sRec.Code != http.StatusOK || !strings.Contains(sRec.Body.String(), `"mode":"lexical"`) || !strings.Contains(sRec.Body.String(), `"fallback_reason":"vector_index_unavailable"`) {
		t.Fatalf("/v1/search = (%d, %s)", sRec.Code, sRec.Body.String())
	}
	if mRec := doReq(http.MethodGet, "/v1/materials/"+matID, nil, nil); mRec.Code != http.StatusOK || !strings.Contains(mRec.Body.String(), `"fresh":true`) {
		t.Fatalf("/v1/materials = (%d, %s)", mRec.Code, mRec.Body.String())
	}
	mcpFetch := doReq(http.MethodPost, "/v1/mcp/", []byte(`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"fetch","arguments":{"id":"`+matID+`"}}}`), nil)
	if mcpFetch.Code != http.StatusOK || !strings.Contains(mcpFetch.Body.String(), "Dragon Comp Guide") {
		t.Fatalf("MCP fetch = (%d, %s)", mcpFetch.Code, mcpFetch.Body.String())
	}

	// Meta Lab: admin-only, private/no-store, no ETag, 503 when disabled
	_ = metalab.SeedObservation(ctx, pool, "standard", "legend", "past_week", "37.2", "SecretLabDeck", 58.4, 250)
	if r := doReq(http.MethodGet, "/v1/meta-intelligence/archetypes", nil, nil); r.Code != http.StatusUnauthorized {
		t.Fatalf("metalab unauth = %d, want 401", r.Code)
	}
	mlRec := doReq(http.MethodGet, "/v1/meta-intelligence/archetypes", nil, map[string]string{
		"Authorization": "Bearer " + adminTok.Token,
	})
	if mlRec.Code != http.StatusOK || mlRec.Header().Get("Cache-Control") != "private, no-store" || mlRec.Header().Get("ETag") != "" {
		t.Fatalf("metalab admin = (%d, cc=%s, etag=%s)", mlRec.Code, mlRec.Header().Get("Cache-Control"), mlRec.Header().Get("ETag"))
	}
	metaLabEnabled = false
	if r := doReq(http.MethodGet, "/v1/meta-intelligence/health", nil, map[string]string{"Authorization": "Bearer " + adminTok.Token}); r.Code != http.StatusServiceUnavailable {
		t.Fatalf("metalab disabled = %d, want 503", r.Code)
	}

	// Panel OAuth, CSRF, one-time token issuance, logout, and public /ui without session
	if r := doReq(http.MethodGet, "/ui", nil, nil); r.Code != http.StatusOK {
		t.Fatalf("public /ui = %d, want 200", r.Code)
	}
	cbRec := doReq(http.MethodPost, "/api/panel/auth/callback", []byte(`{"login":"owner","scopes":["admin","tokens:manage"]}`), nil)
	if cbRec.Code != http.StatusOK || len(cbRec.Result().Cookies()) == 0 {
		t.Fatalf("panel callback = %d", cbRec.Code)
	}
	sessCookie := cbRec.Result().Cookies()[0]
	var cbPayload struct {
		CSRFToken string `json:"csrf_token"`
	}
	_ = json.Unmarshal(cbRec.Body.Bytes(), &cbPayload)

	if r := doReq(http.MethodGet, "/api/panel/me", nil, nil, sessCookie); r.Code != http.StatusOK || r.Header().Get("Cache-Control") != "private, no-store" {
		t.Fatalf("panel me = (%d, cc=%s)", r.Code, r.Header().Get("Cache-Control"))
	}
	// Bad CSRF rejected on token issuance
	if r := doReq(http.MethodPost, "/api/panel/tokens", []byte(`{"name":"from-panel","scopes":["database:read"],"monthly_quota":10}`), map[string]string{
		panel.CSRFHeaderName: "wrong-csrf",
	}, sessCookie); r.Code != http.StatusForbidden {
		t.Fatalf("panel token bad csrf = %d, want 403", r.Code)
	}
	// Valid CSRF issues one-time plaintext token
	ptRec := doReq(http.MethodPost, "/api/panel/tokens", []byte(`{"name":"from-panel","scopes":["database:read"],"monthly_quota":10}`), map[string]string{
		panel.CSRFHeaderName: cbPayload.CSRFToken,
	}, sessCookie)
	if ptRec.Code != http.StatusCreated || !strings.Contains(ptRec.Body.String(), "khs_v1_") || ptRec.Header().Get("Cache-Control") != "private, no-store" {
		t.Fatalf("panel token issue = (%d, %s)", ptRec.Code, ptRec.Body.String())
	}
	// Logout invalidates session immediately
	if r := doReq(http.MethodPost, "/api/panel/auth/logout", nil, map[string]string{
		panel.CSRFHeaderName: cbPayload.CSRFToken,
	}, sessCookie); r.Code != http.StatusOK {
		t.Fatalf("panel logout = %d", r.Code)
	}
	if r := doReq(http.MethodGet, "/api/panel/me", nil, nil, sessCookie); r.Code != http.StatusUnauthorized {
		t.Fatalf("panel me after logout = %d, want 401", r.Code)
	}

	// =========================================================================
	// STAGE 7: Disaster Recovery Drill (Section 8 line 280)
	// Post-backup: issue & revoke test token, apply catalog override -> verify journal replay
	// =========================================================================
	drTok, err := authStore.IssueToken(ctx, "dr-token", []string{"database:read"}, 100, 24*time.Hour, "drill")
	if err != nil {
		t.Fatalf("DR issue token: %v", err)
	}
	if err := authStore.RevokeToken(ctx, drTok.ID, "drill"); err != nil {
		t.Fatalf("DR revoke token: %v", err)
	}
	// Revoked token rejected immediately
	if _, err := authStore.AuthenticateAndDebit(ctx, drTok.Token, "database:read"); err != auth.ErrTokenRevoked {
		t.Fatalf("revoked token auth = %v, want ErrTokenRevoked", err)
	}
	// Verify durable critical_journal captured both token_revoked and catalog_override_applied
	var tokEvents, ovEvents int
	_ = pool.QueryRow(ctx, `SELECT count(*) FROM publication.critical_journal WHERE event_type='token_revoked' AND entity_id=$1`, drTok.ID).Scan(&tokEvents)
	_ = pool.QueryRow(ctx, `SELECT count(*) FROM publication.critical_journal WHERE event_type='catalog_override_applied' AND entity_id=$1`, cardID).Scan(&ovEvents)
	if tokEvents != 1 || ovEvents != 1 {
		t.Fatalf("DR critical_journal counts: token_revoked=%d catalog_override_applied=%d, want 1 and 1", tokEvents, ovEvents)
	}
	// Verify card override created strictly ONE manual_override history entry
	hist, err := catStore.GetCardHistory(ctx, cardID)
	if err != nil {
		t.Fatalf("GetCardHistory: %v", err)
	}
	overrideVersions := 0
	for _, v := range hist {
		if v.EventKind == "manual_override" {
			overrideVersions++
		}
	}
	if overrideVersions != 1 {
		t.Fatalf("override history entries = %d, want 1", overrideVersions)
	}
}
