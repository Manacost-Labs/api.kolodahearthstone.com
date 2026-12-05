package battlegrounds

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"sort"
	"strings"

	"github.com/google/uuid"
)

// DayAggregate summarizes total and complete matches per played_day ("" for NULL).
type DayAggregate struct {
	PlayedDay string `json:"played_day"`
	Total     uint64 `json:"total"`
	Complete  uint64 `json:"complete"`
}

// MismatchSample records a specific key-level difference found during reconciliation.
type MismatchSample struct {
	Key    string `json:"key"`
	Source string `json:"source"`
	Target string `json:"target"`
}

// ReconcileReport captures Section 4's full verification criteria between SQLite and ClickHouse.
type ReconcileReport struct {
	SnapshotID            string           `json:"snapshot_id"`
	Passed                bool             `json:"passed"`
	SourceRowCount        int              `json:"source_row_count"`
	SourceUniqueReviewIDs int              `json:"source_unique_review_ids"`
	SourceCanonicalSHA256 string           `json:"source_canonical_sha256"`
	TargetRowCount        uint64           `json:"target_row_count"`
	TargetUniqueReviewIDs uint64           `json:"target_unique_review_ids"`
	TargetCanonicalSHA256 string           `json:"target_canonical_sha256"`
	SourceGroupCount      int              `json:"source_group_count"`
	TargetGroupCount      int              `json:"target_group_count"`
	GroupsWithoutFacts    int              `json:"groups_without_facts"`
	DayTotalsMatched      bool             `json:"day_totals_matched"`
	Mismatches            []MismatchSample `json:"mismatches"`
}

// CanonicalFactsSHA256 hashes a canonical, order-independent representation of public match facts
// sorted by stable key (review_id), matching Section 3 reconciliation rules.
func CanonicalFactsSHA256(facts []PublicMatchFact) string {
	ordered := make([]PublicMatchFact, len(facts))
	copy(ordered, facts)
	sort.Slice(ordered, func(i, j int) bool {
		return ordered[i].ReviewID < ordered[j].ReviewID
	})

	h := sha256.New()
	for _, f := range ordered {
		tribes := make([]string, len(f.Tribes))
		copy(tribes, f.Tribes)
		sort.Strings(tribes)
		line := fmt.Sprintf("%s|%s|%s|%d|%s|%s|%d|%d|%d\n",
			f.ReviewID,
			derefOrSentinel(f.PlayedDay),
			derefOrSentinel(f.Patch),
			f.Build,
			derefOrSentinel(f.DominantTribe),
			strings.Join(tribes, ","),
			f.HasPostMatch,
			f.HasReplay,
			f.ArchiveRevision,
		)
		h.Write([]byte(line))
	}
	return hex.EncodeToString(h.Sum(nil))
}

func derefOrSentinel(p *string) string {
	if p == nil {
		return "<NULL>"
	}
	return "V:" + *p
}

func aggregateByDay(groups []MatchGroup) map[string]DayAggregate {
	res := make(map[string]DayAggregate)
	for _, g := range groups {
		key := "<NULL>"
		if g.PlayedDay != nil {
			key = *g.PlayedDay
		}
		agg := res[key]
		agg.PlayedDay = key
		agg.Total += g.Total
		agg.Complete += g.Complete
		res[key] = agg
	}
	return res
}

func groupKey(g MatchGroup) string {
	return fmt.Sprintf("%s|%s|%d|%s",
		derefOrSentinel(g.PlayedDay),
		derefOrSentinel(g.Patch),
		g.Build,
		derefOrSentinel(g.DominantTribe),
	)
}

