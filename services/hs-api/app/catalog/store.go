package catalog

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

var (
	ErrCardNotFound         = errors.New("catalog: card not found")
	ErrReverseSyncConflict  = errors.New("catalog: reverse sync mutation payload mismatch")
)

// Card represents a catalog entry in PostgreSQL (BG or Constructed).
type Card struct {
	CardID           string            `json:"card_id"`
	DbfID            *int              `json:"dbf_id,omitempty"`
	GameMode         string            `json:"game_mode"`
	Name             string            `json:"name"`
	Attack           *int              `json:"attack,omitempty"`
	Health           *int              `json:"health,omitempty"`
	TavernTier       *int              `json:"tavern_tier,omitempty"`
	SourceAttack     *int              `json:"source_attack,omitempty"`
	SourceHealth     *int              `json:"source_health,omitempty"`
	SourceTavernTier *int              `json:"source_tavern_tier,omitempty"`
	Localizations    map[string]string `json:"localizations"`
	VariantOf        *string           `json:"variant_of,omitempty"`
	MediaURL         *string           `json:"media_url,omitempty"`
	MirrorURL        *string           `json:"mirror_url,omitempty"`
	UpdatedAt        time.Time         `json:"updated_at"`
}

// CardVersion matches catalog.catalog_card_versions preserving original IDs and hash chain.
type CardVersion struct {
	VersionID      int64           `json:"version_id"`
	CardID         string          `json:"card_id"`
	PreviousCardID *string         `json:"previous_card_id,omitempty"`
	GameMode       string          `json:"game_mode"`
	ObservedAt     time.Time       `json:"observed_at"`
	SnapshotHash   string          `json:"snapshot_hash"`
	PreviousHash   *string         `json:"previous_hash,omitempty"`
	EventKind      string          `json:"event_kind"`
	Payload        json.RawMessage `json:"payload"`
}

// OverrideState describes an active or resolved BG manual override.
type OverrideState struct {
	CardID          string  `json:"card_id"`
	FieldName       string  `json:"field_name"`
	SourceBaseline  *int    `json:"source_baseline,omitempty"`
	OverrideValue   int     `json:"override_value"`
	Active          bool    `json:"active"`
	ResolutionEvent *string `json:"resolution_event,omitempty"`
}

// ImportResult reports effective values and any override settlement/release events.
type ImportResult struct {
	Card           Card     `json:"card"`
	VersionCreated bool     `json:"version_created"`
	OverrideEvents []string `json:"override_events"`
}

// Store owns PostgreSQL catalog reads, imports, manual overrides, history, and rollback receipts.
type Store struct {
	pool *pgxpool.Pool
}

func NewStore(pool *pgxpool.Pool) *Store {
	return &Store{pool: pool}
}

func (s *Store) EnsureSchema(ctx context.Context, ddl string) error {
	_, err := s.pool.Exec(ctx, ddl)
	return err
}

