package catalog_test

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/manacost-labs/hs-data-api/services/hs-api/app/catalog"
	"github.com/manacost-labs/hs-data-api/services/hs-api/app/publication"
)

func intPtr(v int) *int       { return &v }
func strPtr(v string) *string { return &v }

func TestCatalogBGOverridesHistoryRenameAndReverseSync(t *testing.T) {
	pgURL := os.Getenv("HS_TEST_POSTGRES_URL")
	if pgURL == "" {
		t.Skip("HS_TEST_POSTGRES_URL not set")
	}
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, pgURL)
	if err != nil {
		t.Fatalf("connect postgres: %v", err)
	}
	defer pool.Close()

	for _, f := range []string{"001_publication_core.sql", "002_catalog_core.sql", "004_auth_search_metalab.sql"} {
		ddl, err := os.ReadFile(filepath.Join("..", "..", "migrations", "postgres", f))
		if err != nil {
			t.Fatalf("read %s: %v", f, err)
		}
		if err := publication.NewStore(pool).EnsureSchema(ctx, string(ddl)); err != nil {
			t.Fatalf("apply %s: %v", f, err)
		}
	}

	store := catalog.NewStore(pool)
	suffix := uuid.NewString()[:8]

	// Helper to set up initial state: BG card with source attack=2, health=5, manual override attack=3.
	setupCard := func(tag string) string {
		id := "BG_TEST_" + tag + "_" + suffix
		res, err := store.UpsertFromImport(ctx, catalog.Card{
			CardID: id, GameMode: "battlegrounds", Name: "Test Dragon",
			Attack: intPtr(2), Health: intPtr(5), TavernTier: intPtr(3),
			Localizations: map[string]string{"ruRU": "Тестовый дракон"},
		})
		if err != nil || !res.VersionCreated {
			t.Fatalf("initial import %s: (%+v, %v)", id, res, err)
		}
		if _, err := store.ApplyManualOverride(ctx, id, "attack", 3, "editor1"); err != nil {
			t.Fatalf("ApplyManualOverride %s: %v", id, err)
		}
		return id
	}

	// Outcome 1 (Section 3 table row 1): Next import sends attack=2, health=6 -> attack stays 3 (active), health updates to 6.
	c1 := setupCard("keep")
	res1, err := store.UpsertFromImport(ctx, catalog.Card{
		CardID: c1, GameMode: "battlegrounds", Name: "Test Dragon",
		Attack: intPtr(2), Health: intPtr(6), TavernTier: intPtr(3),
		Localizations: map[string]string{"ruRU": "Тестовый дракон"},
	})
	if err != nil || *res1.Card.Attack != 3 || *res1.Card.Health != 6 || len(res1.OverrideEvents) != 0 {
		t.Fatalf("outcome 1 = (%+v, %v), want attack=3 health=6 no events", res1, err)
	}
	ov1, _ := store.GetOverride(ctx, c1, "attack")
	if ov1 == nil || !ov1.Active {
		t.Fatalf("outcome 1 override should remain active: %+v", ov1)
	}

	// Unchanged re-import with only mirror_url changed must NOT create a new version.
	histBefore, _ := store.GetCardHistory(ctx, c1)
	resNoop, err := store.UpsertFromImport(ctx, catalog.Card{
		CardID: c1, GameMode: "battlegrounds", Name: "Test Dragon",
		Attack: intPtr(2), Health: intPtr(6), TavernTier: intPtr(3),
		Localizations: map[string]string{"ruRU": "Тестовый дракон"},
		MirrorURL:     strPtr("/uploads/mirror/c1.webp"),
	})
	if err != nil || resNoop.VersionCreated {
		t.Fatalf("noop mirror update should not create version: (%+v, %v)", resNoop, err)
	}
	histAfter, _ := store.GetCardHistory(ctx, c1)
	if len(histAfter) != len(histBefore) {
		t.Fatalf("history grew on mirror-only update: %d -> %d", len(histBefore), len(histAfter))
	}

	// Outcome 2 (Section 3 table row 2): Next import sends attack=3 -> attack=3, override cleared with manual_settled.
	c2 := setupCard("settled")
	res2, err := store.UpsertFromImport(ctx, catalog.Card{
		CardID: c2, GameMode: "battlegrounds", Name: "Test Dragon",
		Attack: intPtr(3), Health: intPtr(5), TavernTier: intPtr(3),
		Localizations: map[string]string{"ruRU": "Тестовый дракон"},
	})
	if err != nil || *res2.Card.Attack != 3 || len(res2.OverrideEvents) != 1 || res2.OverrideEvents[0] != "manual_settled" {
		t.Fatalf("outcome 2 = (%+v, %v), want attack=3 manual_settled", res2, err)
	}
	ov2, _ := store.GetOverride(ctx, c2, "attack")
	if ov2 == nil || ov2.Active || ov2.ResolutionEvent == nil || *ov2.ResolutionEvent != "manual_settled" {
		t.Fatalf("outcome 2 override state = %+v", ov2)
	}

	// Outcome 3 (Section 3 table row 3): Next import sends attack=4 -> attack=4, override cleared with manual_released.
	c3 := setupCard("released")
	res3, err := store.UpsertFromImport(ctx, catalog.Card{
		CardID: c3, GameMode: "battlegrounds", Name: "Test Dragon",
		Attack: intPtr(4), Health: intPtr(5), TavernTier: intPtr(3),
		Localizations: map[string]string{"ruRU": "Тестовый дракон"},
	})
	if err != nil || *res3.Card.Attack != 4 || len(res3.OverrideEvents) != 1 || res3.OverrideEvents[0] != "manual_released" {
		t.Fatalf("outcome 3 = (%+v, %v), want attack=4 manual_released", res3, err)
	}
	ov3, _ := store.GetOverride(ctx, c3, "attack")
	if ov3 == nil || ov3.Active || ov3.ResolutionEvent == nil || *ov3.ResolutionEvent != "manual_released" {
		t.Fatalf("outcome 3 override state = %+v", ov3)
	}

	// Rename test: active override follows new card_id and version links previous_card_id.
	newID := "BG_RENAMED_" + suffix
	if _, err := store.RenameCard(ctx, c1, newID); err != nil {
		t.Fatalf("RenameCard: %v", err)
	}
	ovMoved, err := store.GetOverride(ctx, newID, "attack")
	if err != nil || ovMoved == nil || !ovMoved.Active || ovMoved.OverrideValue != 3 {
		t.Fatalf("override did not follow rename: (%+v, %v)", ovMoved, err)
	}
	renamedHist, err := store.GetCardHistory(ctx, newID)
	if err != nil || len(renamedHist) == 0 || renamedHist[len(renamedHist)-1].PreviousCardID == nil || *renamedHist[len(renamedHist)-1].PreviousCardID != c1 {
		t.Fatalf("rename history missing previous_card_id link: %+v", renamedHist)
	}

	// Legacy version import preserves original version_id and hash chain.
	legacyID := int64(900000 + time.Now().UnixNano()%10000)
	if err := store.ImportLegacyVersion(ctx, catalog.CardVersion{
		VersionID:    legacyID,
		CardID:       "LEGACY_" + suffix,
		GameMode:     "constructed",
		ObservedAt:   time.Date(2026, 10, 1, 12, 0, 0, 0, time.UTC),
		SnapshotHash: "legacy_hash_v1",
		EventKind:    "legacy_import",
	}); err != nil {
		t.Fatalf("ImportLegacyVersion: %v", err)
	}
	legHist, _ := store.GetCardHistory(ctx, "LEGACY_"+suffix)
	if len(legHist) != 1 || legHist[0].VersionID != legacyID || legHist[0].SnapshotHash != "legacy_hash_v1" {
		t.Fatalf("legacy history = %+v", legHist)
	}

	// Reverse-sync MySQL rollback receipts: idempotent replay ok, mismatched payload conflicts.
	mutID := "mut-" + suffix
	applied, err := store.RecordReverseSyncReceipt(ctx, mutID, "sha256-aaa")
	if err != nil || !applied {
		t.Fatalf("first receipt = (%v, %v), want (true, nil)", applied, err)
	}
	applied, err = store.RecordReverseSyncReceipt(ctx, mutID, "sha256-aaa")
	if err != nil || applied {
		t.Fatalf("duplicate identical receipt = (%v, %v), want (false, nil)", applied, err)
	}
	if _, err := store.RecordReverseSyncReceipt(ctx, mutID, "sha256-DIFFERENT"); !errors.Is(err, catalog.ErrReverseSyncConflict) {
		t.Fatalf("mismatched receipt = %v, want ErrReverseSyncConflict", err)
	}
}
