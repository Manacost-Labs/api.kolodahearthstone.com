package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/ClickHouse/clickhouse-go/v2"
	"github.com/ClickHouse/clickhouse-go/v2/lib/driver"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/battlegrounds"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/publication"
	"github.com/manacost-labs/hs-data-api/services/hs-api/bootstrap"
	"github.com/manacost-labs/hs-data-api/services/hs-api/internal/buildinfo"
)

func main() {
	if len(os.Args) < 2 {
		printUsage()
		os.Exit(2)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	var err error
	switch os.Args[1] {
	case "version":
		err = runVersion()
	case "serve":
		err = runServe(ctx, os.Args[2:])
	case "migrate":
		err = runMigrate(ctx, os.Args[2:])
	case "bg-matches":
		err = runBgMatches(ctx, os.Args[2:])
	default:
		printUsage()
		os.Exit(2)
	}
	if err != nil {
		log.Fatalf("hs-api %s: %v", os.Args[1], err)
	}
}

func printUsage() {
	fmt.Fprintln(os.Stderr, `Usage: hs-api <command> [flags]

Commands:
  version                 Print build ID, Go version, and Laravel Go module version
  serve                   Run HTTP server (SQLite or ClickHouse+PostgreSQL backend)
  migrate                 Apply PostgreSQL and/or ClickHouse migrations
  bg-matches sync         Load a SQLite snapshot into ClickHouse and optionally publish via PostgreSQL
  bg-matches reconcile    Reconcile a SQLite snapshot against a ClickHouse snapshot UUID`)
}

func runVersion() error {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(buildinfo.Current())
}

func runServe(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("serve", flag.ContinueOnError)
	addr := fs.String("addr", envOr("HS_GO_ADDR", "127.0.0.1:8080"), "HTTP listen address")
	backend := fs.String("backend", envOr("HS_GO_BACKEND", "sqlite"), "Groups backend: sqlite or clickhouse")
	sqlitePath := fs.String("sqlite", envOr("HS_GO_BG_SQLITE", "data/firestone-bg-matches.sqlite3"), "Path to firestone-bg-matches.sqlite3")
	chAddr := fs.String("clickhouse-addr", envOr("HS_GO_CLICKHOUSE_ADDR", "127.0.0.1:9000"), "ClickHouse native addr")
	chUser := fs.String("clickhouse-user", envOr("HS_GO_CLICKHOUSE_USER", "default"), "ClickHouse user")
	chPass := fs.String("clickhouse-password", os.Getenv("HS_GO_CLICKHOUSE_PASSWORD"), "ClickHouse password")
	pgURL := fs.String("postgres-url", os.Getenv("HS_GO_POSTGRES_URL"), "PostgreSQL URL for active_revision")
	staticSnap := fs.String("snapshot-id", os.Getenv("HS_GO_BG_SNAPSHOT_ID"), "Optional static ClickHouse snapshot UUID when postgres-url is unset")
	reqTimeout := fs.Duration("request-timeout", 10*time.Second, "Per-request HTTP timeout")
	shutdownTimeout := fs.Duration("shutdown-timeout", 10*time.Second, "Graceful shutdown timeout")
	if err := fs.Parse(args); err != nil {
		return err
	}

	var (
		store   battlegrounds.GroupsStore
		cleanup []func()
	)
	defer func() {
		for _, fn := range cleanup {
			fn()
		}
	}()

	switch *backend {
	case "sqlite":
		store = battlegrounds.NewSQLiteStore(*sqlitePath)
	case "clickhouse":
		chConn, err := dialClickHouse(*chAddr, *chUser, *chPass)
		if err != nil {
			return err
		}
		cleanup = append(cleanup, func() { _ = chConn.Close() })

		var provider battlegrounds.ActiveSnapshotProvider
		if *pgURL != "" {
			pool, err := dialPostgres(ctx, *pgURL)
			if err != nil {
				return err
			}
			cleanup = append(cleanup, pool.Close)
			provider = publication.NewStore(pool)
		} else if *staticSnap != "" {
			id, err := uuid.Parse(*staticSnap)
			if err != nil {
				return fmt.Errorf("parse snapshot-id: %w", err)
			}
			provider = battlegrounds.StaticSnapshotProvider{SnapshotID: &id, Generation: 1}
		} else {
			return fmt.Errorf("clickhouse backend requires --postgres-url or --snapshot-id")
		}
		store = battlegrounds.NewClickHouseStore(chConn, provider)
	default:
		return fmt.Errorf("unsupported backend %q", *backend)
	}

	app, err := bootstrap.NewApp(bootstrap.AppConfig{
		BackendName:     *backend,
		GroupsStore:     store,
		IsSourceEnabled: isFirestoneBgAuthorized,
		RequestTimeout:  *reqTimeout,
		ShutdownTimeout: *shutdownTimeout,
	})
	if err != nil {
		return err
	}
	defer func() { _ = app.Close() }()

	srv := &http.Server{
		Addr:              *addr,
		Handler:           app,
		ReadHeaderTimeout: 5 * time.Second,
	}

	errCh := make(chan error, 1)
	go func() {
		log.Printf("hs-api listening on %s (backend=%s build=%s)", *addr, *backend, buildinfo.BuildID)
		if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			errCh <- err
		}
		close(errCh)
	}()

	select {
	case err := <-errCh:
		return err
	case <-ctx.Done():
		shutCtx, cancel := context.WithTimeout(context.Background(), *shutdownTimeout)
		defer cancel()
		return srv.Shutdown(shutCtx)
	}
}

