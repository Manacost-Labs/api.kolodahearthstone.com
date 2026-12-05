package battlegrounds

import (
	"context"
	"database/sql"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	"github.com/ClickHouse/clickhouse-go/v2"
	"github.com/google/uuid"
	_ "modernc.org/sqlite"
)

const testSQLiteSchema = `
CREATE TABLE bg_matches (
    review_id TEXT PRIMARY KEY,
    replay_key TEXT NOT NULL,
    hero_card_id TEXT NOT NULL,
    build INTEGER NOT NULL,
    played_at_ms INTEGER NOT NULL,
    duration_seconds INTEGER,
    turns INTEGER,
    rating INTEGER,
    catalogue TEXT NOT NULL,
    post_match TEXT,
    replay_zip BLOB,
    replay_sha256 TEXT,
    replay_xml_bytes INTEGER,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    synced_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE bg_match_facts (
    review_id TEXT PRIMARY KEY,
    played_day TEXT NOT NULL,
    patch TEXT,
    patch_source TEXT,
    final_board TEXT,
    dominant_tribe TEXT,
    used_build_reference INTEGER NOT NULL DEFAULT 1,
    calendar_revision TEXT NOT NULL DEFAULT 'cal-v1',
    archive_revision INTEGER NOT NULL DEFAULT 1
);
`

func createPilotSQLiteFixture(t *testing.T, dir string, stage string) string {
	t.Helper()
	p := filepath.Join(dir, "fixture-"+stage+".sqlite3")
	db, err := sql.Open("sqlite", p)
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	defer db.Close()

	if _, err := db.Exec(testSQLiteSchema); err != nil {
		t.Fatalf("create schema: %v", err)
	}

	insertMatch := func(id string, build int64, catalogue string, postMatch, replaySHA *string, rev int64) {
		_, err := db.Exec(`
			INSERT INTO bg_matches (review_id, replay_key, hero_card_id, build, played_at_ms, catalogue, post_match, replay_sha256, revision)
			VALUES (?, 'replays/test.zip', 'BG_HERO_01', ?, 1796472000000, ?, ?, ?, ?)
		`, id, build, catalogue, postMatch, replaySHA, rev)
		if err != nil {
			t.Fatalf("insert match %s: %v", id, err)
		}
	}
	insertFact := func(id, day string, patch, dom *string, tribes map[string]int) {
		var fb *string
		if tribes != nil {
			b, _ := json.Marshal(map[string]any{"tribe_counts": tribes, "dominant_tribe": dom})
			s := string(b)
			fb = &s
		}
		_, err := db.Exec(`
			INSERT INTO bg_match_facts (review_id, played_day, patch, final_board, dominant_tribe)
			VALUES (?, ?, ?, ?, ?)
		`, id, day, patch, fb, dom)
		if err != nil {
			t.Fatalf("insert fact %s: %v", id, err)
		}
	}

	postMatch := `{"boardHistory":[{"turn":12}]}`
	sha1 := "1111111111111111111111111111111111111111111111111111111111111111"
	sha2 := "2222222222222222222222222222222222222222222222222222222222222222"
	sha3 := "3333333333333333333333333333333333333333333333333333333333333333"
	patch372 := "37.2"
	patch371 := "37.1"
	dragon := "DRAGON"

	switch stage {
	case "base":
		insertMatch("11111111-1111-4111-8111-111111111111", 258741, `{"gameMode":"battlegrounds"}`, &postMatch, nil, 1)
		insertMatch("22222222-2222-4222-8222-222222222222", 258741, `{"gameMode":"battlegrounds"}`, &postMatch, &sha2, 1)
		insertMatch("33333333-3333-4333-8333-333333333333", 258741, `{"gameMode":"battlegrounds","historyOnly":true}`, &postMatch, &sha3, 1)
		insertFact("11111111-1111-4111-8111-111111111111", "2026-12-05", &patch372, &dragon, map[string]int{"DRAGON": 3, "BEAST": 1})
		insertFact("22222222-2222-4222-8222-222222222222", "2026-12-05", &patch372, &dragon, map[string]int{"DRAGON": 4})
		insertFact("33333333-3333-4333-8333-333333333333", "2026-12-05", &patch372, &dragon, map[string]int{"DRAGON": 3, "BEAST": 2})
	case "late_zip":
		insertMatch("11111111-1111-4111-8111-111111111111", 258741, `{"gameMode":"battlegrounds"}`, &postMatch, &sha1, 2)
		insertMatch("22222222-2222-4222-8222-222222222222", 258741, `{"gameMode":"battlegrounds"}`, &postMatch, &sha2, 1)
		insertMatch("33333333-3333-4333-8333-333333333333", 258741, `{"gameMode":"battlegrounds","historyOnly":true}`, &postMatch, &sha3, 1)
		insertFact("11111111-1111-4111-8111-111111111111", "2026-12-05", &patch372, &dragon, map[string]int{"DRAGON": 3, "BEAST": 1})
		insertFact("22222222-2222-4222-8222-222222222222", "2026-12-05", &patch372, &dragon, map[string]int{"DRAGON": 4})
		insertFact("33333333-3333-4333-8333-333333333333", "2026-12-05", &patch372, &dragon, map[string]int{"DRAGON": 3, "BEAST": 2})
	case "revoked":
		insertMatch("11111111-1111-4111-8111-111111111111", 258741, `{"gameMode":"battlegrounds","historyOnly":true}`, &postMatch, &sha1, 3)
		insertMatch("22222222-2222-4222-8222-222222222222", 258741, `{"gameMode":"battlegrounds"}`, &postMatch, &sha2, 1)
		insertFact("11111111-1111-4111-8111-111111111111", "2026-12-05", &patch372, &dragon, map[string]int{"DRAGON": 3, "BEAST": 1})
		insertFact("22222222-2222-4222-8222-222222222222", "2026-12-05", &patch372, &dragon, map[string]int{"DRAGON": 4})
	case "edge_cases":
		// Missing facts, zero-value tribe key, and tie-breaking patches (NULL, 37.1, 37.2)
		insertMatch("44444444-4444-4444-8444-444444444444", 258700, `{"gameMode":"battlegrounds"}`, &postMatch, nil, 1)
		insertMatch("55555555-5555-4555-8555-555555555555", 258741, `{"gameMode":"battlegrounds"}`, &postMatch, nil, 1)
		insertMatch("66666666-6666-4666-8666-666666666666", 258741, `{"gameMode":"battlegrounds"}`, &postMatch, nil, 1)
		insertMatch("77777777-7777-4777-8777-777777777777", 258741, `{"gameMode":"battlegrounds"}`, &postMatch, nil, 1)
		insertFact("55555555-5555-4555-8555-555555555555", "2026-12-05", &patch372, &dragon, map[string]int{"ZERO_KEY": 0})
		insertFact("66666666-6666-4666-8666-666666666666", "2026-12-05", &patch371, &dragon, map[string]int{"DRAGON": 1})
		insertFact("77777777-7777-4777-8777-777777777777", "2026-12-05", nil, &dragon, map[string]int{"DRAGON": 1})
	case "legacy_no_facts":
		insertMatch("44444444-4444-4444-8444-444444444444", 258700, `{"gameMode":"battlegrounds"}`, &postMatch, nil, 1)
		if _, err := db.Exec("DROP TABLE bg_match_facts"); err != nil {
			t.Fatalf("drop facts: %v", err)
		}
	}
	return p
}

