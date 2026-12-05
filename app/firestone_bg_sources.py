from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Any


STRUCTURED_TYPE = "firestone_bg_snapshot"
FIRESTONE_BG_PERIODS = ("last-patch", "past-three", "past-seven", "all-time")
FIRESTONE_BG_PERCENTILES = (100, 50, 25, 10, 1)
TIMEWARPED_CATALOG_ID = "firestone_bg_timewarped_catalog"
_CDN = "https://static.zerotoheroes.com"
_OVERVIEW = "overview-from-hourly.gz.json"
_STRATEGIES = "/hearthstone/data/battlegrounds-strategies"


@dataclass(frozen=True)
class FirestoneBgFeed:
    path: str
    collections: tuple[tuple[str | None, str | None], ...]
    allow_empty: bool = False


_FEEDS = {
    "heroes": FirestoneBgFeed(
        f"/api/bgs/{{duo}}hero-stats/mmr-{{mmr}}/{{period}}/{_OVERVIEW}",
        (("heroStats", "heroCardId"),),
    ),
    "cards": FirestoneBgFeed(
        f"/api/bgs/card-stats/mmr-{{mmr}}/{{period}}/{_OVERVIEW}",
        (("cardStats", "cardId"),),
    ),
    "compositions": FirestoneBgFeed(
        f"/api/bgs/comp-stats/{{period}}/{_OVERVIEW}",
        (("compStats", "archetype"),),
    ),
    "trinkets": FirestoneBgFeed(
        f"/api/bgs/trinket-stats/{{period}}/{_OVERVIEW}",
        (("trinketStats", "trinketCardId"),),
        allow_empty=True,
    ),
    "quests": FirestoneBgFeed(
        f"/api/bgs/quest-stats/mmr-{{mmr}}/{{period}}/{_OVERVIEW}",
        (("questStats", "questCardId"), ("rewardStats", "rewardCardId")),
        allow_empty=True,
    ),
    "mmr": FirestoneBgFeed(
        "/api/bgs/{duo}hero-stats/{period}/mmr-percentiles.gz.json",
        ((None, "percentile"),),
    ),
    "anomalies": FirestoneBgFeed(
        "/api/bgs/anomalies-list.gz.json",
        ((None, None),),
        allow_empty=True,
    ),
    "leaderboards": FirestoneBgFeed(
        "/api/bgs/{duo}leaderboards/global.gz.json",
        (("leaderboards", "region"),),
    ),
    "perfect_games": FirestoneBgFeed(
        "/api/bgs/bgs-perfect-games.json",
        ((None, None),),
        allow_empty=True,
    ),
    "composition_strategies": FirestoneBgFeed(
        f"{_STRATEGIES}/bgs-comps-strategies.gz.json", ((None, "compId"),),
    ),
    "hero_strategies": FirestoneBgFeed(
        f"{_STRATEGIES}/bgs-hero-strategies.gz.json",
        (("heroes", "cardId"), ("curves", "id")),
    ),
    "trinket_strategies": FirestoneBgFeed(
        f"{_STRATEGIES}/bgs-trinket-strategies.gz.json", ((None, "cardId"),),
    ),
    "timewarped_catalog": FirestoneBgFeed(
        "/data/cards/cards_enUS.gz.json", ((None, "cardId"),),
    ),
}


@dataclass(frozen=True)
class FirestoneBgSlice:
    feed: str
    mode: str | None = None
    period: str | None = None
    mmr: int | None = None

    @property
    def source_id(self) -> str:
        # Reuse the existing PostgreSQL IDs for the Solo three-day series.
        if self.feed == "heroes" and self.mode == "solo" and self.period == "past-three":
            return f"firestone_bg_heroes_mmr_{self.mmr}"

        parts = ["firestone_bg", self.feed]
        if self.mode and self.feed in {"heroes", "mmr", "leaderboards"}:
            parts.append(self.mode)
        if self.mmr is not None:
            parts.extend(("mmr", str(self.mmr)))
        if self.period:
            parts.append(self.period.replace("-", "_"))
        return "_".join(parts)

    @property
    def url(self) -> str:
        return _CDN + _FEEDS[self.feed].path.format(
            duo="duo/" if self.mode == "duos" else "",
            period=self.period,
            mmr=self.mmr,
        )

    @property
    def filters(self) -> dict[str, str | int]:
        return {
            key: value
            for key, value in (
                ("mode", self.mode),
                ("time_period", self.period),
                ("mmr_percentile", self.mmr),
            )
            if value is not None
        }

    @property
    def allows_empty(self) -> bool:
        return _FEEDS[self.feed].allow_empty


