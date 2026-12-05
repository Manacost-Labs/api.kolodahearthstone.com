package battlegrounds

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"regexp"
	"sort"
	"strings"
)

var (
	heroPattern      = regexp.MustCompile(`^[A-Za-z0-9_]{1,80}$`)
	archetypePattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,100}$`)
)

// MatchesFilter holds validated query filters for GET /v1/battlegrounds/matches.
type MatchesFilter struct {
	Hero      *string
	Build     *int64
	Complete  *bool
	Day       *string
	Patch     *string
	Tribe     *string
	Archetype *string
	Limit     int
	Offset    int
}

// ParseMatchesFilter validates query parameters matching app/routers/bg.py battlegrounds_matches.
func ParseMatchesFilter(
	hero, patch, tribe, archetype, day string,
	hasHero, hasPatch, hasTribe, hasArchetype, hasDay bool,
	build *int64, complete *bool, limit, offset int,
) (MatchesFilter, error) {
	base, err := ParseGroupsFilter(day, patch, tribe, hasDay, hasPatch, hasTribe)
	if err != nil {
		return MatchesFilter{}, err
	}
	f := MatchesFilter{
		Day:      base.Day,
		Patch:    base.Patch,
		Tribe:    base.Tribe,
		Build:    build,
		Complete: complete,
		Limit:    limit,
		Offset:   offset,
	}
	if hasHero {
		if !heroPattern.MatchString(hero) {
			return f, &ValidationError{Field: "hero", Message: "must match ^[A-Za-z0-9_]{1,80}$"}
		}
		v := hero
		f.Hero = &v
	}
	if build != nil && *build < 0 {
		return f, &ValidationError{Field: "build", Message: "must be >= 0"}
	}
	if hasArchetype {
		if !archetypePattern.MatchString(archetype) {
			return f, &ValidationError{Field: "archetype", Message: "must match ^[A-Za-z0-9_-]{1,100}$"}
		}
		v := archetype
		f.Archetype = &v
	}
	if f.Limit < 1 || f.Limit > 200 {
		return f, &ValidationError{Field: "limit", Message: "must be between 1 and 200"}
	}
	if f.Offset < 0 || f.Offset > 20000 {
		return f, &ValidationError{Field: "offset", Message: "must be between 0 and 20000"}
	}
	return f, nil
}

// MatchSummary matches app/firestone_bg_match_store.py _summary.
type MatchSummary struct {
	ReviewID        string  `json:"review_id"`
	HeroCardID      string  `json:"hero_card_id"`
	Build           int64   `json:"build"`
	PlayedAtMs      int64   `json:"played_at_ms"`
	DurationSeconds *int64  `json:"duration_seconds"`
	Turns           *int64  `json:"turns"`
	Rating          *int64  `json:"rating"`
	HasPostMatch    bool    `json:"has_post_match"`
	HasReplay       bool    `json:"has_replay"`
	ReplaySHA256    *string `json:"replay_sha256"`
	ReplayXMLBytes  *int64  `json:"replay_xml_bytes"`
	PlayedDay       *string `json:"played_day"`
	Patch           *string `json:"patch"`
	PatchSource     *string `json:"patch_source"`
	DominantTribe   *string `json:"dominant_tribe"`
	Complete        bool    `json:"complete"`
	WatchURL        string  `json:"watch_url"`
}

// BoardHistoryCoverage matches app/firestone_bg_match_store.py _board_history_coverage.
type BoardHistoryCoverage struct {
	ExpectedTurns *int64 `json:"expected_turns"`
	RecordedTurns []int  `json:"recorded_turns"`
	MissingTurns  []int  `json:"missing_turns"`
	Complete      *bool  `json:"complete"`
}

// MatchDetail matches GET /v1/battlegrounds/matches/{review_id} data payload.
type MatchDetail struct {
	MatchSummary
	ReplayURL            string               `json:"replay_url,omitempty"`
	Catalogue            json.RawMessage      `json:"catalogue"`
	PostMatch            json.RawMessage      `json:"post_match"`
	BoardHistoryCoverage BoardHistoryCoverage `json:"board_history_coverage"`
	FinalBoard           json.RawMessage      `json:"final_board"`
}

// ReplayArtifact holds ZIP bytes and SHA-256 digest for /matches/{review_id}/replay.
type ReplayArtifact struct {
	Content []byte
	SHA256  string
}

// MatchLibraryStore extends GroupsStore with match list, detail, and replay reads.
type MatchLibraryStore interface {
	GroupsStore
	ListMatches(ctx context.Context, filter MatchesFilter) ([]MatchSummary, int, error)
	GetMatch(ctx context.Context, reviewID string) (*MatchDetail, error)
	GetReplay(ctx context.Context, reviewID string) (*ReplayArtifact, error)
}

// ComputeBoardHistoryCoverage mirrors app/firestone_bg_match_store.py::_board_history_coverage exactly.
func ComputeBoardHistoryCoverage(postMatchRaw json.RawMessage, turns *int64) BoardHistoryCoverage {
	recordedSet := make(map[int]struct{})
	hasHistoryList := false

	if len(postMatchRaw) > 0 && string(postMatchRaw) != "null" {
		var pm map[string]any
		if err := json.Unmarshal(postMatchRaw, &pm); err == nil {
			if hist, ok := pm["boardHistory"].([]any); ok {
				hasHistoryList = true
				for _, entry := range hist {
					m, ok := entry.(map[string]any)
					if !ok {
						continue
					}
					if _, ok := m["board"].([]any); !ok {
						continue
					}
					tVal, ok := m["turn"].(float64)
					if !ok || tVal <= 0 || math.Trunc(tVal) != tVal {
						continue
					}
					recordedSet[int(tVal)] = struct{}{}
				}
			}
		}
	}

	recorded := make([]int, 0, len(recordedSet))
	for t := range recordedSet {
		recorded = append(recorded, t)
	}
	sort.Ints(recorded)

	var (
		expected *int64
		missing  []int
		complete *bool
	)
	if turns != nil && *turns >= 1 && *turns <= 100 {
		exp := *turns
		expected = &exp
		missing = make([]int, 0)
		for t := 1; t <= int(exp); t++ {
			if _, ok := recordedSet[t]; !ok {
				missing = append(missing, t)
			}
		}
		if hasHistoryList {
			c := len(missing) == 0
			complete = &c
		}
	}
	return BoardHistoryCoverage{
		ExpectedTurns: expected,
		RecordedTurns: recorded,
		MissingTurns:  missing,
		Complete:      complete,
	}
}

// ListMatches queries public matches with exact pagination and filter parity.
func (s *SQLiteStore) ListMatches(ctx context.Context, filter MatchesFilter) ([]MatchSummary, int, error) {
	if _, err := os.Stat(s.Path); errors.Is(err, os.ErrNotExist) {
		return make([]MatchSummary, 0), 0, nil
	} else if err != nil {
		return nil, 0, err
	}

	db, err := openSQLiteReadOnly(s.Path)
	if err != nil {
		return nil, 0, err
	}
	defer db.Close()

	factsPresent, err := hasFactsTable(ctx, db)
	if err != nil {
		return nil, 0, err
	}
	if !factsPresent && (filter.Day != nil || filter.Patch != nil || filter.Tribe != nil) {
		return make([]MatchSummary, 0), 0, nil
	}

	clauses := []string{sqlitePublicPredicate}
	args := make([]any, 0, 8)
	if filter.Hero != nil {
		clauses = append(clauses, "m.hero_card_id = ?")
		args = append(args, *filter.Hero)
	}
	if filter.Build != nil {
		clauses = append(clauses, "m.build = ?")
		args = append(args, *filter.Build)
	}
	if filter.Complete != nil {
		clauses = append(clauses, "(m.post_match IS NOT NULL AND m.replay_sha256 IS NOT NULL) = ?")
		if *filter.Complete {
			args = append(args, 1)
		} else {
			args = append(args, 0)
		}
	}
	if filter.Archetype != nil {
		clauses = append(clauses, "COALESCE(NULLIF(json_extract(m.catalogue, '$.bgsCompArchetype'), ''), json_extract(m.catalogue, '$.archetype')) = ?")
		args = append(args, *filter.Archetype)
	}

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
			       NULL AS patch_source, NULL AS dominant_tribe, NULL AS final_board WHERE 0
		) f ON m.review_id = f.review_id`
	}

	whereClause := " WHERE " + strings.Join(clauses, " AND ")
	var total int
	if err := db.QueryRowContext(ctx, "SELECT count(*) "+fromClause+whereClause, args...).Scan(&total); err != nil {
		return nil, 0, fmt.Errorf("count sqlite matches: %w", err)
	}

	listArgs := append(append([]any{}, args...), filter.Limit, filter.Offset)
	rows, err := db.QueryContext(ctx, `
		SELECT m.review_id, m.hero_card_id, m.build, m.played_at_ms, m.duration_seconds, m.turns, m.rating,
		       m.post_match IS NOT NULL AS has_post_match, m.replay_sha256 IS NOT NULL AS has_replay,
		       m.replay_sha256, m.replay_xml_bytes, f.played_day, f.patch, f.patch_source, f.dominant_tribe
		`+fromClause+whereClause+`
		ORDER BY m.played_at_ms DESC, m.review_id ASC LIMIT ? OFFSET ?
	`, listArgs...)
	if err != nil {
		return nil, 0, fmt.Errorf("list sqlite matches: %w", err)
	}
	defer rows.Close()

	items := make([]MatchSummary, 0)
	for rows.Next() {
		item, err := scanMatchSummary(rows)
		if err != nil {
			return nil, 0, err
		}
		items = append(items, item)
	}
	return items, total, rows.Err()
}

