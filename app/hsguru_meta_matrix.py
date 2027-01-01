from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import re
import threading
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urljoin, urlparse

from bs4 import BeautifulSoup

from . import config, phoenix_transport as phoenix
from .config import hsguru_current_patch_period
from .firecrawl_backend import FirecrawlScrape, scrape_source_with_options
from .hsguru_auth import hsguru_firecrawl_headers
from .hsguru_decks import CATALOG_PERIODS, cached_hsguru_catalog_decks, is_patch_period
from .meta_intelligence.budget import validate_attempt
from .job_run import (
    AtomicJobRunSnapshotWriter,
    JobRunContext,
    run_periodic_heartbeat,
)
from .resource_locks import ResourceLocked, ResourceLockSet
from .source_state import EFFECTIVE_OK_CACHED, SourceState
from .sources import Source
from .storage import (
    load_baseline,
    load_dataset,
    save_baseline,
    save_dataset,
    save_status,
)

logger = logging.getLogger(__name__)

SOURCE_ID = "hsguru_meta_matrix"
# Account for the Warsaw DST shift, collection timeout and timer accuracy.
MATRIX_STALE_GRACE_HOURS = 4
HSGURU_META_URL = "https://www.hsguru.com/meta"
FORMATS = ("standard", "wild")
RANKS = (
    "all",
    "bronze_plat",
    "diamond",
    "diamond_4to1",
    "diamond_to_legend",
    "legend",
    "top_5k",
    "top_legend",
    "top_500",
    "top_100",
)
ROLLING_PERIODS = (
    "past_3_hours",
    "past_6_hours",
    "past_day",
    "past_3_days",
    "past_week",
    "past_2_weeks",
    "past_30_days",
)
# Rolling windows short enough that high-rank slices can legitimately be empty.
SHORT_ROLLING_PERIODS = ("past_3_hours", "past_6_hours")
SCHEDULED_SHORT_RANKS = ("all", "legend")
DEFAULT_PATCH_PERIOD = "patch_36.6.3"
# ``black_empire_ban`` is HSGuru's "Bans" window: games since the Black Empire
# ban update. It is scraped like the release window but never becomes current.
NAMED_PERIODS = ("black_empire", "black_empire_ban")
# Named windows are not ordinary patch identifiers. When HSGuru advertises one
# of these release windows, it is a more precise current-catalog boundary than
# the preceding patch_* window (for example, the Black Empire expansion is
# exposed as ``black_empire`` next to the newest patch link 36.6.3). Retired
# windows (violet_hold, most_wanted) are no longer advertised and not scraped.
CURRENT_NAMED_PERIODS = ("black_empire",)
# ``CATALOG_PERIODS`` (the Bans window) and the run's patch window (while a
# named release is current) get an archetype catalog of their own next to the
# current one. It is built from the
# matrix Any Player/all-rank slice, so it costs no request beyond the matrix.
PERIODS = (*ROLLING_PERIODS, DEFAULT_PATCH_PERIOD, *NAMED_PERIODS)
COINS = ("any_player", "on_coin", "going_first")
# HSGuru's ``player_has_coin`` filter: second with the Coin, or first.
_COIN_QUERY = {"on_coin": "yes", "going_first": "no"}
# The coin split triples the request count; it covers every rank so each
# rank view has the same Any Player / On Coin / Going First choice.
COIN_RANKS = RANKS
# Every slice is requested with the lowest useful HSGuru threshold and then
# filtered locally, so one request serves every published min-games view.
# Below ten games an archetype's winrate is noise; HSGuru accepts any value.
SLICE_QUERY_MIN_GAMES = 10
MIN_GAMES = (10, 25, 50, 100, 250, 500, 1000, 2500, 5000)
CURRENT_MIN_GAMES = SLICE_QUERY_MIN_GAMES
# Scrape.do needs about an hour per 420 pages, so the 600-page matrix takes
# about 90 minutes. The checkpoint still bounds retries and lets an
# interrupted run resume, while this deadline avoids turning a healthy slow run
# into an LKG.
DEFAULT_RUN_DEADLINE_SECONDS = 150 * 60
CHECKPOINT_SCHEMA_VERSION = 1
CHECKPOINT_LABEL = "refresh_checkpoint_v1"
CHECKPOINT_TTL = timedelta(hours=3)
EMPTY_BASE_SLICE_ALLOWLIST = frozenset(
    {
        *(
            (format_name, rank, period)
            for format_name in FORMATS
            for rank in ("top_500", "top_100")
            for period in ("past_day", "past_3_days")
        ),
        # A 3/6-hour window can miss any narrow rank; only ALL must have rows.
        *(
            (format_name, rank, period)
            for format_name in FORMATS
            for rank in RANKS
            if rank != "all"
            for period in SHORT_ROLLING_PERIODS
        ),
    }
)
CRITICAL_BASE_SLICE_SOURCE_IDS = {
    "standard": "hsguru_meta_standard_legend",
    "wild": "hsguru_meta_wild_legend",
}

_FORMAT_QUERY = {"standard": "2", "wild": "1"}
_REQUIRED_HEADERS = {
    "archetype": "archetype",
    "winrate": "winrate",
    "popularity": "popularity",
    "turns": "turns",
    "duration": "duration_minutes",
    "climbing speed": "climbing_speed",
}
_CLASS_TOKENS = frozenset(
    {
        "deathknight",
        "demonhunter",
        "druid",
        "hunter",
        "mage",
        "paladin",
        "priest",
        "rogue",
        "shaman",
        "warlock",
        "warrior",
    }
)


class HSGuruMetaValidationError(ValueError):
    """HSGuru returned HTML that cannot be published safely."""


class HSGuruMetaSchemaError(HSGuruMetaValidationError):
    """The expected HSGuru table structure was not rendered."""


class HSGuruMetaDataError(HSGuruMetaValidationError):
    """The rendered HSGuru table contains contradictory row data."""


@dataclass(frozen=True)
class SliceSpec:
    format: str
    rank: str
    period: str
    coin: str
    key: str
    url: str


@dataclass(frozen=True)
class MetaTableParseResult:
    rows: list[dict[str, Any]]
    duplicate_groups: list[dict[str, Any]]
    duplicate_rows_merged: int


def _refresh_window_id(fetched_at: str) -> str:
    digest = hashlib.sha256(f"{SOURCE_ID}\0{fetched_at}".encode()).hexdigest()[:24]
    return f"{SOURCE_ID}:{digest}"


def _checkpoint_targets(specs: tuple[SliceSpec, ...]) -> list[dict[str, str]]:
    return [
        {
            "key": spec.key,
            "format": spec.format,
            "rank": spec.rank,
            "period": spec.period,
            "coin": spec.coin,
            "url": spec.url,
        }
        for spec in specs
    ]


def _checkpoint_target_signature(
    specs: tuple[SliceSpec, ...],
    current_period: str,
) -> str:
    targets = _checkpoint_targets(specs)
    tokens = [current_period]
    tokens.extend(
        "\0".join(
            (
                target["key"],
                target["format"],
                target["rank"],
                target["period"],
                target["coin"],
                target["url"],
            )
        )
        for target in targets
    )
    return hashlib.sha256("\n".join(tokens).encode("utf-8")).hexdigest()


def _parse_checkpoint_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _record_lab_verdict(acquisition_id: str | None, valid: bool) -> None:
    """Meta Lab bookkeeping must never fail a matrix refresh."""

    try:
        validate_attempt(acquisition_id, valid)
    except Exception as exc:  # noqa: BLE001 - telemetry is fail-open
        logger.warning("Meta Lab verdict was not recorded: %s", type(exc).__name__)


def _empty_base_slice_allowed(spec: SliceSpec) -> bool:
    """Allow an empty table only for documented low-sample rank windows."""
    if (spec.format, spec.rank, spec.period) in EMPTY_BASE_SLICE_ALLOWLIST:
        return True
    # A coin side or the young Bans window holds a fraction of the games; only
    # ALL over a full window must have rows there.
    narrow = spec.coin != "any_player" or spec.period == "black_empire_ban"
    return narrow and (spec.rank != "all" or spec.period in SHORT_ROLLING_PERIODS)


def _load_refresh_checkpoint(
    *,
    specs: tuple[SliceSpec, ...],
    current_period: str,
    now: datetime,
) -> dict[str, Any] | None:
    try:
        checkpoint = load_baseline(SOURCE_ID, CHECKPOINT_LABEL) or {}
    except Exception as exc:  # noqa: BLE001 - checkpoint recovery is fail-open
        logger.warning(
            "HSGuru matrix checkpoint could not be loaded after %s",
            type(exc).__name__,
        )
        return None
    expected_targets = _checkpoint_targets(specs)
    if (
        checkpoint.get("state") != "in_progress"
        or checkpoint.get("schema_version") != CHECKPOINT_SCHEMA_VERSION
        or checkpoint.get("current_period") != current_period
        or checkpoint.get("targets") != expected_targets
        or checkpoint.get("target_signature")
        != _checkpoint_target_signature(specs, current_period)
    ):
        return None
    saved_at = _parse_checkpoint_time(checkpoint.get("saved_at"))
    if saved_at is None:
        return None
    age = now - saved_at
    if age < -timedelta(minutes=5) or age > CHECKPOINT_TTL:
        return None

    specs_by_key = {spec.key: spec for spec in specs}
    if len(specs_by_key) != len(specs):
        return None
    matrix_slices: list[dict[str, Any]] = []
    seen_slice_keys: set[str] = set()
    for item in checkpoint.get("matrix_slices") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        spec = specs_by_key.get(key)
        if (
            spec is None
            or key in seen_slice_keys
            or item.get("format") != spec.format
            or item.get("rank") != spec.rank
            or item.get("period") != spec.period
            or item.get("coin") != spec.coin
            or item.get("source_url") != spec.url
            or not _checkpoint_matrix_slice_is_valid(item, spec)
        ):
            continue
        seen_slice_keys.add(key)
        matrix_slices.append(deepcopy(item))

    current_catalog: list[dict[str, Any]] = []
    seen_formats: set[str] = set()
    for item in checkpoint.get("current_catalog") or []:
        if not isinstance(item, dict):
            continue
        format_name = str(item.get("format") or "")
        rows = item.get("rows")
        acquisition = item.get("acquisition")
        if (
            format_name not in FORMATS
            or format_name in seen_formats
            or not _checkpoint_current_catalog_is_valid(
                format_name=format_name,
                current_period=current_period,
                rows=rows,
                acquisition=acquisition,
            )
        ):
            continue
        seen_formats.add(format_name)
        current_catalog.append(deepcopy(item))

    return {
        **checkpoint,
        "matrix_slices": matrix_slices,
        "current_catalog": current_catalog,
    }


