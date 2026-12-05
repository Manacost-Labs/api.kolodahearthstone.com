"""Incremental archive of public Firestone Battlegrounds matches."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import data_dir

LIBRARY_FILE = "firestone-bg-matches.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bg_matches (
    review_id TEXT PRIMARY KEY,
    replay_key TEXT NOT NULL,
    hero_card_id TEXT NOT NULL,
    build INTEGER NOT NULL,
    played_at_ms INTEGER NOT NULL,
    duration_seconds INTEGER,
    turns INTEGER,
    rating INTEGER,
    catalogue TEXT NOT NULL,
    post_match TEXT,
    replay_zip BLOB,
    replay_sha256 TEXT,
    replay_xml_bytes INTEGER,
    next_attempt_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    synced_revision INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS bg_matches_date ON bg_matches(played_at_ms DESC, review_id);
CREATE INDEX IF NOT EXISTS bg_matches_hero ON bg_matches(hero_card_id, played_at_ms DESC);
CREATE INDEX IF NOT EXISTS bg_matches_build ON bg_matches(build, played_at_ms DESC);
CREATE TABLE IF NOT EXISTS bg_match_facts (
    review_id TEXT PRIMARY KEY,
    played_day TEXT NOT NULL,
    patch TEXT,
    patch_source TEXT,
    final_board TEXT,
    dominant_tribe TEXT,
    used_build_reference INTEGER NOT NULL,
    calendar_revision TEXT NOT NULL,
    archive_revision INTEGER NOT NULL,
    FOREIGN KEY(review_id) REFERENCES bg_matches(review_id)
);
CREATE INDEX IF NOT EXISTS bg_match_facts_day ON bg_match_facts(played_day DESC, patch);
CREATE INDEX IF NOT EXISTS bg_match_facts_patch ON bg_match_facts(patch, played_day DESC);
CREATE TABLE IF NOT EXISTS bg_history_files (digest TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS bg_shared_review_queue (
    review_id TEXT PRIMARY KEY,
    submitted_at INTEGER NOT NULL,
    next_attempt_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS bg_shared_review_queue_due
    ON bg_shared_review_queue(next_attempt_at, submitted_at, review_id);
"""

_PUBLIC = "json_extract(m.catalogue, '$.historyOnly') IS NOT 1"

_QUEUE_PUBLIC_MATCH = """
INSERT INTO bg_matches (review_id, replay_key, hero_card_id, build, played_at_ms,
    duration_seconds, turns, rating, catalogue, next_attempt_at, updated_at)
VALUES (:review_id, :replay_key, :hero_card_id, :build, :played_at_ms,
    :duration_seconds, :turns, :rating, :catalogue, 0, :now)
ON CONFLICT(review_id) DO NOTHING
"""

_SUMMARY = """
m.review_id, m.hero_card_id, m.build, m.played_at_ms, m.duration_seconds, m.turns, m.rating,
m.post_match IS NOT NULL AS has_post_match, m.replay_sha256 IS NOT NULL AS has_replay,
m.replay_sha256, m.replay_xml_bytes, f.played_day, f.patch, f.patch_source, f.dominant_tribe
"""


def library_path() -> Path:
    return Path(data_dir()) / LIBRARY_FILE


@contextmanager
def connect(*, write: bool = False) -> Iterator[sqlite3.Connection]:
    path = library_path()
    if write:
        from .storage import root_dir

        conn = sqlite3.connect(root_dir() / LIBRARY_FILE, timeout=15)
    else:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        if write:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
        elif conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bg_match_facts'"
        ).fetchone() is None:
            conn.execute("""
                CREATE TEMP VIEW bg_match_facts AS
                SELECT NULL AS review_id, NULL AS played_day, NULL AS patch,
                       NULL AS patch_source, NULL AS dominant_tribe, NULL AS final_board
                WHERE 0
            """)
        with conn:
            yield conn
    finally:
        conn.close()


def existing_matches() -> dict[str, tuple[bool, bool, int]]:
    if not library_path().exists():
        return {}
    with connect() as conn:
        return {
            row["review_id"]: (
                bool(row["has_stats"]), bool(row["has_replay"]), row["next_attempt_at"]
            )
            for row in conn.execute(
                """SELECT review_id, post_match IS NOT NULL AS has_stats,
                replay_sha256 IS NOT NULL AS has_replay, next_attempt_at FROM bg_matches"""
            )
        }


