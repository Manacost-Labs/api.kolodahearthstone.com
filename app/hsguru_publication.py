"""Existing HSGuru data and the outcome of today's attempt are independent."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .storage import load_dataset

_ROW_FIELDS = {
    "hsguru_streamers": "decks",
    "hsguru_matchups": "slices_with_data",
    "hsguru_mulligan": "targets_with_data",
}


def cached_data(source_id: str, *, checked_at: str) -> dict[str, Any] | None:
    """Validate the shared publication envelope before using its contents."""
    try:
        snapshot = load_dataset(source_id)
        if (
            not isinstance(snapshot, dict)
            or snapshot.get("state") != "ok"
            or snapshot.get("source_id", source_id) != source_id
        ):
            return None
        observed = snapshot.get("fetched_at")
        timestamp = datetime.fromisoformat(observed)
        if timestamp.tzinfo is None or timestamp > datetime.fromisoformat(checked_at):
            return None
        container = snapshot.get("data")
        data = container.get("structured") if isinstance(container, dict) else None
        if not isinstance(data, dict) or data.get("type") != source_id:
            return None
        return data if data.get("fetched_at") == observed else None
    except (OSError, ValueError, TypeError, OverflowError):
        return None


def cached_observation(source_id: str, *, rows: int, checked_at: str) -> str | None:
    """Require both usable store rows and the matching publication manifest.

    Store counts can change as slices leave the active plan. A nonempty
    manifest on disk alone does not establish that the API has any data.
    """
    if rows <= 0:
        return None
    data = cached_data(source_id, checked_at=checked_at)
    if not data:
        return None
    count = data.get(_ROW_FIELDS[source_id])
    if type(count) is not int or count < 1:
        return None
    if source_id == "hsguru_streamers":
        last = data.get("last_run")
        if not isinstance(last, dict) or last.get("decks_complete") != 1:
            return None
    return data["fetched_at"]