// GetMatch returns a single public match detail or nil if missing / historyOnly.
func (s *SQLiteStore) GetMatch(ctx context.Context, reviewID string) (*MatchDetail, error) {
	if _, err := os.Stat(s.Path); errors.Is(err, os.ErrNotExist) {
		return nil, nil
	} else if err != nil {
		return nil, err
	}

	db, err := openSQLiteReadOnly(s.Path)
	if err != nil {
		return nil, err
	}
	defer db.Close()

	factsPresent, err := hasFactsTable(ctx, db)
	if err != nil {
		return nil, err
	}
	fromClause := "FROM bg_matches m LEFT JOIN bg_match_facts f ON m.review_id = f.review_id"
	if !factsPresent {
		fromClause = `FROM bg_matches m LEFT JOIN (
			SELECT NULL AS review_id, NULL AS played_day, NULL AS patch,
			       NULL AS patch_source, NULL AS dominant_tribe, NULL AS final_board WHERE 0
		) f ON m.review_id = f.review_id`
	}

	var (
		summary    MatchSummary
		dur, turns sql.NullInt64
		rating     sql.NullInt64
		xmlBytes   sql.NullInt64
		sha        sql.NullString
		day, patch sql.NullString
		patchSrc   sql.NullString
		domTribe   sql.NullString
		hasPM      int
		hasRep     int
		catStr     string
		pmStr      sql.NullString
		fbStr      sql.NullString
	)
	err = db.QueryRowContext(ctx, `
		SELECT m.review_id, m.hero_card_id, m.build, m.played_at_ms, m.duration_seconds, m.turns, m.rating,
		       m.post_match IS NOT NULL, m.replay_sha256 IS NOT NULL,
		       m.replay_sha256, m.replay_xml_bytes, f.played_day, f.patch, f.patch_source, f.dominant_tribe,
		       m.catalogue, m.post_match, f.final_board
		`+fromClause+` WHERE m.review_id = ? AND `+sqlitePublicPredicate, reviewID).Scan(
		&summary.ReviewID, &summary.HeroCardID, &summary.Build, &summary.PlayedAtMs,
		&dur, &turns, &rating, &hasPM, &hasRep, &sha, &xmlBytes,
		&day, &patch, &patchSrc, &domTribe, &catStr, &pmStr, &fbStr,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("get sqlite match: %w", err)
	}

	summary.DurationSeconds = nullInt64Ptr(dur)
	summary.Turns = nullInt64Ptr(turns)
	summary.Rating = nullInt64Ptr(rating)
	summary.HasPostMatch = hasPM == 1
	summary.HasReplay = hasRep == 1
	summary.ReplaySHA256 = nullStringPtr(sha)
	summary.ReplayXMLBytes = nullInt64Ptr(xmlBytes)
	summary.PlayedDay = nullStringPtr(day)
	summary.Patch = nullStringPtr(patch)
	summary.PatchSource = nullStringPtr(patchSrc)
	summary.DominantTribe = nullStringPtr(domTribe)
	summary.Complete = summary.HasPostMatch && summary.HasReplay
	summary.WatchURL = "https://replays.firestoneapp.com/?reviewId=" + summary.ReviewID

	postMatchJSON := json.RawMessage("null")
	if pmStr.Valid && pmStr.String != "" {
		postMatchJSON = json.RawMessage(pmStr.String)
	}
	finalBoardJSON := json.RawMessage("null")
	if fbStr.Valid && fbStr.String != "" {
		finalBoardJSON = json.RawMessage(fbStr.String)
	}

	detail := &MatchDetail{
		MatchSummary:         summary,
		Catalogue:            json.RawMessage(catStr),
		PostMatch:            postMatchJSON,
		BoardHistoryCoverage: ComputeBoardHistoryCoverage(postMatchJSON, summary.Turns),
		FinalBoard:           finalBoardJSON,
	}
	if summary.HasReplay {
		detail.ReplayURL = "/v1/battlegrounds/matches/" + summary.ReviewID + "/replay"
	}
	return detail, nil
}

