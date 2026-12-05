package datasets

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"sync"
	"time"
)

// PublicationMeta preserves DatasetPublicationStore fields (Section 3 line 99).
type PublicationMeta struct {
	DatasetVersion         string  `json:"dataset_version"`
	PublishedAt            string  `json:"published_at"`
	Stale                  bool    `json:"stale"`
	FallbackReason         *string `json:"fallback_reason"`
	RepresentationRevision string  `json:"representation_revision"`
}

// RawDatasetRecord stores a published raw dataset snapshot and its freshness policy.
type RawDatasetRecord struct {
	SourceID       string          `json:"source_id"`
	FetchedAt      time.Time       `json:"fetched_at"`
	MaxStaleHours  float64         `json:"max_stale_hours"`
	StrictFresh    bool            `json:"strict_fresh"`
	Payload        json.RawMessage `json:"payload"`
	Publication    PublicationMeta `json:"publication"`
}

// RawDatasetEnvelope is served by GET /datasets/{source_id}.
type RawDatasetEnvelope struct {
	SourceID    string          `json:"source_id"`
	FetchedAt   string          `json:"fetched_at"`
	Data        json.RawMessage `json:"data"`
	Publication PublicationMeta `json:"publication"`
}

// Store holds published raw datasets and serves freshness-gated responses + health snapshots.
type Store struct {
	mu      sync.RWMutex
	nowFn   func() time.Time
	records map[string]RawDatasetRecord

	healthMu         sync.Mutex
	healthBuiltAt    time.Time
	healthPayload    []byte
	healthStaleAfter time.Duration // 15s background SWR threshold (Section 8)
	healthMaxStale   time.Duration // 600s hard rebuild threshold (Section 8)
}

// NewStore creates a RawDataset Store with Section 8 health-snapshot thresholds (15s / 600s).
func NewStore(nowFn func() time.Time) *Store {
	if nowFn == nil {
		nowFn = func() time.Time { return time.Now().UTC() }
	}
	return &Store{
		nowFn:            nowFn,
		records:          make(map[string]RawDatasetRecord),
		healthStaleAfter: 15 * time.Second,
		healthMaxStale:   600 * time.Second,
	}
}

// Put publishes or updates a dataset representation, recalculating its representation revision.
func (s *Store) Put(rec RawDatasetRecord) {
	if rec.Publication.PublishedAt == "" {
		rec.Publication.PublishedAt = rec.FetchedAt.UTC().Format(time.RFC3339)
	}
	if rec.Publication.DatasetVersion == "" {
		h := sha256.Sum256(rec.Payload)
		rec.Publication.DatasetVersion = hex.EncodeToString(h[:])
	}
	if rec.Publication.RepresentationRevision == "" {
		fallback := ""
		if rec.Publication.FallbackReason != nil {
			fallback = *rec.Publication.FallbackReason
		}
		staleTag := "fresh"
		if rec.Publication.Stale {
			staleTag = "stale:" + fallback
		}
		h := sha256.Sum256([]byte(rec.Publication.DatasetVersion + "|" + staleTag))
		rec.Publication.RepresentationRevision = hex.EncodeToString(h[:16])
	}
	s.mu.Lock()
	s.records[rec.SourceID] = rec
	s.mu.Unlock()
}

// ReadResult describes the resolved serving outcome for GET / HEAD /datasets/{source_id}.
type ReadResult struct {
	Found       bool
	Unavailable bool // true when strict-fresh dataset is stale -> 503 + Retry-After: 60 + no-store
	Reason      string
	Body        []byte
	ETag        string
}

// Get resolves a raw dataset enforcing strict-freshness and representation-aware ETag.
func (s *Store) Get(sourceID string) ReadResult {
	s.mu.RLock()
	rec, ok := s.records[sourceID]
	s.mu.RUnlock()
	if !ok {
		return ReadResult{Found: false}
	}

	ageHours := s.nowFn().Sub(rec.FetchedAt).Hours()
	isAgedOut := rec.MaxStaleHours > 0 && ageHours > rec.MaxStaleHours
	if rec.StrictFresh && (isAgedOut || rec.Publication.Stale) {
		reason := "upstream snapshot is not fresh"
		if rec.Publication.FallbackReason != nil && *rec.Publication.FallbackReason != "" {
			reason = *rec.Publication.FallbackReason
		}
		return ReadResult{
			Found:       true,
			Unavailable: true,
			Reason:      reason,
		}
	}

	pub := rec.Publication
	if isAgedOut {
		pub.Stale = true
		if pub.FallbackReason == nil {
			r := "max_stale_hours_exceeded"
			pub.FallbackReason = &r
		}
	}

	env := RawDatasetEnvelope{
		SourceID:    rec.SourceID,
		FetchedAt:   rec.FetchedAt.UTC().Format(time.RFC3339),
		Data:        rec.Payload,
		Publication: pub,
	}
	body, _ := json.Marshal(env)
	sum := sha256.Sum256(append([]byte(pub.RepresentationRevision+"\x00"), body...))
	return ReadResult{
		Found: true,
		Body:  body,
		ETag:  `"` + hex.EncodeToString(sum[:16]) + `"`,
	}
}

// HealthSnapshot returns /v1/health JSON + snapshot age seconds enforcing 15s SWR / 600s max-stale.
func (s *Store) HealthSnapshot() (body []byte, ageSeconds int, stale bool) {
	now := s.nowFn()
	s.healthMu.Lock()
	defer s.healthMu.Unlock()

	if len(s.healthPayload) > 0 {
		age := now.Sub(s.healthBuiltAt)
		if age < s.healthStaleAfter {
			return s.healthPayload, int(age.Seconds()), false
		}
		if age < s.healthMaxStale {
			// Serve aged snapshot while triggering background refresh (Section 8).
			go s.rebuildHealthSnapshot()
			return s.healthPayload, int(age.Seconds()), true
		}
	}

	// Missing or >= 600s old: rebuild synchronously before answering.
	payload := s.buildHealthPayload(now)
	s.healthPayload = payload
	s.healthBuiltAt = now
	return payload, 0, false
}

func (s *Store) rebuildHealthSnapshot() {
	now := s.nowFn()
	payload := s.buildHealthPayload(now)
	s.healthMu.Lock()
	s.healthPayload = payload
	s.healthBuiltAt = now
	s.healthMu.Unlock()
}

func (s *Store) buildHealthPayload(now time.Time) []byte {
	s.mu.RLock()
	total := len(s.records)
	degraded := false
	for _, rec := range s.records {
		ageHours := now.Sub(rec.FetchedAt).Hours()
		if rec.Publication.Stale || (rec.MaxStaleHours > 0 && ageHours > rec.MaxStaleHours) {
			degraded = true
		}
	}
	s.mu.RUnlock()

	resp := map[string]any{
		"data": map[string]any{
			"ok":         !degraded,
			"serving_ok": true,
			"degraded":   degraded,
			"sources":    total,
		},
		"meta": map[string]any{
			"stale":        false,
			"generated_at": now.UTC().Format(time.RFC3339),
		},
	}
	b, _ := json.Marshal(resp)
	return b
}
