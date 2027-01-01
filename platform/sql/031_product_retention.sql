-- Private storage. The new views do not grant catalog readers access to the archive.
BEGIN;
SET LOCAL search_path = pg_catalog;
DO $$
BEGIN
    LOCK TABLE product.cutover IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM product.cutover) THEN
        RAISE EXCEPTION 'Apply 031 before product import, on an empty target';
    END IF;
END $$;
CREATE FUNCTION product.valid_days(days text[]) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT cardinality(days) = count(DISTINCT value) FROM unnest(days) value
$$;

-- At most one value per calendar day for each full, non-null series key.
CREATE TABLE product.card_archive (
    card_name text NOT NULL,
    source_id text NOT NULL,
    class text NOT NULL,
    archetype text NOT NULL,
    month_key text NOT NULL,
    ids bigint[] NOT NULL,
    days text[] NOT NULL,
    readings double precision[] NOT NULL,
    PRIMARY KEY (card_name, source_id, class, archetype, month_key),
    CHECK (cardinality(ids) BETWEEN 1 AND 31
       AND cardinality(ids)=cardinality(days) AND cardinality(ids)=cardinality(readings)
       AND array_position(readings,NULL) IS NULL AND array_position(ids,NULL) IS NULL
       AND product.valid_days(days))
);
CREATE VIEW product.archived_cards AS
    SELECT p.id,a.source_id,a.class,a.archetype,a.card_name,p.popularity,p.recorded_at
    FROM product.card_archive a
    CROSS JOIN LATERAL unnest(a.ids,a.readings,a.days) AS p(id,popularity,recorded_at);
CREATE VIEW product.card_history_all AS
    SELECT * FROM product.card_popularity_history UNION ALL SELECT * FROM product.archived_cards;
CREATE VIEW product.card_history_weekly AS
    SELECT source_id,class,archetype,card_name,
           date_trunc('week',recorded_at::date::timestamp)::date AS week_start,
           count(*) AS observations, avg(popularity) AS mean_popularity,
           min(popularity) AS minimum, max(popularity) AS maximum
    FROM product.card_history_all
    WHERE recorded_at ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND pg_input_is_valid(recorded_at,'date')
    GROUP BY 1,2,3,4,5;
GRANT SELECT ON product.card_history_all, product.card_history_weekly TO hs_product_writer;

CREATE FUNCTION product.archive_cutoff() RETURNS text LANGUAGE sql STABLE AS $$
    SELECT to_char((now() AT TIME ZONE 'UTC')::date - 30, 'YYYY-MM-DD')
$$;
CREATE FUNCTION product.packable(day_key text, hero text, deck text) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT hero IS NOT NULL AND deck IS NOT NULL
       AND day_key < product.archive_cutoff()
       AND day_key ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND pg_input_is_valid(day_key,'date')
$$;

-- A group's first ID never changes when new days are appended. Store the
-- addresses of archived rows in sparse blocks of 128 possible signed IDs.
CREATE UNIQUE INDEX card_archive_head ON product.card_archive ((ids[1]));
CREATE TABLE product.history_blocks (
    block_no bigint PRIMARY KEY,
    slots smallint[] NOT NULL,
    heads bigint[] NOT NULL,
    CHECK (cardinality(slots) BETWEEN 1 AND 128 AND cardinality(slots)=cardinality(heads))
);

CREATE FUNCTION product.build_history_blocks() RETURNS void
LANGUAGE sql SET search_path=pg_catalog AS $$
    INSERT INTO product.history_blocks
    SELECT id >> 7, array_agg((id & 127)::smallint ORDER BY id),
           array_agg(a.ids[1] ORDER BY id)
    FROM product.card_archive a CROSS JOIN LATERAL unnest(a.ids) i(id)
    GROUP BY 1
$$;

-- Full recovery clears the archive. Keep the directory correct even for an
-- owner deleting only part of the archive. Never truncate a reader's snapshot.
CREATE FUNCTION product.reset_history_blocks() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    DELETE FROM product.history_blocks;
    PERFORM product.build_history_blocks();
    RETURN NULL;
END $$;
CREATE TRIGGER clear_history_blocks AFTER DELETE OR TRUNCATE ON product.card_archive
    FOR EACH STATEMENT EXECUTE FUNCTION product.reset_history_blocks();