def matrix_periods(current_patch_period: str) -> tuple[str, ...]:
    if not re.fullmatch(r"patch_\d+(?:\.\d+){1,3}", current_patch_period):
        raise ValueError(f"Invalid HSGuru patch period: {current_patch_period}")
    return (*ROLLING_PERIODS, current_patch_period, *NAMED_PERIODS)


def _patch_version_key(period: str) -> tuple[int, ...]:
    return tuple(int(part) for part in period.removeprefix("patch_").split("."))


_BALANCE = re.compile(r"[a-z][a-z0-9_]{0,46}_(?:nerf|buff|hotfix|balance)")


def _menu_periods(page_html: str):
    for link in BeautifulSoup(page_html, "lxml").find_all("a", href=True):
        url = urlparse(str(link["href"]))
        if url.scheme not in ("", "https") or url.netloc not in ("", "www.hsguru.com", "hsguru.com") or url.path not in ("", "/meta"):
            continue
        periods = parse_qs(url.query).get("period", [])
        if len(periods) != 1:
            continue
        value = periods[0]
        yield value, link.get_text(" ", strip=True)


def active_balance_window(page_html: str, newest: str) -> str | None:
    """Only take a labelled balance link preceding the newest numbered release."""
    candidate = None
    for value, label in _menu_periods(page_html):
        if is_patch_period(value):
            return candidate if value == newest else None
        if candidate is None and _BALANCE.fullmatch(value):
            if re.search(r"\b(nerf|buff|hotfix|balance)\b", label, re.I):
                candidate = value
    return None


def patch_periods_from_html(page_html: str) -> tuple[str, ...]:
    periods = {value for value, _ in _menu_periods(page_html) if is_patch_period(value)}
    return tuple(sorted(periods, key=_patch_version_key))


def named_periods_from_html(page_html: str) -> tuple[str, ...]:
    """Return only release windows explicitly supported by this parser.

    HSGuru exposes other short-lived event periods in the same menu. Keeping a
    bounded allowlist prevents one upstream navigation change from multiplying
    the paid matrix request count unexpectedly.
    """
    advertised = {value for value, _ in _menu_periods(page_html)}
    return tuple(period for period in NAMED_PERIODS if period in advertised)


def iter_slice_specs(periods: tuple[str, ...] = PERIODS) -> tuple[SliceSpec, ...]:
    specs = []
    for format_name, rank, period, coin in product(FORMATS, RANKS, periods, COINS):
        if coin != "any_player" and rank not in COIN_RANKS:
            continue
        params = {
            "format": _FORMAT_QUERY[format_name],
            "rank": rank,
            "period": period,
            "min_games": SLICE_QUERY_MIN_GAMES,
            **({"player_has_coin": _COIN_QUERY[coin]} if coin in _COIN_QUERY else {}),
        }
        query = urlencode(params)
        key = "|".join((format_name, rank, period, coin))
        specs.append(
            SliceSpec(
                format_name, rank, period, coin, key, f"{HSGURU_META_URL}?{query}"
            )
        )
    return tuple(specs)


def hsguru_meta_economy_enabled() -> bool:
    return os.environ.get("HS_SCRAPE_DO_ECONOMY", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def matrix_slice_cadence_hours(
    period: str, *, current_period: str, patch_period: str,
    rank: str = "all", coin: str = "any_player",
) -> int:
    if period in SHORT_ROLLING_PERIODS:
        return 12 if rank in SCHEDULED_SHORT_RANKS and coin == "any_player" else 24
    if period in {current_period, patch_period, "past_day", "past_3_days", "past_week"}:
        return 24
    return 72


def _published_slices_by_key(structured: dict[str, Any]) -> dict[str, dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    duplicates = set()
    for item in structured.get("slices") or []:
        key = item.get("key") if isinstance(item, dict) else None
        if not isinstance(key, str):
            continue
        if key in by_key:
            duplicates.add(key)
        by_key[key] = item
    return {key: item for key, item in by_key.items() if key not in duplicates}


def validated_published_slice(item: dict[str, Any] | None, spec: SliceSpec) -> bool:
    return bool(
        item is not None
        and item.get("format") == spec.format
        and item.get("rank") == spec.rank
        and item.get("period") == spec.period
        and item.get("coin") == spec.coin
        and item.get("source_url") == spec.url
        and _checkpoint_matrix_slice_is_valid(item, spec)
        and not item["quality"].get("serving_cached_slice")
    )


_matrix_lock = threading.Lock()
_matrix_cache: tuple[tuple, dict[str, Any]] | None = None


def _matrix_revision() -> tuple:
    path = config.data_dir() / "datasets" / f"{SOURCE_ID}.json"
    s = path.stat()
    return path, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def matrix_publication() -> tuple[tuple, dict[str, Any]] | None:
    """Share one validated snapshot. Never cache status, age, or response objects."""
    global _matrix_cache
    if not config.source_operationally_enabled(SOURCE_ID):
        return None
    with _matrix_lock:
        try:
            for _ in range(2):
                revision = _matrix_revision()
                if _matrix_cache is not None and _matrix_cache[0] == revision:
                    return _matrix_cache
                _matrix_cache = None
                data = load_dataset(SOURCE_ID)
                if not valid_published_matrix(data, now=datetime.now(UTC)):
                    return None
                if _matrix_revision() == revision:
                    _matrix_cache = revision, data
                    return _matrix_cache
        except (OSError, ValueError, RecursionError):
            _matrix_cache = None
    return None


def valid_published_matrix(
    dataset: Any, *, now: datetime, captured_since: datetime | None = None,
) -> bool:
    """Check the schema-9 publication. Old, valid data may still serve as a fallback.

    Only readiness supplies captured_since. It also checks each observation against
    its own schedule, including slices reused from earlier successful runs.
    """
    def observed(value: str) -> datetime:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None or stamp > now or (
            captured_since is not None and stamp < captured_since
        ):
            raise ValueError("matrix observation outside the accepted window")
        return stamp

    try:
        if (
            dataset["source_id"] != SOURCE_ID or dataset["state"] != SourceState.OK
            or dataset["http_status"] != 200
        ):
            return False
        observed(dataset["fetched_at"])
        data = dataset["data"]["structured"]
        if (
            data["type"] != SOURCE_ID or data["schema_version"] != 9 or data.get("provisional")
            or data["fetched_at"] != dataset["fetched_at"]
            or any(type(data[k]) is not int for k in (
                "cached_base_slice_count", "reused_base_slice_count",
                "fresh_base_slice_count", "logical_slice_count", "base_slice_count",
            ))
            or data["cached_base_slice_count"] != 0
            or data["quality"]["cached_slices"] != 0
            or data["quality"]["cached_current_formats"] != []
            or data["quality"]["errors"] != []
        ):
            return False
        catalog = data["current_catalog"]
        period = catalog["criteria"]["period"]
        dimensions = data["dimensions"]
        periods = dimensions["periods"]
        patch = periods[len(ROLLING_PERIODS)]
        expected = matrix_periods(patch)
        if _BALANCE.fullmatch(period):
            expected = tuple(period if p == "black_empire" else p for p in expected)
        if (
            periods != list(expected) or period not in expected
            or (period != patch and period not in CURRENT_NAMED_PERIODS and not _BALANCE.fullmatch(period))
            or dimensions["formats"] != list(FORMATS) or dimensions["ranks"] != list(RANKS)
            or dimensions["coins"] != list(COINS) or dimensions["min_games"] != list(MIN_GAMES)
        ):
            return False
        specs = iter_slice_specs(expected)
        count = len(specs)
        if (
            not count or not isinstance(data["slices"], list) or len(data["slices"]) != count
            or data["base_slice_count"] != count
            or data["logical_slice_count"] != count * len(MIN_GAMES)
        ):
            return False
        by_key = _published_slices_by_key(data)
        reused = 0
        for spec in specs:
            item = by_key[spec.key]
            if not validated_published_slice(item, spec):
                return False
            stamp = observed(item["fetched_at"])
            if captured_since is not None:
                hours = matrix_slice_cadence_hours(
                    spec.period, current_period=period, patch_period=patch,
                    rank=spec.rank, coin=spec.coin,
                ) if data.get("scheduled_economy") else None
                if now - stamp > timedelta(hours=hours + MATRIX_STALE_GRACE_HOURS if hours else 36):
                    return False
            reused += int(item["quality"].get("reused_by_cadence") is True)
        if (
            data["reused_base_slice_count"] != reused
            or data["fresh_base_slice_count"] != count - reused
            or (reused and not data.get("scheduled_economy"))
        ):
            return False
        rows = catalog["archetypes"]
        if not isinstance(rows, list) or catalog["total_archetypes"] != len(rows):
            return False
        formats = set()
        for row in rows:
            name = row["format"]
            if name not in FORMATS or not _checkpoint_current_row_is_valid(
                row, format_name=name, current_period=period,
            ):
                return False
            formats.add(name)
        if formats != set(FORMATS):
            return False
        if data.get("scheduled_economy"):
            acquisitions = catalog["acquisition"]
            if len(acquisitions) != len(FORMATS) or {a["format"] for a in acquisitions} != formats:
                return False
            for record in acquisitions:
                key = f"{record['format']}|all|{period}|any_player"
                if record["source_slice"] != key or record["fetched_at"] != by_key[key]["fetched_at"]:
                    return False
        return True
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
        return False


def _load_refresh_matrix() -> dict[str, Any] | None:
    if not phoenix.enabled():
        return load_dataset(SOURCE_ID)
    try:
        cached = load_dataset(SOURCE_ID)
    except (OSError, ValueError, RecursionError):
        return None
    return cached if valid_published_matrix(cached, now=datetime.now(UTC)) else None


def _scheduled_reuse(
    specs: tuple[SliceSpec, ...],
    dataset: dict[str, Any] | None,
    current_period: str,
    patch_period: str,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    structured = ((dataset or {}).get("data") or {}).get("structured") or {}
    previous_period = (
        (structured.get("current_catalog") or {}).get("criteria") or {}
    ).get("period")
    previous_periods = (structured.get("dimensions") or {}).get("periods") or []
    same_patch = previous_period == current_period and patch_period in previous_periods
    # Revalidate the daily windows when switching the active patch, even if a
    # slice with the same rolling-window key was collected before that patch.
    by_key = _published_slices_by_key(structured)
    reused = {}
    for spec in specs:
        cadence = matrix_slice_cadence_hours(
            spec.period,
            current_period=current_period,
            patch_period=patch_period,
            rank=spec.rank, coin=spec.coin,
        )
        if cadence == 12 or (cadence == 24 and not same_patch):
            continue
        item = by_key.get(spec.key)
        if item is None or not validated_published_slice(item, spec):
            continue
        timestamp = _parse_checkpoint_time(item["fetched_at"])
        # Allow timer jitter and the one-hour Warsaw DST transition without
        # missing the intended slot and waiting another twelve hours.
        if timestamp is None or not timedelta(0) <= now - timestamp < timedelta(
            hours=cadence - 2
        ):
            continue
        reused[spec.key] = deepcopy(item)
        reused[spec.key]["quality"]["reused_by_cadence"] = True
    return reused


def _number(value: str) -> float | None:
    match = re.search(r"[-+]?\d[\d\s.,]*", value.replace("\u00a0", " "))
    if not match:
        return None
    token = match.group(0).replace(" ", "")
    if token.count(",") == 1 and "." not in token:
        token = token.replace(",", ".")
    else:
        token = token.replace(",", "")
    try:
        return float(token)
    except ValueError:
        return None


def _games(value: str) -> int | None:
    match = re.search(r"\(([\d\s,.]+)\)", value)
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    return int(digits) if digits else None


def _header(value: str) -> str:
    return re.sub(r"[^a-z]+", " ", value.lower()).strip()


def _canonical_archetype_url(value: str) -> str:
    parsed = urlparse(urljoin(HSGURU_META_URL, value))
    query = urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True)))
    return parsed._replace(query=query, fragment="").geturl()


