-- The default deck feed excludes Arena, which accounts for most rows.
BEGIN;
CREATE INDEX decks_non_arena_page ON product.decks (updated_at DESC, id)
    INCLUDE (source_id) WHERE source_id != 'hsreplay_arena_winning_decks';
INSERT INTO platform.schema_migrations (version) VALUES ('032_product_deck_pages');
COMMIT;
