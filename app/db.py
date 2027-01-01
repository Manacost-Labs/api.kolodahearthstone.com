from __future__ import annotations

from contextlib import closing, contextmanager
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import data_dir
from .source_state import SourceState
from .product_db import ProductConnection, uses_postgres

logger = logging.getLogger(__name__)


def history_relation(conn) -> str:
    """Daily data, including all archived PostgreSQL observations."""
    return "card_history_all" if isinstance(conn, ProductConnection) else "card_popularity_history"


def get_db_path() -> Path:
    db_dir = data_dir()
    db_dir.mkdir(parents=True, exist_ok=True)
    return db_dir / "hs_parses.db"


def get_db_connection() -> sqlite3.Connection | ProductConnection:
    if uses_postgres():
        return ProductConnection()
    path = get_db_path()
    conn = sqlite3.connect(str(path), timeout=15.0)
    # Enable WAL mode for high concurrency and fast writes
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_decks_column(conn: sqlite3.Connection, column: str, definition: str) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(decks)")}
    if column not in columns:
        conn.execute(f"ALTER TABLE decks ADD COLUMN {column} {definition}")


def _normalize_class_name(cls: str) -> str:
    return (
        (cls or "Unknown")
        .replace("Demonhunter", "DemonHunter")
        .replace("Deathknight", "DeathKnight")
    )


def _win_rate_from_record(record: str | None) -> float | None:
    if not record:
        return None
    match = re.match(r"(\d+)\s*-\s*(\d+)", str(record).strip())
    if not match:
        return None
    wins, losses = int(match.group(1)), int(match.group(2))
    total = wins + losses
    if total <= 0:
        return None
    return round(wins / total * 100, 2)


RETIRED_DECK_SOURCES = ("hearthstone_decks", "metastats_decks")
_DECK_COLUMNS = (
    "id, source_id, class, archetype, deck_code, win_rate, score, title, url, "
    "format, added_at, updated_at, draft_id"
)
_DECK_SCHEMA = """
    CREATE TABLE IF NOT EXISTS decks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id TEXT NOT NULL,
        class TEXT NOT NULL,
        archetype TEXT NOT NULL,
        deck_code TEXT,
        win_rate REAL,
        score TEXT,
        title TEXT,
        url TEXT,
        format TEXT,
        added_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        draft_id TEXT,
        UNIQUE (source_id, deck_code)
    )
"""


# Legacy global deck keys allowed unrelated sources to overwrite these fields.
# Radar publishes none of them, so they cannot be attributed to it.
CLEAR_RADAR_FIELDS = """
    UPDATE decks SET win_rate=NULL, score=NULL, title=NULL, format=NULL
    WHERE source_id='vicious_syndicate_radars'
      AND (win_rate IS NOT NULL OR score IS NOT NULL OR title IS NOT NULL OR format IS NOT NULL)
"""


def _init_decks(conn: sqlite3.Connection) -> None:
    """Upgrade the legacy global deck key without reusing archived IDs."""
    conn.execute(_DECK_SCHEMA)
    _ensure_decks_column(conn, "draft_id", "TEXT")
    legacy = conn.execute("""
        SELECT 1 FROM pragma_index_list('decks') i
        WHERE i."unique" AND (SELECT group_concat(name) FROM pragma_index_info(i.name))='deck_code'
    """).fetchone()
    retired = conn.execute(
        "SELECT 1 FROM decks WHERE source_id IN (?, ?) LIMIT 1", RETIRED_DECK_SOURCES
    ).fetchone()
    if not legacy and not retired:
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if legacy:
            fields = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(decks)"))
            if fields != _DECK_COLUMNS:
                raise RuntimeError("Unexpected legacy deck schema, migration refused")
            seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='decks'").fetchone()
            conn.execute("ALTER TABLE decks RENAME TO decks_before_source_keys")
            conn.execute(_DECK_SCHEMA)
            conn.execute(f"INSERT INTO decks SELECT {_DECK_COLUMNS} FROM decks_before_source_keys")
            if seq:
                conn.execute("UPDATE sqlite_sequence SET seq=max(seq,?) WHERE name='decks'", (seq[0],))
            conn.execute("DROP TABLE decks_before_source_keys")
        conn.execute(CLEAR_RADAR_FIELDS)
        conn.execute("CREATE TABLE IF NOT EXISTS retired_decks AS SELECT * FROM decks WHERE 0")
        conn.execute("INSERT INTO retired_decks SELECT * FROM decks WHERE source_id IN (?, ?)", RETIRED_DECK_SOURCES)
        conn.execute("DELETE FROM decks WHERE source_id IN (?, ?)", RETIRED_DECK_SOURCES)


