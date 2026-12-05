package routes

import (
	"net/http"
	"time"

	"go.laravel.com/middleware"
	"go.laravel.com/routing"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/graphql"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/metalab"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/panel"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/search"
	"github.com/manacost-labs/hs-data-api/services/hs-api/handlers"
)

// Handlers aggregates optional route-family handlers across Stages 2–6.
type Handlers struct {
	BgGroups    *handlers.BgMatchesGroupsHandler
	BgMatches   *handlers.BgMatchesHandler
	RawDatasets *handlers.RawDatasetsHandler
	Catalog     *handlers.CatalogHandler
	Control     *handlers.ControlHandler
	GraphQL     *graphql.Handler
	Search      *search.Handler
	MetaLab     *metalab.Handler
	Panel       *panel.Handler
	Readiness   *handlers.ReadinessProbe
}

// RegisterAPI mounts /v1 routes onto the Laravel Go API router (Routes.APIPrefix = "/v1").
func RegisterAPI(route *routing.Router, h Handlers, reqTimeout time.Duration) {
	scoped := route
	if reqTimeout > 0 {
		scoped = scoped.Timeout(reqTimeout)
	}

	// Stage 2 pilot: GET /v1/battlegrounds/matches/groups + explicit HEAD 405
	if h.BgGroups != nil {
		scoped.
			Middleware(middleware.CacheHeaders{
				Public: true,
				MaxAge: 5 * time.Minute,
				ETag:   true,
			}).
			Match([]string{http.MethodGet}, "/battlegrounds/matches/groups", h.BgGroups.Index)
		scoped.Match([]string{http.MethodHead}, "/battlegrounds/matches/groups", h.BgGroups.MethodNotAllowedHead)
	}

	// Stage 3: remaining Battlegrounds match routes
	if h.BgMatches != nil {
		scoped.Match([]string{http.MethodGet}, "/battlegrounds/matches", h.BgMatches.List)
		scoped.Match([]string{http.MethodGet}, "/battlegrounds/matches/{review_id}", h.BgMatches.Detail)
		scoped.Match([]string{http.MethodGet}, "/battlegrounds/matches/{review_id}/replay", h.BgMatches.Replay)
	}

	// Stage 3: /v1/health
	if h.RawDatasets != nil {
		scoped.Match([]string{http.MethodGet}, "/health", h.RawDatasets.V1Health)
	}

	// Stage 6: GraphQL
	if h.GraphQL != nil {
		scoped.Match([]string{http.MethodGet}, "/graphql", h.GraphQL.Info)
		scoped.Match([]string{http.MethodPost}, "/graphql", h.GraphQL.Execute)
	}

	// Stage 6: Search & MCP Streamable HTTP
	if h.Search != nil {
		scoped.Match([]string{http.MethodGet}, "/search", h.Search.Search)
		scoped.Match([]string{http.MethodGet}, "/materials/{material_id}", h.Search.GetMaterial)
		scoped.Match([]string{http.MethodPost}, "/mcp/", h.Search.MCP)
	}

	// Stage 6: Closed Meta Intelligence Lab (admin-gated, private/no-store)
	if h.MetaLab != nil {
		scoped.Match([]string{http.MethodGet}, "/meta-intelligence/health", h.MetaLab.Health)
		scoped.Match([]string{http.MethodGet}, "/meta-intelligence/archetypes", h.MetaLab.Archetypes)
	}
}

// RegisterBare mounts non-/v1 routes preserving exact legacy prefixes (/health, /datasets,
// /api/v1 catalog, /admin, /api/panel, /ui, and /internal/ready/*).
func RegisterBare(route *routing.Router, h Handlers) {
	if h.Readiness != nil {
		route.Match([]string{http.MethodGet}, "/internal/ready/bg-matches", h.Readiness.Check)
	}
	if h.RawDatasets != nil {
		route.Match([]string{http.MethodGet}, "/health", h.RawDatasets.ProcessHealth)
		route.Match([]string{http.MethodGet, http.MethodHead}, "/datasets/{source_id}", h.RawDatasets.GetOrHead)
	}
	if h.Catalog != nil {
		route.Match([]string{http.MethodGet}, "/api/v1/cards", h.Catalog.List)
		route.Match([]string{http.MethodGet}, "/api/v1/cards/{card_id}/history", h.Catalog.History)
		route.Match([]string{http.MethodPatch}, "/api/v1/cards/{card_id}/overrides", h.Catalog.ApplyOverride)
	}
	if h.Control != nil {
		route.Match([]string{http.MethodPut}, "/admin/parser-control/policy", h.Control.UpdatePolicy)
		route.Match([]string{http.MethodPost}, "/admin/orchestrator/parser-runs", h.Control.SubmitOrchestratorRun)
	}
	if h.Panel != nil {
		route.Match([]string{http.MethodGet}, "/ui", h.Panel.PublicUI)
		route.Match([]string{http.MethodPost}, "/api/panel/auth/callback", h.Panel.OAuthCallback)
		route.Match([]string{http.MethodGet}, "/api/panel/me", h.Panel.Me)
		route.Match([]string{http.MethodPost}, "/api/panel/auth/logout", h.Panel.Logout)
		route.Match([]string{http.MethodPost}, "/api/panel/tokens", h.Panel.IssueToken)
	}
}
