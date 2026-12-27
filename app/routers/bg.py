from __future__ import annotations

import asyncio
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from .. import bg_minion_freshness as freshness
from ..public_cache import slice_response
from ..sources import SOURCE_BY_ID
from .models import (
    ApiMeta,
    BgHeroCompositionsMeta,
    BgHeroCompositionsRow,
    BgHeroListMeta,
    BgHeroRow,
    BgMinionRow,
    BgMinionStatsDetail,
    BgMinionStatsHistory,
    BgMinionStatsRow,
    BgMinionStatsSlice,
    Envelope,
    MetaEnvelope,
    freshest_timestamp,
    timestamp_is_stale,
)

HERO_DETAILS_SOURCE_ID = "hsreplay_battlegrounds_hero_details"
MINION_CATALOG_MAX_AGE_HOURS = 30  # daily full SQLite rebuild plus delivery margin
MINION_STATS_SOURCE_ID = freshness.STATS_SOURCE
MMR_QUERY = Query(
    "TOP_50_PERCENT",
    description="HSReplay MMR slice: TOP_50_PERCENT, TOP_20_PERCENT or ALL.",
)
PERIOD_QUERY = Query(
    "LAST_7_DAYS",
    description="HSReplay time range: LAST_7_DAYS or CURRENT_BATTLEGROUNDS_PATCH.",
)


router = APIRouter(
    prefix="/v1/bg",
    tags=["v1-battlegrounds"],
    deprecated=True,
)
canonical_router = APIRouter(
    prefix="/v1/battlegrounds",
    tags=["v1-battlegrounds"],
)


HeroListEnvelope = MetaEnvelope[list[BgHeroRow], BgHeroListMeta]
HeroCompositionsEnvelope = MetaEnvelope[
    list[BgHeroCompositionsRow], BgHeroCompositionsMeta
]


@router.get(
    "/heroes",
    response_model=HeroListEnvelope,
    response_model_exclude_none=True,
)
def heroes(
    mode: str = Query("solo", pattern="^(solo|duos)$"),
    q: str | None = Query(None, min_length=1, max_length=120),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0, le=10_000),
) -> HeroListEnvelope:
    from ..hsreplay_bg_hero_details import list_bg_heroes

    payload = list_bg_heroes(mode=mode, q=q)
    all_rows = list(payload.get("heroes") or [])
    rows = all_rows[offset : offset + limit]
    fetched_at = payload.get("fetched_at") or freshest_timestamp(rows, "fetched_at")
    list_source_id = payload.get("list_source_id") or HERO_DETAILS_SOURCE_ID
    details_fetched_at = payload.get("details_fetched_at")
    details_max_age = SOURCE_BY_ID[HERO_DETAILS_SOURCE_ID].stale_hours or 24
    list_source = SOURCE_BY_ID.get(list_source_id)
    list_max_age = (list_source.stale_hours if list_source else None) or 24
    return HeroListEnvelope(
        data=[BgHeroRow.model_validate(row) for row in rows],
        meta=BgHeroListMeta(
            source_id=HERO_DETAILS_SOURCE_ID,
            fetched_at=fetched_at,
            stale=timestamp_is_stale(fetched_at, max_age_hours=list_max_age),
            count=int(payload.get("count") or len(all_rows)),
            limit=limit,
            offset=offset,
            list_fetched_at=payload.get("list_fetched_at"),
            details_fetched_at=details_fetched_at,
            details_stale=timestamp_is_stale(details_fetched_at, max_age_hours=details_max_age),
            list_source_id=list_source_id,
        ),
    )


