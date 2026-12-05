from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response

from ..hsreplay_bg_timewarped import (
    DEFAULT_LIMIT,
    DEFAULT_MMR,
    DEFAULT_TIME_RANGE,
    MAX_LIMIT,
    MMR_OPTIONS,
    SOURCE_ID,
    TIME_RANGE_OPTIONS,
    SliceNotCollected,
    available_slices,
    list_timewarped,
)
from .models import (
    ApiMeta,
    BgTimewarpedMeta,
    BgTimewarpedRow,
    BgTimewarpedSlice,
    Envelope,
    MetaEnvelope,
    freshest_timestamp,
)

router = APIRouter(prefix="/v1/battlegrounds", tags=["v1-battlegrounds"])

TimewarpedEnvelope = MetaEnvelope[list[BgTimewarpedRow], BgTimewarpedMeta]


@router.get(
    "/timewarped",
    response_model=TimewarpedEnvelope,
    summary="HSReplay statistics of Battlegrounds timewarped cards (one MMR/period slice)",
)
async def timewarped_cards(
    response: Response,
    mmr: str = Query(
        DEFAULT_MMR, description=f"HSReplay MMR slice: {', '.join(MMR_OPTIONS)}."
    ),
    period: str = Query(
        DEFAULT_TIME_RANGE,
        description=f"HSReplay time range: {', '.join(TIME_RANGE_OPTIONS)}.",
    ),
    timewarp: Literal["minor", "major"] | None = Query(
        None, description="minor (tavern tier 3) or major (tavern tier 5) timewarp."
    ),
    card_type: Literal["minion", "spell"] | None = Query(None),
    sort: Literal[
        "avg_placement", "pick_rate", "popularity", "top1_rate", "games", "tier"
    ] = Query(
        "avg_placement",
        description="avg_placement and tier ascend (best first); the other fields descend.",
    ),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0, le=10_000),
) -> TimewarpedEnvelope:
    try:
        payload = await asyncio.to_thread(
            list_timewarped,
            mmr=mmr,
            period=period,
            timewarp=timewarp,
            card_type=card_type,
            sort=sort,
            limit=limit,
            offset=offset,
        )
    except SliceNotCollected as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Timewarped statistics for {exc.args[0]} are not collected yet; retry later.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not payload["cards_complete"]:
        # Names come later from the card base: never let an ETag pin this body.
        from ..public_cache import DEGRADED_RESPONSE_HEADER

        response.headers[DEGRADED_RESPONSE_HEADER] = "1"
    slice_ = payload["slice"]
    return TimewarpedEnvelope(
        data=[BgTimewarpedRow.model_validate(row) for row in payload["rows"]],
        meta=BgTimewarpedMeta(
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
    "/timewarped/slices",
    response_model=Envelope[list[BgTimewarpedSlice]],
    summary="Stored MMR/period slices of timewarped card statistics and their freshness",
)
async def timewarped_slices() -> Envelope[list[BgTimewarpedSlice]]:
    rows = await asyncio.to_thread(available_slices)
    data = [BgTimewarpedSlice.model_validate(row) for row in rows]
    return Envelope(
        data=data,
        meta=ApiMeta(
            source_id=SOURCE_ID,
            fetched_at=freshest_timestamp(rows, "fetched_at"),
            stale=not data or any(row.stale for row in data),
            count=len(data),
        ),
    )
