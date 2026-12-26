"""Reconcile abandoned records while the new collector owns its resource lock."""

import sqlite3

TABLES = {
    "hsguru_streamer_runs",
    "hsguru_stat_runs",
    "hsguru_matchup_runs",
    "hsreplay_mulligan_runs",
    "hsreplay_card_choice_runs",
}


def reconcile(conn: sqlite3.Connection, table: str, now: str) -> int:
    if table not in TABLES:
        raise ValueError("unexpected run ledger")
    # The longest systemd budget for these collectors is under three hours.
    # This timestamp is the point of detection, not a fabricated completion.
    return conn.execute(
        f"""UPDATE {table} SET state='timed_out', finished_at=?,
            stop_reason=coalesce(stop_reason, 'interrupted_before_finish')
            WHERE state='running' AND finished_at IS NULL
            AND julianday(started_at) < julianday(?) - 0.25""",
        (now, now),
    ).rowcount
