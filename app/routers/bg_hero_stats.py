from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response

from ..hsreplay_bg_hero_stats import (
    DEFAULT_LIMIT,
    DEFAULT_MMR,
    DEFAULT_TIME_RANGE,
    MAX_LIMIT,
    MMR_OPTIONS,
    SOURCE_ID,
    TIME_RANGE_OPTIONS,
    SliceNotCollected,
    available_slices,
    list_hero_stats,
)
from .models import (
    ApiMeta,
    BgHeroStatsMeta,
    BgHeroStatsRow,
    BgHeroStatsSlice,
    Envelope,
    MetaEnvelope,
    freshest_timestamp,
)

router = APIRouter(prefix="/v1/battlegrounds", tags=["v1-battlegrounds"])

HeroStatsEnvelope = MetaEnvelope[list[BgHeroStatsRow], BgHeroStatsMeta]


@router.get(
    "/heroes/stats",
    response_model=HeroStatsEnvelope,
    summary="HSReplay statistics of Battlegrounds solo heroes (one MMR/period slice)",
    responses={
        422: {"description": "Unknown mmr, period, sort, limit or offset."},
        503: {"description": "The slice has not been collected yet."},
    },
)
async def hero_stats(
    response: Response,
    mmr: str = Query(
        DEFAULT_MMR, description=f"HSReplay MMR slice: {', '.join(MMR_OPTIONS)}."
    ),
    period: str = Query(
        DEFAULT_TIME_RANGE,
        description=f"HSReplay time range: {', '.join(TIME_RANGE_OPTIONS)}.",
    ),
    sort: Literal[
        "avg_placement", "pick_rate", "top1_rate", "top4_rate", "armor", "tier"
    ] = Query(
        "avg_placement",
        description="avg_placement and tier ascend (best first); the other fields descend.",
    ),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0, le=10_000),
) -> HeroStatsEnvelope:
    try:
        payload = await asyncio.to_thread(
            list_hero_stats,
            mmr=mmr,
            period=period,
            sort=sort,
            limit=limit,
            offset=offset,
        )
    except SliceNotCollected as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Hero statistics for {exc.args[0]} are not collected yet; retry later.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not payload["complete"]:
        # Names come later from the card base: never let an ETag pin this body.
        from ..public_cache import DEGRADED_RESPONSE_HEADER

        response.headers[DEGRADED_RESPONSE_HEADER] = "1"
    slice_ = payload["slice"]
    return HeroStatsEnvelope(
        data=[BgHeroStatsRow.model_validate(row) for row in payload["rows"]],
        meta=BgHeroStatsMeta(
            source_id=SOURCE_ID,
            fetched_at=slice_["fetched_at"],
            stale=slice_["stale"],
            count=payload["total"],
            limit=limit,
            offset=offset,
            mmr=slice_["mmr"],
            period=slice_["period"],
            stats_level=slice_["stats_level"],
        ),
    )


@router.get(
    "/heroes/stats/slices",
    response_model=Envelope[list[BgHeroStatsSlice]],
    summary="Stored MMR/period slices of hero statistics and their freshness",
)
async def hero_stats_slices() -> Envelope[list[BgHeroStatsSlice]]:
    rows = await asyncio.to_thread(available_slices)
    data = [BgHeroStatsSlice.model_validate(row) for row in rows]
    return Envelope(
        data=data,
        meta=ApiMeta(
            source_id=SOURCE_ID,
            fetched_at=freshest_timestamp(rows, "fetched_at"),
            stale=not data or any(row.stale for row in data),
            count=len(data),
        ),
    )
