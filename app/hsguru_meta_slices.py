"""Read HSGuru meta slices imported by Phoenix, one page of filters at a time.

Phoenix stores every slice under the exact HSGuru URL it was read from:
``phoenix_meta_members`` holds the archetypes of the latest read and
``archetype_meta`` their rows by day. A filter combination that was never read,
or that came back empty, is reported as unavailable instead of being guessed.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, NamedTuple

from .graphql_api.repository import RepositoryUnavailable, get_graphql_repository

SOURCE_ID = "phoenix_hsguru_meta"
INDEX_TTL_SECONDS = 60.0
# After a failed read the next visitors get the answer at once, not after
# another wait for a database that is down.
INDEX_RETRY_SECONDS = 5.0
FETCH_TIMEOUT_SECONDS = 8.0

FORMATS = {"standard": "2", "wild": "1", "brawl": "-1"}
RANKS = (
    "all",
    "bronze_plat",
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
COINS = {"any_player": None, "going_first": "no", "on_coin": "yes"}
CLASSES = (
    "DEATHKNIGHT",
    "DEMONHUNTER",
    "DRUID",
    "HUNTER",
    "MAGE",
    "PALADIN",
    "PRIEST",
    "ROGUE",
    "SHAMAN",
    "WARLOCK",
    "WARRIOR",
)
REGIONS = ("EU", "AM", "AP", "CN", "unknown")
MODES = ("aggregated", "fresh")
ANY = "any"

_FORMAT_NAMES = {value: name for name, value in FORMATS.items()}
_COIN_NAMES = {value: name for name, value in COINS.items()}
_PATCH = re.compile(r"patch_(\d+(?:\.\d+)*)")
# The importer writes one canonical parameter order. Any other URL, including
# several classes or regions at once, is a different slice and is skipped.
_URL = re.compile(
    r"https://www\.hsguru\.com/meta"
    r"\?format=(?P<format>2|1|-1)"
    r"&period=(?P<period>[a-z0-9_.]{1,40})"
    rf"&rank=(?P<rank>{'|'.join(RANKS)})"
    r"&min_games=10"
    r"(?:&player_has_coin=(?P<coin>yes|no))?"
    r"(?P<fresh>&force_fresh=yes)?"
    rf"(?:&opponent_class%5B%5D=(?P<opponent>{'|'.join(CLASSES)}))?"
    rf"(?:&region%5B%5D=(?P<region>{'|'.join(REGIONS)}))?"
)

INDEX_SQL = """
    SELECT url, fetched_at, cardinality(members) AS members
    FROM phoenix_import.phoenix_meta_members
"""
# The importer writes a slice and its rows in one transaction, and one statement
# reads them from one snapshot; `members` lets the caller verify that.
ROWS_SQL = """
    SELECT slice.fetched_at,
           cardinality(slice.members) AS members,
           meta.archetype,
           round(meta.winrate::numeric, 2)::float8 AS winrate,
           round(meta.popularity::numeric, 2)::float8 AS popularity,
           meta.popularity_games AS games,
           round(meta.turns::numeric, 2)::float8 AS turns,
           round(meta.duration::numeric, 2)::float8 AS duration_minutes,
           round(meta.climbing_speed::numeric, 2)::float8 AS climbing_speed
    FROM phoenix_import.phoenix_meta_members AS slice
    JOIN phoenix_import.archetype_meta AS meta
      ON meta.url = slice.url
     AND meta.archetype = ANY(slice.members)
     AND meta.observed_on = (
         SELECT max(latest.observed_on)
         FROM phoenix_import.archetype_meta AS latest
         WHERE latest.url = %(url)s
     )
    WHERE slice.url = %(url)s
    ORDER BY meta.popularity_games DESC, meta.archetype COLLATE "C"