def _slices() -> list[FirestoneBgSlice]:
    result = []
    for mode, period, mmr in product(("solo", "duos"), FIRESTONE_BG_PERIODS, FIRESTONE_BG_PERCENTILES):
        result.append(FirestoneBgSlice("heroes", mode, period, mmr))
    for period in FIRESTONE_BG_PERIODS:
        for mmr in FIRESTONE_BG_PERCENTILES:
            result.extend(FirestoneBgSlice(feed, "solo", period, mmr) for feed in ("cards", "quests"))
        result.extend(FirestoneBgSlice(feed, "solo", period) for feed in ("compositions", "trinkets"))
        result.extend(FirestoneBgSlice("mmr", mode, period) for mode in ("solo", "duos"))
    result.extend(FirestoneBgSlice("leaderboards", mode) for mode in ("solo", "duos"))
    result.extend(
        FirestoneBgSlice(feed)
        for feed in (
            "anomalies", "perfect_games", "composition_strategies",
            "hero_strategies", "trinket_strategies", "timewarped_catalog",
        )
    )
    return result


FIRESTONE_BG_SLICES = {item.source_id: item for item in _slices()}
FIRESTONE_BG_SOURCE_IDS = frozenset(FIRESTONE_BG_SLICES)
FIRESTONE_BG_HERO_SOURCE_IDS = frozenset(
    source_id for source_id, spec in FIRESTONE_BG_SLICES.items() if spec.feed == "heroes"
)


def snapshot_from_payload(source_id: str, payload: Any) -> dict[str, Any]:
    spec = FIRESTONE_BG_SLICES[source_id]
    return {
        "type": STRUCTURED_TYPE,
        "source_id": source_id,
        "feed": spec.feed,
        "filters": spec.filters,
        "payload": payload,
    }


def snapshot_rows(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate the provider collections and expose their rows to quality checks."""
    source_id = snapshot.get("source_id")
    spec = FIRESTONE_BG_SLICES.get(source_id) if isinstance(source_id, str) else None
    if spec is None or snapshot.get("feed") != spec.feed or snapshot.get("filters") != spec.filters:
        raise ValueError("Invalid Firestone Battlegrounds snapshot dimensions")

    payload = snapshot.get("payload")
    if isinstance(payload, dict) and payload.get("timePeriod", spec.period) != spec.period:
        raise ValueError("Firestone reported a different time period")
    if isinstance(payload, dict) and spec.mmr is not None and payload.get(
        "mmrPercentile", spec.mmr
    ) != spec.mmr:
        raise ValueError("Firestone reported a different MMR percentile")
    rows = []
    for collection, identity in _FEEDS[spec.feed].collections:
        values = payload if collection is None else (
            payload.get(collection) if isinstance(payload, dict) else None
        )
        if not isinstance(values, list):
            raise ValueError(f"Firestone {collection or spec.feed} must be a list")
        seen: set[str | int] = set()
        for row in values:
            if spec.feed == "anomalies":
                # The provider includes an entry for games without an anomaly.
                if row is None:
                    continue
                if not isinstance(row, str) or not row.strip():
                    raise ValueError("Invalid Firestone anomaly ID")
                rows.append({"id": row})
                continue
            if not isinstance(row, dict) or not row:
                raise ValueError(f"Invalid Firestone {collection or spec.feed} row")
            # Firestone exports a blank template row alongside curated strategies.
            if identity is not None and spec.feed.endswith("_strategies"):
                strategy_id = row.get(identity)
                if isinstance(strategy_id, str) and not strategy_id.strip():
                    continue
            if identity == "percentile":
                percentile = row.get("percentile")
                mmr = row.get("mmr")
                if type(percentile) is not int or percentile not in FIRESTONE_BG_PERCENTILES:
                    raise ValueError("Invalid Firestone MMR percentile")
                if type(mmr) is not int or mmr < 0:
                    raise ValueError("Invalid Firestone MMR cutoff")
            elif identity is not None and not (
                isinstance(row.get(identity), str) and row[identity].strip()
            ):
                raise ValueError(f"Firestone row requires {identity}")
            if identity is not None:
                identifier = row[identity]
                if identifier in seen:
                    raise ValueError(f"Duplicate Firestone {identity}: {identifier}")
                seen.add(identifier)
            if spec.period is not None and row.get("timePeriod", spec.period) != spec.period:
                raise ValueError("Firestone row reports a different time period")
            if spec.mmr is not None and row.get("mmrPercentile", spec.mmr) != spec.mmr:
                raise ValueError("Firestone row reports a different MMR percentile")
            if spec.feed == "leaderboards" and (
                row["region"] not in {"AP", "CN", "EU", "US"}
                or not isinstance(row.get("entries"), list)
            ):
                raise ValueError("Invalid Firestone regional leaderboard")
            rows.append(row)
    if not rows and not spec.allows_empty:
        raise ValueError("Empty Firestone Battlegrounds snapshot")
    return rows
