package bootstrap

import (
	"crypto/rand"
	"encoding/base64"
	"fmt"
	"os"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	laravel "go.laravel.com"
	"go.laravel.com/config"
	"go.laravel.com/middleware"
	"go.laravel.com/routing"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/auth"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/battlegrounds"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/catalog"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/control"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/datasets"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/graphql"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/metalab"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/panel"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/search"
	"github.com/manacost-labs/hs-data-api/services/hs-api/handlers"
	"github.com/manacost-labs/hs-data-api/services/hs-api/routes"
)

// AppConfig defines dependencies for constructing the hs-api Laravel Go application.
type AppConfig struct {
	BackendName      string
	GroupsStore      battlegrounds.GroupsStore
	MatchStore       battlegrounds.MatchLibraryStore
	DatasetsStore    *datasets.Store
	CatalogStore     *catalog.Store
	ControlStore     *control.Store
	AuthStore        *auth.Store
	SearchStore      *search.Store
	MetaLabPool      *pgxpool.Pool
	MetaLabEnabled   func() bool
	OrchestratorKey  string
	IsSourceEnabled  func() bool
	RequestTimeout   time.Duration
	ShutdownTimeout  time.Duration
	ReadinessProbe   *handlers.ReadinessProbe
	TrustedHosts     []string
	TrustedProxies   []string
}

// NewApp constructs a configured Laravel Go application wiring Stages 1–6:
// - Routes.APIPrefix = "/v1" (keeping /api/v1 strictly for catalog routes)
// - Routes.Health = "/up"
// - Request timeout propagation, TrustHosts/Proxies, and graceful shutdown
func NewApp(cfg AppConfig) (*laravel.App, error) {
	if cfg.RequestTimeout <= 0 {
		cfg.RequestTimeout = 10 * time.Second
	}
	if cfg.ShutdownTimeout <= 0 {
		cfg.ShutdownTimeout = 10 * time.Second
	}

	bgGroups := &handlers.BgMatchesGroupsHandler{
		Store:     cfg.GroupsStore,
		IsEnabled: cfg.IsSourceEnabled,
	}

	probe := cfg.ReadinessProbe
	if probe == nil {
		probe = &handlers.ReadinessProbe{
			BackendName: cfg.BackendName,
			Store:       cfg.GroupsStore,
			IsEnabled:   cfg.IsSourceEnabled,
			Timeout:     2 * time.Second,
		}
	}

	h := routes.Handlers{
		BgGroups:  bgGroups,
		Readiness: probe,
	}
	if cfg.MatchStore != nil {
		h.BgMatches = &handlers.BgMatchesHandler{Store: cfg.MatchStore, IsEnabled: cfg.IsSourceEnabled}
	}
	if cfg.DatasetsStore != nil {
		h.RawDatasets = &handlers.RawDatasetsHandler{Store: cfg.DatasetsStore}
	}
	if cfg.CatalogStore != nil {
		h.Catalog = &handlers.CatalogHandler{Store: cfg.CatalogStore, AuthStore: cfg.AuthStore}
	}
	if cfg.ControlStore != nil {
		h.Control = &handlers.ControlHandler{
			Store:           cfg.ControlStore,
			AuthStore:       cfg.AuthStore,
			OrchestratorKey: cfg.OrchestratorKey,
		}
	}
	if cfg.AuthStore != nil || cfg.CatalogStore != nil {
		var loader graphql.BatchCardLoader
		if cfg.CatalogStore != nil {
			loader = cfg.CatalogStore
		}
		h.GraphQL = graphql.NewHandler(cfg.AuthStore, loader)
	}
	if cfg.SearchStore != nil {
		h.Search = &search.Handler{Store: cfg.SearchStore}
	}
	if cfg.MetaLabPool != nil {
		h.MetaLab = &metalab.Handler{
			Pool:      cfg.MetaLabPool,
			AuthStore: cfg.AuthStore,
			Enabled:   cfg.MetaLabEnabled,
		}
	}
	if cfg.AuthStore != nil {
		h.Panel = &panel.Handler{AuthStore: cfg.AuthStore}
	}

	appCfg := config.Default()
	appCfg.App.Name = "hs-api"
	appCfg.App.Env = config.Production
	appCfg.App.Key = resolveAppKey()
	appCfg.Server.Host = "127.0.0.1"
	appCfg.Server.Port = 8080
	appCfg.Server.ShutdownTimeout = cfg.ShutdownTimeout
	appCfg.Cache.Store = "memory"
	appCfg.Session.Driver = "memory"
	appCfg.Queue.Default = "sync"
	appCfg.Database.Default = ""

	trustedHosts := cfg.TrustedHosts
	if len(trustedHosts) == 0 {
		trustedHosts = []string{"localhost", "127.0.0.1", "api.kolodahearthstone.com"}
	}
	trustedProxies := cfg.TrustedProxies
	if len(trustedProxies) == 0 {
		trustedProxies = []string{"127.0.0.1/32", "::1/128"}
	}

	app, err := laravel.New(laravel.Options{
		Config: appCfg,
		Middleware: func(m *laravel.Middleware, _ *config.Config) {
			m.Proxies = trustedProxies
			m.Replace(middleware.TrustHosts{Hosts: trustedHosts})
		},
		Routes: laravel.Routes{
			APIPrefix: "/v1",
			Health:    "/up",
			API: func(route *routing.Router, _ *config.Config) {
				routes.RegisterAPI(route, h, cfg.RequestTimeout)
			},
			Bare: func(route *routing.Router, _ *config.Config) {
				routes.RegisterBare(route, h)
			},
		},
	})
	if err != nil {
		return nil, fmt.Errorf("bootstrap laravel go app: %w", err)
	}
	return app, nil
}

func resolveAppKey() string {
	if v := os.Getenv("APP_KEY"); v != "" {
		return v
	}
	buf := make([]byte, 32)
	_, _ = rand.Read(buf)
	return "base64:" + base64.StdEncoding.EncodeToString(buf)
}
