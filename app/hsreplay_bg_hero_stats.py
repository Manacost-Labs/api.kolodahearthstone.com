"""HSReplay Battlegrounds hero statistics, one snapshot per MMR/period slice.

HSReplay's ``/battlegrounds/heroes/`` page reads one Django REST endpoint per
slice (verified live on 2026-12-05 for ``ALL``, ``TOP_50_PERCENT`` and
``TOP_5_PERCENT``; ``TOP_20_PERCENT`` is already read by the on-demand
``/api/bg/heroes`` slices):

``/api/v1/battlegrounds/heroes/?BattlegroundsMMRPercentile&BattlegroundsTimeRange&format=json``

answers ``{"data": [row, ...]}`` for a premium session, one row per solo hero:
``hero_dbf_id``, ``pick_rate`` (percent), ``armor``, ``avg_final_placement``,
``adjusted_avg_final_placement``, ``final_placement_distribution`` (8
percentages), ``tier_v2`` (``s`` … ``f``), ``anomaly_adjusted``,
``best_composition`` (composition id) and ``key_minions_top3`` (minion dbf ids,
partly golden versions). A hero with too few games in a narrow slice has null
placement, distribution and tier and no composition or key minions.

Every configured slice is read once per run through the shared HSReplay JSON
client. A slice that fails or breaks a publication check keeps its last good
snapshot. Hero names, hero power and key minions are joined from
HearthstoneJSON at read time and composition names from the composition
catalog behind ``/v1/battlegrounds/heroes/compositions``, so the stored snapshot
stays small and upstream-shaped. A composition's tribes come from the catalog,
else from its name, else from the majority race of the hero's key minions;
``tribes_source`` says which.

The scheduled Top-50% list (:mod:`app.hsreplay_bg_heroes`), the on-demand
slices (:mod:`app.bg_hero_slices`) and the hero detail bundle
(:mod:`app.hsreplay_bg_hero_details`) are separate sources; this module only
reads their helpers.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, get_args
from urllib.parse import urlencode

from . import phoenix_transport
from . import bg_slice_cache
from .cards_index import cards_by_dbfid, cards_by_id
from .hsreplay_bg_heroes import _tier_label
from .hsreplay_bg_stats import COMPOSITION_RU_NAMES
from .resource_locks import ResourceLocked, ResourceLockSet
from .source_state import SourceState
from .storage import dataset_path, load_dataset, save_dataset, save_status

SOURCE_ID = "hsreplay_battlegrounds_hero_stats"
STRUCTURED_TYPE = "bg_hero_stats"
PAGE_URL = "https://hsreplay.net/battlegrounds/heroes/"
API_URL = "https://hsreplay.net/api/v1/battlegrounds/heroes/"
BACKEND = "hsreplay_json_api"
STATS_LEVEL = "premium"

# HSReplay's own code for "all players" on this endpoint is ``ALL``.
MMR_OPTIONS = ("ALL", "TOP_50_PERCENT", "TOP_20_PERCENT", "TOP_5_PERCENT")
TIME_RANGE_OPTIONS = ("LAST_7_DAYS", "CURRENT_BATTLEGROUNDS_PATCH")
DEFAULT_MMR = "TOP_50_PERCENT"
DEFAULT_TIME_RANGE = "LAST_7_DAYS"

TIERS = ("S", "A", "B", "C", "D", "F")
PLACES = 8
KEY_MINIONS = 3

# Publication checks. HSReplay rates ~118 solo heroes; a narrow slice early in
# a patch leaves some of them without placement statistics.
MIN_ROWS = 60
MIN_PLACED_ROWS = 30
MAX_BAD_ROW_SHARE = 0.05
MAX_DROP_RATIO = 0.4
DISTRIBUTION_SUM_RANGE = (95.0, 105.0)

# A slice is stale for readers after this (6 h timer, one missed run + slack).
STALE_HOURS = 18
# Eight slices must finish with time to commit inside the 20-minute unit.
SLICE_TIMEOUT_SECONDS = 120

SortField = Literal[
    "avg_placement", "pick_rate", "top1_rate", "top4_rate", "armor", "tier"
]
SORT_FIELDS: tuple[str, ...] = get_args(SortField)
DEFAULT_LIMIT = 300
MAX_LIMIT = 500

# Composition tribes as HearthstoneJSON race keys.
TRIBES = frozenset(
    {
        "ABERRATION",
        "BEAST",
        "DEMON",
        "DRAGON",
        "ELEMENTAL",
        "MECHANICAL",
        "MURLOC",
        "NAGA",
        "PIRATE",
        "QUILBOAR",
        "UNDEAD",
    }
)
_TRIBE_ALIASES = {"MECH": "MECHANICAL", "MECHS": "MECHANICAL"}
# English and Russian composition names (casefolded) → tribe, for catalog
# entries without tribes (the catalog leaves "Aberrations" empty).
_TRIBE_BY_NAME = {
    name: tribe
    for tribe, names in {
        "ABERRATION": ("aberration", "aberrations", "аберрация", "аберрации"),
        "BEAST": ("beast", "beasts", "зверь", "звери"),
        "DEMON": ("demon", "demons", "демон", "демоны"),
        "DRAGON": ("dragon", "dragons", "дракон", "драконы"),
        "ELEMENTAL": ("elemental", "elementals", "элементаль", "элементали"),
        "MECHANICAL": ("mech", "mechs", "mechanical", "механизм", "механизмы"),
        "MURLOC": ("murloc", "murlocs", "мурлок", "мурлоки"),
        "NAGA": ("naga", "nagas", "нага", "наги"),
        "PIRATE": ("pirate", "pirates", "пират", "пираты"),
        "QUILBOAR": ("quilboar", "quilboars", "свинобраз", "свинобразы"),
        "UNDEAD": ("undead", "нежить"),
    }.items()
    for name in names
}
TRIBE_SOURCES = ("catalog", "name", "key_minions")
_COMPOSITION_EN_BY_RU = {ru: en for en, ru in COMPOSITION_RU_NAMES.items()}
_PLACEHOLDER_COMPOSITION = re.compile(r"^Composition \d+$")
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")

Fetcher = Callable[[str, str], Awaitable[Any]]


@dataclass(frozen=True)
class HeroStatsSlice:
    mmr: str
    period: str

    @property
    def key(self) -> str:
        return f"{self.mmr}:{self.period}"


DEFAULT_SLICES: tuple[HeroStatsSlice, ...] = tuple(
    HeroStatsSlice(mmr, period) for mmr in MMR_OPTIONS for period in TIME_RANGE_OPTIONS
)


class PayloadRejected(ValueError):
    """The body is JSON but not a hero statistics answer (contract drift or an error page)."""


class InvalidQuery(ValueError):
    """A reader asked for an unsupported mmr, period or sort (HTTP 422)."""


def normalize_mmr(value: str | None) -> str:
    normalized = str(value or DEFAULT_MMR).strip().upper()
    if normalized not in MMR_OPTIONS:
        raise ValueError(
            f"Unsupported mmr: {normalized}; expected one of {', '.join(MMR_OPTIONS)}"
        )
    return normalized


def normalize_period(value: str | None) -> str:
    normalized = str(value or DEFAULT_TIME_RANGE).strip().upper()
    if normalized not in TIME_RANGE_OPTIONS:
        raise ValueError(
            f"Unsupported period: {normalized}; expected one of {', '.join(TIME_RANGE_OPTIONS)}"
        )
    return normalized


def slices_from_cli(values: list[str] | None) -> tuple[HeroStatsSlice, ...]:
    if not values:
        return DEFAULT_SLICES
    out: list[HeroStatsSlice] = []
    for value in values:
        mmr, _, period = value.partition(":")
        slice_ = HeroStatsSlice(normalize_mmr(mmr), normalize_period(period or None))
        if slice_ not in out:
            out.append(slice_)
    return tuple(out)


def query_url(slice_: HeroStatsSlice) -> str:
    params = urlencode(
        {
            "BattlegroundsMMRPercentile": slice_.mmr,
            "BattlegroundsTimeRange": slice_.period,
            "format": "json",
        }
    )
    return f"{API_URL}?{params}"


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _age_hours(value: Any, now: datetime) -> float | None:
    parsed = _parse_time(value)
    return None if parsed is None else (now - parsed).total_seconds() / 3600


# --- parsing --------------------------------------------------------------------


def _number(value: Any, *, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("not a number")
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError("out of range")
    return number


def _optional_number(value: Any, *, low: float, high: float) -> float | None:
    return None if value is None else _number(value, low=low, high=high)


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("not a count")
    return value


def _optional_count(value: Any) -> int | None:
    return None if value is None else _count(value)


def _distribution(value: Any) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != PLACES:
        raise ValueError("distribution is not 8 values")
    shares = [_number(item, low=0.0, high=100.0) for item in value]
    low, high = DISTRIBUTION_SUM_RANGE
    if not low <= sum(shares) <= high:
        raise ValueError("distribution does not sum to 100")
    return shares


def _tier(value: Any) -> str | None:
    """Upper-case S…F; a numeric ``tier_v2`` is mapped, anything else is dropped."""

    if value is None or isinstance(value, bool):
        return None
    label = _tier_label(value)
    return label if label in TIERS else None


def _key_minions(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    out: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
            continue
        if item not in out:
            out.append(item)
    return out[:KEY_MINIONS]


def parse_row(item: Any) -> dict[str, Any]:
    """One upstream row in our field names; ``ValueError``/``TypeError`` when unusable."""

    if not isinstance(item, Mapping):
        raise TypeError("row is not an object")
    dbf_id = _count(item.get("hero_dbf_id"))
    if dbf_id <= 0:
        raise ValueError("dbf id is not positive")
    composition = _optional_count(item.get("best_composition"))
    return {
        "dbf_id": dbf_id,
        "pick_rate": _number(item.get("pick_rate"), low=0.0, high=100.0),
        "armor": _optional_count(item.get("armor")),
        "avg_placement": _optional_number(
            item.get("avg_final_placement"), low=1.0, high=8.0
        ),
        "adjusted_avg_placement": _optional_number(
            item.get("adjusted_avg_final_placement"), low=1.0, high=8.0
        ),
        "anomaly_adjusted": item.get("anomaly_adjusted") is True,
        "placement_distribution": _distribution(
            item.get("final_placement_distribution")
        ),
        "tier": _tier(item.get("tier_v2")),
        "best_composition_id": composition or None,
        "key_minion_dbf_ids": _key_minions(item.get("key_minions_top3")),
    }


def parse_payload(payload: Any) -> tuple[list[dict[str, Any]], int]:
    """Usable rows and the number of rejected ones."""

    data = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(data, list):
        raise PayloadRejected("answer has no data list")
    rows: list[dict[str, Any]] = []
    bad = 0
    for item in data:
        try:
            rows.append(parse_row(item))
        except (TypeError, ValueError):
            bad += 1
    return rows, bad


def check_slice(
    rows: list[dict[str, Any]],
    *,
    bad: int,
    previous_count: int | None = None,
) -> list[str]:
    """Reasons that keep a candidate from publication (empty when it is good)."""

    reasons: list[str] = []
    total = len(rows) + bad
    if len(rows) < MIN_ROWS:
        reasons.append(f"{len(rows)} usable rows < {MIN_ROWS}")
    if total and bad / total > MAX_BAD_ROW_SHARE:
        reasons.append(f"{bad} of {total} rows rejected")
    dbf_ids = [row["dbf_id"] for row in rows]
    if len(set(dbf_ids)) != len(dbf_ids):
        reasons.append("duplicate heroes")
    placed = sum(1 for row in rows if row["avg_placement"] is not None)
    if rows and placed < MIN_PLACED_ROWS:
        reasons.append(
            f"only {placed} of {len(rows)} heroes carry placement statistics"
        )
    if previous_count and len(rows) < previous_count * (1 - MAX_DROP_RATIO):
        reasons.append(f"{len(rows)} rows after {previous_count} in the last snapshot")
    return reasons


def content_hash(rows: list[dict[str, Any]]) -> str:
    body = json.dumps(sorted(rows, key=lambda row: row["dbf_id"]), sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:16]


# --- refresh --------------------------------------------------------------------


async def _default_fetch(url: str, cache_key: str) -> Any:
    from .hsreplay_client import fetch_hsreplay_json

    return await fetch_hsreplay_json(url, source_id=SOURCE_ID, cache_key=cache_key)


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def _failure_state(exc: BaseException) -> str:
    from .hsreplay_client import HsReplayQueryProcessingError
    from .proxy_errors import ProxyPaymentRequiredError

    stop = phoenix_transport.batch_stop(exc)
    if stop is not None:
        return stop.failure
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, HsReplayQueryProcessingError):
        return "upstream_processing"
    if isinstance(exc, ProxyPaymentRequiredError):
        return f"proxy_{exc.status_code}"
    if isinstance(exc, (PayloadRejected, TypeError, ValueError, KeyError)):
        return "schema_rejected"
    return str(SourceState.FETCH_ERROR)


async def _read_slice(
    fetch: Fetcher,
    slice_: HeroStatsSlice,
    previous: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]] | None, int, dict[str, Any]]:
    """(publishable rows or None, rejected row count, outcome row for the status)."""

    outcome: dict[str, Any] = {"mmr": slice_.mmr, "period": slice_.period}
    previous_count = int(previous.get("count") or 0) if previous else None
    serving = {"serving_checked_at": (previous or {}).get("checked_at")}
    try:
        async with asyncio.timeout(SLICE_TIMEOUT_SECONDS):
            payload = await fetch(query_url(slice_), f"bg:hero-stats:{slice_.key}")
        rows, bad = parse_payload(payload)
    except Exception as exc:  # noqa: BLE001 - report this slice separately
        stop = phoenix_transport.batch_stop(exc)
        if stop is not None:
            outcome["stop_reason"] = stop.reason
            outcome.update(phoenix_transport.observed_stop_http(exc))
        return (
            None,
            0,
            {
                **outcome,
                "state": _failure_state(exc),
                "error": _error_text(exc),
                **serving,
            },
        )
    reasons = check_slice(rows, bad=bad, previous_count=previous_count)
    if reasons:
        return (
            None,
            bad,
            {
                **outcome,
                "state": "quality_rejected",
                "error": "; ".join(reasons)[:500],
                **serving,
            },
        )
    return rows, bad, outcome


def identical_mmr_slices(
    candidates: Mapping[str, tuple[HeroStatsSlice, str]],
    stored: Mapping[str, Mapping[str, Any]],
) -> dict[str, str]:
    """Candidate key → the other MMR of the same period with the same content.

    Different MMR percentiles never share every number. Identical answers mean
    HSReplay served one default list to every slice (a lapsed premium session
    answered with data instead of 403), so none of them may be published. A
    candidate is compared with this run's other candidates and with the stored
    snapshots of MMRs not read again in this run.
    """

    effective: dict[str, dict[str, str]] = {}
    for snapshot in stored.values():
        digest = snapshot.get("content_hash")
        if digest and snapshot.get("mmr") and snapshot.get("period"):
            effective.setdefault(str(snapshot["period"]), {})[str(snapshot["mmr"])] = (
                str(digest)
            )
    for slice_, digest in candidates.values():
        effective.setdefault(slice_.period, {})[slice_.mmr] = digest
    duplicates: dict[str, str] = {}
    for key, (slice_, digest) in candidates.items():
        other = next(
            (
                mmr
                for mmr, other_digest in sorted(effective[slice_.period].items())
                if mmr != slice_.mmr and other_digest == digest
            ),
            None,
        )
        if other:
            duplicates[key] = other
    return duplicates


def _valid_saved(snapshot: dict[str, Any]) -> bool:
    rows = snapshot["rows"]
    bad = _count(snapshot["rejected_rows"])
    if (
        snapshot["stats_level"] != STATS_LEVEL
        or content_hash(rows) != snapshot["content_hash"]
        or check_slice(rows, bad=bad)
    ):
        return False
    for row in rows:
        if not isinstance(row["anomaly_adjusted"], bool):
            return False
        # Apply the same range and type checks as the original response.
        if (
            parse_row(
                {
                    **row,
                    "hero_dbf_id": row["dbf_id"],
                    "avg_final_placement": row["avg_placement"],
                    "adjusted_avg_final_placement": row["adjusted_avg_placement"],
                    "final_placement_distribution": row["placement_distribution"],
                    "tier_v2": row["tier"],
                    "best_composition": row["best_composition_id"],
                    "key_minions_top3": row["key_minion_dbf_ids"],
                }
            )
            != row
        ):
            return False
    return True


def _stored_slices(
    dataset: Mapping[str, Any] | None,
    *,
    now: datetime | None = None,
) -> bg_slice_cache.SliceMap:
    return bg_slice_cache.checked(
        dataset,
        source=SOURCE_ID,
        kind=STRUCTURED_TYPE,
        now=now or _now(),
        keys={spec.key for spec in DEFAULT_SLICES},
        valid=_valid_saved,
    )


async def _refresh_unlocked(
    *, slices: tuple[HeroStatsSlice, ...], fetch: Fetcher, now: datetime | None
) -> dict[str, Any]:
    snapshots = _stored_slices(bg_slice_cache.load(load_dataset, SOURCE_ID), now=now)
    checked_at = (now or _now()).isoformat()
    results: list[dict[str, Any]] = []
    candidates: dict[
        str, tuple[HeroStatsSlice, list[dict[str, Any]], int, dict[str, Any]]
    ] = {}
    stop_reason: str | None = None
    for slice_ in slices:
        previous = snapshots.get(slice_.key)
        if stop_reason:
            results.append(
                {
                    "mmr": slice_.mmr,
                    "period": slice_.period,
                    "state": "skipped",
                    "stop_reason": stop_reason,
                    "serving_checked_at": (previous or {}).get("checked_at"),
                }
            )
            continue
        rows, bad, outcome = await _read_slice(fetch, slice_, previous)
        stop_reason = outcome.get("stop_reason")
        results.append(outcome)
        if rows is not None:
            candidates[slice_.key] = (slice_, rows, bad, outcome)

    hashes = {key: content_hash(item[1]) for key, item in candidates.items()}
    duplicates = identical_mmr_slices(
        {key: (item[0], hashes[key]) for key, item in candidates.items()}, snapshots
    )
    published: list[str] = []
    for key, (slice_, rows, bad, outcome) in candidates.items():
        previous = snapshots.get(key)
        if key in duplicates:
            outcome.update(
                state="quality_rejected",
                error=(
                    f"identical to the {duplicates[key]} slice of {slice_.period}; "
                    "the premium session may have lapsed"
                ),
                serving_checked_at=(previous or {}).get("checked_at"),
            )
            continue
        snapshots[key] = {
            "mmr": slice_.mmr,
            "period": slice_.period,
            "stats_level": STATS_LEVEL,
            "checked_at": checked_at,
            "count": len(rows),
            "rejected_rows": bad,
            "content_hash": hashes[key],
            "rows": sorted(rows, key=lambda row: row["dbf_id"]),
        }
        outcome.update(
            state="stored",
            rows=len(rows),
            rejected_rows=bad,
            changed=not previous or previous.get("content_hash") != hashes[key],
        )
        published.append(key)

    finished_at = (now or _now()).isoformat()
    newest = bg_slice_cache.newest(snapshots)
    if published:
        save_dataset(
            SOURCE_ID,
            {
                "state": SourceState.OK,
                "fetched_at": newest,
                "http_status": 200,
                "final_url": PAGE_URL,
                "backend": BACKEND,
                "data": {
                    "structured": {
                        "type": STRUCTURED_TYPE,
                        "fetched_at": newest,
                        "default_slice": f"{DEFAULT_MMR}:{DEFAULT_TIME_RANGE}",
                        "slices": dict(sorted(snapshots.items())),
                    }
                },
            },
        )
    failed = [row for row in results if row["state"] != "stored"]
    if not failed:
        state = SourceState.OK
    elif published:
        state = SourceState.PARTIAL
    else:
        state = SourceState.FETCH_ERROR
    serving_cached = bool(failed) and all(
        snapshots.get(f"{row['mmr']}:{row['period']}") for row in failed
    )
    detail = ", ".join(
        f"{row['mmr']}/{row['period']}={row['state']}" for row in results
    )
    status: dict[str, Any] = {
        "source_id": SOURCE_ID,
        "site": "hsreplay",
        "category": "battlegrounds",
        "url": PAGE_URL,
        "state": str(SourceState.OK if not failed or serving_cached else state),
        "fetched_at": newest,
        "http_status": 200 if published or snapshots else None,
        "backend": BACKEND,
        "rows_total": sum(int(item.get("count") or 0) for item in snapshots.values()),
        "detail": f"BG hero statistics slices: {detail}"[:1500],
        "slices": results,
        "serving_cached_dataset": serving_cached,
        "last_refresh_state": str(state),
        "last_refresh_at": finished_at,
    }
    if failed:
        status["last_refresh_failure_class"] = failed[0]["state"]
        status["last_refresh_error"] = "; ".join(
            f"{row['mmr']}/{row['period']}: {row.get('error') or row['state']}"
            for row in failed
        )[:700]
    stopped = phoenix_transport.slice_stop_fields(stop_reason, results)
    status.update(stopped)
    save_status(SOURCE_ID, status)
    return {
        "ok": not failed,
        "state": str(state),
        "published": bool(published),
        "serving_cached_dataset": serving_cached,
        "source_id": SOURCE_ID,
        "fetched_at": newest,
        "slices": results,
        "published_slices": published,
        "last_refresh_at": finished_at,
        **stopped,
        "heroes": max(
            (int(item.get("count") or 0) for item in snapshots.values()), default=0
        ),
    }


async def refresh_bg_hero_stats(
    *,
    slices: tuple[HeroStatsSlice, ...] = DEFAULT_SLICES,
    fetch: Fetcher | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Refresh each slice until the upstream refuses the entire batch."""

    locks = ResourceLockSet(
        [SOURCE_ID], metadata={"operation": "refresh_bg_hero_stats"}
    )
    try:
        locks.acquire()
    except ResourceLocked as exc:
        return {
            "ok": True,
            "published": False,
            "source_id": SOURCE_ID,
            **exc.as_outcome(),
        }
    try:
        if fetch is None:
            from .hsreplay_client import reset_hsreplay_refresh_state

            reset_hsreplay_refresh_state()
        return await _refresh_unlocked(
            slices=slices, fetch=fetch or _default_fetch, now=now
        )
    finally:
        locks.release()


