package stats

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/ClickHouse/clickhouse-go/v2"
	"github.com/ClickHouse/clickhouse-go/v2/lib/driver"
	"github.com/google/uuid"
)

// MetaWinrateFact represents one slice row storing wins/games numerator & denominator.
type MetaWinrateFact struct {
	SourceID    string
	Mode        string // constructed | battlegrounds | arena
	Format      string
	Patch       string
	RankBracket string
	Period      string
	EntityKey   string
	EntityName  string
	Wins        uint64
	Games       uint64
	ObservedAt  time.Time
}

// MetaWinrateRow is the aggregated API output with weighted winrate = sum(wins)/sum(games).
type MetaWinrateRow struct {
	EntityKey  string  `json:"entity_key"`
	EntityName string  `json:"entity_name"`
	Wins       uint64  `json:"wins"`
	Games      uint64  `json:"games"`
	WinratePct float64 `json:"winrate_pct"`
}

// LeaderboardEntry captures one ranked player snapshot.
type LeaderboardEntry struct {
	Region     string    `json:"region"`
	Season     uint32    `json:"season"`
	Mode       string    `json:"mode"`
	ObservedAt time.Time `json:"observed_at"`
	Rank       uint32    `json:"rank"`
	AccountID  string    `json:"account_id"`
	Rating     int32     `json:"rating"`
}

// LeaderboardResponse explicitly marks missing historical archives per Section 7.
type LeaderboardResponse struct {
	Data           []LeaderboardEntry `json:"data"`
	ArchivePresent bool               `json:"archive_present"`
	ObservedAt     *string            `json:"observed_at"`
	Count          int                `json:"count"`
}

// ClickHouseStatsStore serves Meta/Winrates and Leaderboard snapshots from ClickHouse.
type ClickHouseStatsStore struct {
	conn driver.Conn
}

func NewClickHouseStatsStore(conn driver.Conn) *ClickHouseStatsStore {
	return &ClickHouseStatsStore{conn: conn}
}

func (s *ClickHouseStatsStore) EnsureSchema(ctx context.Context, ddl string) error {
	for _, stmt := range strings.Split(ddl, ";") {
		q := strings.TrimSpace(stmt)
		if q == "" {
			continue
		}
		if err := s.conn.Exec(ctx, q); err != nil {
			return fmt.Errorf("apply clickhouse stats ddl: %w", err)
		}
	}
	return nil
}

func (s *ClickHouseStatsStore) LoadMetaWinrates(ctx context.Context, snapshotID uuid.UUID, rows []MetaWinrateFact) error {
	if len(rows) == 0 {
		return nil
	}
	batch, err := s.conn.PrepareBatch(ctx, `
		INSERT INTO analytics.meta_winrate_facts (
			snapshot_id, source_id, mode, format, patch, rank_bracket,
			period, entity_key, entity_name, wins, games, observed_at
		)
	`)
	if err != nil {
		return err
	}
	for _, r := range rows {
		if err := batch.Append(
			snapshotID, r.SourceID, r.Mode, r.Format, r.Patch, r.RankBracket,
			r.Period, r.EntityKey, r.EntityName, r.Wins, r.Games, r.ObservedAt.UTC(),
		); err != nil {
			return err
		}
	}
	return batch.Send()
}

// QueryMetaWinrates computes exact weighted winrates sum(wins)/sum(games) across slices
// rather than averaging percentages (Section 7 bullet 1).
func (s *ClickHouseStatsStore) QueryMetaWinrates(
	ctx context.Context,
	snapshotID uuid.UUID,
	mode, format, patch string,
) ([]MetaWinrateRow, error) {
	clauses := []string{"snapshot_id = {snapshot_id:UUID}", "mode = {mode:String}"}
	params := clickhouse.Parameters{
		"snapshot_id": snapshotID.String(),
		"mode":        mode,
	}
	if format != "" {
		clauses = append(clauses, "format = {format:String}")
		params["format"] = format
	}
	if patch != "" {
		clauses = append(clauses, "patch = {patch:String}")
		params["patch"] = patch
	}

	q := fmt.Sprintf(`
SELECT
    entity_key,
    any(entity_name) AS entity_name,
    sum(wins) AS total_wins,
    sum(games) AS total_games
FROM analytics.meta_winrate_facts
WHERE %s
GROUP BY entity_key
ORDER BY total_games DESC, entity_key ASC
`, strings.Join(clauses, " AND "))

	rows, err := s.conn.Query(clickhouse.Context(ctx, clickhouse.WithParameters(params)), q)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	out := make([]MetaWinrateRow, 0)
	for rows.Next() {
		var r MetaWinrateRow
		if err := rows.Scan(&r.EntityKey, &r.EntityName, &r.Wins, &r.Games); err != nil {
			return nil, err
		}
		if r.Games > 0 {
			r.WinratePct = (float64(r.Wins) / float64(r.Games)) * 100.0
		}
		out = append(out, r)
	}
	return out, rows.Err()
}

func (s *ClickHouseStatsStore) LoadLeaderboardSnapshot(ctx context.Context, snapshotID uuid.UUID, entries []LeaderboardEntry) error {
	if len(entries) == 0 {
		return nil
	}
	batch, err := s.conn.PrepareBatch(ctx, `
		INSERT INTO analytics.leaderboard_snapshots (
			snapshot_id, region, season, mode, observed_at, rank, account_id, rating
		)
	`)
	if err != nil {
		return err
	}
	for _, e := range entries {
		if err := batch.Append(
			snapshotID, e.Region, e.Season, e.Mode, e.ObservedAt.UTC(), e.Rank, e.AccountID, e.Rating,
		); err != nil {
			return err
		}
	}
	return batch.Send()
}

// QueryLeaderboard reads a specific snapshot or the latest available observed_at for (region, season, mode),
// returning ArchivePresent=false when no historical snapshot exists for that slice.
func (s *ClickHouseStatsStore) QueryLeaderboard(
	ctx context.Context,
	snapshotID uuid.UUID,
	region string,
	season uint32,
	mode string,
) (LeaderboardResponse, error) {
	params := clickhouse.Parameters{
		"snapshot_id": snapshotID.String(),
		"region":      region,
		"season":      fmt.Sprintf("%d", season),
		"mode":        mode,
	}
	rows, err := s.conn.Query(clickhouse.Context(ctx, clickhouse.WithParameters(params)), `
		SELECT region, season, mode, observed_at, rank, account_id, rating
		FROM analytics.leaderboard_snapshots
		WHERE snapshot_id = {snapshot_id:UUID}
		  AND region = {region:String}
		  AND season = {season:UInt32}
		  AND mode = {mode:String}
		ORDER BY rank ASC, account_id ASC
	`)
	if err != nil {
		return LeaderboardResponse{}, err
	}
	defer rows.Close()

	entries := make([]LeaderboardEntry, 0)
	var obs *string
	for rows.Next() {
		var e LeaderboardEntry
		if err := rows.Scan(&e.Region, &e.Season, &e.Mode, &e.ObservedAt, &e.Rank, &e.AccountID, &e.Rating); err != nil {
			return LeaderboardResponse{}, err
		}
		if obs == nil {
			ts := e.ObservedAt.UTC().Format(time.RFC3339)
			obs = &ts
		}
		entries = append(entries, e)
	}
	if err := rows.Err(); err != nil {
		return LeaderboardResponse{}, err
	}
	return LeaderboardResponse{
		Data:           entries,
		ArchivePresent: len(entries) > 0,
		ObservedAt:     obs,
		Count:          len(entries),
	}, nil
}