// GetReplay returns the public ZIP artifact and SHA-256 digest, or nil if unavailable / historyOnly.
func (s *SQLiteStore) GetReplay(ctx context.Context, reviewID string) (*ReplayArtifact, error) {
	if _, err := os.Stat(s.Path); errors.Is(err, os.ErrNotExist) {
		return nil, nil
	} else if err != nil {
		return nil, err
	}
	db, err := openSQLiteReadOnly(s.Path)
	if err != nil {
		return nil, err
	}
	defer db.Close()

	var (
		zipBytes []byte
		sha      string
	)
	err = db.QueryRowContext(ctx, `
		SELECT m.replay_zip, m.replay_sha256
		FROM bg_matches m
		WHERE m.review_id = ? AND m.replay_sha256 IS NOT NULL AND `+sqlitePublicPredicate,
		reviewID,
	).Scan(&zipBytes, &sha)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("get sqlite replay: %w", err)
	}
	return &ReplayArtifact{Content: zipBytes, SHA256: sha}, nil
}

func scanMatchSummary(rows *sql.Rows) (MatchSummary, error) {
	var (
		s          MatchSummary
		dur, turns sql.NullInt64
		rating     sql.NullInt64
		xmlBytes   sql.NullInt64
		sha        sql.NullString
		day, patch sql.NullString
		patchSrc   sql.NullString
		domTribe   sql.NullString
		hasPM      int
		hasRep     int
	)
	if err := rows.Scan(
		&s.ReviewID, &s.HeroCardID, &s.Build, &s.PlayedAtMs,
		&dur, &turns, &rating, &hasPM, &hasRep, &sha, &xmlBytes,
		&day, &patch, &patchSrc, &domTribe,
	); err != nil {
		return MatchSummary{}, err
	}
	s.DurationSeconds = nullInt64Ptr(dur)
	s.Turns = nullInt64Ptr(turns)
	s.Rating = nullInt64Ptr(rating)
	s.HasPostMatch = hasPM == 1
	s.HasReplay = hasRep == 1
	s.ReplaySHA256 = nullStringPtr(sha)
	s.ReplayXMLBytes = nullInt64Ptr(xmlBytes)
	s.PlayedDay = nullStringPtr(day)
	s.Patch = nullStringPtr(patch)
	s.PatchSource = nullStringPtr(patchSrc)
	s.DominantTribe = nullStringPtr(domTribe)
	s.Complete = s.HasPostMatch && s.HasReplay
	s.WatchURL = "https://replays.firestoneapp.com/?reviewId=" + s.ReviewID
	return s, nil
}

func nullInt64Ptr(n sql.NullInt64) *int64 {
	if !n.Valid {
		return nil
	}
	v := n.Int64
	return &v
}