func TestPlayedDayWarsawMidnightAndDST(t *testing.T) {
	cases := []struct {
		iso  string
		want string
	}{
		// Winter CET (UTC+1): 22:59Z is Dec 4, 23:00Z is Dec 5
		{"2026-12-04T22:59:00Z", "2026-12-04"},
		{"2026-12-04T23:00:00Z", "2026-12-05"},
		// Summer CEST (UTC+2): 21:59Z is Jul 10, 22:00Z is Jul 11
		{"2026-07-10T21:59:00Z", "2026-07-10"},
		{"2026-07-10T22:00:00Z", "2026-07-11"},
		// Spring-forward DST day (2026-03-29 01:00 UTC -> 03:00 CEST)
		{"2026-03-28T22:59:59Z", "2026-03-28"},
		{"2026-03-28T23:00:00Z", "2026-03-29"},
		{"2026-03-29T21:59:59Z", "2026-03-29"},
		{"2026-03-29T22:00:00Z", "2026-03-30"},
	}
	for _, tc := range cases {
		ts, err := time.Parse(time.RFC3339, tc.iso)
		if err != nil {
			t.Fatalf("parse %s: %v", tc.iso, err)
		}
		got, err := PlayedDayWarsaw(ts.UnixMilli())
		if err != nil {
			t.Fatalf("PlayedDayWarsaw(%s): %v", tc.iso, err)
		}
		if got != tc.want {
			t.Errorf("PlayedDayWarsaw(%s) = %q, want %q", tc.iso, got, tc.want)
		}
	}

	if pm, err := PartitionMonth(nil); err != nil || pm != 0 {
		t.Fatalf("PartitionMonth(nil) = (%d, %v), want (0, nil)", pm, err)
	}
	d := "2026-12-05"
	if pm, err := PartitionMonth(&d); err != nil || pm != 202612 {
		t.Fatalf("PartitionMonth(2026-12-05) = (%d, %v), want (202612, nil)", pm, err)
	}
}

