"""Paginated views of published Firestone Battlegrounds snapshots."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, Field, JsonValue

from ..config import source_operationally_enabled
from ..firestone_bg_sources import (
    FIRESTONE_BG_PERCENTILES,
    FIRESTONE_BG_SLICES,
    STRUCTURED_TYPE,
    TIMEWARPED_CATALOG_ID,
    FirestoneBgSlice,
)
from ..parser_control import load_resolved_public_dataset
from .models import ApiMeta, MetaEnvelope, timestamp_is_stale

router = APIRouter(
    prefix="/v1/battlegrounds/firestone",
    tags=["v1-battlegrounds"],
)

Feed = Literal[
    "heroes",
    "cards",
    "timewarped-cards",
    "timewarped-catalog",
    "compositions",
    "trinkets",
    "quests",
    "rewards",
    "mmr",
    "anomalies",
    "leaderboards",
    "perfect-games",
    "composition-strategies",
    "hero-strategies",
    "hero-curves",
    "trinket-strategies",
]
Mode = Literal["solo", "duos"]
Period = Literal["last-patch", "past-three", "past-seven", "all-time"]
Percentile = Literal[1, 10, 25, 50, 100]

_CATALOG_FIELDS = "name dbfId type techLevel isBaconPool battlegroundsPremiumDbfId"


@dataclass(frozen=True)
class _View:
    source: str
    collection: str | None
    identity: str = "cardId"
    fields: str = ""
    detail_fields: str = ""
    sample: str | None = None
    placement: str | None = None


_VIEWS: dict[Feed, _View] = {
    "heroes": _View(
        "heroes",
        "heroStats",
        "heroCardId",
        "totalOffered totalPicked conservativePositionEstimate",
        "placementDistribution tribeStats combatWinrate warbandStats",
        "dataPoints",
        "averagePosition",
    ),
    "cards": _View(
        "cards",
        "cardStats",
        fields="averagePlacementOther",
        detail_fields="turnStats",
        sample="totalPlayed",
        placement="averagePlacement",
    ),
    "timewarped-cards": _View(
        "cards",
        "cardStats",
        fields="averagePlacementOther",
        detail_fields="turnStats",
        sample="totalPlayed",
        placement="averagePlacement",
    ),
    "timewarped-catalog": _View("timewarped_catalog", None, fields=_CATALOG_FIELDS),
    "compositions": _View(
        "compositions",
        "compStats",
        "archetype",
        detail_fields="placementDistribution",
        sample="dataPoints",
        placement="averagePlacement",
    ),
    "trinkets": _View(
        "trinkets",
        "trinketStats",
        "trinketCardId",
        fields="pickRate",
        detail_fields="averagePlacementAtMmr pickRateAtMmr",
        sample="dataPoints",
        placement="averagePlacement",
    ),
    "quests": _View(
        "quests",
        "questStats",
        "questCardId",
        fields="averageTurnToComplete completionRate",
        detail_fields="difficultyStats heroStats tribeStats",
        sample="dataPoints",
    ),
    "rewards": _View(
        "quests",
        "rewardStats",
        "rewardCardId",
        detail_fields="heroStats tribeStats",
        sample="dataPoints",
        placement="averagePlacement",
    ),
    "mmr": _View("mmr", None, "percentile", fields="percentile mmr"),
    "anomalies": _View("anomalies", None),
    "leaderboards": _View("leaderboards", "leaderboards", "region"),
    "perfect-games": _View(
        "perfect_games",
        None,
        "reviewId",
        fields="playerCardId buildNumber creationTimestamp gameDurationTurns playerRank bgsCompArchetype",
    ),
    "composition-strategies": _View(
        "composition_strategies",
        None,
        "compId",
        fields="name patchNumber difficulty powerLevel forcedTribes",
        detail_fields="cards tips",
    ),
    "hero-strategies": _View(
        "hero_strategies", "heroes", fields="name", detail_fields="tips"
    ),
    "hero-curves": _View("hero_strategies", "curves", "id", "name", "notes steps"),
    "trinket-strategies": _View(
        "trinket_strategies", None, fields="name", detail_fields="tips"
    ),
}
_SLICED = {"heroes", "cards", "compositions", "trinkets", "quests", "mmr"}
_MMR_IN_URL = {"heroes", "cards", "quests"}
_MMR_IN_ROWS = {"compositions", "trinkets"}
_DUOS = {"heroes", "mmr", "leaderboards"}
_FIRST_WORD = re.compile(r"(.)([A-Z][a-z]+)")
_LAST_WORD = re.compile(r"([a-z0-9])([A-Z])")


class FirestoneRow(BaseModel):
    id: str
    sample_size: int | None = Field(default=None, ge=0)
    average_placement: float | None = None
    metrics: dict[str, JsonValue]


class FirestoneMeta(ApiMeta):
    provider: Literal["firestone"] = "firestone"
    feed: Feed
    mode: Mode | None = None
    period: Period | None = None
    mmr_percentile: Percentile | None = None
    turn: int | None = None
    updated_at: str | None = None
    reference_source_id: str | None = None
    reference_fetched_at: str | None = None
    snapshot_data_points: int | None = Field(default=None, ge=0)


ListResponse = MetaEnvelope[list[FirestoneRow], FirestoneMeta]
DetailResponse = MetaEnvelope[FirestoneRow, FirestoneMeta]


def _resolve_slice(
    view: _View,
    mode: Mode | None,
    period: Period | None,
    mmr: int | None,
    turn: int | None,
) -> FirestoneBgSlice:
    feed = view.source
    if mode is not None and (
        feed not in _SLICED | _DUOS or mode == "duos" and feed not in _DUOS
    ):
        raise HTTPException(422, "Mode is not available for this Firestone feed")
    if period is not None and feed not in _SLICED:
        raise HTTPException(422, "Period is not available for this Firestone feed")
    if mmr is not None and mmr not in FIRESTONE_BG_PERCENTILES:
        raise HTTPException(
            422, "Firestone MMR percentile must be 1, 10, 25, 50 or 100"
        )
    if mmr is not None and feed not in _MMR_IN_URL | _MMR_IN_ROWS:
        raise HTTPException(
            422, "MMR percentile is not available for this Firestone feed"
        )
    if turn is not None and feed != "cards":
        raise HTTPException(422, "Turn filtering is only available for Firestone cards")
    return FirestoneBgSlice(
        feed,
        mode=(mode or "solo") if feed in _SLICED | _DUOS else None,
        period=(period or "last-patch") if feed in _SLICED else None,
        mmr=(mmr or 100) if feed in _MMR_IN_URL else None,
    )


def _snapshot(spec: FirestoneBgSlice) -> tuple[dict[str, Any], Any]:
    source_id = spec.source_id
    if not source_operationally_enabled(source_id):
        raise HTTPException(404, "Firestone Battlegrounds statistics are unavailable")
    dataset = load_resolved_public_dataset(source_id)
    data = dataset.get("data") if isinstance(dataset, dict) else None
    structured = data.get("structured") if isinstance(data, dict) else None
    if (
        source_id not in FIRESTONE_BG_SLICES
        or not isinstance(structured, dict)
        or structured.get("type") != STRUCTURED_TYPE
        or structured.get("source_id") != source_id
        or structured.get("feed") != spec.feed
        or structured.get("filters") != spec.filters
    ):
        raise HTTPException(
            404, {"message": "No published Firestone snapshot", "source_id": source_id}
        )
    return dataset, structured.get("payload")


def _snake(name: str) -> str:
    return _LAST_WORD.sub(r"\1_\2", _FIRST_WORD.sub(r"\1_\2", name)).lower()


def _normalize(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {_snake(k): _normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    return value


def _fields(row: dict[str, Any], fields: str) -> dict[str, JsonValue]:
    return {_snake(key): _normalize(row[key]) for key in fields.split() if key in row}


def _dict_rows(rows: Any) -> list[dict[str, Any]]:
    return (
        [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    )


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _placement(value: Any) -> float | None:
    return float(value) if type(value) in {int, float} and 1 <= value <= 8 else None


def _bucket(row: dict[str, Any], field: str, mmr: int) -> dict[str, Any]:
    return next(
        (entry for entry in _dict_rows(row.get(field)) if entry.get("mmr") == mmr), {}
    )


def _composition_details(row: dict[str, Any], metrics: dict[str, JsonValue]) -> None:
    metrics["placement_by_mmr"] = _normalize(row.get("averagePlacementAtMmr", []))
    heroes = _dict_rows(row.get("heroStats"))
    metrics["hero_stats_all_mmr"] = [
        _fields(hero, "heroCardId dataPoints averagePlacement") for hero in heroes
    ]
    boards = []
    for hero in heroes:
        for item in _dict_rows(hero.get("finalBoards")):
            comp = item.get("finalComp")
            if not isinstance(comp, dict):
                continue
            board = [
                {"card_id": card_id}
                for card in _dict_rows(comp.get("board"))
                if isinstance(card_id := card.get("cardID", card.get("cardId")), str)
            ]
            if board:
                boards.append(
                    {
                        **_fields(hero, "heroCardId"),
                        **_fields(item, "mmr"),
                        **_fields(comp, "turn"),
                        "board": board,
                    }
                )
            if len(boards) == 10:
                break
        if len(boards) == 10:
            break
    metrics["example_boards"] = boards


def _project(
    feed: Feed,
    view: _View,
    item_id: str,
    row: dict[str, Any],
    *,
    detail: bool,
    turn: int | None,
    mmr: int | None,
    catalog: dict[str, Any],
    entry_limit: int = 100,
    entry_offset: int = 0,
) -> FirestoneRow | None:
    selected = row
    if turn is not None:
        selected = next(
            (
                item
                for item in _dict_rows(row.get("turnStats"))
                if item.get("turn") == turn
            ),
            {},
        )
        if not selected:
            return None

    sample_size = _count(selected.get(view.sample)) if view.sample else None
    average_placement = (
        _placement(selected.get(view.placement)) if view.placement else None
    )
    metrics = _fields(selected, view.fields)
    if detail and turn is None:
        metrics.update(_fields(row, view.detail_fields))
    if turn is not None:
        metrics.update(_fields(selected, "turn totalOther"))

    if mmr is not None and view.source in _MMR_IN_ROWS:
        placement = _bucket(row, "averagePlacementAtMmr", mmr)
        sample_size = _count(placement.get("dataPoints"))
        average_placement = _placement(placement.get("placement"))
        if feed == "compositions":
            distribution = _bucket(row, "placementDistributionAtMmr", mmr)
            if detail:
                metrics.pop("placement_distribution", None)
                metrics.update(_fields(distribution, "placementDistribution"))
        else:
            metrics.pop("pick_rate", None)
            metrics.update(_fields(_bucket(row, "pickRateAtMmr", mmr), "pickRate"))

    if feed == "timewarped-cards":
        metrics["card"] = _fields(catalog[item_id], _CATALOG_FIELDS)
    if feed == "compositions" and detail:
        _composition_details(row, metrics)
    if feed == "leaderboards":
        entries = _dict_rows(row.get("entries"))
        metrics["entry_count"] = len(entries)
        if detail:
            metrics["entries"] = [
                _fields(entry, "rank rating")
                for entry in entries[entry_offset : entry_offset + entry_limit]
            ]
            metrics["entry_offset"] = entry_offset
            metrics["entry_limit"] = entry_limit
    if feed == "perfect-games":
        metrics["watch_url"] = (
            f"https://replays.firestoneapp.com/?{urlencode({'reviewId': item_id})}"
        )
    return FirestoneRow(
        id=item_id,
        sample_size=sample_size,
        average_placement=average_placement,
        metrics=metrics,
    )


def _read(
    feed: Feed,
    *,
    mode: Mode | None,
    period: Period | None,
    mmr: int | None,
    turn: int | None,
) -> tuple[_View, list[tuple[str, dict[str, Any]]], dict[str, Any], FirestoneMeta]:
    view = _VIEWS[feed]
    spec = _resolve_slice(view, mode, period, mmr, turn)
    dataset, payload = _snapshot(spec)
    raw_rows = payload
    if view.collection is not None:
        raw_rows = payload.get(view.collection) if isinstance(payload, dict) else None
    if not isinstance(raw_rows, list):
        raise HTTPException(404, "Published Firestone collection is unavailable")

    catalog: dict[str, Any] = {}
    reference_fetched_at = None
    if feed == "timewarped-cards":
        catalog_dataset, reference = _snapshot(
            FIRESTONE_BG_SLICES[TIMEWARPED_CATALOG_ID]
        )
        if isinstance(catalog_dataset.get("fetched_at"), str):
            reference_fetched_at = catalog_dataset["fetched_at"]
        catalog = {
            entry["cardId"]: entry
            for entry in _dict_rows(reference)
            if isinstance(entry.get("cardId"), str)
        }

    if feed == "anomalies" and isinstance(raw_rows, list):
        rows = [
            (value, {})
            for value in raw_rows
            if isinstance(value, str) and value.strip()
        ]
    else:
        rows = [
            (str(row[view.identity]), row)
            for row in _dict_rows(raw_rows)
            if type(row.get(view.identity)) in {str, int}
            and str(row[view.identity]).strip()
        ]
    if feed == "timewarped-cards":
        rows = [(item_id, row) for item_id, row in rows if item_id in catalog]

    upstream = payload if isinstance(payload, dict) else {}
    updated_at = upstream.get("lastUpdateDate")
    updated_at = updated_at if isinstance(updated_at, str) else None
    fetched_at = dataset.get("fetched_at")
    fetched_at = fetched_at if isinstance(fetched_at, str) else None
    meta = FirestoneMeta(
        source_id=spec.source_id,
        feed=feed,
        mode=spec.mode,
        period=spec.period,
        mmr_percentile=spec.mmr if spec.mmr is not None else mmr,
        turn=turn,
        fetched_at=fetched_at,
        updated_at=updated_at,
        reference_source_id=TIMEWARPED_CATALOG_ID
        if feed == "timewarped-cards"
        else None,
        reference_fetched_at=reference_fetched_at,
        count=0,
        stale=timestamp_is_stale(fetched_at)
        or bool(updated_at and timestamp_is_stale(updated_at))
        or (feed == "timewarped-cards" and timestamp_is_stale(reference_fetched_at)),
        snapshot_data_points=_count(upstream.get("dataPoints")),
    )
    return view, rows, catalog, meta


@router.get(
    "/{feed}",
    response_model=ListResponse,
    response_model_exclude_none=True,
    summary="List a published Firestone Battlegrounds feed",
)
def firestone_feed(
    feed: Feed,
    mode: Mode | None = None,
    period: Period | None = None,
    mmr: int | None = None,
    turn: Annotated[int | None, Query(ge=0, le=50)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=20_000)] = 0,
) -> ListResponse:
    view, rows, catalog, meta = _read(
        feed, mode=mode, period=period, mmr=mmr, turn=turn
    )
    if turn is not None:
        rows = [
            (item_id, row)
            for item_id, row in rows
            if any(
                item.get("turn") == turn for item in _dict_rows(row.get("turnStats"))
            )
        ]
    data = [
        projected
        for item_id, row in rows[offset : offset + limit]
        if (
            projected := _project(
                feed,
                view,
                item_id,
                row,
                detail=False,
                turn=turn,
                mmr=mmr,
                catalog=catalog,
            )
        )
        is not None
    ]
    meta.count, meta.limit, meta.offset = len(rows), limit, offset
    return ListResponse(data=data, meta=meta)


@router.get(
    "/{feed}/{item_id}",
    response_model=DetailResponse,
    response_model_exclude_none=True,
    summary="Get details of one row in a published Firestone Battlegrounds feed",
)
def firestone_feed_item(
    feed: Feed,
    item_id: Annotated[str, Path(min_length=1, max_length=120)],
    mode: Mode | None = None,
    period: Period | None = None,
    mmr: int | None = None,
    turn: Annotated[int | None, Query(ge=0, le=50)] = None,
    entry_limit: Annotated[int | None, Query(ge=1, le=200)] = None,
    entry_offset: Annotated[int | None, Query(ge=0, le=20_000)] = None,
) -> DetailResponse:
    if feed != "leaderboards" and (entry_limit is not None or entry_offset is not None):
        raise HTTPException(
            422, "Entry pagination is only available for Firestone leaderboards"
        )
    view, rows, catalog, meta = _read(
        feed, mode=mode, period=period, mmr=mmr, turn=turn
    )
    row = next((row for identity, row in rows if identity == item_id), None)
    data = (
        None
        if row is None
        else _project(
            feed,
            view,
            item_id,
            row,
            detail=True,
            turn=turn,
            mmr=mmr,
            catalog=catalog,
            entry_limit=entry_limit or 100,
            entry_offset=entry_offset or 0,
        )
    )
    if data is None:
        raise HTTPException(
            404, "Item is not present in the selected Firestone snapshot"
        )
    meta.count = 1
    return DetailResponse(data=data, meta=meta)
