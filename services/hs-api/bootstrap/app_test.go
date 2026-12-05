package bootstrap_test

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/battlegrounds"
	"github.com/manacost-labs/hs-data-api/services/hs-api/bootstrap"
)

type dynamicStore struct {
	muFn func(ctx context.Context, filter battlegrounds.GroupsFilter) (battlegrounds.GroupsResult, error)
}

func (d *dynamicStore) QueryGroups(ctx context.Context, filter battlegrounds.GroupsFilter) (battlegrounds.GroupsResult, error) {
	return d.muFn(ctx, filter)
}

func ptr(s string) *string { return &s }

func apiReq(method, target string) *http.Request {
	req := httptest.NewRequest(method, target, nil)
	req.Host = "api.kolodahearthstone.com"
	return req
}

func TestRoutesPrefixHealthAndHead405(t *testing.T) {
	var storeCalls atomic.Int32
	store := &dynamicStore{
		muFn: func(_ context.Context, _ battlegrounds.GroupsFilter) (battlegrounds.GroupsResult, error) {
			storeCalls.Add(1)
			return battlegrounds.GroupsResult{
				Groups:   []battlegrounds.MatchGroup{},
				Revision: "rev-empty",
			}, nil
		},
	}

	app, err := bootstrap.NewApp(bootstrap.AppConfig{
		BackendName:     "sqlite",
		GroupsStore:     store,
		IsSourceEnabled: func() bool { return true },
	})
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	defer app.Close()

	// 1. /up returns 200
	rec := httptest.NewRecorder()
	app.ServeHTTP(rec, apiReq(http.MethodGet, "/up"))
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /up = %d, want 200", rec.Code)
	}

	// 2. /v1/battlegrounds/matches/groups returns 200 with exact empty JSON []
	rec = httptest.NewRecorder()
	app.ServeHTTP(rec, apiReq(http.MethodGet, "/v1/battlegrounds/matches/groups"))
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /v1/battlegrounds/matches/groups = %d, want 200", rec.Code)
	}
	wantBody := `{"data":[],"meta":{"count":0,"timezone":"Europe/Warsaw"}}`
	if rec.Body.String() != wantBody {
		t.Fatalf("body = %q, want %q", rec.Body.String(), wantBody)
	}
	if storeCalls.Load() != 1 {
		t.Fatalf("expected 1 store call, got %d", storeCalls.Load())
	}

	// 3. /api/v1/battlegrounds/matches/groups returns 404 (APIPrefix is /v1, not /api)
	rec = httptest.NewRecorder()
	app.ServeHTTP(rec, apiReq(http.MethodGet, "/api/v1/battlegrounds/matches/groups"))
	if rec.Code != http.StatusNotFound {
		t.Fatalf("GET /api/v1/battlegrounds/matches/groups = %d, want 404", rec.Code)
	}

	// 4. HEAD /v1/battlegrounds/matches/groups returns 405 with Allow: GET and empty body BEFORE touching DB
	rec = httptest.NewRecorder()
	app.ServeHTTP(rec, apiReq(http.MethodHead, "/v1/battlegrounds/matches/groups"))
	if rec.Code != http.StatusMethodNotAllowed {
		t.Fatalf("HEAD status = %d, want 405", rec.Code)
	}
	if rec.Header().Get("Allow") != "GET" {
		t.Fatalf("HEAD Allow = %q, want GET", rec.Header().Get("Allow"))
	}
	if rec.Body.Len() != 0 {
		t.Fatalf("HEAD body len = %d, want 0", rec.Body.Len())
	}
	if storeCalls.Load() != 1 {
		t.Fatalf("HEAD must not hit store; storeCalls = %d", storeCalls.Load())
	}
}