# --- read service -------------------------------------------------------------


class SliceNotCollected(LookupError):
    """A supported slice has no published snapshot yet."""


_DATASET_CACHE: dict[str, Any] = {"identity": None, "slices": {}}


def _published_slices() -> dict[str, dict[str, Any]]:
    """Stored slices, parsed again only when the dataset file is replaced."""

    return bg_slice_cache.published(
        _DATASET_CACHE,
        dataset_path(SOURCE_ID),
        lambda: _stored_slices(bg_slice_cache.load(load_dataset, SOURCE_ID)),
    )


def slice_is_stale(snapshot: Mapping[str, Any], now: datetime | None = None) -> bool:
    age = _age_hours(snapshot.get("checked_at"), now or _now())
    return age is None or not 0 <= age <= STALE_HOURS


def _races(card: Mapping[str, Any]) -> list[str]:
    races = card.get("races")
    if isinstance(races, list):
        return [str(race) for race in races if race]
    return [str(card["race"])] if card.get("race") else []


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass(frozen=True)
class _Cards:
    en: Mapping[int, Mapping[str, Any]]
    ru: Mapping[str, Mapping[str, Any]]

    def localized(self, card: Mapping[str, Any]) -> Mapping[str, Any]:
        card_id = card.get("id")
        return (self.ru.get(str(card_id)) if card_id else None) or {}

    def hero(self, dbf_id: int) -> dict[str, Any]:
        card = self.en.get(int(dbf_id)) or {}
        name_en = card.get("name")
        return {
            "hero_id": card.get("id"),
            "name_en": name_en,
            "name_ru": self.localized(card).get("name") or name_en,
            "hero_power": self.hero_power(card),
        }

    def hero_power(self, hero: Mapping[str, Any]) -> dict[str, Any] | None:
        power_dbf = _int_or_none(hero.get("heroPowerDbfId"))
        power = self.en.get(power_dbf) if power_dbf and power_dbf > 0 else None
        if not power:
            return None
        localized = self.localized(power)
        return {
            "id": power.get("id"),
            "dbf_id": power_dbf,
            "name_ru": localized.get("name") or power.get("name"),
            "text_ru": localized.get("text"),
            "cost": _int_or_none(power.get("cost")),
        }

    def minion(self, dbf_id: int) -> dict[str, Any] | None:
        card = self.en.get(int(dbf_id))
        if not card:
            return None
        name_en = card.get("name")
        return {
            "id": card.get("id"),
            "dbf_id": int(dbf_id),
            "name_en": name_en,
            "name_ru": self.localized(card).get("name") or name_en,
            "tech_level": _int_or_none(card.get("techLevel")),
            "races": _races(card),
        }