func TestParseGroupsFilter(t *testing.T) {
	f, err := ParseGroupsFilter("2026-12-05", "37.2", "BeAsT", true, true, true)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if *f.Day != "2026-12-05" || *f.Patch != "37.2" || *f.Tribe != "BEAST" {
		t.Fatalf("unexpected filter: %+v", f)
	}
	if _, err := ParseGroupsFilter("2026-13-40", "", "", true, false, false); err == nil {
		t.Fatal("expected invalid day error")
	}
	if _, err := ParseGroupsFilter("", "", "", false, true, false); err == nil {
		t.Fatal("expected empty patch error")
	}
	if _, err := ParseGroupsFilter("", "", "123", false, false, true); err == nil {
		t.Fatal("expected invalid tribe error")
	}
}

func TestSQLiteStoreAllPilotFixtures(t *testing.T) {
	ctx := context.Background()
	tmp := t.TempDir()

	// Missing SQLite file returns empty slice
	missing := NewSQLiteStore(filepath.Join(tmp, "does-not-exist.sqlite3"))
	res, err := missing.QueryGroups(ctx, GroupsFilter{})
	if err != nil || len(res.Groups) != 0 {
		t.Fatalf("missing sqlite = (%+v, %v), want empty", res, err)
	}

	// Base fixture
	baseStore := NewSQLiteStore(createPilotSQLiteFixture(t, tmp, "base"))
	all, err := baseStore.QueryGroups(ctx, GroupsFilter{})
	if err != nil || len(all.Groups) != 1 || all.Groups[0].Total != 2 || all.Groups[0].Complete != 1 {
		t.Fatalf("base unfiltered = (%+v, %v)", all, err)
	}
	beast := "BEAST"
	beastBefore, err := baseStore.QueryGroups(ctx, GroupsFilter{Tribe: &beast})
	if err != nil || len(beastBefore.Groups) != 1 || beastBefore.Groups[0].Total != 1 || beastBefore.Groups[0].Complete != 0 {
		t.Fatalf("base beast = (%+v, %v)", beastBefore, err)
	}

	// Late ZIP fixture
	lateStore := NewSQLiteStore(createPilotSQLiteFixture(t, tmp, "late_zip"))
	beastAfter, err := lateStore.QueryGroups(ctx, GroupsFilter{Tribe: &beast})
	if err != nil || len(beastAfter.Groups) != 1 || beastAfter.Groups[0].Total != 1 || beastAfter.Groups[0].Complete != 1 {
		t.Fatalf("late_zip beast = (%+v, %v)", beastAfter, err)
	}

	// Revoked fixture
	revStore := NewSQLiteStore(createPilotSQLiteFixture(t, tmp, "revoked"))
	beastRevoked, err := revStore.QueryGroups(ctx, GroupsFilter{Tribe: &beast})
	if err != nil || len(beastRevoked.Groups) != 0 {
		t.Fatalf("revoked beast = (%+v, %v), want empty", beastRevoked, err)
	}

	// Edge cases: patch tie-breaking (NULL, 37.1, 37.2), missing facts, zero-value tribe key
	edgeStore := NewSQLiteStore(createPilotSQLiteFixture(t, tmp, "edge_cases"))
	edgeAll, err := edgeStore.QueryGroups(ctx, GroupsFilter{})
	if err != nil || len(edgeAll.Groups) != 4 {
		t.Fatalf("edge_cases unfiltered = (%+v, %v)", edgeAll, err)
	}
	if edgeAll.Groups[0].Patch != nil || *edgeAll.Groups[1].Patch != "37.1" || *edgeAll.Groups[2].Patch != "37.2" {
		t.Fatalf("unexpected patch tie-break order: %+v", edgeAll.Groups)
	}
	if edgeAll.Groups[3].PlayedDay != nil || edgeAll.Groups[3].Build != 258700 {
		t.Fatalf("expected missing-facts row last with NULL played_day, got %+v", edgeAll.Groups[3])
	}
	zeroKey := "ZERO_KEY"
	zk, err := edgeStore.QueryGroups(ctx, GroupsFilter{Tribe: &zeroKey})
	if err != nil || len(zk.Groups) != 1 {
		t.Fatalf("zero-value tribe key filter = (%+v, %v), want 1 group", zk, err)
	}

	// Legacy archive without bg_match_facts
	legacyStore := NewSQLiteStore(createPilotSQLiteFixture(t, tmp, "legacy_no_facts"))
	legacyAll, err := legacyStore.QueryGroups(ctx, GroupsFilter{})
	if err != nil || len(legacyAll.Groups) != 1 || legacyAll.Groups[0].PlayedDay != nil {
		t.Fatalf("legacy unfiltered = (%+v, %v)", legacyAll, err)
	}
	legacyFiltered, err := legacyStore.QueryGroups(ctx, GroupsFilter{Tribe: &beast})
	if err != nil || len(legacyFiltered.Groups) != 0 {
		t.Fatalf("legacy filtered = (%+v, %v), want empty", legacyFiltered, err)
	}
}

