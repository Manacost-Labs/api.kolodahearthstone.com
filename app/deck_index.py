"""One read snapshot and stable pagination for the two public deck endpoints."""
from __future__ import annotations

from contextlib import closing
from typing import Any

MAX_DECK_OFFSET = 2_147_483_647


def read_deck_page(
    *,
    class_name: str | None,
    format_name: str | None,
    source_id: str | None,
    min_win_rate: float | None,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[int, list[dict[str, Any]]]:
    from .db import RETIRED_DECK_SOURCES, get_db_connection

    if not 1 <= limit <= 200 or not 0 <= offset <= MAX_DECK_OFFSET:
        raise ValueError("Invalid deck pagination")
    parts = ["source_id NOT IN (?, ?)"]
    params: list[object] = list(RETIRED_DECK_SOURCES)
    if class_name:
        parts.append("LOWER(class) = LOWER(?)")
        params.append(class_name)
    if format_name:
        parts.append("LOWER(format) = LOWER(?)")
        params.append(format_name)
    if source_id:
        parts.append("source_id = ?")
        params.append(source_id)
    else:
        # Match the partial index predicate even when SQLite prepares the query.
        parts.append("source_id != 'hsreplay_arena_winning_decks'")
    if min_win_rate is not None:
        parts.append("win_rate >= ?")
        params.append(min_win_rate)
    if q:
        parts.append("(title LIKE ? OR archetype LIKE ? OR deck_code LIKE ?)")
        params.extend([f"%{q}%"] * 3)
    where = " AND ".join(parts)
    with closing(get_db_connection()) as conn:
        # Without an explicit read transaction the count and the page can
        # describe different releases if a writer commits between the SELECTs.
        if not conn.in_transaction:
            conn.execute("BEGIN")
        total = int(conn.execute(f"SELECT COUNT(*) FROM decks WHERE {where}", params).fetchone()[0])
        if offset >= total:
            return total, []
        # Sort just the keys for deep pages. SQLite fetches the complete
        # records only for the requested window, never for skipped positions.
        rows = conn.execute(
            f"""SELECT * FROM decks WHERE id IN (
                SELECT id FROM decks WHERE {where}
                ORDER BY updated_at DESC, id ASC LIMIT ? OFFSET ?
            ) ORDER BY updated_at DESC, id ASC""",
            [*params, limit, offset],
        )
        return total, [dict(row) for row in rows]