def _card_lookup() -> tuple[_Cards, bool]:
    """HearthstoneJSON enUS (by dbf id) and ruRU (by card id), and whether both loaded."""

    complete = True
    try:
        en = cards_by_dbfid()
    except Exception:  # noqa: BLE001 - statistics stay readable without names
        en, complete = {}, False
    try:
        ru = cards_by_id("ruRU")
    except Exception:  # noqa: BLE001 - localized names fall back to English
        ru, complete = {}, False
    return _Cards(en=en, ru=ru), complete


def normalize_tribes(values: Any) -> list[str]:
    """HearthstoneJSON race keys (``MECH`` → ``MECHANICAL``), unknown values dropped."""

    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    for value in values:
        key = str(value or "").strip().upper()
        key = _TRIBE_ALIASES.get(key, key)
        if key in TRIBES and key not in out:
            out.append(key)
    return out


def composition_names(name: Any) -> tuple[str | None, str | None]:
    """(English, Russian) name of a catalog entry; the catalog stores either."""

    text = str(name or "").strip()
    if not text or _PLACEHOLDER_COMPOSITION.match(text):
        return None, None
    if text in _COMPOSITION_EN_BY_RU:
        return _COMPOSITION_EN_BY_RU[text], text
    if text in COMPOSITION_RU_NAMES:
        return text, COMPOSITION_RU_NAMES[text]
    if _CYRILLIC.search(text):
        return None, text
    return text, None