@canonical_router.get(
    "/heroes/compositions",
    response_model=HeroCompositionsEnvelope,
    summary="Composition statistics of every Battlegrounds hero in one response",
    responses={
        404: {"description": "The hero detail bundle is not cached."},
        422: {"description": "The requested MMR slice is not stored."},
    },
)
async def hero_compositions(
    mmr: str = Query(
        "TOP_50_PERCENT",
        pattern="^[A-Z0-9_]{1,40}$",
        description="HSReplay MMR slice. Only the stored slice (TOP_50_PERCENT) is served.",
    ),
) -> HeroCompositionsEnvelope:
    """Per hero: the games, average placement and placement distribution of each
    composition played with it, from the stored `hsreplay_battlegrounds_hero_details`
    bundle (the `compositions[]` of `/api/bg/heroes/{dbf_id}` without lineups,
    tavern-up and hero-power sections).

    `tribes` holds HearthstoneJSON race keys (`BEAST`, `MECHANICAL`, ...) resolved
    from the composition type of `hsreplay_battlegrounds_compositions`; it is empty
    for a composition that is not a single-tribe build.
    """

    from ..config import stale_dataset_hours
    from ..hsreplay_bg_hero_details import SOURCE_ID, list_bg_hero_compositions
    from ..sources import SOURCE_BY_ID

    payload = await asyncio.to_thread(list_bg_hero_compositions)
    filters = payload.get("filters") or {}
    stored_mmr = str(filters.get("mmr_percentile") or "")
    rows = payload.get("heroes") or []
    if not rows:
        raise HTTPException(
            status_code=404, detail="Battlegrounds hero detail bundle is not cached"
        )
    if mmr != stored_mmr:
        raise HTTPException(
            status_code=422,
            detail=f"Only the stored MMR slice is available: {stored_mmr or 'unknown'}",
        )
    fetched_at = payload.get("fetched_at")
    return HeroCompositionsEnvelope(
        data=[BgHeroCompositionsRow.model_validate(row) for row in rows],
        meta=BgHeroCompositionsMeta(
            source_id=SOURCE_ID,
            fetched_at=fetched_at,
            stale=timestamp_is_stale(
                fetched_at,
                max_age_hours=SOURCE_BY_ID[SOURCE_ID].stale_hours
                or stale_dataset_hours(),
            ),
            count=len(rows),
            mmr=stored_mmr,
            time_range=filters.get("time_range"),
            tribes_source_id=payload.get("tribes_source_id"),
            tribes_fetched_at=payload.get("tribes_fetched_at"),
        ),
    )


@router.head("/minions", include_in_schema=False)
@canonical_router.head("/minions", include_in_schema=False)
@router.get(
    "/minions",
    response_model=Envelope[list[BgMinionRow]],
    response_model_exclude_none=True,
)
def minions(
    request: Request,
    q: str | None = Query(None, min_length=1, max_length=120),
    tavern_tier: int | None = Query(None, ge=1, le=7),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0, le=10_000),
) -> Response:
    from ..hsreplay_bg_minions_db import list_minion_snapshots

    payload = list_minion_snapshots(
        q=q,
        tavern_tier=tavern_tier,
        limit=limit,
        offset=offset,
    )
    rows = list(payload.get("minions") or [])
    fetched_at = freshness.newest(rows)
    envelope = Envelope(
        data=[BgMinionRow.model_validate(row) for row in rows],
        meta=ApiMeta(
            source_id="hsreplay_battlegrounds_minions",
            fetched_at=fetched_at,
            stale=not rows or any(
                freshness.stale(row.get("fetched_at"), hours=MINION_CATALOG_MAX_AGE_HOURS) for row in rows
            ),
            count=int(payload.get("total") or 0),
            limit=limit,
            offset=offset,
        ),
    )
    return slice_response(request, envelope.model_dump(mode="json", exclude_none=True))


canonical_router.add_api_route(
    "/heroes",
    heroes,
    methods=["GET"],
    response_model=HeroListEnvelope,
    response_model_exclude_none=True,
)
canonical_router.add_api_route(
    "/minions",
    minions,
    methods=["GET"],
    response_model=Envelope[list[BgMinionRow]],
    response_model_exclude_none=True,
)


def _stats_response(
    request: Request,
    data: Any,
    snapshots: list[dict[str, Any]],
    *,
    count: int,
    limit: int | None = None,
    offset: int | None = None,
    degraded: bool = False,
    stale: bool,
) -> Response:
    meta = ApiMeta(
        source_id=MINION_STATS_SOURCE_ID,
        fetched_at=freshness.newest(snapshots),
        stale=stale,
        count=count,
        limit=limit,
        offset=offset,
    )
    if freshness.cached_after_failure(snapshots):
        meta.serving_cached_dataset = True
        meta.cached_after_failure = True
        meta.fresh_candidate_published = False
    document = Envelope(data=data, meta=meta).model_dump(mode="json")
    if degraded:
        # Unavailable catalog enrichment must never pin an incomplete body.
        return JSONResponse(document, headers={"Cache-Control": "no-store"})
    return slice_response(request, document)


