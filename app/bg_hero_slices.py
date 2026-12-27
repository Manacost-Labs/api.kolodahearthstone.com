"""On-demand Battlegrounds hero slices with a last-known-good copy.

Narrow MMR slices of ``/api/bg/heroes`` share the current-patch solo
observations when available. Other slices are read on demand. This
module keeps the last good answer of every such slice on disk, so that:

* a fresh copy answers without an upstream request;
* a failed upstream read serves the previous copy marked stale;
* without a copy the caller gets :class:`HeroSliceUnavailable` (HTTP 503),
  never an unhandled exception;
* a failure is never stored as data, and is not retried on every request.

The copies are not registered sources: they have no schedule, so they are not
part of the source inventory or of the health diagnostics.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import threading
import time
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import phoenix_transport as phoenix
from .storage import _assert_not_test_prod_write, root_dir

logger = logging.getLogger(__name__)

ON_DEMAND_MMRS: frozenset[str] = frozenset(
    {"TOP_20_PERCENT", "TOP_5_PERCENT", "TOP_1_PERCENT"}
)
MODES: frozenset[str] = frozenset({"solo", "duos"})
# A copy younger than this answers without asking HSReplay: the upstream list
# is a daily aggregate, and every read may spend a paid provider request.
FRESH_SECONDS = 3 * 60 * 60
# After a failed read the same slice is not requested again for this long.
FAILURE_COOLDOWN_SECONDS = 10 * 60
# Same floors as the publication checks of the scheduled hero lists.
MIN_HEROES = {"solo": 30, "duos": 20}

_locks: dict[tuple[str, str], asyncio.Lock] = {}
_retry_not_before: dict[tuple[str, str], float] = {}


class HeroSliceUnavailable(Exception):
    """The slice could not be read and no stored copy exists."""

    def __init__(self, retry_after: int) -> None:
        super().__init__("Battlegrounds hero slice is temporarily unavailable")
        self.retry_after = max(1, int(retry_after))


def slice_path(mode: str, mmr: str) -> Path:
    if mode not in MODES or mmr not in ON_DEMAND_MMRS:
        raise ValueError("Unknown Battlegrounds hero slice")
    return root_dir() / "on_demand" / f"bg_heroes.{mode}.{mmr}.json"


def _digest(copy: dict[str, Any]) -> str:
    fields = {"fetched_at": copy["fetched_at"], "payload": copy["payload"]}
    raw = json.dumps(fields, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _read_copy(path: Path, mode: str, mmr: str) -> dict[str, Any] | None:
    try:
        stored = json.loads(path.read_bytes())
        if not isinstance(stored, dict):
            return None
        age = _age_seconds(stored.get("fetched_at"))
        if age is None or age < 0:
            return None
        validate_hero_index(stored.get("payload"), mode=mode, mmr=mmr)
        # Legacy copies have no checksum, but must pass the same contract.
        if "content_hash" in stored and stored["content_hash"] != _digest(stored):
            return None
        return stored
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return None


def _write_copy(path: Path, copy: dict[str, Any]) -> None:
    _assert_not_test_prod_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        temp_data = (
            {**copy, "content_hash": _digest(copy)} if phoenix.enabled() else copy
        )
        tmp.write_text(
            json.dumps(temp_data, ensure_ascii=False, allow_nan=False), encoding="utf-8"
        )
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _age_seconds(fetched_at: Any) -> float | None:
    if not isinstance(fetched_at, str):
        return None
    try:
        parsed = datetime.fromisoformat(fetched_at)
        if parsed.tzinfo is None:
            return None
        return (datetime.now(UTC) - parsed).total_seconds()
    except (ValueError, OverflowError):
        return None


def _bounded(value: Any, low: float, high: float) -> bool:
    return type(value) in (float, int) and low <= value <= high


def _check_statistics(row: dict[str, Any], places: int) -> None:
    if (
        not isinstance(row.get("hero"), str)
        or not row["hero"].strip()
        or not isinstance(row.get("anomaly_adjusted"), bool)
        or row.get("tier") not in (None, "S", "A", "B", "C", "D", "E", "F")
        or row.get("pick_rate") != f"{row['pick_rate_value']:.2f}%"
    ):
        raise ValueError("Invalid hero metadata")
    distribution = row.get("placement_distribution")
    if not isinstance(distribution, list) or len(distribution) not in (0, places):
        raise ValueError("Invalid placement distribution")
    if distribution:
        rates = []
        for value in distribution:
            if not isinstance(value, str) or not value.endswith("%"):
                raise ValueError("Invalid placement share")
            share = float(value[:-1])
            if not 0 <= share <= 100:
                raise ValueError("Invalid placement share")
            rates.append(share)
        if not 95 <= sum(rates) <= 105:
            raise ValueError("Invalid placement distribution total")


def validate_hero_index(payload: Any, *, mode: str, mmr: str) -> None:
    """A previous list may be used only with the exact requested filters."""
    from .hsreplay_bg_hero_details import BG_TIME_RANGE, _heroes_url

    heroes = payload.get("heroes") if isinstance(payload, dict) else None
    count = len(heroes) if isinstance(heroes, list) else 0
    minimum = MIN_HEROES[mode]
    if count < minimum:
        raise ValueError(f"hero index too small ({count} < {minimum})")
    expected = _heroes_url(duos=mode == "duos", mmr=mmr, time_range=BG_TIME_RANGE)
    source = payload.get("source")
    if (
        payload.get("mode") != mode
        or type(payload.get("count")) is not int
        or payload.get("count") != count
        or payload.get("filters")
        != {"mmr_percentile": mmr, "time_range": BG_TIME_RANGE}
        or not isinstance(source, dict)
        or source.get("api_url") != expected
        or source.get("backend") != "hsreplay_json_api"
        or "published_source_id" in source
    ):
        raise ValueError("Hero list does not match the requested slice")
    validate_hero_rows(heroes, mode=mode)
    # Also validate secondary metrics before a cold request can return them.
    json.dumps(payload, allow_nan=False)


def validate_hero_rows(heroes: list[dict], *, mode: str) -> None:
    """Same metric and uniqueness rules for the on-demand and scheduled lists."""
    seen = set()
    placements = 0
    strict = phoenix.enabled()
    high = 4 if mode == "duos" and strict else 8
    for row in heroes:
        if not isinstance(row, dict):
            raise TypeError("Invalid hero row")
        hero = row.get("dbfId")
        if type(hero) is not int or hero <= 0 or hero in seen:
            raise ValueError("Invalid or duplicate hero")
        seen.add(hero)
        if not _bounded(row.get("pick_rate_value"), 0, 100):
            raise ValueError("Invalid hero pick rate")
        for field in ("avg_placement", "adjusted_avg_placement"):
            if row.get(field) is not None and not _bounded(row[field], 1, high):
                raise ValueError("Invalid hero placement")
        if strict:
            _check_statistics(row, high)
        placements += row.get("avg_placement") is not None
    if not placements:
        raise ValueError("Empty placement statistics")


@lru_cache(maxsize=2)
def _local_cards(
    path: Path,
    revision: tuple[int, ...],
    ids: frozenset[int],
) -> dict[int, dict[str, Any]]:
    """Only keep labels needed for this slice. No catalog refresh on a cache hit."""
    from .cards_index import _read_cache_file

    saved = _read_cache_file(path) or {}
    return {
        item["dbfId"]: item
        for item in saved.get("cards", [])
        if isinstance(item, dict)
        and type(item.get("dbfId")) is int
        and item["dbfId"] in ids
    }


def _latest_copy(path: Path, mode: str, mmr: str) -> dict[str, Any] | None:
    previous = _read_copy(path, mode, mmr)
    if (
        mode != "solo"
        or mmr not in {"TOP_20_PERCENT", "TOP_5_PERCENT"}
        or not phoenix.enabled()
    ):
        return previous

    from . import cards_index, config
    from . import hsreplay_bg_hero_details as details
    from . import hsreplay_bg_hero_stats as stats

    if not config.source_operationally_enabled(stats.SOURCE_ID):
        return previous
    period = details.BG_TIME_RANGE
    key = stats.HeroStatsSlice(mmr, period).key
    entry = stats._published_slices().get(key)
    if not entry:
        return previous
    stamp = entry["checked_at"]
    age = _age_seconds(stamp)
    if age is None or age < 0:
        return previous
    if previous and datetime.fromisoformat(
        previous["fetched_at"]
    ) >= datetime.fromisoformat(stamp):
        return previous
    try:
        rows = [stats.hero_index_input(row) for row in entry["rows"]]
        ids = frozenset(
            card
            for row in rows
            for card in (row["hero_dbf_id"], *row["key_minions_top3"])
        )
        catalog = cards_index.CACHE_PATH_EN
        try:
            version = catalog.stat()
            cards = _local_cards(
                catalog,
                (
                    version.st_dev,
                    version.st_ino,
                    version.st_size,
                    version.st_mtime_ns,
                    version.st_ctime_ns,
                ),
                ids,
            )
        except (OSError, ValueError, RecursionError, OverflowError):
            cards = {}
        payload = details.hero_index_rows(
            rows, duos=False, mmr=mmr, time_range=period, cards=cards
        )
        validate_hero_index(payload, mode=mode, mmr=mmr)
        payload["source"]["published_source_id"] = stats.SOURCE_ID
        return {"fetched_at": stamp, "payload": payload}
    except (OSError, ValueError, TypeError, RecursionError, OverflowError, KeyError):
        return previous


def _remaining_hold() -> int:
    if not phoenix.enabled():
        return 0
    from .phoenix_account_pause import current

    return int((current() or {}).get("retry_after", 0))


def _response(copy: dict[str, Any], *, stale: bool) -> dict[str, Any]:
    payload = copy["payload"]
    return {
        "mode": payload.get("mode"),
        "fetched_at": copy["fetched_at"],
        "stale": stale,
        "filters": payload.get("filters"),
        "source": payload.get("source"),
        "heroes": list(payload.get("heroes") or []),
    }


async def load_hero_slice(*, mode: str, mmr: str) -> dict[str, Any]:
    """Return the hero list of one on-demand slice.

    ``stale`` is true when the answer is the stored copy served because
    HSReplay could not be read. Raises :class:`HeroSliceUnavailable` when the
    read failed and nothing is stored.
    """

    from .hsreplay_bg_hero_details import fetch_hero_index

    path = slice_path(mode, mmr)
    key = (mode, mmr)
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        copy = await asyncio.to_thread(_latest_copy, path, mode, mmr)
        if copy is not None:
            age = _age_seconds(copy["fetched_at"])
            if age is not None and 0 <= age < FRESH_SECONDS:
                return _response(copy, stale=False)
        cooldown = max(
            _retry_not_before.get(key, 0.0) - time.monotonic(),
            await asyncio.to_thread(_remaining_hold),
        )
        if cooldown <= 0:
            try:
                payload = await fetch_hero_index(duos=mode == "duos", mmr=mmr)
                validate_hero_index(payload, mode=mode, mmr=mmr)
            except Exception as exc:  # noqa: BLE001 - any upstream failure degrades
                # Upstream errors can carry request data: log the type only.
                logger.warning(
                    "BG hero slice %s/%s refresh failed (%s)",
                    mode,
                    mmr,
                    type(exc).__name__,
                )
                delay = exc.delay if isinstance(exc, phoenix.PhoenixError) else 0
                cooldown = max(delay, FAILURE_COOLDOWN_SECONDS)
                _retry_not_before[key] = time.monotonic() + cooldown
                cooldown = max(cooldown, await asyncio.to_thread(_remaining_hold))
            else:
                _retry_not_before.pop(key, None)
                fresh = {
                    "fetched_at": datetime.now(UTC).isoformat(),
                    "payload": payload,
                }
                try:
                    await asyncio.to_thread(_write_copy, path, fresh)
                except OSError as exc:
                    logger.warning(
                        "BG hero slice %s/%s copy was not stored (%s)",
                        mode,
                        mmr,
                        type(exc).__name__,
                    )
                return _response(fresh, stale=False)
        if copy is not None:
            return _response(copy, stale=True)
        raise HeroSliceUnavailable(retry_after=math.ceil(cooldown))


def _reset_for_tests() -> None:
    _locks.clear()
    _retry_not_before.clear()