def tribe_for_name(*names: Any) -> str | None:
    """Tribe of an English or Russian composition name (``Аберрации`` → ``ABERRATION``)."""

    for name in names:
        tribe = _TRIBE_BY_NAME.get(str(name or "").strip().casefold())
        if tribe:
            return tribe
    return None


def majority_race(minions: Any) -> str | None:
    """The most frequent race of key minions (``ALL`` ignored); ``None`` on a tie."""

    counts: Counter[str] = Counter()
    for minion in minions or []:
        if isinstance(minion, Mapping):
            counts.update(normalize_tribes(minion.get("races")))
    ranked = counts.most_common(2)
    if not ranked or (len(ranked) == 2 and ranked[0][1] == ranked[1][1]):
        return None
    return ranked[0][0]


def resolve_tribes(
    entry: Mapping[str, Any], key_minions: Any
) -> tuple[list[str], str | None]:
    """(tribes, tribes_source): catalog tribes, else the name, else key minions."""

    tribes = normalize_tribes(entry.get("tribes"))
    if tribes:
        return tribes, "catalog"
    tribe = tribe_for_name(
        entry.get("name"), entry.get("name_en"), entry.get("name_ru")
    )
    if tribe:
        return [tribe], "name"
    tribe = majority_race(key_minions)
    if tribe:
        return [tribe], "key_minions"
    return [], None


