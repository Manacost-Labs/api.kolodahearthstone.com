"""HSReplay Battlegrounds Timewarped («Хрономальные») card statistics.

HSReplay's ``/battlegrounds/timewarp/`` page reads one Django REST endpoint per
MMR/time-range slice (verified live on 2026-12-05):

``/api/v1/battlegrounds/timewarped/?BattlegroundsMMRPercentile&BattlegroundsTimeRange``

answers ``{"data": [row, ...]}`` for a premium session, one row per timewarped
card: ``battlegrounds_tech_level`` (3 = minor timewarp, 5 = major),
``timewarped_dbf_id``, ``num_games_played``, ``pick_rate`` (percent of offers
taken), ``popularity``, ``times_offered``, ``times_chosen``,
``avg_final_placement``, ``first_place_finishing_rate``,
``final_placement_distribution`` (8 percentages), ``confidence_interval`` and
HSReplay's own ``tier`` (``s`` … ``f``). Without premium the page reads
``…/timewarped/free/``, which keeps only the tech level, the dbf id, games and
pick rate.

Every configured slice is read once per run through the shared HSReplay JSON
client (premium session cookies). A slice that fails or breaks a publication
check keeps its last good snapshot; a premium snapshot is preferred to a free
one until it is older than ``PREMIUM_KEEP_HOURS``. Card identity (names, type,
Chronum cost, minion types, golden version) is joined from HearthstoneJSON at
read time, so the stored snapshot stays small and upstream-shaped.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from . import bg_slice_cache
from .cards_index import cards_by_dbfid, cards_by_id
from .resource_locks import ResourceLocked, ResourceLockSet
from . import phoenix_transport as phoenix
from .scrape_do_budget import ScrapeDoBudgetExceeded
from .source_state import SourceState
from .storage import dataset_path, load_dataset, save_dataset, save_status

SOURCE_ID = "hsreplay_battlegrounds_timewarped"
STRUCTURED_TYPE = "bg_timewarped"
PAGE_URL = "https://hsreplay.net/battlegrounds/timewarp/"
PREMIUM_API = "https://hsreplay.net/api/v1/battlegrounds/timewarped/"
FREE_API = f"{PREMIUM_API}free/"
BACKEND = "hsreplay_json_api"

# TOP_1_PERCENT also answers but with ~15x fewer games than TOP_50 (sparse).
MMR_OPTIONS = ("ALL", "TOP_50_PERCENT", "TOP_20_PERCENT", "TOP_5_PERCENT")
# LAST_3_DAYS is not accepted by this endpoint.
TIME_RANGE_OPTIONS = ("LAST_7_DAYS", "CURRENT_BATTLEGROUNDS_PATCH")
DEFAULT_MMR = "TOP_50_PERCENT"
DEFAULT_TIME_RANGE = "LAST_7_DAYS"

TIMEWARP_BY_TECH_LEVEL = {3: "minor", 5: "major"}
TIERS = ("S", "A", "B", "C", "D", "F")
PLACES = 8

# Publication checks.
MIN_ROWS = 100
MAX_BAD_ROW_SHARE = 0.05
MIN_PREMIUM_SHARE = 0.9
MAX_DROP_RATIO = 0.4
DISTRIBUTION_SUM_RANGE = (95.0, 105.0)

# A slice is stale for readers after this (6 h timer, one missed run + slack).
STALE_HOURS = 18
# A premium snapshot wins over a fresh free read until it is this old.
PREMIUM_KEEP_HOURS = 72

SORT_FIELDS = ("avg_placement", "pick_rate", "popularity", "top1_rate", "games", "tier")
DEFAULT_LIMIT = 300
MAX_LIMIT = 500

Fetcher = Callable[[str, str], Awaitable[Any]]


@dataclass(frozen=True)
class TimewarpedSlice:
    mmr: str
    period: str

    @property
    def key(self) -> str:
        return f"{self.mmr}:{self.period}"


DEFAULT_SLICES: tuple[TimewarpedSlice, ...] = tuple(
    TimewarpedSlice(mmr, period) for mmr in MMR_OPTIONS for period in TIME_RANGE_OPTIONS
)


class PayloadRejected(ValueError):
    """The body is JSON but not a timewarped answer (contract drift or an error page)."""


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


def slices_from_cli(values: list[str] | None) -> tuple[TimewarpedSlice, ...]:
    if not values:
        return DEFAULT_SLICES
    out: list[TimewarpedSlice] = []
    for value in values:
        mmr, _, period = value.partition(":")
        slice_ = TimewarpedSlice(normalize_mmr(mmr), normalize_period(period or None))
        if slice_ not in out:
            out.append(slice_)
    return tuple(out)


def query_url(slice_: TimewarpedSlice, *, premium: bool = True) -> str:
    params = urlencode(
        {
            "BattlegroundsMMRPercentile": slice_.mmr,
            "BattlegroundsTimeRange": slice_.period,
        }
    )
    return f"{PREMIUM_API if premium else FREE_API}?{params}"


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
    text = str(value or "").strip().upper()
    return text if text in TIERS else None


def parse_row(item: Any) -> dict[str, Any]:
    """One upstream row in our field names; ``ValueError``/``TypeError`` when unusable."""

    if not isinstance(item, Mapping):
        raise TypeError("row is not an object")
    dbf_id = _count(item.get("timewarped_dbf_id"))
    if dbf_id <= 0:
        raise ValueError("dbf id is not positive")
    tech_level = _count(item.get("battlegrounds_tech_level"))
    if tech_level not in TIMEWARP_BY_TECH_LEVEL:
        raise ValueError("unknown tech level")
    return {
        "dbf_id": dbf_id,
        "tech_level": tech_level,
        "games": _count(item.get("num_games_played")),
        "pick_rate": _number(item.get("pick_rate"), low=0.0, high=100.0),
        "popularity": _optional_number(item.get("popularity"), low=0.0, high=100.0),
        "times_offered": _optional_count(item.get("times_offered")),
        "times_chosen": _optional_count(item.get("times_chosen")),
        "avg_placement": _optional_number(
            item.get("avg_final_placement"), low=1.0, high=8.0
        ),
        "top1_rate": _optional_number(
            item.get("first_place_finishing_rate"), low=0.0, high=100.0
        ),
        "placement_distribution": _distribution(
            item.get("final_placement_distribution")
        ),
        "confidence_interval": _optional_number(
            item.get("confidence_interval"), low=0.0, high=8.0
        ),
        "tier": _tier(item.get("tier")),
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
    premium: bool,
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
        reasons.append("duplicate cards")
    levels = {row["tech_level"] for row in rows}
    missing = sorted(set(TIMEWARP_BY_TECH_LEVEL) - levels)
    if missing:
        reasons.append(
            "no rows of tech level " + ", ".join(str(level) for level in missing)
        )
    if rows and not sum(row["games"] for row in rows):
        reasons.append("no games")
    if premium and rows:
        with_placement = sum(1 for row in rows if row["avg_placement"] is not None)
        if with_placement / len(rows) < MIN_PREMIUM_SHARE:
            reasons.append(
                f"only {with_placement} of {len(rows)} rows carry premium placement"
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

    if isinstance(exc, HsReplayQueryProcessingError):
        return "upstream_processing"
    if isinstance(exc, ProxyPaymentRequiredError):
        return f"proxy_{exc.status_code}"
    if isinstance(exc, (PayloadRejected, TypeError, ValueError, KeyError)):
        return "schema_rejected"
    return str(SourceState.FETCH_ERROR)


async def _read_candidate(
    fetch: Fetcher,
    slice_: TimewarpedSlice,
    *,
    premium: bool,
    previous_count: int | None,
) -> tuple[list[dict[str, Any]] | None, str, str | None]:
    """(rows or None, state, error) of one read of one endpoint."""

    level = "premium" if premium else "free"
    try:
        payload = await fetch(
            query_url(slice_, premium=premium), f"bg:timewarped:{level}:{slice_.key}"
        )
        rows, bad = parse_payload(payload)
    except ScrapeDoBudgetExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 - one slice must not abort the others
        if phoenix.batch_stop(exc):
            raise
        return None, _failure_state(exc), _error_text(exc)
    reasons = check_slice(rows, bad=bad, premium=premium, previous_count=previous_count)
    if reasons:
        return None, "quality_rejected", "; ".join(reasons)[:500]
    return rows, "stored", None


async def _refresh_slice(
    fetch: Fetcher,
    slice_: TimewarpedSlice,
    previous: Mapping[str, Any] | None,
    now: datetime,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """(new snapshot or None, outcome row for the status)."""

    outcome: dict[str, Any] = {"mmr": slice_.mmr, "period": slice_.period}
    previous_count = int(previous.get("count") or 0) if previous else None
    previous_level = (previous or {}).get("stats_level")
    rows, state, error = await _read_candidate(
        fetch, slice_, premium=True, previous_count=previous_count
    )
    level = "premium"
    if rows is None:
        outcome["premium_state"] = state
        outcome["premium_error"] = error
        age = _age_hours((previous or {}).get("checked_at"), now)
        keep_premium = (
            previous_level == "premium"
            and age is not None
            and age <= PREMIUM_KEEP_HOURS
        )
        if keep_premium:
            return None, {
                **outcome,
                "state": "kept_premium",
                "error": error,
                "serving_checked_at": previous.get("checked_at") if previous else None,
            }
        # Compare a free answer only with an earlier free one.
        free_previous = previous_count if previous_level == "free" else None
        rows, state, error = await _read_candidate(
            fetch, slice_, premium=False, previous_count=free_previous
        )
        level = "free"
    if rows is None:
        return None, {
            **outcome,
            "state": state,
            "error": error,
            "serving_checked_at": (previous or {}).get("checked_at"),
        }
    snapshot = {
        "mmr": slice_.mmr,
        "period": slice_.period,
        "stats_level": level,
        "checked_at": now.isoformat(),
        "count": len(rows),
        "content_hash": content_hash(rows),
        "rows": sorted(rows, key=lambda row: row["dbf_id"]),
    }
    changed = not previous or previous.get("content_hash") != snapshot["content_hash"]
    return snapshot, {
        **outcome,
        "state": "stored" if level == "premium" else "stored_free",
        "stats_level": level,
        "rows": len(rows),
        "changed": changed,
    }


def _valid_saved(snapshot: dict[str, Any]) -> bool:
    rows = snapshot["rows"]
    level = snapshot["stats_level"]
    if (
        level not in ("free", "premium")
        or content_hash(rows) != snapshot["content_hash"]
        or check_slice(rows, bad=0, premium=level == "premium")
    ):
        return False
    for row in rows:
        if (
            parse_row(
                {
                    **row,
                    "timewarped_dbf_id": row["dbf_id"],
                    "battlegrounds_tech_level": row["tech_level"],
                    "num_games_played": row["games"],
                    "avg_final_placement": row["avg_placement"],
                    "first_place_finishing_rate": row["top1_rate"],
                    "final_placement_distribution": row["placement_distribution"],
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


GOOD_STATES = frozenset({"stored", "stored_free"})


async def _refresh_unlocked(
    *, slices: tuple[TimewarpedSlice, ...], fetch: Fetcher, now: datetime | None
) -> dict[str, Any]:
    snapshots = _stored_slices(bg_slice_cache.load(load_dataset, SOURCE_ID), now=now)
    results: list[dict[str, Any]] = []
    published: list[str] = []
    refusal: ScrapeDoBudgetExceeded | phoenix.PhoenixError | None = None
    stop = None
    for slice_ in slices:
        previous = snapshots.get(slice_.key)
        observed = {}
        if refusal is None:
            try:
                snapshot, outcome = await _refresh_slice(
                    fetch, slice_, previous, now or _now()
                )
            except (ScrapeDoBudgetExceeded, phoenix.PhoenixError) as exc:
                refusal = exc
                stop = phoenix.batch_stop(exc)
                observed = phoenix.observed_stop_http(exc)
            else:
                results.append(outcome)
                if snapshot is not None:
                    snapshots[slice_.key] = snapshot
                    published.append(slice_.key)
                continue
        results.append(
            {
                "mmr": slice_.mmr,
                "period": slice_.period,
                "state": stop.reason if stop else "scrape_do_budget",
                **observed,
                "error": stop.reason if stop else _error_text(refusal),
                "serving_checked_at": (previous or {}).get("checked_at"),
            }
        )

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
    failed = [row for row in results if row["state"] not in GOOD_STATES]
    # A free read is published but means the premium session is not working.
    free = [row for row in results if row["state"] == "stored_free"]
    degraded = failed + free
    if not degraded:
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
    stopped = phoenix.slice_stop_fields(stop.reason if stop else None, results)
    status: dict[str, Any] = {
        "source_id": SOURCE_ID,
        "site": "hsreplay",
        "category": "battlegrounds",
        "url": PAGE_URL,
        "state": str(
            SourceState.OK if not free and (not failed or serving_cached) else state
        ),
        "fetched_at": newest,
        **stopped,
        "http_status": 200 if published or snapshots else None,
        "backend": BACKEND,
        "rows_total": sum(int(item.get("count") or 0) for item in snapshots.values()),
        "detail": f"BG timewarped slices: {detail}"[:1500],
        "slices": results,
        "serving_cached_dataset": serving_cached,
        "last_refresh_state": str(state),
        "last_refresh_at": finished_at,
    }
    if degraded:
        status["last_refresh_failure_class"] = degraded[0]["state"]
        status["last_refresh_error"] = "; ".join(
            f"{row['mmr']}/{row['period']}: "
            f"{row.get('error') or row.get('premium_error') or row['state']}"
            for row in degraded
        )[:700]
    save_status(SOURCE_ID, status)
    return {
        "ok": not degraded,
        "state": str(state),
        "published": bool(published),
        "serving_cached_dataset": serving_cached,
        "source_id": SOURCE_ID,
        "fetched_at": newest,
        "last_refresh_at": finished_at,
        **stopped,
        "slices": results,
        "published_slices": published,
        "free_slices": [f"{row['mmr']}:{row['period']}" for row in free],
        "cards": max(
            (int(item.get("count") or 0) for item in snapshots.values()), default=0
        ),
    }


async def refresh_bg_timewarped(
    *,
    slices: tuple[TimewarpedSlice, ...] = DEFAULT_SLICES,
    fetch: Fetcher | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read every slice once unless another process owns this source."""

    locks = ResourceLockSet(
        [SOURCE_ID], metadata={"operation": "refresh_bg_timewarped"}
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


def _tags(card: Mapping[str, Any]) -> list[str]:
    """Sorted unique HearthstoneJSON ``mechanics`` and ``referencedTags``."""

    tags: set[str] = set()
    for field in ("mechanics", "referencedTags"):
        values = card.get(field)
        if isinstance(values, list):
            tags.update(str(value) for value in values if value)
    return sorted(tags)


def _card_lookup() -> tuple[Callable[[int], dict[str, Any]], bool]:
    """Card identity by dbf id and whether the card base was available."""

    complete = True
    try:
        en = cards_by_dbfid()
    except Exception:  # noqa: BLE001 - statistics stay readable without names
        en, complete = {}, False
    try:
        ru = cards_by_id("ruRU")
    except Exception:  # noqa: BLE001 - localized names are decorative
        ru, complete = {}, False

    def lookup(dbf_id: int) -> dict[str, Any]:
        card = en.get(int(dbf_id)) or {}
        card_id = card.get("id")
        localized = ru.get(str(card_id)) if card_id else None
        golden_dbf = card.get("battlegroundsPremiumDbfId")
        golden = (
            en.get(int(golden_dbf))
            if isinstance(golden_dbf, int) and golden_dbf > 0
            else None
        )
        card_type = str(card.get("type") or "").upper()
        races = card.get("races") or ([card["race"]] if card.get("race") else [])
        return {
            "card_id": card_id,
            "name": card.get("name"),
            "name_ru": (localized or {}).get("name"),
            "text_ru": (localized or {}).get("text"),
            "card_type": (
                "minion"
                if card_type == "MINION"
                else "spell"
                if "SPELL" in card_type
                else None
            ),
            "tavern_tier": card.get("techLevel"),
            "chronum_cost": card.get("cost"),
            "minion_types": list(races),
            "mechanics": _tags(card),
            "golden_dbf_id": golden.get("dbfId") if golden else None,
            "golden_card_id": golden.get("id") if golden else None,
        }

    return lookup, complete


def public_row(row: Mapping[str, Any], card: Mapping[str, Any]) -> dict[str, Any]:
    tech_level = int(row["tech_level"])
    return {
        "dbf_id": row["dbf_id"],
        "card_id": card.get("card_id"),
        "name": card.get("name"),
        "name_ru": card.get("name_ru"),
        "text_ru": card.get("text_ru"),
        "card_type": card.get("card_type"),
        "timewarp": TIMEWARP_BY_TECH_LEVEL[tech_level],
        "tavern_tier": card.get("tavern_tier") or tech_level,
        "chronum_cost": card.get("chronum_cost"),
        "minion_types": card.get("minion_types") or [],
        "mechanics": card.get("mechanics") or [],
        "golden_dbf_id": card.get("golden_dbf_id"),
        "golden_card_id": card.get("golden_card_id"),
        "tier": row.get("tier"),
        "avg_placement": row.get("avg_placement"),
        "top1_rate": row.get("top1_rate"),
        "pick_rate": row["pick_rate"],
        "popularity": row.get("popularity"),
        "games": row["games"],
        "times_offered": row.get("times_offered"),
        "times_chosen": row.get("times_chosen"),
        "placement_distribution": list(row["placement_distribution"])
        if row.get("placement_distribution") is not None
        else None,
        "confidence_interval": row.get("confidence_interval"),
    }


def _missing_last(value: Any, *, descending: bool) -> tuple[int, float]:
    if value is None:
        return (1, 0.0)
    return (0, -float(value) if descending else float(value))


def _sort_key(sort: str) -> Callable[[Mapping[str, Any]], tuple[Any, ...]]:
    def placement(row: Mapping[str, Any]) -> tuple[int, float]:
        return _missing_last(row.get("avg_placement"), descending=False)

    if sort == "avg_placement":
        return lambda row: (*placement(row), -row["games"], row["dbf_id"])
    if sort == "tier":
        order = {tier: index for index, tier in enumerate(TIERS)}
        return lambda row: (
            order.get(row.get("tier") or "", len(TIERS)),
            *placement(row),
            row["dbf_id"],
        )
    if sort == "games":
        return lambda row: (-row["games"], row["dbf_id"])
    return lambda row: (*_missing_last(row.get(sort), descending=True), row["dbf_id"])


def list_timewarped(
    *,
    mmr: str | None = None,
    period: str | None = None,
    timewarp: str | None = None,
    card_type: str | None = None,
    sort: str = "avg_placement",
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    slice_ = TimewarpedSlice(normalize_mmr(mmr), normalize_period(period))
    if timewarp is not None and timewarp not in TIMEWARP_BY_TECH_LEVEL.values():
        raise ValueError("Unsupported timewarp: expected minor or major")
    if card_type is not None and card_type not in {"minion", "spell"}:
        raise ValueError("Unsupported card_type: expected minion or spell")
    if sort not in SORT_FIELDS:
        raise ValueError(f"Unsupported sort: expected one of {', '.join(SORT_FIELDS)}")
    snapshot = _published_slices().get(slice_.key)
    if not snapshot:
        raise SliceNotCollected(slice_.key)
    lookup, cards_complete = _card_lookup()
    rows = [
        public_row(row, lookup(row["dbf_id"])) for row in snapshot.get("rows") or []
    ]
    if timewarp:
        rows = [row for row in rows if row["timewarp"] == timewarp]
    if card_type:
        rows = [row for row in rows if row["card_type"] == card_type]
    rows.sort(key=_sort_key(sort))
    return {
        "rows": rows[offset : offset + limit],
        "total": len(rows),
        "cards_complete": cards_complete,
        "slice": {
            "mmr": slice_.mmr,
            "period": slice_.period,
            "stats_level": snapshot.get("stats_level"),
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
            "stats_level": snapshot.get("stats_level"),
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