def _archetype_class(cell: Any) -> str:
    classes = {str(value).casefold() for value in (cell.get("class") or [])}
    return next(
        (name for name in sorted(_CLASS_TOKENS) if name in classes),
        "",
    )


def _validate_row(row: dict[str, Any]) -> bool:
    try:
        return (
            isinstance(row["archetype"], str) and bool(row["archetype"].strip())
            and type(row["games"]) is int
            and row["games"] >= 0
            and all(type(row[k]) in (int, float) and math.isfinite(row[k]) for k in (
                "winrate", "popularity", "turns", "duration_minutes", "climbing_speed",
            ))
            and 0 <= row["winrate"] <= 100
            and 0 <= row["popularity"] <= 100
            and row["turns"] >= 0
            and row["duration_minutes"] >= 0
        )
    except (KeyError, TypeError, OverflowError):
        return False


def _checkpoint_matrix_slice_is_valid(
    item: dict[str, Any],
    spec: SliceSpec,
) -> bool:
    rows = item.get("rows")
    if not isinstance(rows, list):
        return False
    if not rows and not _empty_base_slice_allowed(spec):
        return False
    if any(not isinstance(row, dict) or not _validate_row(row) for row in rows):
        return False
    archetypes = [str(row["archetype"]).strip().casefold() for row in rows]
    if len(archetypes) != len(set(archetypes)):
        return False

    expected_counts = {
        str(min_games): sum(1 for row in rows if int(row["games"]) >= min_games)
        for min_games in MIN_GAMES
    }
    if item.get("row_counts") != expected_counts:
        return False
    quality = item.get("quality")
    if not isinstance(quality, dict):
        return False
    duplicate_rows_merged = quality.get("duplicate_rows_merged")
    duplicate_groups = quality.get("duplicate_groups")
    return (
        _parse_checkpoint_time(item.get("fetched_at")) is not None
        and bool(str(item.get("backend") or "").strip())
        and isinstance(duplicate_rows_merged, int)
        and duplicate_rows_merged >= 0
        and isinstance(duplicate_groups, list)
        and all(isinstance(group, dict) for group in duplicate_groups)
    )


def _checkpoint_current_row_is_valid(
    row: dict[str, Any],
    *,
    format_name: str,
    current_period: str,
) -> bool:
    expected_format_id = int(_FORMAT_QUERY[format_name])
    try:
        return (
            row["format"] == format_name
            and row["format_id"] == expected_format_id
            and bool(str(row["archetype"]).strip())
            and isinstance(row["games"], int)
            and row["games"] >= CURRENT_MIN_GAMES
            and row["winrate"] is not None
            and 0 <= row["winrate"] <= 100
            and row["popularity_pct"] is not None
            and 0 <= row["popularity_pct"] <= 100
            and row["avg_turns"] is not None
            and row["avg_turns"] >= 0
            and row["avg_duration_minutes"] is not None
            and row["avg_duration_minutes"] >= 0
            and row["climbing_speed_stars_per_hour"] is not None
            and row["period"] == current_period
            and row["rank"] == "all"
            and bool(str(row["source_url"]).strip())
            and bool(str(row["archetype_url"]).strip())
            and bool(str(row["decks_url"]).strip())
            and isinstance(row["decks"], list)
        )
    except (KeyError, TypeError):
        return False


def _checkpoint_current_catalog_is_valid(
    *,
    format_name: str,
    current_period: str,
    rows: Any,
    acquisition: Any,
) -> bool:
    if (
        not isinstance(rows, list)
        or not rows
        or any(
            not isinstance(row, dict)
            or not _checkpoint_current_row_is_valid(
                row,
                format_name=format_name,
                current_period=current_period,
            )
            for row in rows
        )
        or not isinstance(acquisition, dict)
    ):
        return False
    acquisition_rows = acquisition.get("rows")
    duplicate_rows_merged = acquisition.get("duplicate_rows_merged")
    duplicate_groups = acquisition.get("duplicate_groups")
    return (
        acquisition.get("format") == format_name
        and bool(str(acquisition.get("backend") or "").strip())
        and isinstance(acquisition.get("request_credits"), (int, float))
        and acquisition["request_credits"] >= 0
        and isinstance(acquisition_rows, int)
        and acquisition_rows >= len(rows)
        and isinstance(duplicate_rows_merged, int)
        and duplicate_rows_merged >= 0
        and isinstance(duplicate_groups, list)
        and all(isinstance(group, dict) for group in duplicate_groups)
    )


def _weighted_value(rows: list[dict[str, Any]], field: str, total_games: int) -> float:
    return round(
        sum(float(row[field]) * int(row["games"]) for row in rows) / total_games,
        6,
    )


def parse_meta_table(page_html: str) -> MetaTableParseResult:
    soup = BeautifulSoup(page_html, "lxml")
    selected = None
    indexes: dict[str, int] = {}
    for table in soup.find_all("table"):
        header_row = table.find("thead") or table.find("tr")
        headers = [
            _header(cell.get_text(" ", strip=True))
            for cell in header_row.find_all("th")
        ]
        candidate = {
            field: headers.index(label)
            for label, field in _REQUIRED_HEADERS.items()
            if label in headers
        }
        if len(candidate) == len(_REQUIRED_HEADERS):
            selected = table
            indexes = candidate
            break
    if selected is None:
        raise HSGuruMetaSchemaError("HSGuru meta table was not found")

    parsed_rows: list[dict[str, Any]] = []
    table_rows = selected.select("tbody tr") or selected.find_all("tr")[1:]
    for row_number, tr in enumerate(table_rows, start=1):
        cell_nodes = tr.find_all(["th", "td"])
        cells = [cell.get_text(" ", strip=True) for cell in cell_nodes]
        if len(cells) <= max(indexes.values()):
            raise HSGuruMetaDataError(
                f"HSGuru meta row {row_number} has missing columns"
            )
        archetype = re.sub(r"\s+", " ", cells[indexes["archetype"]]).strip()
        popularity_cell = cells[indexes["popularity"]]
        games = _games(popularity_cell)
        if not archetype or games is None:
            raise HSGuruMetaDataError(
                f"HSGuru meta row {row_number} has no archetype or game count"
            )
        row = {
            "archetype": archetype,
            "winrate": _number(cells[indexes["winrate"]]),
            "popularity": _number(popularity_cell),
            "games": games,
            "turns": _number(cells[indexes["turns"]]),
            "duration_minutes": _number(cells[indexes["duration_minutes"]]),
            "climbing_speed": _number(cells[indexes["climbing_speed"]]),
        }
        if not _validate_row(row):
            raise HSGuruMetaDataError(
                f"HSGuru meta row {row_number} has invalid statistics"
            )
        archetype_cell = cell_nodes[indexes["archetype"]]
        link = archetype_cell.find("a", href=True)
        parsed_rows.append(
            {
                "row": row,
                "row_number": row_number,
                "source_url": (
                    _canonical_archetype_url(str(link.get("href") or ""))
                    if link
                    else ""
                ),
                "class": _archetype_class(archetype_cell),
            }
        )

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in parsed_rows:
        key = str(item["row"]["archetype"]).casefold()
        grouped.setdefault(key, []).append(item)

    rows: list[dict[str, Any]] = []
    duplicate_groups: list[dict[str, Any]] = []
    duplicate_rows_merged = 0
    for group in grouped.values():
        if len(group) == 1:
            rows.append(group[0]["row"])
            continue

        identities = {(str(item["source_url"]), str(item["class"])) for item in group}
        archetype = str(group[0]["row"]["archetype"])
        missing_identity = any(
            not source_url or not class_name for source_url, class_name in identities
        )
        if len(identities) != 1 or missing_identity:
            rendered = ", ".join(
                f"row {item['row_number']} url={item['source_url'] or 'missing'} "
                f"class={item['class'] or 'missing'}"
                for item in group
            )
            raise HSGuruMetaDataError(
                f"HSGuru meta table contains conflicting identities for "
                f"{archetype}: {rendered}"
            )

        source_url, class_name = next(iter(identities))
        source_rows = [item["row"] for item in group]
        total_games = sum(int(row["games"]) for row in source_rows)
        if total_games <= 0:
            raise HSGuruMetaDataError(
                f"HSGuru duplicate archetype {archetype} has no games"
            )
        merged = {
            "archetype": archetype,
            "winrate": _weighted_value(source_rows, "winrate", total_games),
            "popularity": round(
                sum(float(row["popularity"]) for row in source_rows),
                6,
            ),
            "games": total_games,
            "turns": _weighted_value(source_rows, "turns", total_games),
            "duration_minutes": _weighted_value(
                source_rows,
                "duration_minutes",
                total_games,
            ),
            "climbing_speed": _weighted_value(
                source_rows,
                "climbing_speed",
                total_games,
            ),
        }
        if not _validate_row(merged):
            raise HSGuruMetaDataError(
                f"HSGuru duplicate archetype {archetype} produced invalid merged statistics"
            )
        rows.append(merged)
        duplicate_rows_merged += len(group) - 1
        duplicate_groups.append(
            {
                "archetype": archetype,
                "rows": len(group),
                "games": total_games,
                "class": class_name,
                "source_url": source_url,
            }
        )

    return MetaTableParseResult(
        rows=rows,
        duplicate_groups=duplicate_groups,
        duplicate_rows_merged=duplicate_rows_merged,
    )


def parse_meta_rows(page_html: str) -> list[dict[str, Any]]:
    return parse_meta_table(page_html).rows