def _composition_catalog() -> tuple[dict[int, dict[str, Any]], bool]:
    """Composition id → names and tribes from the hero composition catalog."""

    from .hsreplay_bg_hero_details import list_bg_hero_compositions

    try:
        payload = list_bg_hero_compositions()
    except Exception:  # noqa: BLE001 - names are decorative, statistics stay
        return {}, False
    catalog: dict[int, dict[str, Any]] = {}
    for hero in payload.get("heroes") or []:
        if not isinstance(hero, Mapping):
            continue
        for comp in hero.get("compositions") or []:
            if not isinstance(comp, Mapping):
                continue
            comp_id = _int_or_none(comp.get("composition_id"))
            if comp_id is None:
                continue
            entry = catalog.setdefault(
                comp_id, {"name": None, "name_en": None, "name_ru": None, "tribes": []}
            )
            # The first real name and the first non-empty tribes win; a
            # placeholder name ("Composition 77") keeps its tribes, not its name.
            name_en, name_ru = composition_names(comp.get("name"))
            if entry["name"] is None and (name_en or name_ru):
                entry.update(name=comp.get("name"), name_en=name_en, name_ru=name_ru)
            if not entry["tribes"]:
                entry["tribes"] = normalize_tribes(comp.get("tribes"))
    return catalog, True