-- A cursor can land inside a block or in a gap. Stop as soon as enough IDs
-- from this side of the merge have been found, even for sparse sequences.
CREATE FUNCTION product.archive_keys(boundary bigint, backwards boolean, wanted integer)
RETURNS TABLE (item_id bigint, head bigint)
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE
    b record;
    k record;
BEGIN
    FOR b IN EXECUTE format(
        'SELECT * FROM product.history_blocks WHERE $1 IS NULL OR block_no %s ($1 >> 7)
         ORDER BY block_no %s LIMIT $2 + 1',
        CASE WHEN backwards THEN '<=' ELSE '>=' END,
        CASE WHEN backwards THEN 'DESC' ELSE 'ASC' END)
        USING boundary, wanted
    LOOP
        FOR k IN SELECT s,h FROM unnest(b.slots,b.heads) t(s,h)
                 ORDER BY CASE WHEN backwards THEN -s ELSE s END
        LOOP
            item_id := (b.block_no << 7) | k.s::bigint;
            IF boundary IS NULL OR (backwards AND item_id < boundary)
                                OR (NOT backwards AND item_id > boundary) THEN
                head := k.h;
                RETURN NEXT;
                wanted := wanted - 1;
                IF wanted = 0 THEN RETURN; END IF;
            END IF;
        END LOOP;
    END LOOP;
END $$;

CREATE FUNCTION product.history_page(boundary bigint, backwards boolean, amount integer, skipped integer)
RETURNS SETOF product.card_popularity_history
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
DECLARE
    direction text := CASE WHEN backwards THEN 'DESC' ELSE 'ASC' END;
BEGIN
    IF amount IS NULL OR amount NOT BETWEEN 1 AND 201 OR skipped IS NULL
       OR skipped NOT BETWEEN 0 AND 100000 OR backwards IS NULL THEN
        RAISE EXCEPTION 'Invalid history page';
    END IF;
    -- The SQL fragments are fixed operators. All client values stay bound.
    RETURN QUERY EXECUTE format($query$
        WITH page AS MATERIALIZED (
            (SELECT id AS item_id, NULL::bigint AS head FROM product.card_popularity_history
              WHERE $1 IS NULL OR id %1$s $1 ORDER BY id %2$s LIMIT $3 + $4)
            UNION ALL
            SELECT * FROM product.archive_keys($1,$2,$3+$4)
            ORDER BY item_id %2$s LIMIT $3 OFFSET $4
        )
        SELECT h.* FROM page p JOIN product.card_popularity_history h
          ON p.head IS NULL AND h.id=p.item_id
        UNION ALL
        SELECT p.item_id,a.source_id,a.class,a.archetype,a.card_name,
               a.readings[array_position(a.ids,p.item_id)],a.days[array_position(a.ids,p.item_id)]
          FROM page p JOIN product.card_archive a ON a.ids[1]=p.head
        ORDER BY 1 %2$s
    $query$,CASE WHEN backwards THEN '<' ELSE '>' END,direction)
    USING boundary,backwards,amount,skipped;
END $$;
REVOKE ALL ON FUNCTION product.archive_keys(bigint,boolean,integer),
    product.history_page(bigint,boolean,integer,integer),
    product.build_history_blocks(), product.reset_history_blocks() FROM PUBLIC;

-- Both the initial import and bounded maintenance supply a transaction-local batch.
CREATE FUNCTION product.pack_batch() RETURNS bigint LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    n bigint;
    initial boolean := NOT EXISTS (SELECT FROM product.card_archive);
BEGIN
    SELECT count(*) INTO n FROM pg_temp.history_batch;
    IF n=0 THEN RETURN 0; END IF;
    INSERT INTO product.card_archive AS a
        (card_name,source_id,class,archetype,month_key,ids,days,readings)
    SELECT card_name,source_id,class,archetype,left(recorded_at,7),
           array_agg(id ORDER BY recorded_at),array_agg(recorded_at ORDER BY recorded_at),
           array_agg(popularity ORDER BY recorded_at)
    FROM pg_temp.history_batch GROUP BY 1,2,3,4,5
    ON CONFLICT (card_name,source_id,class,archetype,month_key) DO UPDATE
    SET ids=a.ids||excluded.ids, days=a.days||excluded.days, readings=a.readings||excluded.readings;
    IF initial THEN
        PERFORM product.build_history_blocks();
    ELSE
        -- Only touch the blocks containing the newly moved observations.
        INSERT INTO product.history_blocks AS b
        SELECT h.id >> 7, array_agg((h.id & 127)::smallint ORDER BY h.id),
               array_agg(a.ids[1] ORDER BY h.id)
        FROM pg_temp.history_batch h JOIN product.card_archive a
          ON (a.card_name,a.source_id,a.class,a.archetype,a.month_key)
           = (h.card_name,h.source_id,h.class,h.archetype,left(h.recorded_at,7))
        GROUP BY 1
        ON CONFLICT(block_no) DO UPDATE
        SET slots=b.slots||excluded.slots, heads=b.heads||excluded.heads;
    END IF;
    RETURN n;
