package stats_test

import (
	"context"
	"math"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/ClickHouse/clickhouse-go/v2"
	"github.com/google/uuid"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/stats"
)

func TestClickHouseMetaWinratesAndLeaderboards(t *testing.T) {
	addr := os.Getenv("HS_TEST_CLICKHOUSE_ADDR")
	if addr == "" {
		t.Skip("HS_TEST_CLICKHOUSE_ADDR not set")
	}
	ctx := context.Background()
	conn, err := clickhouse.Open(&clickhouse.Options{
		Addr: []string{addr},
		Auth: clickhouse.Auth{Database: "default", Username: "default"},
	})
	if err != nil {
		t.Fatalf("open clickhouse: %v", err)
	}
	defer conn.Close()

	ddl, err := os.ReadFile(filepath.Join("..", "..", "migrations", "clickhouse", "002_analytics_projections.sql"))
	if err != nil {
		t.Fatalf("read ddl: %v", err)
	}
	store := stats.NewClickHouseStatsStore(conn)
	if err := store.EnsureSchema(ctx, string(ddl)); err != nil {
		t.Fatalf("EnsureSchema: %v", err)
	}

	// 1. Meta & Winrates: verify weighted sum(wins)/sum(games), NEVER average of percentages.
	// Slice 1: 60/100 (60%), Slice 2: 400/1000 (40%). True combined = 460/1100 = 41.818%, not 50%.
	snapMeta := uuid.New()
	now := time.Now().UTC().Truncate(time.Millisecond)
	if err := store.LoadMetaWinrates(ctx, snapMeta, []stats.MetaWinrateFact{
		{SourceID: "hsreplay", Mode: "constructed", Format: "standard", Patch: "37.2", RankBracket: "LEGEND", Period: "LAST_7_DAYS", EntityKey: "deck_a", EntityName: "Dragon Warrior", Wins: 60, Games: 100, ObservedAt: now},
		{SourceID: "hsreplay", Mode: "constructed", Format: "standard", Patch: "37.2", RankBracket: "DIAMOND", Period: "LAST_7_DAYS", EntityKey: "deck_a", EntityName: "Dragon Warrior", Wins: 400, Games: 1000, ObservedAt: now},
		{SourceID: "hsreplay", Mode: "battlegrounds", Format: "solo", Patch: "37.2", RankBracket: "TOP_50", Period: "LAST_7_DAYS", EntityKey: "hero_1", EntityName: "Gallywix", Wins: 520, Games: 1000, ObservedAt: now},
		{SourceID: "hsreplay", Mode: "arena", Format: "arena", Patch: "37.2", RankBracket: "ALL", Period: "LAST_7_DAYS", EntityKey: "DEATHKNIGHT", EntityName: "Death Knight", Wins: 550, Games: 1000, ObservedAt: now},
	}); err != nil {
		t.Fatalf("LoadMetaWinrates: %v", err)
	}

	constructed, err := store.QueryMetaWinrates(ctx, snapMeta, "constructed", "standard", "37.2")
	if err != nil || len(constructed) != 1 {
		t.Fatalf("QueryMetaWinrates constructed = (%+v, %v)", constructed, err)
	}
	wantPct := (460.0 / 1100.0) * 100.0
	if constructed[0].Wins != 460 || constructed[0].Games != 1100 || math.Abs(constructed[0].WinratePct-wantPct) > 0.001 {
		t.Fatalf("weighted winrate = %+v, want wins=460 games=1100 pct=%.3f", constructed[0], wantPct)
	}

	bg, err := store.QueryMetaWinrates(ctx, snapMeta, "battlegrounds", "solo", "37.2")
	if err != nil || len(bg) != 1 || bg[0].EntityKey != "hero_1" {
		t.Fatalf("QueryMetaWinrates bg = (%+v, %v)", bg, err)
	}
	arena, err := store.QueryMetaWinrates(ctx, snapMeta, "arena", "arena", "37.2")
	if err != nil || len(arena) != 1 || arena[0].EntityKey != "DEATHKNIGHT" {
		t.Fatalf("QueryMetaWinrates arena = (%+v, %v)", arena, err)
	}

	// 2. Leaderboards: rank move between snapshots preserves prior snapshot & marks missing seasons explicitly.
	snapLB1 := uuid.New()
	snapLB2 := uuid.New()
	if err := store.LoadLeaderboardSnapshot(ctx, snapLB1, []stats.LeaderboardEntry{
		{Region: "EU", Season: 15, Mode: "battlegrounds", ObservedAt: now.Add(-time.Hour), Rank: 1, AccountID: "PlayerA", Rating: 14000},
		{Region: "EU", Season: 15, Mode: "battlegrounds", ObservedAt: now.Add(-time.Hour), Rank: 2, AccountID: "PlayerB", Rating: 13900},
	}); err != nil {
		t.Fatalf("LoadLeaderboardSnapshot 1: %v", err)
	}
	if err := store.LoadLeaderboardSnapshot(ctx, snapLB2, []stats.LeaderboardEntry{
		{Region: "EU", Season: 15, Mode: "battlegrounds", ObservedAt: now, Rank: 1, AccountID: "PlayerB", Rating: 14150},
		{Region: "EU", Season: 15, Mode: "battlegrounds", ObservedAt: now, Rank: 2, AccountID: "PlayerA", Rating: 14050},
	}); err != nil {
		t.Fatalf("LoadLeaderboardSnapshot 2: %v", err)
	}

	lbPrev, err := store.QueryLeaderboard(ctx, snapLB1, "EU", 15, "battlegrounds")
	if err != nil || !lbPrev.ArchivePresent || lbPrev.Data[0].AccountID != "PlayerA" {
		t.Fatalf("prev snapshot = (%+v, %v)", lbPrev, err)
	}
	lbCurr, err := store.QueryLeaderboard(ctx, snapLB2, "EU", 15, "battlegrounds")
	if err != nil || !lbCurr.ArchivePresent || lbCurr.Data[0].AccountID != "PlayerB" {
		t.Fatalf("curr snapshot = (%+v, %v)", lbCurr, err)
	}
	lbMissing, err := store.QueryLeaderboard(ctx, snapLB2, "AP", 1, "battlegrounds")
	if err != nil || lbMissing.ArchivePresent || lbMissing.Count != 0 {
		t.Fatalf("missing archive = (%+v, %v), want ArchivePresent=false", lbMissing, err)
	}
}