func runMigrate(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("migrate", flag.ContinueOnError)
	migrationsDir := fs.String("dir", "migrations", "Path to migrations directory")
	pgURL := fs.String("postgres-url", os.Getenv("HS_GO_POSTGRES_URL"), "PostgreSQL URL")
	chAddr := fs.String("clickhouse-addr", os.Getenv("HS_GO_CLICKHOUSE_ADDR"), "ClickHouse native addr")
	chUser := fs.String("clickhouse-user", envOr("HS_GO_CLICKHOUSE_USER", "default"), "ClickHouse user")
	chPass := fs.String("clickhouse-password", os.Getenv("HS_GO_CLICKHOUSE_PASSWORD"), "ClickHouse password")
	if err := fs.Parse(args); err != nil {
		return err
	}

	if *pgURL != "" {
		files, err := filepath.Glob(filepath.Join(*migrationsDir, "postgres", "*.sql"))
		if err != nil {
			return err
		}
		pool, err := dialPostgres(ctx, *pgURL)
		if err != nil {
			return err
		}
		defer pool.Close()
		store := publication.NewStore(pool)
		for _, f := range files {
			ddl, err := os.ReadFile(f)
			if err != nil {
				return err
			}
			if err := store.EnsureSchema(ctx, string(ddl)); err != nil {
				return fmt.Errorf("%s: %w", filepath.Base(f), err)
			}
			log.Printf("applied postgres migration %s", filepath.Base(f))
		}
	}

	if *chAddr != "" {
		files, err := filepath.Glob(filepath.Join(*migrationsDir, "clickhouse", "*.sql"))
		if err != nil {
			return err
		}
		chConn, err := dialClickHouse(*chAddr, *chUser, *chPass)
		if err != nil {
			return err
		}
		defer func() { _ = chConn.Close() }()
		chStore := battlegrounds.NewClickHouseStore(chConn, nil)
		for _, f := range files {
			ddl, err := os.ReadFile(f)
			if err != nil {
				return err
			}
			if err := chStore.EnsureSchema(ctx, string(ddl)); err != nil {
				return fmt.Errorf("%s: %w", filepath.Base(f), err)
			}
			log.Printf("applied clickhouse migration %s", filepath.Base(f))
		}
	}
	return nil
}

func runBgMatches(ctx context.Context, args []string) error {
	if len(args) < 1 {
		return fmt.Errorf("expected subcommand: sync or reconcile")
	}
	switch args[0] {
	case "sync":
		return runBgMatchesSync(ctx, args[1:])
	case "reconcile":
		return runBgMatchesReconcile(ctx, args[1:])
	default:
		return fmt.Errorf("unknown bg-matches subcommand %q", args[0])
	}
}