"""


@dataclass(frozen=True, slots=True)
class Selection:
    """One combination of the filters on the HSGuru meta page."""

    format: str = "standard"
    rank: str = "diamond_to_legend"
    period: str = "past_week"
    coin: str = "any_player"
    opponent_class: str = ANY
    region: str = ANY
    mode: str = "aggregated"


ITEM_FIELDS = (
    "archetype",
    "winrate",
    "popularity",
    "games",
    "turns",
    "duration_minutes",
    "climbing_speed",
)

# Fixed dimensions keep the order of the filter; periods are ordered below.
DIMENSIONS: dict[str, tuple[str, ...]] = {
    "rank": RANKS,
    "period": (),
    "coin": tuple(COINS),
    "opponent_class": (ANY, *CLASSES),
    "region": (ANY, *REGIONS),
    "mode": MODES,
}


class StoredSlice(NamedTuple):
    url: str
    fetched_at: datetime
    members: int


class SliceRows(NamedTuple):
    fetched_at: datetime
    items: list[dict[str, Any]]


def parse_url(url: str) -> Selection | None:
    match = _URL.fullmatch(url)
    if match is None:
        return None
    return Selection(
        format=_FORMAT_NAMES[match["format"]],
        rank=match["rank"],
        period=match["period"],
        coin=_COIN_NAMES[match["coin"]],
        opponent_class=match["opponent"] or ANY,
        region=match["region"] or ANY,
        mode="fresh" if match["fresh"] else "aggregated",
    )


def period_order(period: str) -> tuple[int, tuple[int, ...], str]:
    """Rolling windows first, then named events, then patches from the newest."""
    if period in ROLLING_PERIODS:
        return (0, (ROLLING_PERIODS.index(period),), period)
    patch = _PATCH.fullmatch(period)
    if patch is None:
        return (1, (), period)
    parts = [int(part) for part in patch[1].split(".")]
    padded = (parts + [0] * 4)[:4]
    return (2, tuple(-part for part in padded), period)


class SliceIndex:
    """Which filter combinations have rows, by format and dimension."""

    def __init__(self, rows: Iterable[Mapping[str, Any]]) -> None:
        self.slices: dict[Selection, StoredSlice] = {}
        self._values: dict[str, dict[str, set[str]]] = {}
        for row in rows:
            selection = parse_url(row["url"])
            if selection is None:
                continue
            stored = StoredSlice(row["url"], row["fetched_at"], row["members"])
            self.slices[selection] = stored
            if stored.members:
                values = self._values.setdefault(
                    selection.format, {name: set() for name in DIMENSIONS}
                )
                for name in DIMENSIONS:
                    values[name].add(getattr(selection, name))

    def has_rows(self, selection: Selection) -> bool:
        stored = self.slices.get(selection)
        return stored is not None and stored.members > 0

    def dimensions(self, selection: Selection) -> dict[str, list[dict[str, Any]]]:
        """Values seen in this format; available with the other filters as chosen."""
        values = self._values.get(selection.format, {})
        result = {}
        for name, order in DIMENSIONS.items():
            seen = values.get(name, set())
            ordered = (
                [value for value in order if value in seen]
                if order
                else sorted(seen, key=period_order)
            )
            result[name] = [
                {
                    "value": value,
                    "available": self.has_rows(replace(selection, **{name: value})),
                }
                for value in ordered
            ]
        return result


class MetaSliceRepository:
    def __init__(self) -> None:
        self._index: SliceIndex | None = None
        self._loaded_at = 0.0
        self._retry_at = 0.0
        self._loading: asyncio.Task[SliceIndex] | None = None

    async def _fetch(
        self, query: str, params: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        try:
            async with asyncio.timeout(FETCH_TIMEOUT_SECONDS):
                pool = await get_graphql_repository()._get_pool()
                async with pool.connection() as connection, connection.cursor() as cur:
                    await cur.execute(query, params)
                    return await cur.fetchall()
        except RepositoryUnavailable:
            raise
        except Exception as exc:
            raise RepositoryUnavailable("HSGuru meta slices unavailable") from exc

    async def _load(self) -> SliceIndex:
        # Tens of thousands of URLs are parsed, so keep it off the event loop.
        return await asyncio.to_thread(SliceIndex, await self._fetch(INDEX_SQL))

    def _finish(self, task: asyncio.Task[SliceIndex]) -> None:
        self._loading = None
        now = time.monotonic()
        if task.cancelled() or task.exception() is not None:
            self._retry_at = now + INDEX_RETRY_SECONDS
            return
        self._index = task.result()
        self._loaded_at = now

    async def index(self) -> SliceIndex:
        """The current list of slices; concurrent callers share one read."""
        if self._loading is None:
            now = time.monotonic()
            if self._index is not None and now - self._loaded_at < INDEX_TTL_SECONDS:
                return self._index
            if now < self._retry_at:
                raise RepositoryUnavailable("HSGuru meta slices unavailable")
            self._loading = asyncio.create_task(self._load())
            self._loading.add_done_callback(self._finish)
        # A visitor who leaves must not cancel the read for the others.
        return await asyncio.shield(self._loading)

    async def rows(self, url: str, min_games: int) -> SliceRows | None:
        """Rows of one slice, or None when it has none.

        `fetched_at` comes with the rows: the index may be a minute older. A
        slice that lost some of its members is an error, not a smaller table.
        """
        rows = await self._fetch(ROWS_SQL, {"url": url})
        if not rows:
            return None
        if len(rows) != rows[0]["members"]:
            raise RepositoryUnavailable("HSGuru meta slice is incomplete")
        return SliceRows(
            fetched_at=rows[0]["fetched_at"],
            items=[
                {name: row[name] for name in ITEM_FIELDS}
                for row in rows
                if (row["games"] or 0) >= min_games
            ],
        )


meta_slice_repository = MetaSliceRepository()
