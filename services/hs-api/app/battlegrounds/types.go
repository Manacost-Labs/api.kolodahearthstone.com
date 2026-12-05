package battlegrounds

import (
	"context"
	"fmt"
	"regexp"
	"strings"
	"time"
)

const (
	// Timezone is the canonical calendar timezone for Battlegrounds played_day grouping.
	Timezone = "Europe/Warsaw"
	// DatasetID identifies the Battlegrounds public match groups dataset in publication tables.
	DatasetID = "firestone_bg_matches"
	// ProjectionID identifies the ClickHouse MergeTree projection in projection_receipt.
	ProjectionID = "clickhouse:analytics.bg_public_match_facts:v1"
)

var (
	tribePattern = regexp.MustCompile(`^[A-Za-z_]{1,30}$`)
	dayPattern   = regexp.MustCompile(`^\d{4}-\d{2}-\d{2}$`)
)

// MatchGroup matches the exact JSON shape returned by FastAPI
// GET /v1/battlegrounds/matches/groups.
type MatchGroup struct {
	PlayedDay     *string `json:"played_day"`
	Patch         *string `json:"patch"`
	Build         int64   `json:"build"`
	DominantTribe *string `json:"dominant_tribe"`
	Total         uint64  `json:"total"`
	Complete      uint64  `json:"complete"`
}

// GroupsMeta matches FastAPI's meta object for /v1/battlegrounds/matches/groups.
type GroupsMeta struct {
	Count    int    `json:"count"`
	Timezone string `json:"timezone"`
}

// GroupsResponse is the deterministic HTTP response envelope.
// Data is always initialized as a non-nil slice so JSON encodes "data":[] on empty sets.
type GroupsResponse struct {
	Data []MatchGroup `json:"data"`
	Meta GroupsMeta   `json:"meta"`
}

// GroupsFilter holds validated optional query parameters.
type GroupsFilter struct {
	Day   *string
	Patch *string
	Tribe *string // Normalized to uppercase.
}

// ValidationError describes a query validation failure that maps to HTTP 422.
type ValidationError struct {
	Field   string
	Message string
}

func (e *ValidationError) Error() string {
	return fmt.Sprintf("invalid %s: %s", e.Field, e.Message)
}

// ParseGroupsFilter validates raw query parameters according to the FastAPI contract:
// - day: optional YYYY-MM-DD valid calendar date
// - patch: optional string with length 1..30
// - tribe: optional ^[A-Za-z_]{1,30}$, normalized to uppercase
func ParseGroupsFilter(dayRaw, patchRaw, tribeRaw string, hasDay, hasPatch, hasTribe bool) (GroupsFilter, error) {
	var f GroupsFilter
	if hasDay {
		if !dayPattern.MatchString(dayRaw) {
			return f, &ValidationError{Field: "day", Message: "must be a valid YYYY-MM-DD date"}
		}
		if _, err := time.Parse("2006-01-02", dayRaw); err != nil {
			return f, &ValidationError{Field: "day", Message: "must be a valid YYYY-MM-DD date"}
		}
		v := dayRaw
		f.Day = &v
	}
	if hasPatch {
		if len(patchRaw) < 1 || len(patchRaw) > 30 {
			return f, &ValidationError{Field: "patch", Message: "length must be between 1 and 30"}
		}
		v := patchRaw
		f.Patch = &v
	}
	if hasTribe {
		if !tribePattern.MatchString(tribeRaw) {
			return f, &ValidationError{Field: "tribe", Message: "must match ^[A-Za-z_]{1,30}$"}
		}
		v := strings.ToUpper(tribeRaw)
		f.Tribe = &v
	}
	return f, nil
}

// PublicMatchFact represents one public (non-historyOnly) match row extracted from SQLite
// and loaded into ClickHouse analytics.bg_public_match_facts.
type PublicMatchFact struct {
	ReviewID        string
	PlayedDay       *string
	Patch           *string
	Build           int64
	DominantTribe   *string
	Tribes          []string
	HasPostMatch    uint8
	HasReplay       uint8
	ArchiveRevision int64
}

// GroupsResult carries queried groups alongside the snapshot version identifier used
// for deterministic conditional caching (ETag / If-None-Match).
type GroupsResult struct {
	Groups   []MatchGroup
	Revision string // e.g., active snapshot UUID + generation, or sqlite snapshot digest
}

// GroupsStore abstracts SQLite and ClickHouse read backends behind one domain contract.
type GroupsStore interface {
	QueryGroups(ctx context.Context, filter GroupsFilter) (GroupsResult, error)
}