def _distribution_rates(
    distribution: list[float] | None,
) -> tuple[float | None, float | None]:
    if not distribution:
        return None, None
    return round(distribution[0], 2), round(sum(distribution[:4]), 2)


def public_row(
    row: Mapping[str, Any],
    cards: _Cards,
    compositions: Mapping[int, Mapping[str, Any]],
) -> dict[str, Any]:
    hero = cards.hero(row["dbf_id"])
    distribution = row.get("placement_distribution")
    top1, top4 = _distribution_rates(distribution)
    key_minions = [
        minion
        for dbf_id in row.get("key_minion_dbf_ids") or []
        if (minion := cards.minion(dbf_id)) is not None
    ]
    composition_id = row.get("best_composition_id")
    best = None
    if composition_id:
        entry = compositions.get(int(composition_id)) or {}
        tribes, tribes_source = resolve_tribes(entry, key_minions)
        best = {
            "id": int(composition_id),
            "name_en": entry.get("name_en"),
            "name_ru": entry.get("name_ru"),
            "tribes": tribes,
            "tribes_source": tribes_source,
        }
    return {
        "hero_id": hero["hero_id"],
        "dbf_id": row["dbf_id"],
        "name_en": hero["name_en"],
        "name_ru": hero["name_ru"],
        "tier": row.get("tier"),
        "avg_placement": row.get("avg_placement"),
        "adjusted_avg_placement": row.get("adjusted_avg_placement"),
        "anomaly_adjusted": bool(row.get("anomaly_adjusted")),
        "top1_rate": top1,
        "top4_rate": top4,
        "pick_rate": row["pick_rate"],
        "armor": row.get("armor"),
        "placement_distribution": list(distribution)
        if distribution is not None
        else None,
        "hero_power": hero["hero_power"],
        "key_minions": key_minions,
        "best_composition": best,
    }


