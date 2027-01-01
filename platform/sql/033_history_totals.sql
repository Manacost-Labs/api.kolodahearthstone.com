-- Exact history counts share MVCC visibility with the page they describe.
BEGIN;
SET LOCAL search_path = pg_catalog;
SET LOCAL lock_timeout = '10s';
LOCK TABLE product.cutover IN ACCESS EXCLUSIVE MODE;
LOCK TABLE product.card_popularity_history, product.history_blocks IN SHARE ROW EXCLUSIVE MODE;

-- Split changes across slots so concurrent publications need no common row lock.
-- Individual slots can go negative. Only their sum for each relation is a count.
CREATE TABLE product.history_totals (
    archived boolean NOT NULL,
    slot smallint NOT NULL,
    delta bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (archived,slot)
) WITH (fillfactor=60);
INSERT INTO product.history_totals (archived,slot)
    SELECT b,i FROM (VALUES (false),(true)) t(b) CROSS JOIN generate_series(0,127) s(i);
UPDATE product.history_totals SET delta = (SELECT count(*) FROM product.card_popularity_history)
    WHERE NOT archived AND slot=0;
UPDATE product.history_totals SET delta =
    (SELECT coalesce(sum(cardinality(slots)),0) FROM product.history_blocks)
    WHERE archived AND slot=0;

CREATE FUNCTION product.track_history_total() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    packed boolean := TG_RELID='product.history_blocks'::regclass;
    change bigint := 0;
BEGIN
    IF NOT packed AND TG_RELID <> 'product.card_popularity_history'::regclass THEN
        RAISE EXCEPTION 'Invalid history relation';
    END IF;
    IF TG_OP='TRUNCATE' THEN
        UPDATE product.history_totals SET delta=0 WHERE archived=packed;
        RETURN NULL;
    END IF;
    -- Transition tables include only actual changes. Corrections can suppress an
    -- insert, and ON CONFLICT can produce both INSERT and UPDATE trigger events.
    IF TG_OP IN ('INSERT','UPDATE') THEN
        IF packed THEN
            SELECT coalesce(sum(cardinality(slots)),0) INTO change FROM added;
        ELSE
            SELECT count(*) INTO change FROM added;
        END IF;
    END IF;
    IF TG_OP IN ('DELETE','UPDATE') THEN
        IF packed THEN
            SELECT change-coalesce(sum(cardinality(slots)),0) INTO change FROM removed;
        ELSE
            SELECT change-count(*) INTO change FROM removed;
        END IF;
    END IF;
    IF change <> 0 THEN
        UPDATE product.history_totals SET delta=delta+change
         WHERE archived=packed AND slot=(
             SELECT slot FROM product.history_totals WHERE archived=packed
             ORDER BY slot LIMIT 1 FOR UPDATE SKIP LOCKED
         );
        IF NOT FOUND THEN
            RAISE EXCEPTION 'No available history counter' USING ERRCODE='55P03';
        END IF;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION product.track_history_total() FROM PUBLIC;

CREATE TRIGGER count_add AFTER INSERT ON product.card_popularity_history
    REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION product.track_history_total();
CREATE TRIGGER count_remove AFTER DELETE ON product.card_popularity_history
    REFERENCING OLD TABLE AS removed FOR EACH STATEMENT EXECUTE FUNCTION product.track_history_total();
CREATE TRIGGER count_clear AFTER TRUNCATE ON product.card_popularity_history
    FOR EACH STATEMENT EXECUTE FUNCTION product.track_history_total();
CREATE TRIGGER count_add AFTER INSERT ON product.history_blocks
    REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION product.track_history_total();
CREATE TRIGGER count_change AFTER UPDATE ON product.history_blocks
    REFERENCING OLD TABLE AS removed NEW TABLE AS added
    FOR EACH STATEMENT EXECUTE FUNCTION product.track_history_total();
CREATE TRIGGER count_remove AFTER DELETE ON product.history_blocks
    REFERENCING OLD TABLE AS removed FOR EACH STATEMENT EXECUTE FUNCTION product.track_history_total();
CREATE TRIGGER count_clear AFTER TRUNCATE ON product.history_blocks
    FOR EACH STATEMENT EXECUTE FUNCTION product.track_history_total();

-- Existing installations keep their grants. A fresh import grants access at publication.
CREATE OR REPLACE FUNCTION analytics.card_history_size() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog
BEGIN ATOMIC
    SELECT sum(delta)::bigint FROM product.history_totals;
END;
REVOKE ALL ON FUNCTION analytics.card_history_size() FROM PUBLIC;

CREATE INDEX streamer_runs_observed ON product.hsguru_streamer_runs(started_at DESC)
    WHERE live_streams IS NOT NULL;
INSERT INTO platform.schema_migrations (version) VALUES ('033_history_totals');
COMMIT;