def _critical_slice_regression(
    *,
    spec: SliceSpec,
    rows: list[dict[str, Any]],
    cached_dataset: dict[str, Any] | None,
    current_period: str,
) -> str | None:
    source_id = CRITICAL_BASE_SLICE_SOURCE_IDS.get(spec.format)
    if source_id is None or spec.rank != "legend" or spec.period != "past_week":
        return None

    cached_structured = ((cached_dataset or {}).get("data") or {}).get(
        "structured"
    ) or {}
    cached_current_period = str(
        ((cached_structured.get("current_catalog") or {}).get("criteria") or {}).get(
            "period"
        )
        or ""
    )
    if cached_current_period != current_period:
        return None
    previous = next(
        (
            item
            for item in cached_structured.get("slices") or []
            if isinstance(item, dict) and item.get("key") == spec.key
        ),
        None,
    )
    previous_rows = (previous or {}).get("rows")
    if not isinstance(previous_rows, list) or not previous_rows:
        return None

    from .dataset_regression import check_dataset_regression

    source = Source(
        id=source_id,
        url=spec.url,
        site="hsguru",
        category="meta",
    )
    regression, message, _extra = check_dataset_regression(
        source,
        previous_data={
            "url": spec.url,
            "structured": {"type": "meta", "strategies": previous_rows},
        },
        new_data={
            "url": spec.url,
            "structured": {"type": "meta", "strategies": rows},
        },
    )
    return message if regression else None


def _carry_forward_missing_slices(
    *,
    specs: tuple[SliceSpec, ...],
    fresh_slices: list[dict[str, Any]],
    cached_dataset: dict[str, Any] | None,
    errors: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], int]:
    cached_structured = ((cached_dataset or {}).get("data") or {}).get(
        "structured"
    ) or {}
    cached_by_key = {
        str(item.get("key") or ""): item
        for item in cached_structured.get("slices") or []
        if isinstance(item, dict) and item.get("key")
    }
    error_by_key = {
        str(item.get("key") or ""): str(item.get("error") or "") for item in errors
    }
    slices = list(fresh_slices)
    fresh_keys = {str(item.get("key") or "") for item in fresh_slices}
    carried = 0
    cached_fetched_at = str((cached_dataset or {}).get("fetched_at") or "")
    for spec in specs:
        if spec.key in fresh_keys:
            continue
        previous = cached_by_key.get(spec.key)
        if not previous:
            continue
        fallback = deepcopy(previous)
        fallback["fetched_at"] = str(fallback.get("fetched_at") or cached_fetched_at)
        fallback["quality"] = {
            **(
                fallback.get("quality")
                if isinstance(fallback.get("quality"), dict)
                else {}
            ),
            "serving_cached_slice": True,
            "last_refresh_error": error_by_key.get(
                spec.key,
                "slice was not refreshed",
            ),
        }
        slices.append(fallback)
        carried += 1
    slices.sort(key=lambda item: str(item.get("key") or ""))
    return slices, carried