END $$;

-- Late corrections must keep the original ID. No additional privileges for parsers.
CREATE FUNCTION product.correct_archived_card() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_RELID <> 'product.card_popularity_history'::regclass THEN
        RAISE EXCEPTION 'Invalid history relation';
    END IF;
    IF NEW.popularity IS NULL THEN
        RAISE not_null_violation USING MESSAGE='Missing popularity';
    END IF;
    UPDATE product.card_archive
       SET readings[array_position(days,NEW.recorded_at)] = NEW.popularity
     WHERE card_name=NEW.card_name AND source_id=NEW.source_id AND class=NEW.class
       AND archetype=NEW.archetype AND month_key=left(NEW.recorded_at,7)
       AND NEW.recorded_at=ANY(days);
    IF FOUND THEN RETURN NULL; END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION product.correct_archived_card() FROM PUBLIC;
CREATE TRIGGER correct_archived BEFORE INSERT ON product.card_popularity_history
    FOR EACH ROW EXECUTE FUNCTION product.correct_archived_card();
-- A writer may correct popularity, never forge a previously archived identity.
REVOKE INSERT,UPDATE ON product.card_popularity_history FROM hs_product_writer;
GRANT INSERT(source_id,class,archetype,card_name,popularity,recorded_at),UPDATE(popularity)
ON product.card_popularity_history TO hs_product_writer;
CREATE INDEX card_retention_days ON product.card_popularity_history USING brin(recorded_at);

CREATE TABLE product.housekeeping_archive (
    source_table text NOT NULL,
    original_id bigint NOT NULL,
    archived_at timestamptz NOT NULL DEFAULT now(),
    payload jsonb NOT NULL,
    PRIMARY KEY (source_table, original_id)
);

-- Owner-only, exact counts on demand. No scans on the request path.
CREATE VIEW product.retention_status AS
    SELECT (SELECT count(*) FROM product.card_popularity_history) AS hot_observations,
           coalesce(sum(cardinality(ids)),0) AS archived_observations,
           count(*) AS archive_groups,
           (SELECT count(*) FROM product.housekeeping_archive WHERE source_table='fetch_log') AS archived_receipts,
           (SELECT count(*) FROM product.housekeeping_archive WHERE source_table<>'fetch_log') AS archived_targets,
           product.archive_cutoff() AS archive_before,
           pg_total_relation_size('product.card_popularity_history') AS hot_bytes,
           pg_total_relation_size('product.card_archive') AS archive_bytes,
           pg_total_relation_size('product.housekeeping_archive') AS housekeeping_bytes
    FROM product.card_archive;

CREATE FUNCTION product.maintain_history() RETURNS jsonb
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    archived bigint;
    receipts bigint;
    retired bigint := 0;
    n bigint;
    family text;
    expired date := (now() AT TIME ZONE 'UTC')::date - 30;
