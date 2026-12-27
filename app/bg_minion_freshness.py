"""Evaluate the clocks and the last refresh of the exact minion snapshots served."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from . import storage
from .source_state import SourceState

STATS_SOURCE = "hsreplay_battlegrounds_minion_stats"


def _time(stamp: Any) -> datetime | None:
    if not isinstance(stamp, str):
        return None
    try:
        value = datetime.fromisoformat(stamp)
        return value.astimezone(UTC) if value.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def stale(fetched_at: str | None, *upstream: str | None, hours: int = 48) -> bool:
    """Optional component clocks are absent for statistics outside that slice."""
    now = datetime.now(UTC)
    earliest = now - timedelta(hours=hours)
    for stamp in (fetched_at, *(value for value in upstream if value is not None)):
        observed = _time(stamp)
        if observed is None or not earliest <= observed <= now:
            return True
    return False


def newest(rows: Iterable[Mapping[str, Any]]) -> str | None:
    now = datetime.now(UTC)
    observed = ((row.get("fetched_at"), _time(row.get("fetched_at"))) for row in rows)
    return max(
        ((dt, stamp) for stamp, dt in observed if dt and dt <= now),
        default=(None, None),
    )[1]


def cached_after_failure(snapshots: Iterable[Mapping[str, Any]]) -> bool:
    """Join a failed attempt to a served snapshot by slice, positive id and observation time."""
    try:
        status = storage.load_status(STATS_SOURCE)
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(status, dict) or status.get("source_id") != STATS_SOURCE:
        return False
    if status.get("last_refresh_state") not in (SourceState.FETCH_ERROR, SourceState.PARTIAL):
        return False
    checked = _time(status.get("last_refresh_at"))
    results = status.get("slices")
    if not checked or checked > datetime.now(UTC) or not isinstance(results, list):
        return False
    for snapshot in snapshots:
        observed = _time(snapshot.get("fetched_at"))
        identifier = snapshot.get("snapshot_id", snapshot.get("id"))
        if (
            not observed
            or observed > checked
            or type(identifier) is not int
            or identifier <= 0
        ):
            continue
        matching = [
            row
            for row in results
            if isinstance(row, dict)
            and row.get("mmr_percentile") == snapshot["mmr_percentile"]
            and row.get("time_range") == snapshot["time_range"]
        ]
        if len(matching) != 1:
            continue
        row = matching[0]
        state = row.get("state")
        serving = row.get("serving_snapshot_id")
        if (
            type(serving) is int
            and serving == identifier
            and isinstance(state, str)
            and state.strip()
            and state not in ("stored", "unchanged", SourceState.OK)
        ):
            return True
    return False