func TestClickHouseParityAndReconcileIntegration(t *testing.T) {
	addr := os.Getenv("HS_TEST_CLICKHOUSE_ADDR")
	if addr == "" {
		t.Skip("HS_TEST_CLICKHOUSE_ADDR not set; skipping ClickHouse integration test")
	}
	ctx := context.Background()
	conn, err := clickhouse.Open(&clickhouse.Options{
		Addr: []string{addr},
		Auth: clickhouse.Auth{
			Database: "default",
			Username: envOrDefault("HS_TEST_CLICKHOUSE_USER", "default"),
			Password: os.Getenv("HS_TEST_CLICKHOUSE_PASSWORD"),
		},
	})
	if err != nil {
		t.Fatalf("open clickhouse: %v", err)
	}
	defer conn.Close()

	ddl, err := os.ReadFile(filepath.Join("..", "..", "migrations", "clickhouse", "001_bg_public_match_facts.sql"))
	if err != nil {
		t.Fatalf("read clickhouse ddl: %v", err)
	}
	chStore := NewClickHouseStore(conn, nil)
	if err := chStore.EnsureSchema(ctx, string(ddl)); err != nil {
		t.Fatalf("ensure schema: %v", err)
	}

	tmp := t.TempDir()
	day := "2026-12-05"
	patch372 := "37.2"
	beast := "BEAST"
	murloc := "MURLOC"
	zeroKey := "ZERO_KEY"

	filters := []GroupsFilter{
		{},
		{Tribe: &beast},
		{Day: &day, Patch: &patch372, Tribe: &beast},
		{Tribe: &murloc},
		{Tribe: &zeroKey},
	}

	for _, stage := range []string{"base", "late_zip", "revoked", "edge_cases", "legacy_no_facts"} {
		sqliteStore := NewSQLiteStore(createPilotSQLiteFixture(t, tmp, stage))
		facts, err := sqliteStore.ExtractPublicMatchFacts(ctx)
		if err != nil {
			t.Fatalf("extract %s: %v", stage, err)
		}
		snapID := uuid.New()
		if err := chStore.LoadSnapshot(ctx, snapID, facts); err != nil {
			t.Fatalf("load clickhouse %s: %v", stage, err)
		}

		report, err := ReconcileSnapshot(ctx, sqliteStore, chStore, snapID)
		if err != nil {
			t.Fatalf("reconcile %s: %v", stage, err)
		}
		if !report.Passed {
			t.Fatalf("reconcile %s failed: %+v", stage, report)
		}

		for i, filter := range filters {
			sqlRes, err := sqliteStore.QueryGroups(ctx, filter)
			if err != nil {
				t.Fatalf("sqlite %s filter[%d]: %v", stage, i, err)
			}
			chGroups, err := chStore.QueryGroupsForSnapshot(ctx, snapID, filter)
			if err != nil {
				t.Fatalf("clickhouse %s filter[%d]: %v", stage, i, err)
			}
			if !reflect.DeepEqual(sqlRes.Groups, chGroups) {
				t.Fatalf("parity mismatch on %s filter[%d]:\nsqlite=%+v\nclickhouse=%+v", stage, i, sqlRes.Groups, chGroups)
			}
		}
	}
}

func envOrDefault(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}