def init_db() -> None:
    """PostgreSQL uses versioned offline migrations only."""
    if uses_postgres():
        return
    conn = get_db_connection()
    try:
        with conn:
            # 1. Fetch Log table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS fetch_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    state TEXT NOT NULL,
                    content_length INTEGER
                );
            """)

            _init_decks(conn)

            # 3. Card Popularity History table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS card_popularity_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    class TEXT,
                    archetype TEXT,
                    card_name TEXT NOT NULL,
                    popularity REAL NOT NULL,
                    recorded_at TEXT NOT NULL,
                    UNIQUE(source_id, class, archetype, card_name, recorded_at)
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS archetype_refresh_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    game_type TEXT NOT NULL,
                    rank_range TEXT NOT NULL,
                    region TEXT NOT NULL,
                    summary_time_range TEXT NOT NULL,
                    deck_time_range TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    state TEXT NOT NULL,
                    archetypes_total INTEGER DEFAULT 0,
                    archetypes_ok INTEGER DEFAULT 0,
                    error TEXT
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS hsreplay_archetypes (
                    archetype_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    slug TEXT,
                    player_class TEXT,
                    class_name TEXT,
                    url TEXT,
                    format TEXT DEFAULT 'standard',
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS archetype_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    archetype_id INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    game_type TEXT NOT NULL,
                    rank_range TEXT NOT NULL,
                    region TEXT NOT NULL,
                    summary_time_range TEXT NOT NULL,
                    deck_time_range TEXT NOT NULL,
                    mulligan_time_range TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    as_of_popularity TEXT,
                    as_of_matchups TEXT,
                    as_of_decks TEXT,
                    as_of_mulligan TEXT,
                    total_games INTEGER,
                    win_rate REAL,
                    pct_of_class REAL,
                    pct_of_total REAL,
                    raw_json TEXT,
                    UNIQUE(run_id, archetype_id),
                    FOREIGN KEY(run_id) REFERENCES archetype_refresh_runs(id),
                    FOREIGN KEY(archetype_id) REFERENCES hsreplay_archetypes(archetype_id)
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS archetype_snapshot_metadata (
                    snapshot_id INTEGER PRIMARY KEY REFERENCES archetype_snapshots(id) ON DELETE CASCADE,
                    name TEXT NOT NULL, slug TEXT, player_class TEXT, class_name TEXT, url TEXT
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS archetype_matchups (
                    snapshot_id INTEGER NOT NULL,
                    opponent_archetype_id INTEGER NOT NULL,
                    opponent_name TEXT,
                    opponent_class TEXT,
                    total_games INTEGER,
                    win_rate REAL,
                    PRIMARY KEY(snapshot_id, opponent_archetype_id),
                    FOREIGN KEY(snapshot_id) REFERENCES archetype_snapshots(id)
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS archetype_mulligan (
                    snapshot_id INTEGER NOT NULL,
                    dbf_id INTEGER NOT NULL,
                    card_id TEXT,
                    card_name TEXT NOT NULL,
                    card_name_en TEXT,
                    cost INTEGER,
                    card_type TEXT,
                    rarity TEXT,
                    card_class TEXT,
                    hsreplay_rank INTEGER,
                    display_row INTEGER NOT NULL DEFAULT 0,
                    top_30_row INTEGER NOT NULL DEFAULT 0,
                    times_presented_in_initial_cards INTEGER,
                    times_kept INTEGER,
                    keep_percentage REAL,
                    times_in_opening_hand INTEGER,
                    opening_hand_winrate REAL,
                    times_card_drawn INTEGER,
                    winrate_when_drawn REAL,
                    times_card_played INTEGER,
                    avg_turn_played_on REAL,
                    avg_turns_in_hand REAL,
                    winrate_when_played REAL,
                    PRIMARY KEY(snapshot_id, dbf_id),
                    FOREIGN KEY(snapshot_id) REFERENCES archetype_snapshots(id)
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS archetype_decks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_id INTEGER NOT NULL,
                    deck_id TEXT NOT NULL,
                    url TEXT,
                    digest TEXT,
                    total_games INTEGER,
                    win_rate REAL,
                    avg_game_length_seconds REAL,
                    avg_num_player_turns REAL,
                    card_count INTEGER,
                    raw_deck_list TEXT,
                    raw_deck_sideboard TEXT,
                    UNIQUE(snapshot_id, deck_id),
                    FOREIGN KEY(snapshot_id) REFERENCES archetype_snapshots(id)
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS archetype_deck_cards (
                    archetype_deck_id INTEGER NOT NULL,
                    dbf_id INTEGER NOT NULL,
                    card_id TEXT,
                    card_name TEXT NOT NULL,
                    card_name_en TEXT,
                    cost INTEGER,
                    card_type TEXT,
                    rarity TEXT,
                    card_class TEXT,
                    count INTEGER NOT NULL,
                    sideboard INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(archetype_deck_id, dbf_id, sideboard),
                    FOREIGN KEY(archetype_deck_id) REFERENCES archetype_decks(id)
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS archetype_time_series (
                    snapshot_id INTEGER NOT NULL,
                    series_name TEXT NOT NULL,
                    point_date TEXT NOT NULL,
                    value REAL,
                    PRIMARY KEY(snapshot_id, series_name, point_date),
                    FOREIGN KEY(snapshot_id) REFERENCES archetype_snapshots(id)
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS bg_minion_refresh_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    mmr_percentile TEXT NOT NULL,
                    time_range TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    state TEXT NOT NULL,
                    minions_total INTEGER DEFAULT 0,
                    minions_ok INTEGER DEFAULT 0,
                    error TEXT
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS bg_minions (
                    dbf_id INTEGER PRIMARY KEY,
                    card_id TEXT,
                    name TEXT NOT NULL,
                    name_ru TEXT,
                    tavern_tier INTEGER,
                    card_type TEXT,
                    rarity TEXT,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    raw_card_json TEXT
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS bg_minion_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    dbf_id INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    mmr_percentile TEXT NOT NULL,
                    time_range TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    tavern_tier INTEGER,
                    impact REAL,
                    combat_winrate REAL,
                    popularity REAL,
                    games_with_minion INTEGER,
                    games_without_minion INTEGER,
                    avg_placement_with REAL,
                    avg_placement_without REAL,
                    raw_json TEXT,
                    UNIQUE(run_id, dbf_id),
                    FOREIGN KEY(run_id) REFERENCES bg_minion_refresh_runs(id),
                    FOREIGN KEY(dbf_id) REFERENCES bg_minions(dbf_id)
                );
            """)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS bg_minion_round_stats (
                    snapshot_id INTEGER NOT NULL,
                    combat_round INTEGER NOT NULL,
                    games_with_minion INTEGER,
                    games_without_minion INTEGER,
                    avg_placement_with REAL,
                    avg_placement_without REAL,
                    impact REAL,
                    combat_winrate REAL,
                    wins INTEGER,
                    losses INTEGER,
                    PRIMARY KEY(snapshot_id, combat_round),
                    FOREIGN KEY(snapshot_id) REFERENCES bg_minion_snapshots(id)
                );
            """)

            # Create indexing for super fast search and queries
            conn.execute("CREATE INDEX IF NOT EXISTS idx_fetch_receipt ON fetch_log(source_id, fetched_at, state)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_decks_source_class ON decks(source_id, class);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_decks_code ON decks(deck_code);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_decks_url ON decks(url);")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_decks_draft_id "
                "ON decks(draft_id) WHERE draft_id IS NOT NULL"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_decks_format_updated ON decks(format, updated_at);")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS decks_source_page "
                "ON decks(source_id, updated_at DESC, id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS decks_non_arena_page "
                "ON decks(updated_at DESC, id, source_id) "
                "WHERE source_id != 'hsreplay_arena_winning_decks'"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_card_pop_history ON card_popularity_history(source_id, card_name, recorded_at);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archetype_runs_latest ON archetype_refresh_runs(source, state, completed_at);")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_archetype_runs_current "
                "ON archetype_refresh_runs(source, state, game_type, rank_range, completed_at, id);"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archetypes_class ON hsreplay_archetypes(player_class, updated_at);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archetype_snapshots_latest ON archetype_snapshots(archetype_id, rank_range, game_type, fetched_at);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archetype_snapshots_run ON archetype_snapshots(run_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archetype_matchups_wr ON archetype_matchups(snapshot_id, win_rate);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archetype_decks_games ON archetype_decks(snapshot_id, total_games);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archetype_mulligan_display ON archetype_mulligan(snapshot_id, display_row, hsreplay_rank);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bg_minion_runs_latest ON bg_minion_refresh_runs(source, state, completed_at);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bg_minion_snapshots_latest ON bg_minion_snapshots(dbf_id, fetched_at);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bg_minion_snapshots_tier ON bg_minion_snapshots(tavern_tier, popularity);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bg_minion_round_stats_snapshot ON bg_minion_round_stats(snapshot_id, combat_round);")
            from .hsguru_deck_radar import ensure_deck_radar_schema
            from .bg_minion_stats_store import ensure_bg_minion_stats_schema
            from .hsguru_mulligan_store import ensure_hsguru_mulligan_schema
            from .hsreplay_mulligan_store import ensure_hsreplay_mulligan_schema
            from .hsreplay_card_choices_store import (
                ensure_hsreplay_card_choices_schema,
            )
            from .hsguru_matchups import ensure_hsguru_matchups_schema
            from .hsguru_streamers_store import ensure_hsguru_streamers_schema

            ensure_deck_radar_schema(conn)
            ensure_bg_minion_stats_schema(conn)
            ensure_hsguru_mulligan_schema(conn)
            ensure_hsreplay_mulligan_schema(conn)
            ensure_hsreplay_card_choices_schema(conn)
            ensure_hsguru_matchups_schema(conn)
            ensure_hsguru_streamers_schema(conn)
            
            logger.info("SQLite database tables initialized successfully.")
    except Exception as e:
        logger.error(f"Failed to initialize SQLite database: {e}")
        raise
    finally:
        conn.close()


def _parse_percent(val: Any) -> float | None:
    if val is None:
        return None
    val_str = str(val).strip()
    match = re.search(r"([\d.]+)", val_str)
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            pass
    return None


@contextmanager
def dataset_transaction():
    init_db()
    with closing(get_db_connection()) as conn, conn:
        yield conn


def _write_card_batch(conn, rows):
    # 128 rows fit even SQLite's older 999-parameter limit.
    placeholders = ",".join(["(?, ?, ?, ?, ?, ?)"] * len(rows))
    conn.execute(
        f"""INSERT INTO card_popularity_history
            (source_id, class, archetype, card_name, popularity, recorded_at)
            VALUES {placeholders}
            ON CONFLICT(source_id, class, archetype, card_name, recorded_at)
            DO UPDATE SET popularity = excluded.popularity
            WHERE card_popularity_history.popularity <> excluded.popularity""",
        tuple(value for row in rows for value in row),
    )


def store_dataset_to_db(source_id: str, payload: dict[str, Any], *, conn=None) -> None:
    """Parse structured data from a dataset payload and store it in the configured product database."""
    from .dataset_publication_store import STANDARD_CARDS_SOURCE_ID

    if conn is None:
        with dataset_transaction() as transaction:
            store_dataset_to_db(source_id, payload, conn=transaction)
        return

    fetched_at = payload.get("fetched_at") or datetime.now(timezone.utc).isoformat()
    state = payload.get("state") or SourceState.OK
    
    # Safely get structured dict
    data_dict = payload.get("data") or {}
    structured = data_dict.get("structured") or payload.get("structured") or {}
    
    # Calculate content length
    content_length = data_dict.get("content_length") or len(str(payload))

    # The Legend 1d publication reconciler also runs on failures. A
    # restored snapshot is one original observation, not a second fetch.
    replay = False
    if source_id == STANDARD_CARDS_SOURCE_ID and state == SourceState.OK:
        # Check and insert under one SQLite writer lock, also for repair
        # tools running outside the normal publication transaction.
        conn.execute("BEGIN IMMEDIATE")
        replay = conn.execute(
            """SELECT 1 FROM fetch_log
               WHERE source_id=? AND fetched_at=? AND state=?
               ORDER BY id DESC LIMIT 1""",
            (source_id, fetched_at, state),
        ).fetchone() is not None
    if not replay:
        conn.execute("""
            INSERT INTO fetch_log (source_id, fetched_at, state, content_length)
            VALUES (?, ?, ?, ?)
        """, (source_id, fetched_at, state, content_length))

    if source_id == "hsreplay_arena_winning_decks":
        decks_list = structured.get("decks") or []
        for d in decks_list:
            deck_code = (d.get("final_deckstring") or "").strip()
            if not deck_code:
                continue

            draft_id = d.get("draft_id")
            draft_id_s = str(draft_id).strip() if draft_id is not None else None
            cls = _normalize_class_name(d.get("main_class") or d.get("class") or "Unknown")
            arch = (d.get("legendary_group") or "Arena").strip() or "Arena"
            player = (d.get("player") or "Unknown").strip() or "Unknown"
            record = d.get("record")
            title = f"{player} · {record}" if record else player
            url = d.get("url")
            win_rate = _win_rate_from_record(record)
            score = record

            row = None
            if draft_id_s:
                row = conn.execute(
                    "SELECT id FROM decks WHERE source_id = ? AND draft_id = ?",
                    (source_id, draft_id_s),
                ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT id FROM decks WHERE source_id = ? AND deck_code = ?",
                    (source_id, deck_code),
                ).fetchone()

            if row:
                conn.execute(
                    """
                    UPDATE decks
                    SET source_id = ?, class = ?, archetype = ?,
                        draft_id = COALESCE(?, draft_id),
                        win_rate = ?, score = ?, title = ?,
                        url = COALESCE(?, url), format = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        source_id,
                        cls,
                        arch,
                        draft_id_s,
                        win_rate,
                        score,
                        title,
                        url,
                        "Arena",
                        fetched_at,
                        row["id"],
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO decks (
                        source_id, class, archetype, deck_code, draft_id,
                        win_rate, score, title, url, format, added_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_id,
                        cls,
                        arch,
                        deck_code,
                        draft_id_s,
                        win_rate,
                        score,
                        title,
                        url,
                        "Arena",
                        fetched_at,
                        fetched_at,
                    ),
                )

    # Source: vicious_syndicate_radars (Vicious Syndicate Radars)
    elif source_id == "vicious_syndicate_radars":
        radars_list = structured.get("radars") or []
        recorded_date = fetched_at.split("T")[0]

        for r in radars_list:
            cls = r.get("class") or "Neutral"
            cls = cls.replace("Demonhunter", "DemonHunter").replace("Deathknight", "DeathKnight")
            arch = r.get("archetype") or "Overall"
            deck_code = r.get("deck_code")
            url = r.get("url")

            if deck_code:
                row = conn.execute("""
                    SELECT id FROM decks WHERE source_id = ? AND deck_code = ?
                """, (source_id, deck_code)).fetchone()

                if row:
                    conn.execute("""
                        UPDATE decks
                        SET class = ?, archetype = ?, url = ?, updated_at = ?,
                            win_rate = NULL, score = NULL, title = NULL, format = NULL
                        WHERE id = ?
                    """, (cls, arch, url, fetched_at, row["id"]))
                else:
                    conn.execute("""
                        INSERT INTO decks (source_id, class, archetype, deck_code, url, added_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (source_id, cls, arch, deck_code, url, fetched_at, fetched_at))

            # Save card popularity nodes to trend history
            nodes_list = r.get("nodes") or []
            for n in nodes_list:
                card_name = n.get("name")
                popularity = n.get("radius") or 0.0

                if card_name:
                    conn.execute("""
                        INSERT INTO card_popularity_history (source_id, class, archetype, card_name, popularity, recorded_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(source_id, class, archetype, card_name, recorded_at) DO UPDATE SET
                            popularity = excluded.popularity
                    """, (source_id, cls, arch, card_name, popularity, recorded_date))

    # Source: any card stats (HSReplay, Arena, etc.)
    elif source_id.startswith("hsreplay_cards_") or source_id == "hsreplay_arena_cards_advanced":
        cards_list = structured.get("cards") or []
        recorded_date = fetched_at.split("T")[0]

        pending = []
        keys = set()
        for c in cards_list:
            card_name = c.get("name")
            pop = _parse_percent(c.get("deck_popularity") or c.get("avg_copies") or c.get("popularity"))
            if pop is None:
                pop = 0.0

            cls = c.get("cardClass") or "Neutral"
            cls = cls.replace("Demonhunter", "DemonHunter").replace("Deathknight", "DeathKnight")

            if card_name:
                if replay:
                    existing = conn.execute(
                        f"""SELECT popularity FROM {history_relation(conn)}
                           WHERE source_id=? AND class=? AND archetype='Overall'
                             AND card_name=? AND recorded_at=?""",
                        (source_id, cls, card_name, recorded_date),
                    ).fetchone()
                    if existing and existing[0] == pop:
                        continue
                # PostgreSQL rejects duplicate conflict keys in a single INSERT.
                # Preserve input order and the original ID on a later correction.
                key = (cls, card_name)
                if len(pending) == 128 or key in keys:
                    _write_card_batch(conn, pending)
                    pending.clear()
                    keys.clear()
                pending.append((source_id, cls, "Overall", card_name, pop, recorded_date))
                keys.add(key)
                if replay:
                    # The next replay check must see this repair, even for a repeated key.
                    _write_card_batch(conn, pending)
                    pending.clear()
                    keys.clear()
        if pending:
            _write_card_batch(conn, pending)