def _carry_forward_current_catalog(
    *,
    current_period: str,
    fresh_rows: list[dict[str, Any]],
    acquisitions: list[dict[str, Any]],
    cached_dataset: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Fill a failed current-format scrape from the same patch snapshot."""
    cached_catalog = (
        ((cached_dataset or {}).get("data") or {}).get("structured") or {}
    ).get("current_catalog", {})
    cached_period = str((cached_catalog.get("criteria") or {}).get("period") or "")
    if cached_period != current_period:
        return fresh_rows, acquisitions, []

    present_formats = {
        str(row.get("format") or "") for row in fresh_rows if isinstance(row, dict)
    }
    rows = list(fresh_rows)
    acquisition_rows = list(acquisitions)
    cached_formats: list[str] = []
    previous_rows = cached_catalog.get("archetypes") or []
    for format_name in FORMATS:
        if format_name in present_formats:
            continue
        carried = [
            deepcopy(row)
            for row in previous_rows
            if isinstance(row, dict) and str(row.get("format") or "") == format_name
        ]
        if not carried:
            continue
        rows.extend(carried)
        cached_formats.append(format_name)
        acquisition_rows.append(
            {
                "format": format_name,
                "backend": "cache",
                "rows": len(carried),
                "period": current_period,
                "serving_cached_catalog": True,
            }
        )
    return rows, acquisition_rows, cached_formats


def resolve_current_patch_period(cached_dataset: dict[str, Any] | None = None) -> str:
    configured = hsguru_current_patch_period()
    if configured:
        return configured
    discovered_period: str | None = None
    try:
        from scripts.seed_hs_manacost_patches import current_patch_version

        version = current_patch_version()
        if re.fullmatch(r"\d+(?:\.\d+){1,3}", version):
            discovered_period = f"patch_{version}"
    except Exception:
        pass
    previous = (
        (((cached_dataset or {}).get("data") or {}).get("structured") or {})
        .get("current_catalog", {})
        .get("criteria", {})
        .get("period")
    )
    cached_period = (
        previous
        if isinstance(previous, str)
        and re.fullmatch(r"patch_\d+(?:\.\d+){1,3}", previous)
        else None
    )
    candidates = [
        period for period in (discovered_period, cached_period) if period is not None
    ]
    if candidates:
        return max(
            candidates,
            key=lambda period: tuple(
                int(part) for part in period.removeprefix("patch_").split(".")
            ),
        )
    raise RuntimeError(
        "Cannot discover the current Hearthstone patch; set HS_HSGURU_PATCH_PERIOD"
    )


def resolve_current_hsguru_period(cached_dataset: dict[str, Any] | None = None) -> str:
    """Resolve the active HSGuru window, including supported named releases."""

    previous = (
        (((cached_dataset or {}).get("data") or {}).get("structured") or {})
        .get("current_catalog", {})
        .get("criteria", {})
        .get("period")
    )
    if isinstance(previous, str) and (previous in CURRENT_NAMED_PERIODS or _BALANCE.fullmatch(previous)):
        return previous
    return resolve_current_patch_period(cached_dataset)


async def _discover_hsguru_patch_period(
    cached_dataset: dict[str, Any] | None,
) -> tuple[str, dict[str, Any] | None]:
    fallback = await asyncio.to_thread(resolve_current_hsguru_period, cached_dataset)
    url = f"{HSGURU_META_URL}?" + urlencode(
        {
            "format": _FORMAT_QUERY["standard"],
            "rank": "all",
            "period": "past_day",
            "min_games": MIN_GAMES[0],
        }
    )
    source = Source(
        id=f"{SOURCE_ID}:patch-discovery",
        url=url,
        site="hsguru",
        category="meta_patch_discovery",
    )
    try:
        result = await scrape_source_with_options(
            source,
            formats=["html"],
            only_main_content=True,
            headers=hsguru_firecrawl_headers(),
            max_age_ms=0,
            wait_ms=3_000,
            timeout_ms=120_000,
        )
    except Exception as exc:
        if phoenix.batch_stop(exc):
            raise
        return fallback, {
            "kind": "patch_discovery",
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
        }
    discovered = patch_periods_from_html(result.html)
    discovered_named = named_periods_from_html(result.html)
    selected_patch = discovered[-1] if discovered else resolve_current_patch_period(cached_dataset)
    balance = active_balance_window(result.html, selected_patch) if discovered else None
    period = balance or next(
        (
            candidate
            for candidate in reversed(CURRENT_NAMED_PERIODS)
            if candidate in discovered_named
        ),
        selected_patch if discovered else fallback,
    )
    return period, {
        "kind": "patch_discovery",
        "backend": result.backend,
        "request_credits": result.request_credits,
        "source_url": url,
        "periods_found": list(discovered),
        "named_periods_found": list(discovered_named),
        "selected_patch_period": selected_patch,
        "selected_period": period,
    }


def _current_catalog_url(format_name: str, period: str) -> str:
    params = {
        "format": _FORMAT_QUERY[format_name],
        "rank": "all",
        "period": period,
        "min_games": CURRENT_MIN_GAMES,
    }
    return f"{HSGURU_META_URL}?{urlencode(params)}"


def _normalize_current_rows(
    rows: list[dict[str, Any]],
    *,
    format_name: str,
    period: str,
    source_url: str,
) -> list[dict[str, Any]]:
    normalized = []
    for row in rows:
        games = int(row.get("games") or 0)
        if games < CURRENT_MIN_GAMES:
            continue
        archetype = str(row.get("archetype") or "").strip()
        normalized.append(
            {
                "format": format_name,
                "format_id": int(_FORMAT_QUERY[format_name]),
                "archetype": archetype,
                "games": games,
                "winrate": row.get("winrate"),
                "popularity_pct": row.get("popularity"),
                "avg_turns": row.get("turns"),
                "avg_duration_minutes": row.get("duration_minutes"),
                "climbing_speed_stars_per_hour": row.get("climbing_speed"),
                "period": period,
                "rank": "all",
                "source_url": source_url,
                "archetype_url": f"https://www.hsguru.com/archetype/{quote(archetype)}",
                "decks_url": (
                    "https://www.hsguru.com/decks?"
                    + urlencode(
                        [
                            ("format", _FORMAT_QUERY[format_name]),
                            ("min_games", str(CURRENT_MIN_GAMES)),
                            ("period", period),
                            ("rank", "all"),
                            ("player_deck_archetype[]", archetype),
                        ]
                    )
                ),
                "decks": [],
            }
        )
    return normalized


def _cached_catalog(
    cached_dataset: dict[str, Any] | None,
    period: str | None,
) -> dict[str, Any]:
    """Return the published catalog for ``period`` (the current one by default)."""
    structured = ((cached_dataset or {}).get("data") or {}).get("structured") or {}
    published = structured.get("period_catalogs") or {}
    if period in CATALOG_PERIODS or (is_patch_period(period) and period in published):
        catalog = published.get(period)
    else:
        catalog = structured.get("current_catalog")
    return catalog if isinstance(catalog, dict) else {}


def enrich_current_rows_with_cached_decks(
    rows: list[dict[str, Any]],
    cached_dataset: dict[str, Any] | None = None,
    *,
    sample_period: str | None = None,
) -> None:
    """Attach locally cached HSGuru builds without spending scrape credits.

    The dedicated deck-catalog job already refreshes Standard and Wild builds.
    Reusing it here keeps the archetype snapshot self-contained while avoiding
    one paid page request per archetype on every matrix refresh.
    """
    effective_sample_period = sample_period or "past_30_days"
    previous_rows = _cached_catalog(cached_dataset, sample_period).get("archetypes", [])
    previous_decks: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in previous_rows if isinstance(previous_rows, list) else []:
        if not isinstance(row, dict):
            continue
        decks = [
            deck
            for deck in row.get("decks") or []
            if isinstance(deck, dict)
            and (
                sample_period is None
                or str(deck.get("sample_period") or "") == effective_sample_period
                or str(deck.get("sample_fallback_for") or "") == effective_sample_period
            )
        ]
        previous_decks[
            (
                str(row.get("format") or ""),
                str(row.get("archetype") or "").casefold(),
            )
        ] = decks

    for row in rows:
        format_name = str(row.get("format") or "")
        archetype = str(row.get("archetype") or "")
        decks = cached_hsguru_catalog_decks(
            archetype,
            format_name,
            "all",
            period=effective_sample_period,
        )
        if not decks:
            decks = previous_decks.get((format_name, archetype.casefold()), [])

        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for deck in decks:
            if not isinstance(deck, dict):
                continue
            deck_code = str(deck.get("deck_code") or "").strip()
            if not deck_code or deck_code in seen:
                continue
            seen.add(deck_code)
            merged.append(
                {
                    **deck,
                    "sample_rank": deck.get("sample_rank") or "all",
                    "sample_period": (
                        deck.get("sample_period") or effective_sample_period
                    ),
                }
            )
        merged.sort(
            key=lambda deck: (
                int(deck.get("games") or 0),
                float(deck.get("win_rate") or 0),
            ),
            reverse=True,
        )
        row["decks"] = merged
        row["deck_count"] = len(merged)
        row["has_decks"] = bool(merged)
        # Where the builds come from, so a consumer can label borrowed ones
        # ("builds of the whole release", "builds from replays").
        windows = {str(deck.get("sample_period") or "") for deck in merged}
        sources = {str(deck.get("sample_source") or "stats") for deck in merged}
        row["decks_period"] = (
            (windows.pop() if len(windows) == 1 else effective_sample_period)
            if merged
            else None
        )
        row["decks_source"] = (
            (sources.pop() if len(sources) == 1 else "mixed") if merged else None
        )
        row["decks_fallback"] = bool(merged) and (
            row["decks_period"] != effective_sample_period
            or row["decks_source"] != "stats"
        )


def _deck_catalog_join(
    period: str, joined_at: str, *, secondary: bool = False
) -> dict[str, Any]:
    suffix = f"_{period}" if secondary else ""
    return {
        "joined_at": joined_at,
        "source_ids": [
            f"hsguru_deck_catalog_{format_name}_all{suffix}" for format_name in FORMATS
        ],
        "sample_rank": "all",
        "sample_period": period,
    }


def build_period_catalog(
    period: str,
    slices: list[dict[str, Any]],
    cached_dataset: dict[str, Any] | None,
    *,
    joined_at: str,
) -> dict[str, Any]:
    """Build an archetype catalog for ``period`` from its all-rank slices."""
    rows: list[dict[str, Any]] = []
    acquisition: list[dict[str, Any]] = []
    by_key = {str(item.get("key") or ""): item for item in slices}
    for format_name in FORMATS:
        key = f"{format_name}|all|{period}|any_player"
        item = by_key.get(key)
        if item is None:
            continue
        rows.extend(
            _normalize_current_rows(
                [row for row in item.get("rows") or [] if isinstance(row, dict)],
                format_name=format_name,
                period=period,
                source_url=str(item.get("source_url") or ""),
            )
        )
        acquisition.append(
            {
                "format": format_name,
                "source_slice": key,
                "fetched_at": item.get("fetched_at"),
                "serving_cached_slice": bool(
                    (item.get("quality") or {}).get("serving_cached_slice")
                ),
            }
        )
    rows.sort(key=lambda row: (row["format"], -int(row["games"]), row["archetype"]))
    enrich_current_rows_with_cached_decks(rows, cached_dataset, sample_period=period)
    return {
        "criteria": {
            "period": period,
            "rank": "all",
            "minimum_games": CURRENT_MIN_GAMES,
            "formats": list(FORMATS),
        },
        "coverage": _current_catalog_coverage(rows),
        "total_archetypes": len(rows),
        "archetypes": rows,
        "acquisition": acquisition,
        "deck_catalog": _deck_catalog_join(period, joined_at, secondary=True),
    }


def _current_catalog_coverage(
    rows: list[dict[str, Any]],
) -> dict[str, dict[str, int]]:
    return {
        format_name: {
            "archetypes": sum(1 for row in rows if row["format"] == format_name),
            "with_decks": sum(
                1
                for row in rows
                if row["format"] == format_name and row.get("has_decks")
            ),
            "decks": sum(
                int(row.get("deck_count") or 0)
                for row in rows
                if row["format"] == format_name
            ),
            "games": sum(
                int(row["games"]) for row in rows if row["format"] == format_name
            ),
        }
        for format_name in FORMATS
    }


def _refresh_current_catalog_deck_join_unlocked() -> dict[str, Any]:
    """Rejoin refreshed deck catalogs into the current archetype snapshot."""
    dataset = load_dataset(SOURCE_ID)
    structured = ((dataset or {}).get("data") or {}).get("structured") or {}
    catalog = structured.get("current_catalog") or {}
    rows = catalog.get("archetypes")
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("Current HSGuru archetype catalog is unavailable")

    sample_period = str((catalog.get("criteria") or {}).get("period") or "unknown")
    enrich_current_rows_with_cached_decks(
        rows,
        dataset,
        sample_period=sample_period,
    )
    joined_at = datetime.now(UTC).isoformat()
    catalog["coverage"] = _current_catalog_coverage(rows)
    catalog["deck_catalog"] = _deck_catalog_join(sample_period, joined_at)
    period_coverage: dict[str, dict[str, dict[str, int]]] = {}
    for period, period_catalog in (structured.get("period_catalogs") or {}).items():
        period_rows = (
            period_catalog.get("archetypes")
            if isinstance(period_catalog, dict)
            else None
        )
        if not isinstance(period_rows, list):
            continue
        enrich_current_rows_with_cached_decks(
            period_rows,
            dataset,
            sample_period=period,
        )
        period_catalog["coverage"] = _current_catalog_coverage(period_rows)
        period_catalog["deck_catalog"] = _deck_catalog_join(
            period, joined_at, secondary=True
        )
        period_coverage[period] = period_catalog["coverage"]
    structured["schema_version"] = max(int(structured.get("schema_version") or 0), 7)
    save_dataset(SOURCE_ID, dataset)
    return {
        "ok": True,
        "joined_at": joined_at,
        "archetypes": len(rows),
        "with_decks": sum(1 for row in rows if row.get("has_decks")),
        "decks": sum(int(row.get("deck_count") or 0) for row in rows),
        "coverage": catalog["coverage"],
        "period_coverage": period_coverage,
    }


def refresh_current_catalog_deck_join() -> dict[str, Any]:
    """Rejoin decks unless the matrix dataset is being refreshed elsewhere."""
    locks = ResourceLockSet(
        [SOURCE_ID],
        metadata={"operation": "refresh_current_catalog_deck_join"},
    )
    try:
        locks.acquire()
    except ResourceLocked as exc:
        return {
            "ok": True,
            "joined": False,
            "source_id": SOURCE_ID,
            **exc.as_outcome(),
        }

    try:
        return _refresh_current_catalog_deck_join_unlocked()
    finally:
        locks.release()


async def _scrape_current_page(
    format_name: str,
    period: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    url = _current_catalog_url(format_name, period)
    source = Source(
        id=f"{SOURCE_ID}:current:{format_name}",
        url=url,
        site="hsguru",
        category="meta_current",
    )
    result = await scrape_source_with_options(
        source,
        formats=["html"],
        only_main_content=True,
        headers=hsguru_firecrawl_headers(),
        max_age_ms=0,
        wait_ms=5_000,
        timeout_ms=120_000,
    )
    parsed = parse_meta_table(result.html)
    if not parsed.rows:
        raise RuntimeError("Provider cascade returned no current-patch meta rows")
    return _normalize_current_rows(
        parsed.rows,
        format_name=format_name,
        period=period,
        source_url=url,
    ), {
        "format": format_name,
        "backend": result.backend,
        "request_credits": result.request_credits,
        "rows": len(parsed.rows),
        "duplicate_rows_merged": parsed.duplicate_rows_merged,
        "duplicate_groups": parsed.duplicate_groups,
    }


def _record_current_history(rows: list[dict[str, Any]], fetched_at: str) -> None:
    from .db import get_db_connection

    conn = get_db_connection()
    try:
        with conn:
            from .product_db import uses_postgres
            if not uses_postgres():
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS hsguru_archetype_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        format TEXT NOT NULL,
                        archetype TEXT NOT NULL,
                        patch TEXT NOT NULL,
                        rank TEXT NOT NULL,
                        recorded_at TEXT NOT NULL,
                        games INTEGER NOT NULL,
                        winrate REAL,
                        popularity_pct REAL,
                        avg_turns REAL,
                        avg_duration_minutes REAL,
                        climbing_speed_stars_per_hour REAL,
                        UNIQUE(format, archetype, patch, rank, recorded_at)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_hsguru_archetype_history_lookup
                    ON hsguru_archetype_history(format, archetype, recorded_at DESC)
                    """
                )
            conn.executemany(
                """
                INSERT INTO hsguru_archetype_history (
                    format, archetype, patch, rank, recorded_at, games, winrate,
                    popularity_pct, avg_turns, avg_duration_minutes,
                    climbing_speed_stars_per_hour
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(format, archetype, patch, rank, recorded_at) DO UPDATE SET
                    games=excluded.games, winrate=excluded.winrate, popularity_pct=excluded.popularity_pct,
                    avg_turns=excluded.avg_turns, avg_duration_minutes=excluded.avg_duration_minutes,
                    climbing_speed_stars_per_hour=excluded.climbing_speed_stars_per_hour
                """,
                [
                    (
                        row["format"],
                        row["archetype"],
                        row["period"],
                        row["rank"],
                        fetched_at,
                        row["games"],
                        row.get("winrate"),
                        row.get("popularity_pct"),
                        row.get("avg_turns"),
                        row.get("avg_duration_minutes"),
                        row.get("climbing_speed_stars_per_hour"),
                    )
                    for row in rows
                ],
            )
    finally:
        conn.close()


async def _default_scrape(spec: SliceSpec) -> FirecrawlScrape:
    source = Source(
        id=f"{SOURCE_ID}:{spec.key}",
        url=spec.url,
        site="hsguru",
        category="meta_matrix_slice",
    )
    return await scrape_source_with_options(
        source,
        formats=["html"],
        only_main_content=True,
        headers=hsguru_firecrawl_headers(),
        max_age_ms=0,
        wait_ms=5_000,
        timeout_ms=120_000,
    )