func runBgMatchesSync(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("bg-matches sync", flag.ContinueOnError)
	sqlitePath := fs.String("sqlite", envOr("HS_GO_BG_SQLITE", "data/firestone-bg-matches.sqlite3"), "SQLite snapshot path")
	chAddr := fs.String("clickhouse-addr", envOr("HS_GO_CLICKHOUSE_ADDR", "127.0.0.1:9000"), "ClickHouse native addr")
	chUser := fs.String("clickhouse-user", envOr("HS_GO_CLICKHOUSE_USER", "default"), "ClickHouse user")
	chPass := fs.String("clickhouse-password", os.Getenv("HS_GO_CLICKHOUSE_PASSWORD"), "ClickHouse password")
	pgURL := fs.String("postgres-url", os.Getenv("HS_GO_POSTGRES_URL"), "PostgreSQL URL (if set, registers revision/receipt and publishes)")
	sourcePos := fs.String("source-position", "sqlite-snapshot", "Source position label")
	if err := fs.Parse(args); err != nil {
		return err
	}

	sqliteStore := battlegrounds.NewSQLiteStore(*sqlitePath)
	facts, err := sqliteStore.ExtractPublicMatchFacts(ctx)
	if err != nil {
		return err
	}

	chConn, err := dialClickHouse(*chAddr, *chUser, *chPass)
	if err != nil {
		return err
	}
	defer func() { _ = chConn.Close() }()
	chStore := battlegrounds.NewClickHouseStore(chConn, nil)

	snapshotID := uuid.New()
	var (
		pubStore *publication.Store
		attempt  publication.CandidateAttempt
	)
	if *pgURL != "" {
		pool, err := dialPostgres(ctx, *pgURL)
		if err != nil {
			return err
		}
		defer pool.Close()
		pubStore = publication.NewStore(pool)
		attempt, err = pubStore.BeginAttempt(ctx, battlegrounds.DatasetID, snapshotID, *sourcePos, "bg-matches:v1", []publication.ExpectedPartition{
			{ProjectionID: battlegrounds.ProjectionID, PartitionKey: "full"},
		})
		if err != nil {
			return err
		}
	}

	if err := chStore.LoadSnapshot(ctx, snapshotID, facts); err != nil {
		if pubStore != nil {
			_ = pubStore.Quarantine(ctx, battlegrounds.DatasetID, snapshotID, err.Error())
		}
		return err
	}

	report, err := battlegrounds.ReconcileSnapshot(ctx, sqliteStore, chStore, snapshotID)
	if err != nil {
		return err
	}
	if !report.Passed {
		if pubStore != nil {
			_ = pubStore.Quarantine(ctx, battlegrounds.DatasetID, snapshotID, "reconciliation_failed")
		}
		return fmt.Errorf("reconciliation failed for snapshot %s: %d mismatches", snapshotID, len(report.Mismatches))
	}

	var publishedGen int64
	if pubStore != nil {
		if err := pubStore.RecordReceipt(ctx, publication.Receipt{
			DatasetID:       battlegrounds.DatasetID,
			SnapshotID:      snapshotID,
			ProjectionID:    battlegrounds.ProjectionID,
			PartitionKey:    "full",
			RowCount:        int64(report.TargetRowCount),
			UniqueKeyCount:  int64(report.TargetUniqueReviewIDs),
			CanonicalSHA256: report.TargetCanonicalSHA256,
		}); err != nil {
			return err
		}
		publishedGen, err = pubStore.Publish(ctx, battlegrounds.DatasetID, snapshotID, false)
		if err != nil {
			return err
		}
	}

	out := map[string]any{
		"snapshot_id":        snapshotID.String(),
		"attempt_generation": attempt.AttemptGeneration,
		"published_gen":      publishedGen,
		"reconcile":          report,
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(out)
}

func runBgMatchesReconcile(ctx context.Context, args []string) error {
	fs := flag.NewFlagSet("bg-matches reconcile", flag.ContinueOnError)
	sqlitePath := fs.String("sqlite", envOr("HS_GO_BG_SQLITE", "data/firestone-bg-matches.sqlite3"), "SQLite snapshot path")
	chAddr := fs.String("clickhouse-addr", envOr("HS_GO_CLICKHOUSE_ADDR", "127.0.0.1:9000"), "ClickHouse native addr")
	chUser := fs.String("clickhouse-user", envOr("HS_GO_CLICKHOUSE_USER", "default"), "ClickHouse user")
	chPass := fs.String("clickhouse-password", os.Getenv("HS_GO_CLICKHOUSE_PASSWORD"), "ClickHouse password")
	snapRaw := fs.String("snapshot-id", "", "ClickHouse snapshot UUID to reconcile")
	if err := fs.Parse(args); err != nil {
		return err
	}
	snapshotID, err := uuid.Parse(*snapRaw)
	if err != nil {
		return fmt.Errorf("invalid --snapshot-id: %w", err)
	}

	chConn, err := dialClickHouse(*chAddr, *chUser, *chPass)
	if err != nil {
		return err
	}
	defer func() { _ = chConn.Close() }()

	report, err := battlegrounds.ReconcileSnapshot(
		ctx,
		battlegrounds.NewSQLiteStore(*sqlitePath),
		battlegrounds.NewClickHouseStore(chConn, nil),
		snapshotID,
	)
	if err != nil {
		return err
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	if err := enc.Encode(report); err != nil {
		return err
	}
	if !report.Passed {
		return fmt.Errorf("reconciliation mismatch detected")
	}
	return nil
}

func dialClickHouse(addr, user, password string) (driver.Conn, error) {
	conn, err := clickhouse.Open(&clickhouse.Options{
		Addr: []string{addr},
		Auth: clickhouse.Auth{
			Database: "default",
			Username: user,
			Password: password,
		},
		DialTimeout:     5 * time.Second,
		MaxOpenConns:    16,
		MaxIdleConns:    4,
		ConnMaxLifetime: 30 * time.Minute,
	})
	if err != nil {
		return nil, fmt.Errorf("open clickhouse: %w", err)
	}
	return conn, nil
}

func dialPostgres(ctx context.Context, connURL string) (*pgxpool.Pool, error) {
	cfg, err := pgxpool.ParseConfig(connURL)
	if err != nil {
		return nil, fmt.Errorf("parse postgres url: %w", err)
	}
	cfg.MaxConns = 16
	cfg.MinConns = 2
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		return nil, fmt.Errorf("connect postgres: %w", err)
	}
	return pool, nil
}

func isFirestoneBgAuthorized() bool {
	v := strings.TrimSpace(strings.ToLower(os.Getenv("HS_FIRESTONE_BG_AUTHORIZED")))
	return v == "1" || v == "true" || v == "yes" || v == "on"
}

func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}