BEGIN
    IF NOT EXISTS (SELECT FROM product.cutover WHERE ready)
        OR NOT pg_try_advisory_xact_lock(526270182) THEN
        RETURN jsonb_build_object('skipped',true);
    END IF;
    WITH numbered AS (
        SELECT id,row_number() OVER (
            PARTITION BY source_id,fetched_at,state,content_length ORDER BY id
        ) AS occurrence
        FROM product.fetch_log
        WHERE CASE WHEN pg_input_is_valid(fetched_at,'timestamptz')
                   THEN fetched_at::timestamptz END < expired::timestamp AT TIME ZONE 'UTC'
    ), removed AS (
        DELETE FROM product.fetch_log f WHERE id IN (
            SELECT id FROM numbered WHERE occurrence>1 ORDER BY id LIMIT 2000
        ) RETURNING *
    )
    INSERT INTO product.housekeeping_archive(source_table,original_id,payload)
        SELECT 'fetch_log',id,to_jsonb(r) FROM removed r;
    GET DIAGNOSTICS receipts=ROW_COUNT;
    FOREACH family IN ARRAY ARRAY['hsguru_stat','hsreplay_mulligan'] LOOP
        EXECUTE format($q$
            WITH removed AS (
                DELETE FROM product.%1$I t
                WHERE t.id IN (
                    SELECT x.id FROM product.%1$I x
                    WHERE active=0 AND state='pending' AND last_attempt_at IS NULL
                      AND last_success_at IS NULL AND latest_snapshot_id IS NULL
                      AND CASE WHEN pg_input_is_valid(planned_at,'timestamptz')
                               THEN planned_at::timestamptz END < $1
                      AND NOT EXISTS (SELECT FROM product.%2$I WHERE target_id=x.id)
                    ORDER BY x.id LIMIT 2000 FOR UPDATE OF x SKIP LOCKED
                ) RETURNING *
            )
            INSERT INTO product.housekeeping_archive(source_table,original_id,payload)
            SELECT %1$L,id,to_jsonb(r) FROM removed r
        $q$,family||'_targets',family||'_snapshots') USING expired::timestamp AT TIME ZONE 'UTC';
        GET DIAGNOSTICS n=ROW_COUNT;
        retired := retired+n;
    END LOOP;
    -- Exclude writes while moving a batch so that a late upsert cannot race the move.
    BEGIN
        LOCK TABLE product.card_popularity_history IN SHARE ROW EXCLUSIVE MODE NOWAIT;
    EXCEPTION WHEN lock_not_available THEN
        RETURN jsonb_build_object('skipped',true,'duplicate_receipts',receipts,'unused_targets',retired);
    END;
    CREATE TEMP TABLE history_batch ON COMMIT DROP AS
    WITH moved AS (
        DELETE FROM product.card_popularity_history WHERE id IN (
            SELECT id FROM product.card_popularity_history
             WHERE recorded_at < product.archive_cutoff()
               AND product.packable(recorded_at,class,archetype)
             LIMIT 25000
        ) RETURNING *
    ) SELECT * FROM moved;
    archived := product.pack_batch();
    DROP TABLE pg_temp.history_batch;
    RETURN jsonb_build_object('cards',archived,'duplicate_receipts',receipts,'unused_targets',retired);
END $$;

-- Owner-only recovery. Keep conflicting rows archived if a target was reactivated.
CREATE FUNCTION product.restore_housekeeping() RETURNS bigint
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE tbl text; n bigint; restored bigint:=0;
BEGIN
    PERFORM pg_advisory_xact_lock(526270182);
    FOREACH tbl IN ARRAY ARRAY['fetch_log','hsguru_stat_targets','hsreplay_mulligan_targets'] LOOP
        EXECUTE format($q$
            WITH restored AS (
                INSERT INTO product.%1$I
                SELECT (jsonb_populate_record(NULL::product.%1$I,payload)).*
                FROM product.housekeeping_archive WHERE source_table=$1
                ON CONFLICT DO NOTHING RETURNING id
            )
            DELETE FROM product.housekeeping_archive a USING restored r
            WHERE a.source_table=$1 AND a.original_id=r.id
        $q$,tbl) USING tbl;
        GET DIAGNOSTICS n=ROW_COUNT;
        restored:=restored+n;
    END LOOP;
    RETURN restored;
END $$;
CREATE FUNCTION product.restore_card_archive() RETURNS bigint
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE n bigint;
BEGIN
    PERFORM pg_advisory_xact_lock(526270182);
    LOCK TABLE product.card_popularity_history IN SHARE ROW EXCLUSIVE MODE;
    ALTER TABLE product.card_popularity_history DISABLE TRIGGER correct_archived;
    INSERT INTO product.card_popularity_history SELECT * FROM product.archived_cards;
    GET DIAGNOSTICS n=ROW_COUNT;
    DELETE FROM product.card_archive;
    ALTER TABLE product.card_popularity_history ENABLE TRIGGER correct_archived;
    RETURN n;
END $$;
REVOKE ALL ON FUNCTION product.pack_batch(), product.maintain_history(),
    product.restore_housekeeping(), product.restore_card_archive() FROM PUBLIC;
INSERT INTO platform.schema_migrations (version) VALUES ('031_product_retention');
COMMIT;