async def _resolve_minion(value: str) -> int:
    from ..hsreplay_bg_minion_stats import resolve_minion

    dbf_id = await asyncio.to_thread(resolve_minion, value)
    if dbf_id is None:
        raise HTTPException(status_code=404, detail=f"Unknown Battlegrounds minion: {value}")
    return dbf_id


@canonical_router.head("/minions/stats", include_in_schema=False)
@canonical_router.get(
    "/minions/stats",
    response_model=Envelope[list[BgMinionStatsRow]],
    summary="Full HSReplay statistics summary for every Battlegrounds minion",
)
async def minion_stats_list(
    request: Request,
    mmr: str = MMR_QUERY,
    period: str = PERIOD_QUERY,
    tavern_tier: int | None = Query(None, ge=1, le=7),
    sort: str = Query("popularity", pattern="^(popularity|impact|combat_winrate|games_with_minion|tavern_tier)$"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0, le=10_000),
) -> Response:
    from ..hsreplay_bg_minion_stats import (
        catalog_cards,
        list_minion_stats,
        minion_stats_rows,
    )

    try:
        payload = await asyncio.to_thread(
            list_minion_stats,
            mmr=mmr,
            period=period,
            tavern_tier=tavern_tier,
            sort=sort,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    rows: list[dict[str, Any]] = payload["rows"]
    catalog = await catalog_cards([row["dbf_id"] for row in rows])
    data = [
        BgMinionStatsRow.model_validate(row)
        for row in await asyncio.to_thread(minion_stats_rows, rows, catalog)
    ]
    snapshot = payload["snapshot"] or {}
    return await asyncio.to_thread(
        _stats_response, request, data, [snapshot] if snapshot else [],
        count=payload["total"], limit=limit, offset=offset,
        degraded=bool(rows) and not catalog,
        stale=freshness.stale(snapshot.get("fetched_at"), snapshot.get("list_as_of")),
    )


@canonical_router.head("/minions/stats/slices", include_in_schema=False)
@canonical_router.get(
    "/minions/stats/slices",
    response_model=Envelope[list[BgMinionStatsSlice]],
    summary="Stored MMR/time-range slices of minion statistics and their latest snapshot",
)
async def minion_stats_slices(request: Request) -> Response:
    from ..hsreplay_bg_minion_stats import available_slices

    rows = await asyncio.to_thread(available_slices)
    data = [
        BgMinionStatsSlice.model_validate(
            {**row, "stale": freshness.stale(row.get("fetched_at"), row.get("list_as_of"))}
        )
        for row in rows
    ]
    return await asyncio.to_thread(
        _stats_response, request, data, rows, count=len(rows), stale=not data or any(row.stale for row in data),
    )


@canonical_router.head("/minions/{minion}/stats", include_in_schema=False)
@canonical_router.get(
    "/minions/{minion}/stats",
    response_model=Envelope[BgMinionStatsDetail],
    summary="Full HSReplay statistics of one Battlegrounds minion (normal and golden)",
)
async def minion_stats_detail(
    request: Request,
    minion: str = Path(..., min_length=1, max_length=40, description="dbf id or card id, e.g. 104551 or BG28_300"),
    mmr: str = MMR_QUERY,
    period: str = PERIOD_QUERY,
    composition: int = Query(
        0,
        ge=0,
        le=10_000,
        description="Board positions for one composition id; 0 sums every composition like HSReplay.",
    ),
    snapshot_id: int | None = Query(None, ge=1, description="Read an older stored snapshot of the same slice."),
) -> Response:
    from ..hsreplay_bg_minion_stats import catalog_cards, get_minion_stats

    dbf_id = await _resolve_minion(minion)
    catalog = await catalog_cards([dbf_id])
    try:
        payload = await asyncio.to_thread(
            get_minion_stats,
            dbf_id,
            mmr=mmr,
            period=period,
            composition_id=composition,
            snapshot_id=snapshot_id,
            catalog=catalog.get(dbf_id),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if payload is None:
        raise HTTPException(status_code=404, detail="No statistics stored for this minion and slice")
    snapshot = payload["slice"]
    return await asyncio.to_thread(
        _stats_response, request, BgMinionStatsDetail.model_validate(payload), [snapshot],
        count=1, degraded=dbf_id not in catalog,
        stale=freshness.stale(snapshot["fetched_at"], *snapshot["as_of"].values()),
    )


@canonical_router.head("/minions/{minion}/stats/history", include_in_schema=False)
@canonical_router.get(
    "/minions/{minion}/stats/history",
    response_model=Envelope[BgMinionStatsHistory],
    summary="Snapshot history of one minion's normal and golden totals",
)
async def minion_stats_history(
    request: Request,
    minion: str = Path(..., min_length=1, max_length=40),
    mmr: str = MMR_QUERY,
    period: str = PERIOD_QUERY,
    limit: int = Query(90, ge=1, le=1000),
) -> Response:
    from ..hsreplay_bg_minion_stats import get_minion_stats_history

    dbf_id = await _resolve_minion(minion)
    try:
        payload = await asyncio.to_thread(get_minion_stats_history, dbf_id, mmr=mmr, period=period, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    points = payload["points"]
    latest = points[-1] if points else {}
    snapshots = [{
        **latest, "mmr_percentile": payload["mmr_percentile"], "time_range": payload["time_range"],
    }] if latest else []
    return await asyncio.to_thread(
        _stats_response, request, BgMinionStatsHistory.model_validate(payload), snapshots,
        count=len(points), limit=limit,
        stale=freshness.stale(latest.get("fetched_at"), latest.get("as_of")),
    )


def _require_match_library() -> None:
    from ..config import source_operationally_enabled

    if not source_operationally_enabled("firestone_bg_perfect_games"):
        raise HTTPException(status_code=404, detail="Match library is unavailable")


@canonical_router.get("/matches", summary="Search public Battlegrounds match archives")
def battlegrounds_matches(
    hero: str | None = Query(None, pattern=r"^[A-Za-z0-9_]{1,80}$"),
    build: int | None = Query(None, ge=0),
    complete: bool | None = Query(None),
    day: date | None = Query(None),
    patch: str | None = Query(None, min_length=1, max_length=30),
    tribe: str | None = Query(None, pattern=r"^[A-Za-z_]{1,30}$"),
    archetype: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,100}$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=20_000),
) -> dict[str, Any]:
    from ..firestone_bg_match_store import list_matches

    _require_match_library()
    data, total = list_matches(
        hero=hero, build=build, complete=complete, limit=limit, offset=offset,
        day=day.isoformat() if day else None, patch=patch, tribe=tribe.upper() if tribe else None,
        archetype=archetype,
    )
    return {
        "data": data,
        "meta": {"source_id": "firestone_bg_perfect_games", "count": total, "limit": limit, "offset": offset},
    }


@canonical_router.get("/matches/groups", summary="Count Battlegrounds matches by day, patch and final minion type")
def battlegrounds_match_groups(
    day: date | None = Query(None),
    patch: str | None = Query(None, min_length=1, max_length=30),
    tribe: str | None = Query(None, pattern=r"^[A-Za-z_]{1,30}$"),
) -> dict[str, Any]:
    from ..firestone_bg_match_store import group_matches

    _require_match_library()
    data = group_matches(day=day.isoformat() if day else None, patch=patch, tribe=tribe.upper() if tribe else None)
    return {"data": data, "meta": {"count": len(data), "timezone": "Europe/Warsaw"}}


@canonical_router.get("/matches/{review_id}", summary="Get a recorded Battlegrounds match")
def battlegrounds_match(review_id: UUID) -> dict[str, Any]:
    from ..firestone_bg_match_store import get_match

    _require_match_library()
    data = get_match(str(review_id))
    if data is None:
        raise HTTPException(status_code=404, detail="Match is not in the library")
    if data["has_replay"]:
        data["replay_url"] = f"/v1/battlegrounds/matches/{review_id}/replay"
    return {"data": data}


@canonical_router.get("/matches/{review_id}/replay", summary="Download the archived HSReplay ZIP")
def battlegrounds_match_replay(
    review_id: UUID, if_none_match: str | None = Header(None)
) -> Response:
    from ..firestone_bg_match_store import get_replay

    _require_match_library()
    replay = get_replay(str(review_id))
    if replay is None:
        raise HTTPException(status_code=404, detail="Replay is not in the library")
    content, sha256 = replay
    headers = {"ETag": f'"{sha256}"', "Cache-Control": "public, max-age=3600"}
    if if_none_match == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    headers["Content-Disposition"] = f'attachment; filename="firestone-{review_id}.zip"'
    return Response(content, media_type="application/zip", headers=headers)