// ReconcileSnapshot verifies SQLite source facts and grouped outputs against ClickHouse snapshotID.
func ReconcileSnapshot(
	ctx context.Context,
	sqliteStore *SQLiteStore,
	chStore *ClickHouseStore,
	snapshotID uuid.UUID,
) (ReconcileReport, error) {
	sourceFacts, err := sqliteStore.ExtractPublicMatchFacts(ctx)
	if err != nil {
		return ReconcileReport{}, fmt.Errorf("extract source facts: %w", err)
	}
	sourceUnique := make(map[string]struct{}, len(sourceFacts))
	for _, f := range sourceFacts {
		sourceUnique[f.ReviewID] = struct{}{}
	}
	sourceSHA := CanonicalFactsSHA256(sourceFacts)

	targetRows, targetUnique, err := chStore.SnapshotStats(ctx, snapshotID)
	if err != nil {
		return ReconcileReport{}, fmt.Errorf("query clickhouse stats: %w", err)
	}
	targetFacts, err := chStore.ReadSnapshotFacts(ctx, snapshotID)
	if err != nil {
		return ReconcileReport{}, fmt.Errorf("read clickhouse facts: %w", err)
	}
	targetSHA := CanonicalFactsSHA256(targetFacts)

	sourceGroupsRes, err := sqliteStore.QueryGroups(ctx, GroupsFilter{})
	if err != nil {
		return ReconcileReport{}, fmt.Errorf("query sqlite groups: %w", err)
	}
	targetGroups, err := chStore.QueryGroupsForSnapshot(ctx, snapshotID, GroupsFilter{})
	if err != nil {
		return ReconcileReport{}, fmt.Errorf("query clickhouse groups: %w", err)
	}

	mismatches := make([]MismatchSample, 0)
	if uint64(len(sourceFacts)) != targetRows {
		mismatches = append(mismatches, MismatchSample{
			Key:    "row_count",
			Source: fmt.Sprintf("%d", len(sourceFacts)),
			Target: fmt.Sprintf("%d", targetRows),
		})
	}
	if uint64(len(sourceUnique)) != targetUnique {
		mismatches = append(mismatches, MismatchSample{
			Key:    "unique_review_id",
			Source: fmt.Sprintf("%d", len(sourceUnique)),
			Target: fmt.Sprintf("%d", targetUnique),
		})
	}
	if sourceSHA != targetSHA {
		mismatches = append(mismatches, MismatchSample{
			Key:    "canonical_sha256",
			Source: sourceSHA,
			Target: targetSHA,
		})
	}

	// Compare per-day sums of total & complete
	srcDays := aggregateByDay(sourceGroupsRes.Groups)
	dstDays := aggregateByDay(targetGroups)
	dayTotalsMatched := len(srcDays) == len(dstDays)
	for k, sAgg := range srcDays {
		dAgg, ok := dstDays[k]
		if !ok || dAgg.Total != sAgg.Total || dAgg.Complete != sAgg.Complete {
			dayTotalsMatched = false
			mismatches = append(mismatches, MismatchSample{
				Key:    "day_sum:" + k,
				Source: fmt.Sprintf("total=%d,complete=%d", sAgg.Total, sAgg.Complete),
				Target: fmt.Sprintf("present=%v,total=%d,complete=%d", ok, dAgg.Total, dAgg.Complete),
			})
		}
	}

	// Compare exact group rows & order
	groupsWithoutFacts := 0
	for _, g := range sourceGroupsRes.Groups {
		if g.PlayedDay == nil && g.Patch == nil && g.DominantTribe == nil {
			groupsWithoutFacts++
		}
	}
	maxLen := len(sourceGroupsRes.Groups)
	if len(targetGroups) > maxLen {
		maxLen = len(targetGroups)
	}
	for i := 0; i < maxLen && len(mismatches) < 20; i++ {
		if i >= len(sourceGroupsRes.Groups) {
			mismatches = append(mismatches, MismatchSample{
				Key:    fmt.Sprintf("group[%d]", i),
				Source: "<missing>",
				Target: fmt.Sprintf("%s total=%d complete=%d", groupKey(targetGroups[i]), targetGroups[i].Total, targetGroups[i].Complete),
			})
			continue
		}
		if i >= len(targetGroups) {
			mismatches = append(mismatches, MismatchSample{
				Key:    fmt.Sprintf("group[%d]", i),
				Source: fmt.Sprintf("%s total=%d complete=%d", groupKey(sourceGroupsRes.Groups[i]), sourceGroupsRes.Groups[i].Total, sourceGroupsRes.Groups[i].Complete),
				Target: "<missing>",
			})
			continue
		}
		sg, tg := sourceGroupsRes.Groups[i], targetGroups[i]
		if groupKey(sg) != groupKey(tg) || sg.Total != tg.Total || sg.Complete != tg.Complete {
			mismatches = append(mismatches, MismatchSample{
				Key:    fmt.Sprintf("group[%d]", i),
				Source: fmt.Sprintf("%s total=%d complete=%d", groupKey(sg), sg.Total, sg.Complete),
				Target: fmt.Sprintf("%s total=%d complete=%d", groupKey(tg), tg.Total, tg.Complete),
			})
		}
	}

	return ReconcileReport{
		SnapshotID:            snapshotID.String(),
		Passed:                len(mismatches) == 0,
		SourceRowCount:        len(sourceFacts),
		SourceUniqueReviewIDs: len(sourceUnique),
		SourceCanonicalSHA256: sourceSHA,
		TargetRowCount:        targetRows,
		TargetUniqueReviewIDs: targetUnique,
		TargetCanonicalSHA256: targetSHA,
		SourceGroupCount:      len(sourceGroupsRes.Groups),
		TargetGroupCount:      len(targetGroups),
		GroupsWithoutFacts:    groupsWithoutFacts,
		DayTotalsMatched:      dayTotalsMatched,
		Mismatches:            mismatches,
	}, nil
}