def save_match(
    row: dict[str, Any],
    stats: dict[str, Any] | None,
    replay: tuple[bytes, str, int] | None,
    *,
    now: int,
    retry_at: int,
) -> None:
    replay_bytes, sha256, xml_size = replay or (None, None, None)
    with connect(write=True) as conn:
        conn.execute(
            """
            INSERT INTO bg_matches (
                review_id, replay_key, hero_card_id, build, played_at_ms,
                duration_seconds, turns, rating, catalogue, post_match, replay_zip,
                replay_sha256, replay_xml_bytes, next_attempt_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(review_id) DO UPDATE SET
                post_match = COALESCE(bg_matches.post_match, excluded.post_match),
                replay_zip = COALESCE(bg_matches.replay_zip, excluded.replay_zip),
                replay_sha256 = COALESCE(bg_matches.replay_sha256, excluded.replay_sha256),
                replay_xml_bytes = COALESCE(bg_matches.replay_xml_bytes, excluded.replay_xml_bytes),
                next_attempt_at = MAX(bg_matches.next_attempt_at, excluded.next_attempt_at),
                updated_at = MAX(bg_matches.updated_at, excluded.updated_at),
                revision = bg_matches.revision + 1
            WHERE (bg_matches.post_match IS NULL AND excluded.post_match IS NOT NULL)
               OR (bg_matches.replay_sha256 IS NULL AND excluded.replay_sha256 IS NOT NULL)
               OR (bg_matches.post_match IS NULL OR bg_matches.replay_sha256 IS NULL)
                  AND bg_matches.next_attempt_at < excluded.next_attempt_at
            """,
            (
                row["review_id"], row["replay_key"], row["hero_card_id"], row["build"],
                row["played_at_ms"], row["duration_seconds"], row["turns"], row["rating"],
                json.dumps(row["catalogue"], ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                json.dumps(stats, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                if stats is not None else None,
                replay_bytes, sha256, xml_size, retry_at, now,
            ),
        )


def store_history(records: list[dict[str, Any]], *, now: int, digest: str | None = None) -> int | None:
    """Record all known match IDs before any network fetch and mark the export atomically."""
    with connect(write=True) as conn:
        if digest is not None and not conn.execute(
            "INSERT OR IGNORE INTO bg_history_files VALUES (?)", (digest,)
        ).rowcount:
            return None
        return conn.executemany("""
            INSERT INTO bg_matches (review_id, replay_key, hero_card_id, build, played_at_ms,
                duration_seconds, turns, rating, catalogue, next_attempt_at, updated_at)
            VALUES (:review_id, :replay_key, :hero_card_id, :build, :played_at_ms,
                :duration_seconds, :turns, :rating, :catalogue, 0, :now)
            ON CONFLICT(review_id) DO UPDATE SET
                replay_key = COALESCE(NULLIF(bg_matches.replay_key, ''), excluded.replay_key),
                hero_card_id = COALESCE(NULLIF(bg_matches.hero_card_id, ''), excluded.hero_card_id),
                build = COALESCE(NULLIF(bg_matches.build, 0), excluded.build),
                duration_seconds = COALESCE(bg_matches.duration_seconds, excluded.duration_seconds),
                turns = COALESCE(bg_matches.turns, excluded.turns),
                rating = COALESCE(bg_matches.rating, excluded.rating),
                catalogue = json_patch(bg_matches.catalogue, excluded.catalogue),
                updated_at = excluded.updated_at,
                revision = bg_matches.revision + 1
            WHERE json_extract(bg_matches.catalogue, '$.historyOnly') = 1 AND (
                bg_matches.catalogue != json_patch(bg_matches.catalogue, excluded.catalogue)
                OR bg_matches.replay_key = '' AND excluded.replay_key != ''
                OR bg_matches.hero_card_id = '' AND excluded.hero_card_id != ''
                OR bg_matches.build = 0 AND excluded.build != 0
                OR bg_matches.duration_seconds IS NULL AND excluded.duration_seconds IS NOT NULL
                OR bg_matches.turns IS NULL AND excluded.turns IS NOT NULL
                OR bg_matches.rating IS NULL AND excluded.rating IS NOT NULL
            )
            """, (
                {**row, "now": now, "catalogue": _json(row["catalogue"])}
                for row in records
            )).rowcount


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def queue_catalogue_matches(records: list[dict[str, Any]], *, now: int) -> int:
    if not records:
        return 0
    with connect(write=True) as conn:
        return conn.executemany(
            _QUEUE_PUBLIC_MATCH, ({**row, "now": now, "catalogue": _json(row["catalogue"])} for row in records)
        ).rowcount


def queue_shared_reviews(review_ids: set[str], *, now: int) -> int:
    if not review_ids:
        return 0
    with connect(write=True) as conn:
        return conn.executemany("""
            INSERT OR IGNORE INTO bg_shared_review_queue (review_id, submitted_at, next_attempt_at)
            SELECT :review_id, :now, :now WHERE NOT EXISTS (
                SELECT 1 FROM bg_matches WHERE review_id = :review_id
            )
        """, ({"review_id": review_id, "now": now} for review_id in review_ids)).rowcount


def pending_shared_reviews(*, now: int, limit: int) -> list[str]:
    if not library_path().exists():
        return []
    with connect(write=True) as conn:
        # A catalogue or player export may have registered the same ID while it waited.
        conn.execute("""
            DELETE FROM bg_shared_review_queue WHERE review_id IN (SELECT review_id FROM bg_matches)
        """)
        return [
            row["review_id"] for row in conn.execute("""
                SELECT review_id FROM bg_shared_review_queue WHERE next_attempt_at <= ?
                ORDER BY next_attempt_at, submitted_at, review_id LIMIT ?
            """, (now, limit))
        ]


def accept_shared_review(row: dict[str, Any], *, now: int) -> bool:
    """Atomically register a verified public share and remove it from discovery."""
    with connect(write=True) as conn:
        inserted = conn.execute(
            _QUEUE_PUBLIC_MATCH, {**row, "now": now, "catalogue": _json(row["catalogue"])}
        ).rowcount
        conn.execute("DELETE FROM bg_shared_review_queue WHERE review_id = ?", (row["review_id"],))
        return bool(inserted)


def defer_shared_review(review_id: str, *, retry_at: int) -> None:
    with connect(write=True) as conn:
        conn.execute(
            "UPDATE bg_shared_review_queue SET next_attempt_at = ? WHERE review_id = ?",
            (retry_at, review_id),
        )


def history_file_seen(digest: str) -> bool:
    if not library_path().exists():
        return False
    with connect() as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bg_history_files'"
        ).fetchone()
        return bool(exists and conn.execute("SELECT 1 FROM bg_history_files WHERE digest=?", (digest,)).fetchone())


def pending_matches(*, now: int, limit: int, history_only: bool) -> list[dict[str, Any]]:
    if not library_path().exists():
        return []
    visibility = f"NOT ({_PUBLIC})" if history_only else _PUBLIC
    with connect() as conn:
        rows = conn.execute(f"""
            SELECT review_id, replay_key, hero_card_id, build, played_at_ms,
                   duration_seconds, turns, rating, catalogue
            FROM bg_matches m WHERE {visibility} AND (m.post_match IS NULL OR m.replay_sha256 IS NULL)
              AND next_attempt_at <= ?
            ORDER BY next_attempt_at, played_at_ms DESC, review_id LIMIT ?
        """, (now, limit))
        return [{**row, "catalogue": json.loads(row["catalogue"])} for row in rows]


def _summary(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["has_post_match"] = bool(row["has_post_match"])
    result["has_replay"] = bool(row["has_replay"])
    result["complete"] = result["has_post_match"] and result["has_replay"]
    result["watch_url"] = f"https://replays.firestoneapp.com/?reviewId={row['review_id']}"
    return result


def _filters(
    *, hero: str | None, build: int | None, complete: bool | None,
    day: str | None, patch: str | None, tribe: str | None, history_only: bool = False,
    archetype: str | None = None,
) -> tuple[str, list[str | int]]:
    clauses = [f"NOT ({_PUBLIC})" if history_only else _PUBLIC]
    values: list[str | int] = []
    for field, selected in (
        ("m.hero_card_id", hero), ("m.build", build), ("f.played_day", day), ("f.patch", patch),
    ):
        if selected is not None:
            clauses.append(f"{field} = ?")
            values.append(selected)
    if complete is not None:
        clauses.append("(m.post_match IS NOT NULL AND m.replay_sha256 IS NOT NULL) = ?")
        values.append(int(complete))
    if tribe is not None:
        clauses.append("EXISTS (SELECT 1 FROM json_each(f.final_board, '$.tribe_counts') WHERE key = ?)")
        values.append(tribe)
    if archetype is not None:
        clauses.append(
            "COALESCE(NULLIF(json_extract(m.catalogue, '$.bgsCompArchetype'), ''), "
            "json_extract(m.catalogue, '$.archetype')) = ?"
        )
        values.append(archetype)
    return (f" WHERE {' AND '.join(clauses)}" if clauses else "", values)


_FROM = "FROM bg_matches m LEFT JOIN bg_match_facts f ON m.review_id = f.review_id"


def list_matches(
    *, hero: str | None, build: int | None, complete: bool | None, limit: int, offset: int,
    day: str | None = None, patch: str | None = None, tribe: str | None = None,
    archetype: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    if not library_path().exists():
        return [], 0
    where, values = _filters(
        hero=hero, build=build, complete=complete, day=day, patch=patch,
        tribe=tribe, archetype=archetype,
    )
    with connect() as conn:
        total = conn.execute(f"SELECT count(*) {_FROM}{where}", values).fetchone()[0]
        rows = conn.execute(
            f"""SELECT {_SUMMARY} {_FROM}{where}
            ORDER BY m.played_at_ms DESC, m.review_id LIMIT ? OFFSET ?""",
            [*values, limit, offset],
        )
        return [_summary(row) for row in rows], total


def group_matches(*, day: str | None, patch: str | None, tribe: str | None,
                  history_only: bool = False) -> list[dict[str, Any]]:
    if not library_path().exists():
        return []
    where, values = _filters(hero=None, build=None, complete=None, day=day, patch=patch,
                             tribe=tribe, history_only=history_only)
    history_fields = "json_extract(m.catalogue, '$.gameMode') AS game_mode, count(f.final_board) AS with_board," if history_only else ""
    history_group = ", game_mode" if history_only else ""
    with connect() as conn:
        rows = conn.execute(f"""
            SELECT f.played_day, f.patch, m.build, f.dominant_tribe,
                   {history_fields}
                   count(*) AS total,
                   count(*) FILTER (WHERE m.post_match IS NOT NULL AND m.replay_sha256 IS NOT NULL) AS complete
            {_FROM}{where}
            GROUP BY f.played_day, f.patch, m.build, f.dominant_tribe{history_group}
            ORDER BY f.played_day DESC, m.build DESC, total DESC, f.dominant_tribe
            """, values)
        return [dict(row) for row in rows]


def _board_history_coverage(post_match: dict[str, Any] | None, turns: int | None) -> dict[str, Any]:
    history = post_match.get("boardHistory") if isinstance(post_match, dict) else None
    recorded = sorted({
        entry["turn"]
        for entry in history
        if isinstance(entry, dict)
        and isinstance(entry.get("board"), list)
        and type(entry.get("turn")) is int
        and entry["turn"] > 0
    }) if isinstance(history, list) else []
    # Missing entries are unknown, not empty boards. The archive's ordinary
    # "complete" flag still only describes the presence of its two artifacts.
    missing = sorted(set(range(1, turns + 1)) - set(recorded)) if turns and 1 <= turns <= 100 else None
    return {
        "expected_turns": turns if missing is not None else None,
        "recorded_turns": recorded,
        "missing_turns": missing,
        "complete": not missing if missing is not None and isinstance(history, list) else None,
    }


def get_match(review_id: str) -> dict[str, Any] | None:
    if not library_path().exists():
        return None
    with connect() as conn:
        record = conn.execute(
            f"""SELECT {_SUMMARY}, m.catalogue, m.post_match, f.final_board
            {_FROM} WHERE m.review_id = ? AND {_PUBLIC}""",
            (review_id,),
        ).fetchone()
    if record is None:
        return None
    post_match = json.loads(record["post_match"]) if record["post_match"] else None
    return {
        **_summary(record),
        "catalogue": json.loads(record["catalogue"]),
        "post_match": post_match,
        "board_history_coverage": _board_history_coverage(post_match, record["turns"]),
        "final_board": json.loads(record["final_board"]) if record["final_board"] else None,
    }


def get_replay(review_id: str) -> tuple[bytes, str] | None:
    if not library_path().exists():
        return None
    with connect() as conn:
        record = conn.execute(
            f"""SELECT replay_zip, replay_sha256 FROM bg_matches m
            WHERE review_id = ? AND replay_sha256 IS NOT NULL AND {_PUBLIC}""",
            (review_id,),
        ).fetchone()
    return (record["replay_zip"], record["replay_sha256"]) if record else None