// canonicalCardHash hashes only semantic card fields — intentionally excluding collected_at
// and mirror_url so re-collecting or updating local image mirrors never creates spurious versions.
func canonicalCardHash(c Card) string {
	type semantic struct {
		CardID        string            `json:"card_id"`
		DbfID         *int              `json:"dbf_id"`
		GameMode      string            `json:"game_mode"`
		Name          string            `json:"name"`
		Attack        *int              `json:"attack"`
		Health        *int              `json:"health"`
		TavernTier    *int              `json:"tavern_tier"`
		Localizations map[string]string `json:"localizations"`
		VariantOf     *string           `json:"variant_of"`
		MediaURL      *string           `json:"media_url"`
	}
	b, _ := json.Marshal(semantic{
		CardID:        c.CardID,
		DbfID:         c.DbfID,
		GameMode:      c.GameMode,
		Name:          c.Name,
		Attack:        c.Attack,
		Health:        c.Health,
		TavernTier:    c.TavernTier,
		Localizations: c.Localizations,
		VariantOf:     c.VariantOf,
		MediaURL:      c.MediaURL,
	})
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

// ApplyManualOverride sets an active BG override on a single field (attack, health, tavern_tier)
// and appends one version entry in the same transaction.
func (s *Store) ApplyManualOverride(ctx context.Context, cardID, field string, value int, actor string) (Card, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return Card{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	card, err := getCardTx(ctx, tx, cardID)
	if err != nil {
		return Card{}, err
	}

	var baseline *int
	switch field {
	case "attack":
		baseline = card.SourceAttack
		v := value
		card.Attack = &v
	case "health":
		baseline = card.SourceHealth
		v := value
		card.Health = &v
	case "tavern_tier":
		baseline = card.SourceTavernTier
		v := value
		card.TavernTier = &v
	default:
		return Card{}, fmt.Errorf("unsupported override field %q", field)
	}

	_, err = tx.Exec(ctx, `
		INSERT INTO catalog.bg_card_overrides (card_id, field_name, source_baseline, override_value, active, resolution_event, updated_by, updated_at)
		VALUES ($1, $2, $3, $4, TRUE, NULL, $5, NOW())
		ON CONFLICT (card_id, field_name) DO UPDATE
		SET source_baseline = EXCLUDED.source_baseline,
		    override_value = EXCLUDED.override_value,
		    active = TRUE,
		    resolution_event = NULL,
		    updated_by = EXCLUDED.updated_by,
		    updated_at = NOW()
	`, cardID, field, baseline, value, actor)
	if err != nil {
		return Card{}, err
	}

	if _, err := tx.Exec(ctx, `
		UPDATE catalog.cards
		SET attack = $2, health = $3, tavern_tier = $4, updated_at = NOW()
		WHERE card_id = $1
	`, cardID, card.Attack, card.Health, card.TavernTier); err != nil {
		return Card{}, err
	}

	if _, err := appendVersionIfChangedTx(ctx, tx, card, nil, "manual_override"); err != nil {
		return Card{}, err
	}

	// Durable journal entry for Section 8 disaster-recovery replay.
	jPayload, _ := json.Marshal(map[string]any{"field": field, "value": value, "actor": actor})
	_, _ = tx.Exec(ctx, `
		INSERT INTO publication.critical_journal (event_type, entity_id, payload)
		VALUES ('catalog_override_applied', $1, $2)
	`, cardID, jPayload)

	if err := tx.Commit(ctx); err != nil {
		return Card{}, err
	}
	return card, nil
}

// UpsertFromImport applies an upstream card import while enforcing the exact 3 BG manual
// override outcomes from Section 3:
// - incoming == source_baseline -> override stays active
// - incoming == override_value  -> override cleared with 'manual_settled'
// - incoming != both            -> incoming takes effect, override cleared with 'manual_released'
func (s *Store) UpsertFromImport(ctx context.Context, incoming Card) (ImportResult, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return ImportResult{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	if incoming.Localizations == nil {
		incoming.Localizations = map[string]string{}
	}
	incoming.SourceAttack = incoming.Attack
	incoming.SourceHealth = incoming.Health
	incoming.SourceTavernTier = incoming.TavernTier

	events := make([]string, 0)
	if incoming.GameMode == "battlegrounds" {
		resolveField := func(field string, srcVal *int) (*int, error) {
			var (
				baseline      *int
				overrideValue int
				active        bool
			)
			err := tx.QueryRow(ctx, `
				SELECT source_baseline, override_value, active
				FROM catalog.bg_card_overrides
				WHERE card_id = $1 AND field_name = $2
				FOR UPDATE
			`, incoming.CardID, field).Scan(&baseline, &overrideValue, &active)
			if errors.Is(err, pgx.ErrNoRows) || !active {
				return srcVal, nil
			}
			if err != nil {
				return nil, err
			}
			// Compare incoming upstream value against baseline and manual override:
			if srcVal != nil && *srcVal == overrideValue {
				// Upstream caught up with manual override -> manual_settled.
				if _, err := tx.Exec(ctx, `
					UPDATE catalog.bg_card_overrides
					SET active = FALSE, resolution_event = 'manual_settled', updated_at = NOW()
					WHERE card_id = $1 AND field_name = $2
				`, incoming.CardID, field); err != nil {
					return nil, err
				}
				events = append(events, "manual_settled")
				return srcVal, nil
			}
			if intPtrEqual(srcVal, baseline) {
				// Upstream unchanged -> keep manual override active.
				v := overrideValue
				return &v, nil
			}
			// Upstream moved to a new value -> release override and adopt upstream value.
			if _, err := tx.Exec(ctx, `
				UPDATE catalog.bg_card_overrides
				SET active = FALSE, resolution_event = 'manual_released', updated_at = NOW()
				WHERE card_id = $1 AND field_name = $2
			`, incoming.CardID, field); err != nil {
				return nil, err
			}
			events = append(events, "manual_released")
			return srcVal, nil
		}

		var err error
		if incoming.Attack, err = resolveField("attack", incoming.SourceAttack); err != nil {
			return ImportResult{}, err
		}
		if incoming.Health, err = resolveField("health", incoming.SourceHealth); err != nil {
			return ImportResult{}, err
		}
		if incoming.TavernTier, err = resolveField("tavern_tier", incoming.SourceTavernTier); err != nil {
			return ImportResult{}, err
		}
	}

	locJSON, err := json.Marshal(incoming.Localizations)
	if err != nil {
		return ImportResult{}, err
	}
	_, err = tx.Exec(ctx, `
		INSERT INTO catalog.cards (
			card_id, dbf_id, game_mode, name,
			attack, health, tavern_tier,
			source_attack, source_health, source_tavern_tier,
			localizations, variant_of, media_url, mirror_url, collected_at, updated_at
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,NOW(),NOW())
		ON CONFLICT (card_id) DO UPDATE SET
			dbf_id = EXCLUDED.dbf_id,
			game_mode = EXCLUDED.game_mode,
			name = EXCLUDED.name,
			attack = EXCLUDED.attack,
			health = EXCLUDED.health,
			tavern_tier = EXCLUDED.tavern_tier,
			source_attack = EXCLUDED.source_attack,
			source_health = EXCLUDED.source_health,
			source_tavern_tier = EXCLUDED.source_tavern_tier,
			localizations = EXCLUDED.localizations,
			variant_of = EXCLUDED.variant_of,
			media_url = EXCLUDED.media_url,
			mirror_url = EXCLUDED.mirror_url,
			collected_at = NOW(),
			updated_at = NOW()
	`,
		incoming.CardID, incoming.DbfID, incoming.GameMode, incoming.Name,
		incoming.Attack, incoming.Health, incoming.TavernTier,
		incoming.SourceAttack, incoming.SourceHealth, incoming.SourceTavernTier,
		locJSON, incoming.VariantOf, incoming.MediaURL, incoming.MirrorURL,
	)
	if err != nil {
		return ImportResult{}, err
	}

	eventKind := "import"
	if len(events) > 0 {
		eventKind = events[0]
	}
	created, err := appendVersionIfChangedTx(ctx, tx, incoming, nil, eventKind)
	if err != nil {
		return ImportResult{}, err
	}

	if err := tx.Commit(ctx); err != nil {
		return ImportResult{}, err
	}
	return ImportResult{
		Card:           incoming,
		VersionCreated: created,
		OverrideEvents: events,
	}, nil
}

// RenameCard migrates a card to a new card_id while keeping active overrides attached
// (via ON UPDATE CASCADE) and linking previous_card_id in catalog_card_versions.
func (s *Store) RenameCard(ctx context.Context, oldCardID, newCardID string) (Card, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return Card{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	tag, err := tx.Exec(ctx, `UPDATE catalog.cards SET card_id = $2, updated_at = NOW() WHERE card_id = $1`, oldCardID, newCardID)
	if err != nil {
		return Card{}, err
	}
	if tag.RowsAffected() == 0 {
		return Card{}, ErrCardNotFound
	}
	card, err := getCardTx(ctx, tx, newCardID)
	if err != nil {
		return Card{}, err
	}
	if _, err := appendVersionIfChangedTx(ctx, tx, card, &oldCardID, "rename"); err != nil {
		return Card{}, err
	}
	if err := tx.Commit(ctx); err != nil {
		return Card{}, err
	}
	return card, nil
}

// ImportLegacyVersion inserts a pre-existing MySQL version preserving its original version_id,
// observed_at, snapshot_hash, and previous_hash (Section 3 line 87).
func (s *Store) ImportLegacyVersion(ctx context.Context, v CardVersion) error {
	if len(v.Payload) == 0 {
		v.Payload = json.RawMessage(`{}`)
	}
	_, err := s.pool.Exec(ctx, `
		INSERT INTO catalog.catalog_card_versions (
			version_id, card_id, previous_card_id, game_mode,
			observed_at, snapshot_hash, previous_hash, event_kind, payload
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
		ON CONFLICT (version_id) DO NOTHING
	`, v.VersionID, v.CardID, v.PreviousCardID, v.GameMode, v.ObservedAt.UTC(), v.SnapshotHash, v.PreviousHash, v.EventKind, v.Payload)
	if err != nil {
		return err
	}
	// Advance sequence past imported explicit IDs so subsequent inserts never collide.
	_, err = s.pool.Exec(ctx, `
		SELECT setval(pg_get_serial_sequence('catalog.catalog_card_versions', 'version_id'),
		              GREATEST((SELECT COALESCE(MAX(version_id), 1) FROM catalog.catalog_card_versions), 1))
	`)
	return err
}

// RecordReverseSyncReceipt implements Section 8's idempotent MySQL rollback guard:
// exact replay with matching payload_sha256 is skipped cleanly; mismatched payload halts rollback.
func (s *Store) RecordReverseSyncReceipt(ctx context.Context, mutationID, payloadSHA256 string) (applied bool, err error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	var existingHash string
	err = tx.QueryRow(ctx, `SELECT payload_sha256 FROM catalog.reverse_sync_receipts WHERE mutation_id = $1`, mutationID).
		Scan(&existingHash)
	if err == nil {
		if existingHash != payloadSHA256 {
			return false, ErrReverseSyncConflict
		}
		return false, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return false, err
	}
	if _, err := tx.Exec(ctx, `
		INSERT INTO catalog.reverse_sync_receipts (mutation_id, payload_sha256) VALUES ($1, $2)
	`, mutationID, payloadSHA256); err != nil {
		return false, err
	}
	return true, tx.Commit(ctx)
}

func (s *Store) GetCard(ctx context.Context, cardID string) (Card, error) {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return Card{}, err
	}
	defer func() { _ = tx.Rollback(ctx) }()
	return getCardTx(ctx, tx, cardID)
}

func (s *Store) ListCards(ctx context.Context, q, mode string, limit int) ([]Card, error) {
	if limit <= 0 || limit > 500 {
		limit = 100
	}
	rows, err := s.pool.Query(ctx, `
		SELECT card_id, dbf_id, game_mode, name, attack, health, tavern_tier,
		       source_attack, source_health, source_tavern_tier,
		       localizations, variant_of, media_url, mirror_url, updated_at
		FROM catalog.cards
		WHERE ($1 = '' OR game_mode = $1)
		  AND ($2 = '' OR lower(name) LIKE '%' || lower($2) || '%' OR lower(card_id) LIKE '%' || lower($2) || '%')
		ORDER BY card_id ASC
		LIMIT $3
	`, mode, q, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	out := make([]Card, 0)
	for rows.Next() {
		var c Card
		var locRaw []byte
		if err := rows.Scan(
			&c.CardID, &c.DbfID, &c.GameMode, &c.Name, &c.Attack, &c.Health, &c.TavernTier,
			&c.SourceAttack, &c.SourceHealth, &c.SourceTavernTier,
			&locRaw, &c.VariantOf, &c.MediaURL, &c.MirrorURL, &c.UpdatedAt,
		); err != nil {
			return nil, err
		}
		_ = json.Unmarshal(locRaw, &c.Localizations)
		if c.Localizations == nil {
			c.Localizations = map[string]string{}
		}
		out = append(out, c)
	}
	return out, rows.Err()
}

func (s *Store) GetCardHistory(ctx context.Context, cardID string) ([]CardVersion, error) {
	rows, err := s.pool.Query(ctx, `
		SELECT version_id, card_id, previous_card_id, game_mode, observed_at,
		       snapshot_hash, previous_hash, event_kind, payload
		FROM catalog.catalog_card_versions
		WHERE card_id = $1 OR previous_card_id = $1
		ORDER BY version_id ASC
	`, cardID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	out := make([]CardVersion, 0)
	for rows.Next() {
		var v CardVersion
		if err := rows.Scan(
			&v.VersionID, &v.CardID, &v.PreviousCardID, &v.GameMode, &v.ObservedAt,
			&v.SnapshotHash, &v.PreviousHash, &v.EventKind, &v.Payload,
		); err != nil {
			return nil, err
		}
		out = append(out, v)
	}
	return out, rows.Err()
}

func (s *Store) GetOverride(ctx context.Context, cardID, field string) (*OverrideState, error) {
	var o OverrideState
	err := s.pool.QueryRow(ctx, `
		SELECT card_id, field_name, source_baseline, override_value, active, resolution_event
		FROM catalog.bg_card_overrides
		WHERE card_id = $1 AND field_name = $2
	`, cardID, field).Scan(&o.CardID, &o.FieldName, &o.SourceBaseline, &o.OverrideValue, &o.Active, &o.ResolutionEvent)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &o, nil
}

func getCardTx(ctx context.Context, tx pgx.Tx, cardID string) (Card, error) {
	var c Card
	var locRaw []byte
	err := tx.QueryRow(ctx, `
		SELECT card_id, dbf_id, game_mode, name, attack, health, tavern_tier,
		       source_attack, source_health, source_tavern_tier,
		       localizations, variant_of, media_url, mirror_url, updated_at
		FROM catalog.cards
		WHERE card_id = $1
	`, cardID).Scan(
		&c.CardID, &c.DbfID, &c.GameMode, &c.Name, &c.Attack, &c.Health, &c.TavernTier,
		&c.SourceAttack, &c.SourceHealth, &c.SourceTavernTier,
		&locRaw, &c.VariantOf, &c.MediaURL, &c.MirrorURL, &c.UpdatedAt,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return Card{}, ErrCardNotFound
	}
	if err != nil {
		return Card{}, err
	}
	_ = json.Unmarshal(locRaw, &c.Localizations)
	if c.Localizations == nil {
		c.Localizations = map[string]string{}
	}
	return c, nil
}

func appendVersionIfChangedTx(ctx context.Context, tx pgx.Tx, c Card, prevCardID *string, eventKind string) (bool, error) {
	newHash := canonicalCardHash(c)

	var lastHash *string
	lookupID := c.CardID
	if prevCardID != nil {
		lookupID = *prevCardID
	}
	err := tx.QueryRow(ctx, `
		SELECT snapshot_hash
		FROM catalog.catalog_card_versions
		WHERE card_id = $1
		ORDER BY version_id DESC
		LIMIT 1
	`, lookupID).Scan(&lastHash)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return false, err
	}
	if lastHash != nil && *lastHash == newHash && prevCardID == nil {
		// Unchanged semantic snapshot: never create a duplicate version.
		return false, nil
	}

	payload, _ := json.Marshal(c)
	_, err = tx.Exec(ctx, `
		INSERT INTO catalog.catalog_card_versions (
			card_id, previous_card_id, game_mode, observed_at,
			snapshot_hash, previous_hash, event_kind, payload
		) VALUES ($1, $2, $3, NOW(), $4, $5, $6, $7)
	`, c.CardID, prevCardID, c.GameMode, newHash, lastHash, eventKind, payload)
	if err != nil {
		return false, err
	}
	return true, nil
}

func intPtrEqual(a, b *int) bool {
	if a == nil && b == nil {
		return true
	}
	if a == nil || b == nil {
		return false
	}
	return *a == *b
}