func TestConditionalRequestsPublishRollbackAndDisabled(t *testing.T) {
	// Implements the exact 4-row table in Section 4:
	// 1. Snapshot A -> 200 (complete=0, ETag A) -> repeat with If-None-Match A -> 304
	// 2. Publish Snapshot B (late ZIP) -> If-None-Match A -> 200 (complete=1, ETag B) -> repeat with B -> 304
	// 3. Rollback to Snapshot A -> If-None-Match B -> 200 (complete=0, ETag A) -> repeat with A -> 304
	// 4. Source disabled with stale ETag A -> 404 (never 304)
	snapA := battlegrounds.GroupsResult{
		Revision: "snap-A:gen=1",
		Groups: []battlegrounds.MatchGroup{{
			PlayedDay: ptr("2026-12-05"), Patch: ptr("37.2"), Build: 258741,
			DominantTribe: ptr("DRAGON"), Total: 1, Complete: 0,
		}},
	}
	snapB := battlegrounds.GroupsResult{
		Revision: "snap-B:gen=2",
		Groups: []battlegrounds.MatchGroup{{
			PlayedDay: ptr("2026-12-05"), Patch: ptr("37.2"), Build: 258741,
			DominantTribe: ptr("DRAGON"), Total: 1, Complete: 1,
		}},
	}
	snapARollback := battlegrounds.GroupsResult{
		Revision: "snap-A:gen=3",
		Groups:   snapA.Groups,
	}

	current := snapA
	enabled := true
	store := &dynamicStore{
		muFn: func(_ context.Context, _ battlegrounds.GroupsFilter) (battlegrounds.GroupsResult, error) {
			return current, nil
		},
	}

	app, err := bootstrap.NewApp(bootstrap.AppConfig{
		BackendName:     "clickhouse",
		GroupsStore:     store,
		IsSourceEnabled: func() bool { return enabled },
	})
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	defer app.Close()

	doGet := func(ifNoneMatch string) *httptest.ResponseRecorder {
		req := apiReq(http.MethodGet, "/v1/battlegrounds/matches/groups?tribe=beast")
		if ifNoneMatch != "" {
			req.Header.Set("If-None-Match", ifNoneMatch)
		}
		rec := httptest.NewRecorder()
		app.ServeHTTP(rec, req)
		return rec
	}

	// Row 1: Snapshot A
	r1 := doGet("")
	if r1.Code != http.StatusOK {
		t.Fatalf("r1 status = %d, want 200", r1.Code)
	}
	etagA := r1.Header().Get("ETag")
	if etagA == "" {
		t.Fatal("expected non-empty ETag A")
	}
	if r1.Header().Get("Vary") != "Accept-Encoding" {
		t.Fatalf("Vary = %q, want Accept-Encoding", r1.Header().Get("Vary"))
	}
	var payload battlegrounds.GroupsResponse
	if err := json.Unmarshal(r1.Body.Bytes(), &payload); err != nil || payload.Data[0].Complete != 0 {
		t.Fatalf("r1 body = %s, want complete=0", r1.Body.String())
	}

	r1Cached := doGet(etagA)
	if r1Cached.Code != http.StatusNotModified || r1Cached.Body.Len() != 0 {
		t.Fatalf("r1 repeat = (%d, len=%d), want (304, 0)", r1Cached.Code, r1Cached.Body.Len())
	}

	// Row 2: Publish B with late ZIP, client sends ETag A
	current = snapB
	r2 := doGet(etagA)
	if r2.Code != http.StatusOK {
		t.Fatalf("r2 status = %d, want 200", r2.Code)
	}
	etagB := r2.Header().Get("ETag")
	if etagB == "" || etagB == etagA {
		t.Fatalf("expected new ETag B != %s, got %s", etagA, etagB)
	}
	if err := json.Unmarshal(r2.Body.Bytes(), &payload); err != nil || payload.Data[0].Complete != 1 {
		t.Fatalf("r2 body = %s, want complete=1", r2.Body.String())
	}
	r2Cached := doGet(etagB)
	if r2Cached.Code != http.StatusNotModified {
		t.Fatalf("r2 repeat = %d, want 304", r2Cached.Code)
	}

	// Row 3: Rollback to A (new generation 3), client sends ETag B
	current = snapARollback
	r3 := doGet(etagB)
	if r3.Code != http.StatusOK {
		t.Fatalf("r3 rollback status = %d, want 200", r3.Code)
	}
	etagA3 := r3.Header().Get("ETag")
	if err := json.Unmarshal(r3.Body.Bytes(), &payload); err != nil || payload.Data[0].Complete != 0 {
		t.Fatalf("r3 body = %s, want complete=0", r3.Body.String())
	}
	r3Cached := doGet(etagA3)
	if r3Cached.Code != http.StatusNotModified {
		t.Fatalf("r3 repeat = %d, want 304", r3Cached.Code)
	}

	// Row 4: Source disabled, client sends stale ETag -> 404 (not 304)
	enabled = false
	r4 := doGet(etagA3)
	if r4.Code != http.StatusNotFound {
		t.Fatalf("r4 disabled status = %d, want 404", r4.Code)
	}
}

