"""Match a Phoenix HSGuru analysis to its publication before reusing its rows."""

from __future__ import annotations

import threading
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from . import config, storage
from .hsguru_archetype_contract import SOURCE_ID, validate_hsguru_archetype_analysis


def _observation(value: object, now: datetime) -> datetime | None:
    if isinstance(value, str) and 0 < len(value) <= 48:
        observed = datetime.fromisoformat(value)
        if observed.tzinfo is not None and observed <= now:
            return observed.astimezone(UTC)
    return None


def _valid_times(row: dict, now: datetime) -> bool:
    # The envelope is stamped at the start of collection. Components can finish later.
    dates = []
    updates = []
    for name in ("matchups", "card_stats"):
        checked = _observation(row[name + "_checked_at"], now)
        if checked is None:
            return False
        dates.append(checked)
        stamp = row.get(name + "_updated_at")
        if (
            stamp is None
            and name == "card_stats"
            and row["card_stats_state"]
            in (
                "source_no_data",
                "upstream_card_tallies_missing",
            )
        ):
            continue
        observed = _observation(stamp, now)
        if observed is None or observed > checked:
            return False
        updates.append(observed)
    return _observation(row["checked_at"], now) == min(dates) and _observation(
        row["updated_at"], now
    ) == min(updates)


def _string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _count(value: object, minimum: int) -> bool:
    return type(value) is int and minimum <= value < 2**63


def _percentage(value: object, *, impact: bool = False) -> bool:
    return type(value) in (float, int) and (-100 if impact else 0) <= value <= 100


def _valid_matchup(item: object) -> bool:
    return (
        isinstance(item, dict)
        and _string(item.get("class_key"))
        and _string(item.get("class_label"))
        and _count(item.get("games"), 1)
        and _percentage(item.get("winrate"))
        and (item.get("share_pct") is None or _percentage(item["share_pct"]))
    )


def _valid_cards(rows: object) -> bool:
    if not isinstance(rows, list):
        return False
    ids, numbers = set(), set()
    for item in rows:
        if not isinstance(item, dict) or not _string(item.get("card_name")):
            return False
        key = item.get("card_id")
        number = item.get("dbf_id")
        if key is None and number is None:
            return False
        if key is not None:
            if not _string(key) or key in ids:
                return False
            ids.add(key)
        if number is not None:
            if not _count(number, 1) or number in numbers:
                return False
            numbers.add(number)
        if not all(
            _count(item.get(kind + "_count"), 25)
            and _percentage(item.get(kind + "_impact"), impact=True)
            for kind in ("drawn", "mulligan")
        ):
            return False
        if item.get("kept_count") is not None and not _count(item["kept_count"], 0):
            return False
        if item.get("kept_impact") is not None and not _percentage(
            item["kept_impact"], impact=True
        ):
            return False
    return True


def valid_snapshot(doc: object, *, now: datetime) -> bool:
    """Shared by the refresh, publication and read paths. Never re-date old observations."""
    try:
        if (
            not isinstance(doc, dict)
            or doc.get("source_id") != SOURCE_ID
            or doc.get("state") not in ("ok", "partial")
            or _observation(doc.get("fetched_at"), now) is None
        ):
            return False
        details = doc["data"]["structured"]
        if (
            not isinstance(details, dict)
            or not details.get("expected_targets")
            or details.get("provisional")
        ):
            return False
        if not validate_hsguru_archetype_analysis(details).ok:
            return False
        rows = details["archetypes"]
        if any(row["state"] != "ok" for row in rows) != (doc["state"] == "partial"):
            return False
        return all(
            _valid_times(row, now)
            and all(_valid_matchup(item) for item in row["class_matchups"])
            and _valid_cards(row["card_stats"])
            for row in rows
        )
    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
        return False


_lock = threading.Lock()
_Index = tuple[tuple, dict, dict[tuple[str, str], dict]]
_index: _Index | None = None


def _revision() -> tuple:
    path = config.data_dir() / "datasets" / f"{SOURCE_ID}.json"
    s = path.stat()
    return path, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _published_index() -> _Index | None:
    global _index
    if not config.source_operationally_enabled(SOURCE_ID):
        return None
    with _lock:
        try:
            for _ in range(2):
                rev = _revision()
                if _index is not None and rev == _index[0]:
                    return _index
                _index = None
                doc = storage.load_dataset(SOURCE_ID)
                if rev != _revision():
                    continue
                if doc is None or not valid_snapshot(doc, now=datetime.now(UTC)):
                    return None
                rows = {
                    (r["format"], r["archetype"].strip().casefold()): r
                    for r in doc["data"]["structured"]["archetypes"]
                }
                if rev == _revision():
                    _index = rev, doc, rows
                    return _index
        except (OSError, ValueError, RecursionError):
            _index = None
        return None


def analysis_publication() -> tuple[tuple, dict] | None:
    """Internal read-only view of the same version used by the single-row API."""
    index = _published_index()
    return index[:2] if index is not None else None


def lookup(
    format_name: str, archetype: str
) -> tuple[str, dict[str, Any] | None] | None:
    """Distinguish a missing pair in a valid snapshot from an unavailable publication."""
    data = _published_index()
    if data is None:
        return None
    _, doc, rows = data
    return doc["fetched_at"], deepcopy(
        rows.get((format_name, archetype.strip().casefold()))
    )
