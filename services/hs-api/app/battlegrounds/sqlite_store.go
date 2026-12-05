package battlegrounds

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strings"

	_ "modernc.org/sqlite"
)

const sqlitePublicPredicate = "json_extract(m.catalogue, '$.historyOnly') IS NOT 1"

// SQLiteStore reads public Battlegrounds match groups directly from a Firestone SQLite archive.
type SQLiteStore struct {
	Path string
}

// NewSQLiteStore creates a read-only SQLite adapter targeting path.
func NewSQLiteStore(path string) *SQLiteStore {
	return &SQLiteStore{Path: path}
}

func openSQLiteReadOnly(path string) (*sql.DB, error) {
	abs, err := filepath.Abs(path)
	if err != nil {
		return nil, err
	}
	u := url.URL{
		Scheme:   "file",
		Path:     abs,
		RawQuery: "mode=ro&_pragma=busy_timeout(5000)",
	}
	db, err := sql.Open("sqlite", u.String())
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(4)
	return db, nil
}

func hasFactsTable(ctx context.Context, db *sql.DB) (bool, error) {
	var exists int
	err := db.QueryRowContext(
		ctx,
		`SELECT 1 FROM sqlite_master WHERE type='table' AND name='bg_match_facts'`,
	).Scan(&exists)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return exists == 1, nil
}

// QueryGroups executes the exact equivalent of app/firestone_bg_match_store.py group_matches
// with deterministic patch tie-breaking matching ClickHouse (patch ASC NULLS FIRST).
func (s *SQLiteStore) QueryGroups(ctx context.Context, filter GroupsFilter) (GroupsResult, error) {
	if _, err := os.Stat(s.Path); errors.Is(err, os.ErrNotExist) {
		return GroupsResult{
			Groups:   make([]MatchGroup, 0),
			Revision: "sqlite:missing",
		}, nil
	} else if err != nil {
		return GroupsResult{}, fmt.Errorf("stat sqlite library: %w", err)
	}

	db, err := openSQLiteReadOnly(s.Path)
	if err != nil {
		return GroupsResult{}, fmt.Errorf("open sqlite library: %w", err)
	}
	defer db.Close()

	factsPresent, err := hasFactsTable(ctx, db)
	if err != nil {
		return GroupsResult{}, fmt.Errorf("inspect sqlite schema: %w", err)
	}

	var revision string
	if err := db.QueryRowContext(
		ctx,
		`SELECT COALESCE(COUNT(*), 0) || ':' || COALESCE(MAX(revision), 0) || ':' || COALESCE(SUM(revision), 0) FROM bg_matches`,
	).Scan(&revision); err != nil {
		return GroupsResult{}, fmt.Errorf("read sqlite revision: %w", err)
	}

	// Legacy archives without bg_match_facts can still serve unfiltered queries,
	// while any fact-based filter (day, patch, tribe) yields an empty list.
	if !factsPresent && (filter.Day != nil || filter.Patch != nil || filter.Tribe != nil) {
		return GroupsResult{
			Groups:   make([]MatchGroup, 0),
			Revision: "sqlite:" + revision,
		}, nil
	}

	clauses := []string{sqlitePublicPredicate}
	args := make([]any, 0, 3)

	var fromClause string
	if factsPresent {
		fromClause = "FROM bg_matches m LEFT JOIN bg_match_facts f ON m.review_id = f.review_id"
		if filter.Day != nil {
			clauses = append(clauses, "f.played_day = ?")
			args = append(args, *filter.Day)
		}
		if filter.Patch != nil {
			clauses = append(clauses, "f.patch = ?")
			args = append(args, *filter.Patch)
		}
		if filter.Tribe != nil {
			clauses = append(clauses, "EXISTS (SELECT 1 FROM json_each(f.final_board, '$.tribe_counts') WHERE key = ?)")
			args = append(args, *filter.Tribe)
		}
	} else {
		fromClause = `FROM bg_matches m LEFT JOIN (
			SELECT NULL AS review_id, NULL AS played_day, NULL AS patch,
			       NULL AS dominant_tribe, NULL AS final_board WHERE 0
		) f ON m.review_id = f.review_id`
	}

	query := fmt.Sprintf(`
		SELECT f.played_day, f.patch, m.build, f.dominant_tribe,
		       count(*) AS total,
		       count(*) FILTER (WHERE m.post_match IS NOT NULL AND m.replay_sha256 IS NOT NULL) AS complete
		%s
		WHERE %s
		GROUP BY f.played_day, f.patch, m.build, f.dominant_tribe
		ORDER BY f.played_day DESC, m.build DESC, total DESC, f.dominant_tribe ASC, f.patch ASC
	`, fromClause, strings.Join(clauses, " AND "))

	rows, err := db.QueryContext(ctx, query, args...)
	if err != nil {
		return GroupsResult{}, fmt.Errorf("query sqlite groups: %w", err)
	}
	defer rows.Close()

	groups := make([]MatchGroup, 0)
	for rows.Next() {
		var (
			playedDay     sql.NullString
			patch         sql.NullString
			build         int64
			dominantTribe sql.NullString
			total         uint64
			complete      uint64
		)
		if err := rows.Scan(&playedDay, &patch, &build, &dominantTribe, &total, &complete); err != nil {
			return GroupsResult{}, fmt.Errorf("scan sqlite group row: %w", err)
		}
		groups = append(groups, MatchGroup{
			PlayedDay:     nullStringPtr(playedDay),
			Patch:         nullStringPtr(patch),
			Build:         build,
			DominantTribe: nullStringPtr(dominantTribe),
			Total:         total,
			Complete:      complete,
		})
	}
	if err := rows.Err(); err != nil {
		return GroupsResult{}, fmt.Errorf("iterate sqlite group rows: %w", err)
	}

	return GroupsResult{
		Groups:   groups,
		Revision: "sqlite:" + revision,
	}, nil
}