async def _refresh_hsguru_meta_matrix_unlocked(
    *,
    concurrency: int = 2,
    attempts: int = 3,
    scrape: Callable[[SliceSpec], Awaitable[FirecrawlScrape]] = _default_scrape,
    scrape_current: Callable[
        [str, str],
        Awaitable[tuple[list[dict[str, Any]], dict[str, Any]]],
    ] = _scrape_current_page,
    discover_patch: Callable[
        [dict[str, Any] | None],
        Awaitable[tuple[str, dict[str, Any] | None]],
    ] = _discover_hsguru_patch_period,
    run_context: JobRunContext | None = None,
    deadline_seconds: float = DEFAULT_RUN_DEADLINE_SECONDS,
    economy: bool = False,
) -> dict[str, Any]:
    run = run_context or JobRunContext.start(
        timeout_seconds=deadline_seconds,
        total_slices=0,
        snapshot_writer=AtomicJobRunSnapshotWriter.for_job(SOURCE_ID),
        heartbeat_interval_seconds=30,
    )
    run.heartbeat(phase="patch_discovery")
    fetched_at = datetime.now(UTC).isoformat()
    cached_dataset = _load_refresh_matrix()
    discovery_errors: list[dict[str, str]] = []
    patch_discovery_acquisition: dict[str, Any] | None = None
    try:
        current_period, patch_discovery_acquisition = await discover_patch(
            cached_dataset,
        )
    except Exception as exc:
        if stop := phoenix.batch_stop(exc):
            return _unpublished_matrix(run, cached_dataset, fetched_at, stop)
        current_period = DEFAULT_PATCH_PERIOD
        discovery_errors.append(
            {
                "key": "current|patch-discovery",
                "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            }
        )
    matrix_patch_period = str(
        (patch_discovery_acquisition or {}).get("selected_patch_period") or ""
    )
    if not re.fullmatch(r"patch_\d+(?:\.\d+){1,3}", matrix_patch_period):
        matrix_patch_period = (
            current_period
            if re.fullmatch(r"patch_\d+(?:\.\d+){1,3}", current_period)
            else resolve_current_patch_period(cached_dataset)
        )
    periods = matrix_periods(matrix_patch_period)
    if _BALANCE.fullmatch(current_period):
        # Replace the retired expansion slot rather than increasing the acquisition budget.
        periods = tuple(current_period if p == "black_empire" else p for p in periods)
    specs = iter_slice_specs(periods)
    reused_slices = {}
    if economy:
        reused_slices = _scheduled_reuse(
            specs, cached_dataset, current_period, matrix_patch_period, datetime.now(UTC)
        )
        if (patch_discovery_acquisition or {}).get("error"):
            discovery_errors.append({
                "key": "current|patch-discovery",
                "error": str(patch_discovery_acquisition["error"])[:300],
            })
    due_specs = tuple(spec for spec in specs if spec.key not in reused_slices)
    checkpoint = _load_refresh_checkpoint(
        specs=due_specs,
        current_period=current_period,
        now=datetime.now(UTC),
    )
    checkpoint_started_at = _parse_checkpoint_time((checkpoint or {}).get("started_at"))
    if checkpoint_started_at is not None:
        fetched_at = checkpoint_started_at.isoformat()

    matrix_slices_by_key = {
        str(item["key"]): deepcopy(item)
        for item in (checkpoint or {}).get("matrix_slices") or []
    }
    resumed_slice_keys = set(matrix_slices_by_key)
    current_results_by_format = {
        str(item["format"]): (
            deepcopy(item["rows"]),
            deepcopy(item["acquisition"]),
        )
        for item in (checkpoint or {}).get("current_catalog") or []
    }
    resumed_current_formats = set(current_results_by_format)
    pending_specs = tuple(
        spec for spec in due_specs if spec.key not in matrix_slices_by_key
    )
    pending_current_formats = tuple(
        format_name
        for format_name in FORMATS
        if not economy and format_name not in current_results_by_format
    )
    run.set_total_slices(len(pending_specs) + len(pending_current_formats))
    run.heartbeat(phase="matrix_slices")
    semaphore = asyncio.Semaphore(phoenix.job_concurrency(min(concurrency, 5)))
    stop: phoenix.BatchStop | None = None
    errors: list[dict[str, str]] = list(discovery_errors)
    slice_acquisition: list[dict[str, Any]] = []
    checkpoint_save_failed = False

    def save_progress_checkpoint(*, state: str = "in_progress") -> None:
        nonlocal checkpoint_save_failed
        if checkpoint_save_failed:
            return
        payload = {
            "state": state,
            "schema_version": CHECKPOINT_SCHEMA_VERSION,
            "current_period": current_period,
            "started_at": fetched_at,
            "saved_at": datetime.now(UTC).isoformat(),
            "target_signature": _checkpoint_target_signature(
                due_specs,
                current_period,
            ),
            "targets": _checkpoint_targets(due_specs),
            "matrix_slices": sorted(
                (deepcopy(item) for item in matrix_slices_by_key.values()),
                key=lambda item: str(item.get("key") or ""),
            ),
            "current_catalog": [
                {
                    "format": format_name,
                    "rows": deepcopy(rows),
                    "acquisition": deepcopy(acquisition),
                }
                for format_name, (rows, acquisition) in sorted(
                    current_results_by_format.items()
                )
            ],
        }
        try:
            save_baseline(SOURCE_ID, CHECKPOINT_LABEL, payload)
        except Exception as exc:  # noqa: BLE001 - checkpointing is fail-open
            checkpoint_save_failed = True
            logger.warning(
                "HSGuru matrix checkpoint persistence stopped after %s",
                type(exc).__name__,
            )

    save_progress_checkpoint()

    async def fetch_one(spec: SliceSpec) -> dict[str, Any] | None:
        nonlocal stop
        last_error: Exception | None = None
        started = False
        for attempt in range(1, max(1, attempts) + 1):
            acquisition_id: str | None = None
            try:
                async with semaphore:
                    if stop is not None:
                        if started:
                            run.finish_slice(succeeded=False)
                        return None
                    if not started:
                        if not run.try_start_slice():
                            errors.append(
                                {
                                    "key": spec.key,
                                    "error": (
                                        "JobDeadlineExceeded: run deadline reached "
                                        "before slice start"
                                    ),
                                }
                            )
                            return None
                        started = True
                    elif run.deadline_reached():
                        run.mark_timed_out()
                        last_error = TimeoutError(
                            "run deadline reached before slice retry"
                        )
                        break
                    result = await scrape(spec)
                acquisition_id = (getattr(result, "metadata", None) or {}).get(
                    "labAcquisitionId"
                )
                slice_acquisition.append(
                    {
                        "key": spec.key,
                        "attempt": attempt,
                        "backend": result.backend,
                        "content_length": result.content_length,
                        "firecrawl_credits_used": result.firecrawl_credits_used,
                        "scrape_do_credits_used": result.scrape_do_credits_used,
                    }
                )
                parsed = parse_meta_table(result.html)
                if not parsed.rows and not _empty_base_slice_allowed(spec):
                    raise HSGuruMetaSchemaError(
                        f"HSGuru meta empty table is not allowed for {spec.key}"
                    )
                regression = _critical_slice_regression(
                    spec=spec,
                    rows=parsed.rows,
                    cached_dataset=cached_dataset,
                    current_period=current_period,
                )
                if regression:
                    raise HSGuruMetaDataError(regression)
                item = {
                    "key": spec.key,
                    "format": spec.format,
                    "rank": spec.rank,
                    "period": spec.period,
                    "coin": spec.coin,
                    "source_url": spec.url,
                    "fetched_at": fetched_at,
                    "rows": parsed.rows,
                    "row_counts": {
                        str(min_games): sum(
                            1 for row in parsed.rows if int(row["games"]) >= min_games
                        )
                        for min_games in MIN_GAMES
                    },
                    "backend": result.backend,
                    "quality": {
                        "duplicate_rows_merged": parsed.duplicate_rows_merged,
                        "duplicate_groups": parsed.duplicate_groups,
                    },
                }
                matrix_slices_by_key[spec.key] = item
                await asyncio.to_thread(_record_lab_verdict, acquisition_id, True)
                run.finish_slice(succeeded=True)
                save_progress_checkpoint()
                return item
            except HSGuruMetaDataError as exc:
                last_error = exc
                await asyncio.to_thread(_record_lab_verdict, acquisition_id, False)
                break
            except HSGuruMetaSchemaError as exc:
                last_error = exc
                await asyncio.to_thread(_record_lab_verdict, acquisition_id, False)
                if attempt >= min(max(1, attempts), 2):
                    break
                await asyncio.sleep(min(2 ** (attempt - 1), 4))
            except Exception as exc:
                last_error = exc
                if refusal := phoenix.batch_stop(exc):
                    stop = refusal
                    break
                if attempt < attempts:
                    await asyncio.sleep(min(2 ** (attempt - 1), 4))
        errors.append(
            {
                "key": spec.key,
                "error": f"{type(last_error).__name__}: {str(last_error)[:300]}",
            }
        )
        if started:
            run.finish_slice(succeeded=False)
        return None

    if phoenix.enabled():
        # A single Phoenix tab serves the whole job. Do not start hundreds of
        # detached requests (or their retry timers) after a terminal refusal.
        for spec in pending_specs:
            await fetch_one(spec)
            if stop is not None:
                break
    else:
        await asyncio.gather(*(fetch_one(spec) for spec in pending_specs))
    if stop is not None:
        return _unpublished_matrix(run, cached_dataset, fetched_at, stop)
    fresh_slices = list(matrix_slices_by_key.values())
    fresh_slices.sort(key=lambda item: item["key"])
    slices, cached_slice_count = _carry_forward_missing_slices(
        specs=specs,
        fresh_slices=[*fresh_slices, *reused_slices.values()],
        cached_dataset=cached_dataset,
        errors=errors,
    )
    content_length = sum(
        int(item.get("content_length") or 0) for item in slice_acquisition
    )
    firecrawl_credits_used = sum(
        float(item.get("firecrawl_credits_used") or 0) for item in slice_acquisition
    )
    scrape_do_credits_used = sum(
        int(item.get("scrape_do_credits_used") or 0) for item in slice_acquisition
    )
    current_rows: list[dict[str, Any]] = []
    current_acquisition: list[dict[str, Any]] = []

    async def fetch_current(
        format_name: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
        if not run.try_start_slice():
            errors.append(
                {
                    "key": f"current|{format_name}|{current_period}",
                    "error": (
                        "JobDeadlineExceeded: run deadline reached before "
                        "current-catalog slice start"
                    ),
                }
            )
            return None
        try:
            result = await scrape_current(format_name, current_period)
        except BaseException:
            run.finish_slice(succeeded=False)
            raise
        current_results_by_format[format_name] = deepcopy(result)
        run.finish_slice(succeeded=True)
        save_progress_checkpoint()
        return result

    run.heartbeat(phase="current_catalog")
    try:
        if phoenix.enabled():
            current_results = []
            for name in pending_current_formats:
                try:
                    current_result = await fetch_current(name)
                except Exception as exc:
                    if stop := phoenix.batch_stop(exc):
                        break
                    current_result = exc
                current_results.append(current_result)
        else:
            current_results = await asyncio.gather(
                *(fetch_current(format_name) for format_name in pending_current_formats),
                return_exceptions=True,
            )
        for format_name, result in zip(
            pending_current_formats,
            current_results,
            strict=stop is None,
        ):
            if result is None:
                continue
            if isinstance(result, Exception):
                errors.append(
                    {
                        "key": f"current|{format_name}|{current_period}",
                        "error": f"{type(result).__name__}: {str(result)[:300]}",
                    }
                )
                continue
    except Exception as exc:
        errors.append(
            {
                "key": "current|patch-discovery",
                "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            }
        )
    if stop is not None:
        return _unpublished_matrix(run, cached_dataset, fetched_at, stop)
    for format_name in FORMATS:
        if economy:
            # The catalog request is identical to this matrix request.
            key = f"{format_name}|all|{current_period}|any_player"
            item = matrix_slices_by_key.get(key) or reused_slices.get(key)
            if item is not None:
                rows = _normalize_current_rows(
                    item["rows"], format_name=format_name, period=current_period,
                    source_url=item["source_url"],
                )
                current_rows.extend(rows)
                current_acquisition.append({
                    "format": format_name,
                    "source_slice": key,
                    "fetched_at": item["fetched_at"],
                    "reused_by_cadence": key in reused_slices,
                })
            continue
        result = current_results_by_format.get(format_name)
        if result is None:
            continue
        rows, acquisition = result
        current_rows.extend(deepcopy(rows))
        acquisition_row = deepcopy(acquisition)
        if format_name in resumed_current_formats:
            acquisition_row["resumed_from_checkpoint"] = True
        current_acquisition.append(acquisition_row)
    current_rows, current_acquisition, cached_current_formats = (
        _carry_forward_current_catalog(
            current_period=current_period,
            fresh_rows=current_rows,
            acquisitions=current_acquisition,
            cached_dataset=cached_dataset,
        )
    )
    current_rows.sort(
        key=lambda row: (row["format"], -int(row["games"]), row["archetype"])
    )
    enrich_current_rows_with_cached_decks(
        current_rows,
        cached_dataset,
        sample_period=current_period,
    )
    current_coverage = _current_catalog_coverage(current_rows)
    # Bans, and the patch the run selected while a named release is current.
    # The patch number comes from the run, so a new patch replaces the old
    # catalog without a code change.
    period_catalogs = {
        period: build_period_catalog(
            period,
            slices,
            cached_dataset,
            joined_at=fetched_at,
        )
        for period in (*CATALOG_PERIODS, matrix_patch_period)
        if period in periods and period != current_period
    }
    # A patch window without any all-rank slice rows is not published.
    period_catalogs = {
        period: catalog
        for period, catalog in period_catalogs.items()
        if period in CATALOG_PERIODS or catalog.get("archetypes")
    }
    current_complete = current_period is not None and all(
        current_coverage[name]["archetypes"] > 0 for name in FORMATS
    )
    duplicate_groups: list[dict[str, Any]] = []
    duplicate_rows_merged = 0
    for item in slices:
        quality = item.get("quality") or {}
        duplicate_rows_merged += int(quality.get("duplicate_rows_merged") or 0)
        duplicate_groups.extend(
            {
                "key": item["key"],
                **group,
            }
            for group in quality.get("duplicate_groups") or []
            if isinstance(group, dict)
        )
    for acquisition in current_acquisition:
        duplicate_rows_merged += int(acquisition.get("duplicate_rows_merged") or 0)
        duplicate_groups.extend(
            {
                "key": (
                    f"current|{acquisition.get('format') or 'unknown'}|{current_period}"
                ),
                **group,
            }
            for group in acquisition.get("duplicate_groups") or []
            if isinstance(group, dict)
        )
    firecrawl_credits_used += sum(
        float(item.get("request_credits") or 0)
        for item in current_acquisition
        if item.get("backend") == "firecrawl"
        and not item.get("resumed_from_checkpoint")
    )
    scrape_do_credits_used += sum(
        int(item.get("request_credits") or 0)
        for item in current_acquisition
        if str(item.get("backend") or "").startswith("scrape_do")
        and not item.get("resumed_from_checkpoint")
    )
    if patch_discovery_acquisition:
        backend = str(patch_discovery_acquisition.get("backend") or "")
        request_credits = int(patch_discovery_acquisition.get("request_credits") or 0)
        if backend == "firecrawl":
            firecrawl_credits_used += request_credits
        elif backend.startswith("scrape_do"):
            scrape_do_credits_used += request_credits
    firecrawl_requests = sum(
        1 for item in slice_acquisition if item.get("backend") == "firecrawl"
    ) + sum(
        1
        for item in current_acquisition
        if item.get("backend") == "firecrawl"
        and not item.get("resumed_from_checkpoint")
    )
    if (
        patch_discovery_acquisition
        and patch_discovery_acquisition.get("backend") == "firecrawl"
    ):
        firecrawl_requests += 1
    scrape_do_requests = sum(
        1
        for item in slice_acquisition
        if str(item.get("backend") or "").startswith("scrape_do")
    ) + sum(
        1
        for item in current_acquisition
        if str(item.get("backend") or "").startswith("scrape_do")
        and not item.get("resumed_from_checkpoint")
    )
    if patch_discovery_acquisition and str(
        patch_discovery_acquisition.get("backend") or ""
    ).startswith("scrape_do"):
        scrape_do_requests += 1
    active_backends = {
        str(item.get("backend"))
        for item in [*slice_acquisition, *current_acquisition, *fresh_slices]
        if item.get("backend")
    }
    if patch_discovery_acquisition and patch_discovery_acquisition.get("backend"):
        active_backends.add(str(patch_discovery_acquisition["backend"]))
    dataset_backend = "+".join(sorted(active_backends)) or "cache"
    run.heartbeat(phase="finalizing")
    if run.deadline_reached():
        run.mark_timed_out()
    publishable = (
        len(slices) == len(specs)
        and cached_slice_count == 0
        and current_complete
        and not cached_current_formats
        and not errors
        and not run.timed_out
    )
    # A successful economy publication validates its due slices, not a fully
    # new capture of every slice that was deliberately reused.
    complete = publishable and not economy
    scheduled_targets_complete = economy and publishable
    reused_count = len(reused_slices)
    slices = sorted(slices, key=lambda item: item["key"])
    refresh_window_id = _refresh_window_id(fetched_at)
    failure_reason_code = (
        "timeout" if run.timed_out else "contract" if not publishable else None
    )
    run_state = (
        SourceState.TIMED_OUT
        if run.timed_out
        else SourceState.OK
        if publishable
        else SourceState.PARTIAL
    )
    structured = {
        "type": "hsguru_meta_matrix",
        "schema_version": 9,
        "fetched_at": fetched_at,
        "dimensions": {
            "formats": list(FORMATS),
            "ranks": list(RANKS),
            "periods": list(periods),
            "coins": list(COINS),
            "min_games": list(MIN_GAMES),
        },
        "base_slice_count": len(slices),
        "fresh_base_slice_count": len(fresh_slices),
        "cached_base_slice_count": cached_slice_count,
        "reused_base_slice_count": reused_count,
        "logical_slice_count": len(slices) * len(MIN_GAMES),
        "slices": slices,
        "firecrawl": {
            "requests": firecrawl_requests,
            "credits_used": (
                int(firecrawl_credits_used)
                if firecrawl_credits_used.is_integer()
                else firecrawl_credits_used
            ),
            "content_length": content_length,
        },
        "scrape_do": {
            "requests": scrape_do_requests,
            "credits_used": scrape_do_credits_used,
        },
        "quality": {
            "duplicate_rows_merged": duplicate_rows_merged,
            "duplicate_groups": duplicate_groups,
            "cached_slices": cached_slice_count,
            "cached_current_formats": cached_current_formats,
            "resumed_base_slices": len(resumed_slice_keys),
            "resumed_current_formats": sorted(resumed_current_formats),
            "errors": errors,
        },
        "patch_discovery": patch_discovery_acquisition,
        "current_catalog": {
            "criteria": {
                "period": current_period,
                "rank": "all",
                "minimum_games": CURRENT_MIN_GAMES,
                "formats": list(FORMATS),
            },
            "coverage": current_coverage,
            "total_archetypes": len(current_rows),
            "archetypes": current_rows,
            "acquisition": current_acquisition,
            "deck_catalog": _deck_catalog_join(current_period, fetched_at),
        },
        "period_catalogs": period_catalogs,
    }
    if economy:
        structured["scheduled_economy"] = {
            "short_window_ranks": list(SCHEDULED_SHORT_RANKS),
            "short_window_coins": ["any_player"],
            "other_short_window_hours": 24,
        }
    dataset = {
        "source_id": SOURCE_ID,
        "state": run_state,
        "fetched_at": fetched_at,
        "http_status": 200,
        "final_url": HSGURU_META_URL,
        "content_length": content_length,
        "backend": dataset_backend,
        "data": {"structured": structured},
    }
    if publishable:
        fresh_current_rows = [
            row
            for row in current_rows
            if str(row.get("format") or "") not in cached_current_formats
            and f"{row.get('format')}|all|{current_period}|any_player" not in reused_slices
        ]
        if fresh_current_rows:
            _record_current_history(fresh_current_rows, fetched_at)
        save_dataset(SOURCE_ID, dataset)
    serving_cached = bool(cached_dataset) and not publishable
    save_progress_checkpoint(state="complete" if publishable else "in_progress")
    terminal_phase = (
        str(SourceState.TIMED_OUT)
        if run.timed_out
        else "cadence_complete"
        if scheduled_targets_complete
        else "complete"
        if publishable
        else str(SourceState.PARTIAL)
    )
    run.finalize(phase=terminal_phase)
    save_status(
        SOURCE_ID,
        {
            "source_id": SOURCE_ID,
            "site": "hsguru",
            "category": "meta_matrix",
            "url": HSGURU_META_URL,
            "state": SourceState.OK if serving_cached else run_state,
            "failure_reason_code": failure_reason_code,
            "refresh_window_id": refresh_window_id,
            "fetched_at": (cached_dataset or {}).get("fetched_at") if serving_cached else fetched_at,
            "http_status": 200 if publishable else None,
            "backend": dataset_backend,
            "detail": (
                f"HSGuru matrix timed out: {len(fresh_slices)} fresh + "
                f"{cached_slice_count} cached / {len(specs)} slices; "
                "the last-known-good dataset was preserved."
                if run.timed_out
                else (
                    f"HSGuru matrix: {len(fresh_slices)} fresh + "
                    f"{reused_count} reused by cadence + "
                    f"{cached_slice_count} cached after failure / {len(specs)} slices, "
                    f"{(len(slices) - 0) * len(MIN_GAMES)}/"
                    f"{len(specs) * len(MIN_GAMES)} logical slices."
                )
            ),
            "errors": errors[:20],
            "serving_cached_dataset": serving_cached,
            "cached_after_failure": serving_cached,
            "fresh_candidate_published": complete,
            "effective_state": EFFECTIVE_OK_CACHED if serving_cached else None,
            "last_refresh_state": run_state,
            "last_refresh_at": fetched_at,
            "run_id": run.run_id,
            "timed_out": run.timed_out,
            "job_run": run.snapshot(),
            "firecrawl_requests": firecrawl_requests,
            "scrape_do_requests": scrape_do_requests,
            "firecrawl_credits_used": structured["firecrawl"]["credits_used"],
            "scrape_do_credits_used": scrape_do_credits_used,
            "duplicate_rows_merged": duplicate_rows_merged,
            "duplicate_groups": duplicate_groups[:20],
            # Parser monitoring uses rows_total as its generic record count.
            # One base slice produces one row for every local min-games view.
            "rows_total": len(slices) * len(MIN_GAMES),
            "base_slices": len(slices),
            "fresh_base_slices": len(fresh_slices),
            "resumed_base_slices": len(resumed_slice_keys),
            "cached_base_slices": cached_slice_count,
            "reused_base_slices": reused_count,
            "scheduled_targets_complete": scheduled_targets_complete,
            "cached_slices": cached_slice_count,
            "cached_current_formats": cached_current_formats,
            "resumed_current_formats": sorted(resumed_current_formats),
            "published": publishable,
            "current_catalog_archetypes": len(current_rows),
            "current_catalog_period": current_period,
            "period_catalog_archetypes": {
                period: catalog["total_archetypes"]
                for period, catalog in period_catalogs.items()
            },
        },
    )
    return {
        "ok": publishable,
        "published": publishable,
        "complete": complete,
        "scheduled_targets_complete": scheduled_targets_complete,
        "fresh_candidate_published": complete,
        "state": run_state,
        "failure_reason_code": failure_reason_code,
        "refresh_window_id": refresh_window_id,
        "retryable": not publishable,
        "timed_out": run.timed_out,
        "job_run": run.snapshot(),
        "serving_cached_dataset": serving_cached,
        "source_id": SOURCE_ID,
        "fetched_at": fetched_at,
        "base_slices": len(slices),
        "fresh_base_slices": len(fresh_slices),
        "resumed_base_slices": len(resumed_slice_keys),
        "cached_base_slices": cached_slice_count,
        "reused_base_slices": reused_count,
        "cached_current_formats": cached_current_formats,
        "resumed_current_formats": sorted(resumed_current_formats),
        "logical_slices": len(slices) * len(MIN_GAMES),
        "current_catalog_archetypes": len(current_rows),
        "current_catalog_period": current_period,
        "firecrawl_credits_used": structured["firecrawl"]["credits_used"],
        "scrape_do_credits_used": scrape_do_credits_used,
        "duplicate_rows_merged": duplicate_rows_merged,
        "duplicate_groups": duplicate_groups,
        "content_length": content_length,
        "errors": errors,
    }


def _checkpoint_window_start_for_hard_timeout() -> str | None:
    """Recover the logical refresh start saved by the cancelled coroutine."""
    try:
        checkpoint = load_baseline(SOURCE_ID, CHECKPOINT_LABEL) or {}
    except Exception:  # noqa: BLE001 - timeout reporting must remain fail-open
        return None
    if (
        checkpoint.get("state") != "in_progress"
        or checkpoint.get("schema_version") != CHECKPOINT_SCHEMA_VERSION
    ):
        return None
    saved_at = _parse_checkpoint_time(checkpoint.get("saved_at"))
    started_at = _parse_checkpoint_time(checkpoint.get("started_at"))
    now = datetime.now(UTC)
    if (
        saved_at is None
        or started_at is None
        or now - saved_at > CHECKPOINT_TTL
        or saved_at - now > timedelta(minutes=5)
        or started_at > saved_at
    ):
        return None
    return started_at.isoformat()


def _hard_timeout_outcome(run: JobRunContext) -> dict[str, Any]:
    """Record a terminal timeout without publishing an incomplete dataset."""
    fetched_at = (
        _checkpoint_window_start_for_hard_timeout() or run.started_at.isoformat()
    )
    return _unpublished_matrix(run, _load_refresh_matrix(), fetched_at)


def _unpublished_matrix(
    run: JobRunContext,
    cached_dataset: dict[str, Any] | None,
    fetched_at: str,
    stop: phoenix.BatchStop | None = None,
) -> dict[str, Any]:
    """Report a terminal interruption without rewriting the dataset or checkpoint."""
    refresh_window_id = _refresh_window_id(fetched_at)
    cached_structured: dict[str, Any] = {}
    if isinstance(cached_dataset, dict):
        data = cached_dataset.get("data")
        if isinstance(data, dict) and isinstance(data.get("structured"), dict):
            cached_structured = data["structured"]

    cached_slices_value = cached_structured.get("slices")
    cached_slices = cached_slices_value if isinstance(cached_slices_value, list) else []
    current_catalog_value = cached_structured.get("current_catalog")
    current_catalog = (
        current_catalog_value if isinstance(current_catalog_value, dict) else {}
    )
    current_rows_value = current_catalog.get("archetypes")
    current_rows = current_rows_value if isinstance(current_rows_value, list) else []
    cached_current_formats = sorted(
        {
            str(row.get("format"))
            for row in current_rows
            if isinstance(row, dict) and row.get("format")
        }
    )
    criteria_value = current_catalog.get("criteria")
    criteria = criteria_value if isinstance(criteria_value, dict) else {}
    logical_slices_value = cached_structured.get("logical_slice_count")
    logical_slices = (
        logical_slices_value
        if isinstance(logical_slices_value, int) and logical_slices_value >= 0
        else len(cached_slices) * len(MIN_GAMES)
    )

    state = SourceState.FETCH_ERROR if stop else SourceState.TIMED_OUT
    if stop is None:
        run.mark_timed_out()
    else:
        # The remaining pages never entered the transport or consumed a slot.
        run.skipped_slices = max(0, run.total_slices - run.started_slices)
    run.finalize(phase=str(state))
    snapshot = run.snapshot()
    error = {
        "key": "job",
        "error": stop.reason if stop else "JobDeadlineExceeded: hard run deadline reached",
    }
    serving_cached = bool(cached_dataset)
    observation = (cached_dataset or {}).get("fetched_at")
    if stop is None and not serving_cached and not phoenix.enabled():
        # Legacy consumers still expect the logical window on a cold hard timeout.
        observation = fetched_at
    details = {
        "failure_reason_code": stop.failure if stop else "timeout",
        "timed_out": stop is None,
        **({"stop_reason": stop.reason} if stop else {"timeout_kind": "hard"}),
    }
    status = {
        "source_id": SOURCE_ID,
        "site": "hsguru",
        "category": "meta_matrix",
        "url": HSGURU_META_URL,
        "state": SourceState.OK if serving_cached else state,
        **details,
        "refresh_window_id": refresh_window_id,
        "fetched_at": observation,
        "http_status": None,
        "backend": "cache" if serving_cached else None,
        "detail": (
            f"HSGuru matrix stopped ({stop.reason}). No dataset was published."
            if stop
            else "HSGuru matrix reached its hard run deadline; no incomplete "
            "dataset was published and the last-known-good dataset was "
            "preserved."
        ),
        "errors": [error],
        "serving_cached_dataset": serving_cached,
        "cached_after_failure": serving_cached,
        "fresh_candidate_published": False,
        "effective_state": EFFECTIVE_OK_CACHED if serving_cached else None,
        "last_refresh_state": state,
        "last_refresh_at": run.started_at.isoformat(),
        "run_id": run.run_id,
        "job_run": snapshot,
        "metrics_complete": False,
        "rows_total": logical_slices,
        "base_slices": len(cached_slices),
        "fresh_base_slices": 0,
        "cached_base_slices": len(cached_slices),
        "cached_slices": len(cached_slices),
        "cached_current_formats": cached_current_formats,
        "published": False,
        "current_catalog_archetypes": len(current_rows),
        "current_catalog_period": criteria.get("period"),
    }
    save_status(SOURCE_ID, status)
    return {
        "ok": False,
        "published": False,
        "complete": False,
        "state": state,
        **details,
        "refresh_window_id": refresh_window_id,
        "retryable": stop.retryable if stop else True,
        "job_run": snapshot,
        "serving_cached_dataset": serving_cached,
        "source_id": SOURCE_ID,
        "fetched_at": observation,
        "base_slices": len(cached_slices),
        "fresh_base_slices": 0,
        "cached_base_slices": len(cached_slices),
        "cached_current_formats": cached_current_formats,
        "logical_slices": logical_slices,
        "current_catalog_archetypes": len(current_rows),
        "current_catalog_period": criteria.get("period"),
        "metrics_complete": False,
        "errors": [error],
    }


async def refresh_hsguru_meta_matrix(
    *,
    concurrency: int = 2,
    attempts: int = 3,
    scrape: Callable[[SliceSpec], Awaitable[FirecrawlScrape]] = _default_scrape,
    scrape_current: Callable[
        [str, str],
        Awaitable[tuple[list[dict[str, Any]], dict[str, Any]]],
    ] = _scrape_current_page,
    discover_patch: Callable[
        [dict[str, Any] | None],
        Awaitable[tuple[str, dict[str, Any] | None]],
    ] = _discover_hsguru_patch_period,
    run_context: JobRunContext | None = None,
    deadline_seconds: float = DEFAULT_RUN_DEADLINE_SECONDS,
    scheduled: bool = False,
) -> dict[str, Any]:
    """Refresh the matrix unless another process already owns its resource."""
    locks = ResourceLockSet(
        [SOURCE_ID],
        metadata={"operation": "refresh_hsguru_meta_matrix"},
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

    heartbeat_task: asyncio.Task[None] | None = None
    try:
        run = run_context or JobRunContext.start(
            timeout_seconds=deadline_seconds,
            total_slices=0,
            snapshot_writer=AtomicJobRunSnapshotWriter.for_job(SOURCE_ID),
            heartbeat_interval_seconds=30,
        )
        heartbeat_task = asyncio.create_task(run_periodic_heartbeat(run))
        timeout_scope = asyncio.timeout(run.remaining_seconds())
        try:
            async with timeout_scope:
                return await _refresh_hsguru_meta_matrix_unlocked(
                    concurrency=concurrency,
                    attempts=attempts,
                    scrape=scrape,
                    scrape_current=scrape_current,
                    discover_patch=discover_patch,
                    run_context=run,
                    deadline_seconds=deadline_seconds,
                    economy=scheduled and hsguru_meta_economy_enabled(),
                )
        except TimeoutError:
            if not timeout_scope.expired():
                raise
            return _hard_timeout_outcome(run)
    finally:
        try:
            if heartbeat_task is not None:
                _ = heartbeat_task.cancel()
                heartbeat_results = await asyncio.shield(
                    asyncio.gather(heartbeat_task, return_exceptions=True)
                )
                heartbeat_error = heartbeat_results[0]
                if isinstance(heartbeat_error, Exception) and not isinstance(
                    heartbeat_error, asyncio.CancelledError
                ):
                    logger.warning(
                        "HSGuru matrix heartbeat stopped after %s",
                        type(heartbeat_error).__name__,
                    )
        finally:
            locks.release()
