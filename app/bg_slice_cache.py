"""Check saved Battlegrounds slices before either serving or republishing them."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any

SliceMap = dict[str, dict[str, Any]]
_CACHE_LOCK = Lock()
_INVALID = (KeyError, TypeError, ValueError, OverflowError, RecursionError)


def load(read: Callable[[str], Any], source_id: str) -> Any:
    try:
        return read(source_id)
    except (ValueError, RecursionError):
        # A truncated file is no evidence that a previous observation exists.
        return None


def _time(stamp: Any) -> datetime:
    if not isinstance(stamp, str):
        raise TypeError("missing observation")
    parsed = datetime.fromisoformat(stamp)
    if parsed.tzinfo is None:
        raise ValueError("missing observation time zone")
    return parsed


def checked(
    dataset: Mapping[str, Any] | None,
    *,
    source: str,
    kind: str,
    keys: set[str],
    now: datetime,
    valid: Callable[[dict[str, Any]], bool],
) -> SliceMap:
    if not isinstance(dataset, Mapping):
        return {}
    try:
        data = dataset["data"]["structured"]
        if (
            dataset.get("source_id", source) != source
            or dataset.get("state") != "ok"
            or data["type"] != kind
            or data["fetched_at"] != dataset["fetched_at"]
        ):
            return {}
        observed = _time(dataset["fetched_at"])
        entries = data["slices"]
        if observed > now or not isinstance(entries, Mapping):
            return {}
    except _INVALID:
        return {}
    good = {}
    for key, item in entries.items():
        if key not in keys or not isinstance(item, dict):
            continue
        try:
            if (
                key != f"{item['mmr']}:{item['period']}"
                or _time(item["checked_at"]) > observed
                or type(item["count"]) is not int
                or not isinstance(item["rows"], list)
                or item["count"] != len(item["rows"])
                or not all(isinstance(row, dict) for row in item["rows"])
                or not valid(item)
            ):
                continue
        except _INVALID:
            continue
        good[key] = item
    return good


def newest(slices: SliceMap) -> str | None:
    return max(
        (item["checked_at"] for item in slices.values()), key=_time, default=None
    )


def _identity(path: Path) -> tuple[Any, ...]:
    stat = path.stat()
    return (
        path,
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )


def published(
    cache: dict[str, Any], path: Path, read: Callable[[], SliceMap]
) -> SliceMap:
    """Keep only the file version actually read, even during atomic replacement."""
    with _CACHE_LOCK:
        for _ in range(2):
            try:
                before = _identity(path)
                if cache["identity"] == before:
                    return cache["slices"]
                slices = read()
                if before == _identity(path):
                    cache.update(identity=before, slices=slices)
                    return slices
            except OSError:
                break
        return {}


SOURCE_IDS = frozenset(
    {
        "hsreplay_battlegrounds_hero_stats",
        "hsreplay_battlegrounds_timewarped",
        "hsreplay_battlegrounds_hero_details",
        "hsreplay_battlegrounds_heroes",
    }
)


def valid_document(source_id: str, publication: dict[str, Any]) -> bool:
    """A raw document is indivisible. A single-slice reader can still use good siblings."""
    from . import hsreplay_bg_hero_stats as heroes
    from . import hsreplay_bg_timewarped as warp

    if source_id not in SOURCE_IDS:
        return False
    from . import hsreplay_bg_hero_details as details

    if source_id == details.SOURCE_ID:
        return details._validated_snapshot(publication) is not None
    if source_id == details.HEROES_SOURCE_ID:
        return details.validated_daily_list(publication) is not None
    mod = heroes if source_id == heroes.SOURCE_ID else warp
    valid = mod._stored_slices(publication)
    return (
        bool(valid)
        and len(valid) == len(publication["data"]["structured"]["slices"])
        and newest(valid) == publication["fetched_at"]
    )