def _missing_last(value: Any, *, descending: bool) -> tuple[int, float]:
    if value is None:
        return (1, 0.0)
    return (0, -float(value) if descending else float(value))


def _sort_key(sort: str) -> Callable[[Mapping[str, Any]], tuple[Any, ...]]:
    def placement(row: Mapping[str, Any]) -> tuple[int, float]:
        return _missing_last(row.get("avg_placement"), descending=False)

    if sort == "avg_placement":
        return lambda row: (*placement(row), -row["pick_rate"], row["dbf_id"])
    if sort == "tier":
        order = {tier: index for index, tier in enumerate(TIERS)}
        return lambda row: (
            order.get(row.get("tier") or "", len(TIERS)),
            *placement(row),
            row["dbf_id"],
        )
    return lambda row: (*_missing_last(row.get(sort), descending=True), row["dbf_id"])


def list_hero_stats(
    *,
    mmr: str | None = None,
    period: str | None = None,
    sort: str = "avg_placement",
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    try:
        slice_ = HeroStatsSlice(normalize_mmr(mmr), normalize_period(period))
    except ValueError as exc:
        raise InvalidQuery(str(exc)) from exc
    if sort not in SORT_FIELDS:
        raise InvalidQuery(
            f"Unsupported sort: expected one of {', '.join(SORT_FIELDS)}"
        )
    snapshot = _published_slices().get(slice_.key)
    if not snapshot:
        raise SliceNotCollected(slice_.key)
    cards, cards_complete = _card_lookup()
    compositions, compositions_complete = _composition_catalog()
    rows = [public_row(row, cards, compositions) for row in snapshot.get("rows") or []]
    rows.sort(key=_sort_key(sort))
    return {
        "rows": rows[offset : offset + limit],
        "total": len(rows),
        "complete": cards_complete and compositions_complete,
        "slice": {
            "mmr": slice_.mmr,
            "period": slice_.period,
            "stats_level": snapshot.get("stats_level") or STATS_LEVEL,
            "fetched_at": snapshot.get("checked_at"),
            "stale": slice_is_stale(snapshot, now),
        },
    }


def available_slices(now: datetime | None = None) -> list[dict[str, Any]]:
    order = {slice_.key: index for index, slice_ in enumerate(DEFAULT_SLICES)}
    out = [
        {
            "mmr": snapshot.get("mmr"),
            "period": snapshot.get("period"),
            "stats_level": snapshot.get("stats_level") or STATS_LEVEL,
            "fetched_at": snapshot.get("checked_at"),
            "count": int(snapshot.get("count") or 0),
            "stale": slice_is_stale(snapshot, now),
        }
        for snapshot in _published_slices().values()
    ]
    return sorted(
        out, key=lambda row: order.get(f"{row['mmr']}:{row['period']}", len(order))
    )


def cache_revision(now: datetime | None = None) -> str:
    """Changes with a new snapshot and when a slice turns stale (no false 304)."""

    slices = _published_slices()
    if not slices:
        return "not-cached"
    parts = [
        f"{key}={snapshot['checked_at']}:{snapshot['content_hash']}:"
        f"{snapshot['stats_level']}:{int(slice_is_stale(snapshot, now))}"
        for key, snapshot in sorted(slices.items())
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]