func TestRequestTimeoutDBFailureAndReadiness(t *testing.T) {
	// 1. Timeout propagation to store context
	slowStore := &dynamicStore{
		muFn: func(ctx context.Context, _ battlegrounds.GroupsFilter) (battlegrounds.GroupsResult, error) {
			select {
			case <-ctx.Done():
				return battlegrounds.GroupsResult{}, ctx.Err()
			case <-time.After(500 * time.Millisecond):
				return battlegrounds.GroupsResult{}, nil
			}
		},
	}
	appTimeout, err := bootstrap.NewApp(bootstrap.AppConfig{
		BackendName:     "clickhouse",
		GroupsStore:     slowStore,
		IsSourceEnabled: func() bool { return true },
		RequestTimeout:  30 * time.Millisecond,
	})
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	defer appTimeout.Close()

	rec := httptest.NewRecorder()
	appTimeout.ServeHTTP(rec, apiReq(http.MethodGet, "/v1/battlegrounds/matches/groups"))
	if rec.Code != http.StatusGatewayTimeout && rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("timeout status = %d, want 504 or 503", rec.Code)
	}

	// 2. DB failure returns 503 and readiness fails with 503
	brokenStore := &dynamicStore{
		muFn: func(_ context.Context, _ battlegrounds.GroupsFilter) (battlegrounds.GroupsResult, error) {
			return battlegrounds.GroupsResult{}, errors.New("connection refused")
		},
	}
	appBroken, err := bootstrap.NewApp(bootstrap.AppConfig{
		BackendName:     "clickhouse",
		GroupsStore:     brokenStore,
		IsSourceEnabled: func() bool { return true },
	})
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	defer appBroken.Close()

	rec = httptest.NewRecorder()
	appBroken.ServeHTTP(rec, apiReq(http.MethodGet, "/v1/battlegrounds/matches/groups"))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("broken db status = %d, want 503", rec.Code)
	}
	if rec.Header().Get("Cache-Control") != "no-store" {
		t.Fatalf("broken db Cache-Control = %q, want no-store", rec.Header().Get("Cache-Control"))
	}

	rec = httptest.NewRecorder()
	appBroken.ServeHTTP(rec, apiReq(http.MethodGet, "/internal/ready/bg-matches"))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("readiness broken db status = %d, want 503", rec.Code)
	}

	// 3. Healthy readiness returns 200 with build info and revision
	okStore := &dynamicStore{
		muFn: func(_ context.Context, _ battlegrounds.GroupsFilter) (battlegrounds.GroupsResult, error) {
			return battlegrounds.GroupsResult{
				Groups:   []battlegrounds.MatchGroup{{Build: 258741, Total: 2, Complete: 1}},
				Revision: "ch:test:gen=1",
			}, nil
		},
	}
	appOK, err := bootstrap.NewApp(bootstrap.AppConfig{
		BackendName:     "clickhouse",
		GroupsStore:     okStore,
		IsSourceEnabled: func() bool { return true },
	})
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	defer appOK.Close()

	rec = httptest.NewRecorder()
	appOK.ServeHTTP(rec, apiReq(http.MethodGet, "/internal/ready/bg-matches"))
	if rec.Code != http.StatusOK {
		t.Fatalf("readiness ok status = %d, want 200 (body=%s)", rec.Code, rec.Body.String())
	}
}
