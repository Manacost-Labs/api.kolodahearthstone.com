package battlegrounds

import (
	"context"
	"fmt"
	"strings"

	"github.com/ClickHouse/clickhouse-go/v2"
	"github.com/ClickHouse/clickhouse-go/v2/lib/driver"
	"github.com/google/uuid"
)

// ActiveSnapshotProvider supplies the currently active published snapshot UUID and generation.
// In production this reads publication.active_revision from PostgreSQL; tests may inject
// an in-memory or PostgreSQL-backed provider.
type ActiveSnapshotProvider interface {
	ActiveSnapshot(ctx context.Context, datasetID string) (snapshotID *uuid.UUID, generation int64, err error)
}

// StaticSnapshotProvider is useful for CLI verification, benchmarks, and deterministic tests.
type StaticSnapshotProvider struct {
	SnapshotID *uuid.UUID
	Generation int64
}

func (p StaticSnapshotProvider) ActiveSnapshot(_ context.Context, _ string) (*uuid.UUID, int64, error) {
	return p.SnapshotID, p.Generation, nil
}

// ClickHouseStore serves Battlegrounds match groups and loads snapshots into ClickHouse.
type ClickHouseStore struct {
	conn     driver.Conn
	provider ActiveSnapshotProvider
}

// NewClickHouseStore constructs a ClickHouseStore using an existing clickhouse-go/v2 native connection.
func NewClickHouseStore(conn driver.Conn, provider ActiveSnapshotProvider) *ClickHouseStore {
	return &ClickHouseStore{
		conn:     conn,
		provider: provider,
	}
}

// EnsureSchema applies the analytics database and MergeTree table DDL idempotently.
func (s *ClickHouseStore) EnsureSchema(ctx context.Context, ddl string) error {
	for _, stmt := range strings.Split(ddl, ";") {
		q := strings.TrimSpace(stmt)
		if q == "" {
			continue
		}
		if err := s.conn.Exec(ctx, q); err != nil {
			return fmt.Errorf("apply clickhouse ddl: %w", err)
		}
	}
	return nil
}

// LoadSnapshot inserts a full immutable public snapshot into analytics.bg_public_match_facts
// in batches and verifies duplicate-free insertion by review_id before returning.
func (s *ClickHouseStore) LoadSnapshot(ctx context.Context, snapshotID uuid.UUID, facts []PublicMatchFact) error {
	seen := make(map[string]struct{}, len(facts))
	for _, f := range facts {
		if _, dup := seen[f.ReviewID]; dup {
			return fmt.Errorf("duplicate review_id %q inside candidate snapshot %s", f.ReviewID, snapshotID)
		}
		seen[f.ReviewID] = struct{}{}
	}
	if len(facts) == 0 {
		return nil
	}

	const batchSize = 5000
	for start := 0; start < len(facts); start += batchSize {
		end := start + batchSize
		if end > len(facts) {
			end = len(facts)
		}
		batch, err := s.conn.PrepareBatch(ctx, `
			INSERT INTO analytics.bg_public_match_facts (
				snapshot_id, review_id, played_day, played_day_sort, partition_month,
				patch, build, dominant_tribe, tribes, has_post_match, has_replay, archive_revision
			)
		`)
		if err != nil {
			return fmt.Errorf("prepare clickhouse batch: %w", err)
		}
		for _, f := range facts[start:end] {
			partMonth, err := PartitionMonth(f.PlayedDay)
			if err != nil {
				return fmt.Errorf("partition month for %s: %w", f.ReviewID, err)
			}
			daySort := ""
			if f.PlayedDay != nil {
				daySort = *f.PlayedDay
			}
			tribes := f.Tribes
			if tribes == nil {
				tribes = []string{}
			}
			if err := batch.Append(
				snapshotID,
				f.ReviewID,
				f.PlayedDay,
				daySort,
				partMonth,
				f.Patch,
				f.Build,
				f.DominantTribe,
				tribes,
				f.HasPostMatch,
				f.HasReplay,
				f.ArchiveRevision,
			); err != nil {
				return fmt.Errorf("append clickhouse row %s: %w", f.ReviewID, err)
			}
		}
		if err := batch.Send(); err != nil {
			return fmt.Errorf("send clickhouse batch: %w", err)
		}
	}
	return nil
}

// QueryGroups runs the parameterized Section 4 ClickHouse query against the currently active snapshot.
func (s *ClickHouseStore) QueryGroups(ctx context.Context, filter GroupsFilter) (GroupsResult, error) {
	if s.provider == nil {
		return GroupsResult{}, fmt.Errorf("clickhouse store has no active snapshot provider")
	}
	snapshotID, generation, err := s.provider.ActiveSnapshot(ctx, DatasetID)
	if err != nil {
		return GroupsResult{}, fmt.Errorf("resolve active snapshot: %w", err)
	}
	if snapshotID == nil {
		return GroupsResult{
			Groups:   make([]MatchGroup, 0),
			Revision: fmt.Sprintf("ch:empty:gen=%d", generation),
		}, nil
	}
	groups, err := s.QueryGroupsForSnapshot(ctx, *snapshotID, filter)
	if err != nil {
		return GroupsResult{}, err
	}
	return GroupsResult{
		Groups:   groups,
		Revision: fmt.Sprintf("ch:%s:gen=%d", snapshotID.String(), generation),
	}, nil
}