// ExtractPublicMatchFacts reads all public (non-historyOnly) matches from SQLite for
// loading into ClickHouse and reconciliation.
func (s *SQLiteStore) ExtractPublicMatchFacts(ctx context.Context) ([]PublicMatchFact, error) {
	if _, err := os.Stat(s.Path); errors.Is(err, os.ErrNotExist) {
		return make([]PublicMatchFact, 0), nil
	} else if err != nil {
		return nil, fmt.Errorf("stat sqlite library: %w", err)
	}

	db, err := openSQLiteReadOnly(s.Path)
	if err != nil {
		return nil, fmt.Errorf("open sqlite library: %w", err)
	}
	defer db.Close()

	factsPresent, err := hasFactsTable(ctx, db)
	if err != nil {
		return nil, fmt.Errorf("inspect sqlite schema: %w", err)
	}

	var query string
	if factsPresent {
		query = fmt.Sprintf(`
			SELECT m.review_id, f.played_day, f.patch, m.build, f.dominant_tribe, f.final_board,
			       CASE WHEN m.post_match IS NOT NULL THEN 1 ELSE 0 END AS has_post_match,
			       CASE WHEN m.replay_sha256 IS NOT NULL THEN 1 ELSE 0 END AS has_replay,
			       m.revision
			FROM bg_matches m
			LEFT JOIN bg_match_facts f ON m.review_id = f.review_id
			WHERE %s
			ORDER BY m.review_id ASC
		`, sqlitePublicPredicate)
	} else {
		query = fmt.Sprintf(`
			SELECT m.review_id, NULL, NULL, m.build, NULL, NULL,
			       CASE WHEN m.post_match IS NOT NULL THEN 1 ELSE 0 END AS has_post_match,
			       CASE WHEN m.replay_sha256 IS NOT NULL THEN 1 ELSE 0 END AS has_replay,
			       m.revision
			FROM bg_matches m
			WHERE %s
			ORDER BY m.review_id ASC
		`, sqlitePublicPredicate)
	}

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return nil, fmt.Errorf("extract sqlite public facts: %w", err)
	}
	defer rows.Close()

	facts := make([]PublicMatchFact, 0)
	for rows.Next() {
		var (
			reviewID      string
			playedDay     sql.NullString
			patch         sql.NullString
			build         int64
			dominantTribe sql.NullString
			finalBoard    sql.NullString
			hasPostMatch  uint8
			hasReplay     uint8
			archiveRev    int64
		)
		if err := rows.Scan(
			&reviewID, &playedDay, &patch, &build, &dominantTribe, &finalBoard,
			&hasPostMatch, &hasReplay, &archiveRev,
		); err != nil {
			return nil, fmt.Errorf("scan public match fact: %w", err)
		}
		tribes, err := extractTribeKeys(finalBoard)
		if err != nil {
			return nil, fmt.Errorf("parse final_board for %s: %w", reviewID, err)
		}
		facts = append(facts, PublicMatchFact{
			ReviewID:        reviewID,
			PlayedDay:       nullStringPtr(playedDay),
			Patch:           nullStringPtr(patch),
			Build:           build,
			DominantTribe:   nullStringPtr(dominantTribe),
			Tribes:          tribes,
			HasPostMatch:    hasPostMatch,
			HasReplay:       hasReplay,
			ArchiveRevision: archiveRev,
		})
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate public match facts: %w", err)
	}
	return facts, nil
}

// extractTribeKeys extracts every key present in final_board.tribe_counts (even if its value is 0),
// matching SQLite's json_each(f.final_board, '$.tribe_counts') key presence semantics.
func extractTribeKeys(finalBoard sql.NullString) ([]string, error) {
	if !finalBoard.Valid || strings.TrimSpace(finalBoard.String) == "" {
		return []string{}, nil
	}
	var payload struct {
		TribeCounts map[string]json.RawMessage `json:"tribe_counts"`
	}
	if err := json.Unmarshal([]byte(finalBoard.String), &payload); err != nil {
		return nil, err
	}
	if len(payload.TribeCounts) == 0 {
		return []string{}, nil
	}
	keys := make([]string, 0, len(payload.TribeCounts))
	for k := range payload.TribeCounts {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys, nil
}

func nullStringPtr(ns sql.NullString) *string {
	if !ns.Valid {
		return nil
	}
	v := ns.String
	return &v
}
