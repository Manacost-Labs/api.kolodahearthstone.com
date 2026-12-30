from __future__ import annotations

from datetime import UTC
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from ..graphql_api.repository import RepositoryUnavailable
from ..hsguru_meta_slices import SOURCE_ID, Selection, meta_slice_repository
from .models import ApiMeta, Envelope, timestamp_is_stale

router = APIRouter(prefix="/v1/hsguru", tags=["v1-hsguru"])

SliceFormat = Literal["standard", "wild", "brawl"]
SliceRank = Literal[
    "all",
    "bronze_plat",
    "diamond_4to1",
    "diamond_to_legend",
    "legend",
    "top_5k",
    "top_legend",
    "top_500",
    "top_100",
]
SliceCoin = Literal["any_player", "going_first", "on_coin"]
SliceClass = Literal[
    "any",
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
]
SliceRegion = Literal["any", "EU", "AM", "AP", "CN", "unknown"]
SliceMode = Literal["aggregated", "fresh"]


class MetaSliceItem(BaseModel):
    archetype: str
    winrate: float | None = None
    popularity: float | None = None
    games: int
    turns: float | None = None
    duration_minutes: float | None = None
    climbing_speed: float | None = None


class MetaSliceValue(BaseModel):
    value: str
    available: bool


class MetaSliceDimensions(BaseModel):
    rank: list[MetaSliceValue]
    period: list[MetaSliceValue]
    coin: list[MetaSliceValue]
    opponent_class: list[MetaSliceValue]
    region: list[MetaSliceValue]
    mode: list[MetaSliceValue]


class MetaSlice(BaseModel):
    format: SliceFormat
    rank: SliceRank
    period: str
    coin: SliceCoin
    opponent_class: SliceClass
    region: SliceRegion
    mode: SliceMode
    min_games: int
    available: bool = Field(description="The slice was read and has archetypes.")
    source_url: str | None = None
    items: list[MetaSliceItem]
    dimensions: MetaSliceDimensions


@router.get("/meta/slice", response_model=Envelope[MetaSlice])
async def meta_slice(
    response: Response,
    format: SliceFormat = "standard",
    rank: SliceRank = "diamond_to_legend",
    period: Annotated[
        str,
        Query(
            pattern=r"^[a-z0-9_.]{1,40}$",
            description="Rolling window, `patch_<version>` or a named event.",
        ),
    ] = "past_week",
    coin: SliceCoin = "any_player",
    opponent_class: SliceClass = "any",
    region: SliceRegion = "any",
    mode: Annotated[
        SliceMode, Query(description="Fresh or aggregated data.")
    ] = "aggregated",
    min_games: Annotated[int, Query(ge=10, le=1_000_000)] = 10,
) -> dict[str, Any]:
    """One HSGuru meta slice and the filter values that have data next to it."""
    response.headers["Cache-Control"] = "no-store"
    selection = Selection(
        format=format,
        rank=rank,
        period=period,
        coin=coin,
        opponent_class=opponent_class,
        region=region,
        mode=mode,
    )
    try:
        index = await meta_slice_repository.index()
        stored = index.slices.get(selection)
        rows = (
            await meta_slice_repository.rows(stored.url, min_games)
            if stored is not None and stored.members
            else None
        )
    except RepositoryUnavailable:
        raise HTTPException(503, detail="HSGuru meta slices unavailable") from None
    read = rows or stored
    fetched_at = read.fetched_at.astimezone(UTC).isoformat() if read else None
    items = rows.items if rows else []
    return {
        "data": {
            "format": format,
            "rank": rank,
            "period": period,
            "coin": coin,
            "opponent_class": opponent_class,
            "region": region,
            "mode": mode,
            "min_games": min_games,
            "available": rows is not None,
            "source_url": stored.url if stored else None,
            "items": items,
            "dimensions": index.dimensions(selection),
        },
        "meta": ApiMeta(
            source_id=SOURCE_ID,
            fetched_at=fetched_at,
            stale=timestamp_is_stale(fetched_at),
            count=len(items),
        ),
    }