// QueryGroupsForSnapshot runs the Section 4 query against a specific snapshot UUID.
func (s *ClickHouseStore) QueryGroupsForSnapshot(ctx context.Context, snapshotID uuid.UUID, filter GroupsFilter) ([]MatchGroup, error) {
	clauses := []string{"snapshot_id = {snapshot_id:UUID}"}
	params := clickhouse.Parameters{
		"snapshot_id": snapshotID.String(),
	}
	if filter.Day != nil {
		clauses = append(clauses, "played_day = {day:String}")
		params["day"] = *filter.Day
	}
	if filter.Patch != nil {
		clauses = append(clauses, "patch = {patch:String}")
		params["patch"] = *filter.Patch
	}
	if filter.Tribe != nil {
		clauses = append(clauses, "has(tribes, {tribe:String})")
		params["tribe"] = *filter.Tribe
	}

	query := fmt.Sprintf(`
SELECT
    played_day, patch, build, dominant_tribe,
    count() AS total,
    countIf(has_post_match = 1 AND has_replay = 1) AS complete
FROM analytics.bg_public_match_facts
WHERE %s
GROUP BY played_day, patch, build, dominant_tribe
ORDER BY played_day DESC NULLS LAST, build DESC, total DESC,
         dominant_tribe ASC NULLS FIRST, patch ASC NULLS FIRST
`, strings.Join(clauses, "\n  AND "))

	qCtx := clickhouse.Context(ctx, clickhouse.WithParameters(params))
	rows, err := s.conn.Query(qCtx, query)
	if err != nil {
		return nil, fmt.Errorf("query clickhouse groups: %w", err)
	}
	defer rows.Close()

	groups := make([]MatchGroup, 0)
	for rows.Next() {
		var (
			playedDay     *string
			patch         *string
			build         int64
			dominantTribe *string
			total         uint64
			complete      uint64
		)
		if err := rows.Scan(&playedDay, &patch, &build, &dominantTribe, &total, &complete); err != nil {
			return nil, fmt.Errorf("scan clickhouse group row: %w", err)
		}
		groups = append(groups, MatchGroup{
			PlayedDay:     playedDay,
			Patch:         patch,
			Build:         build,
			DominantTribe: dominantTribe,
			Total:         total,
			Complete:      complete,
		})
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate clickhouse group rows: %w", err)
	}
	return groups, nil
}

// SnapshotStats returns row count, unique review_id count, and canonical fact rows for reconciliation.
func (s *ClickHouseStore) SnapshotStats(ctx context.Context, snapshotID uuid.UUID) (rowCount uint64, uniqueReviewIDs uint64, err error) {
	qCtx := clickhouse.Context(ctx, clickhouse.WithParameters(clickhouse.Parameters{
		"snapshot_id": snapshotID.String(),
	}))
	err = s.conn.QueryRow(qCtx, `
		SELECT count(), uniqExact(review_id)
		FROM analytics.bg_public_match_facts
		WHERE snapshot_id = {snapshot_id:UUID}
	`).Scan(&rowCount, &uniqueReviewIDs)
	return rowCount, uniqueReviewIDs, err
}

// ReadSnapshotFacts reads back all rows for snapshotID ordered by review_id for canonical checksum verification.
func (s *ClickHouseStore) ReadSnapshotFacts(ctx context.Context, snapshotID uuid.UUID) ([]PublicMatchFact, error) {
	qCtx := clickhouse.Context(ctx, clickhouse.WithParameters(clickhouse.Parameters{
		"snapshot_id": snapshotID.String(),
	}))
	rows, err := s.conn.Query(qCtx, `
		SELECT review_id, played_day, patch, build, dominant_tribe, tribes,
		       has_post_match, has_replay, archive_revision
		FROM analytics.bg_public_match_facts
		WHERE snapshot_id = {snapshot_id:UUID}
		ORDER BY review_id ASC
	`)
	if err != nil {
		return nil, fmt.Errorf("read clickhouse snapshot facts: %w", err)
	}
	defer rows.Close()

	facts := make([]PublicMatchFact, 0)
	for rows.Next() {
		var f PublicMatchFact
		if err := rows.Scan(
			&f.ReviewID, &f.PlayedDay, &f.Patch, &f.Build, &f.DominantTribe,
			&f.Tribes, &f.HasPostMatch, &f.HasReplay, &f.ArchiveRevision,
		); err != nil {
			return nil, fmt.Errorf("scan clickhouse snapshot fact: %w", err)
		}
		facts = append(facts, f)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return facts, nil
}
