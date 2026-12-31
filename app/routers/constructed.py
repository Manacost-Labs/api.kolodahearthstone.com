from __future__ import annotations

from functools import partial
from typing import Literal

from anyio import from_thread
from fastapi import APIRouter, HTTPException, Query, Request, Response

from .. import phoenix_deck_pages as listings
from .. import phoenix_transport as phoenix
from ..deck_index import MAX_DECK_OFFSET, read_deck_page
from ..graphql_api.repository import RepositoryUnavailable
from ..hsguru_deck_radar import SOURCE_ID as DECK_RADAR_SOURCE_ID
from ..hsguru_deck_radar import list_deck_radar_events
from ..hsguru_decks import exact_hsguru_decks
from ..public_cache import slice_response
from .models import (
    ApiMeta,
    ArchetypeRow,
    DeckRadarEventRow,
    DeckRow,
    Envelope,
    freshest_timestamp,
    timestamp_is_stale,
)

router = APIRouter(prefix="/v1/constructed", tags=["v1-constructed"])


@router.get(
    "/hsguru-deck",
    response_model=Envelope[list[DeckRow]],
    response_model_exclude_none=True,
)
async def hsguru_deck(
    archetype: str = Query(..., min_length=2, max_length=120),
    format_name: str = Query("standard", pattern="^(standard|wild)$"),
    rank: str = Query(
        "legend", pattern="^(legend|diamond_4to1|top_5k|top_legend|all)$"
    ),
) -> Envelope[list[DeckRow]]:
    try:
        rows = await exact_hsguru_decks(archetype, format_name, rank)
    except Exception as exc:
        if isinstance(exc, phoenix.PhoenixError) and (exc.delay or exc.reason == "overloaded"):
            headers = {"Cache-Control": "no-store"}
            if exc.delay:
                headers["Retry-After"] = str(exc.delay)
            raise HTTPException(
                status_code=503, detail="Deck lookup temporarily unavailable", headers=headers
            ) from exc
        raise HTTPException(
            status_code=502, detail="HSGuru deck lookup failed"
        ) from exc
    if not rows:
        raise HTTPException(
            status_code=404, detail="Exact HSGuru archetype deck not found"
        )
    fetched_at = freshest_timestamp(rows, "updated_at")
    return Envelope(
        data=[DeckRow.model_validate(row) for row in rows],
        meta=ApiMeta(
            source_id="hsguru_decks",
            fetched_at=fetched_at,
            stale=timestamp_is_stale(fetched_at),
            count=len(rows),
            limit=len(rows),
            offset=0,
        ),
    )


@router.get(
    "/decks",
    response_model=Envelope[list[DeckRow]],
    response_model_exclude_none=True,
)
def decks(
    request: Request,
    class_name: str | None = Query(None, min_length=1, max_length=80),
    format_name: str | None = Query(None, min_length=1, max_length=80),
    source_id: str | None = Query(None, min_length=1, max_length=120),
    min_win_rate: float | None = None,
    q: str | None = Query(None, min_length=1, max_length=120),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=MAX_DECK_OFFSET),
    period: Literal["past_day", "past_week", "past_30_days"] | None = None,
    format_alias: str | None = Query(None, alias="format", max_length=80),
    rank: Literal["all"] = "all",
    coin: Literal["any_player"] = "any_player",
    region: Literal["any"] = "any",
    opponent_class: Literal["any"] = "any",
    min_games: int = Query(10, ge=10, le=1_000_000),
    archetype: str | None = Query(None, min_length=1, max_length=120),
    order_by: Literal["newest_deck", "winrate", "total", "duration", "turns", "dust"] = "newest_deck",
    direction: Literal["asc", "desc"] = "desc",
) -> Response:
    """Phoenix supplies Standard/Wild rolling windows. Explicit legacy sources retain their own index."""
    if format_name and format_alias and format_name.lower() != format_alias.lower():
        raise HTTPException(422, detail="Conflicting formats")
    format_name = format_name or format_alias
    fmt = (format_name or "all").lower()
    scoped = period or archetype or min_games != 10 or order_by != "newest_deck" or direction != "desc"
    if source_id == listings.COLLECTION:
        if (scoped or min_win_rate is not None or fmt not in ("all", *listings.FORMATS)
                or any(k in request.query_params for k in ("min_games", "rank", "coin", "region",
                "opponent_class", "player_has_coin", "region[]", "opponent_class[]", "force_fresh"))):
            raise HTTPException(422, detail="Archive supports only format, class, code and pagination")
        try:
            archive = from_thread.run(listings.collection,
                list(listings.FORMATS) if fmt == "all" else [fmt], class_name, q, limit, offset)
        except (RepositoryUnavailable, TimeoutError) as exc:
            raise HTTPException(503, detail="Deck collection unavailable") from exc
        fetched = archive["stamp"].isoformat() if archive["stamp"] else None
        return slice_response(request, {
            "data": archive["items"] or [],
            "meta": ApiMeta(source_id=source_id, count=archive["total"], fetched_at=fetched,
                            stale=timestamp_is_stale(fetched), limit=limit, offset=offset).model_dump(exclude_none=True)
        })
    rolling = source_id == listings.SOURCE or (source_id is None and listings.enabled()
        and fmt in ("all", *listings.FORMATS))
    if rolling:
        if fmt not in ("all", *listings.FORMATS) or any(
            key in request.query_params for key in ("region[]", "player_has_coin", "opponent_class[]", "force_fresh")
        ):
            raise HTTPException(422, detail="Unsupported HSGuru selection")
        period = period or "past_week"
        try:
            page, items = from_thread.run(partial(
                listings.page, formats=list(listings.FORMATS) if fmt == "all" else [fmt],
                period=period, class_name=class_name, min_win_rate=min_win_rate,
                min_games=min_games, q=q, archetype=archetype, order_by=order_by,
                direction=direction, limit=limit, offset=offset,
            ))
        except (RepositoryUnavailable, TimeoutError) as exc:
            raise HTTPException(503, detail="HSGuru deck listing unavailable") from exc
        fetched = page["stamp"].isoformat()
        meta = ApiMeta(source_id=listings.SOURCE, count=page["total"], fetched_at=fetched,
                       stale=timestamp_is_stale(fetched), limit=limit, offset=offset)
        return slice_response(request, {
            "data": [DeckRow.model_validate(item).model_dump(mode="json", by_alias=True, exclude_none=True)
                     for item in items],
            "meta": {**meta.model_dump(exclude_none=True), "period": period, "rank": rank,
                     "coin": coin, "region": region, "opponent_class": opponent_class,
                     "source_empty_positions": page["empty_positions"]},
        })
    if scoped:
        raise HTTPException(422, detail="Rolling filters require HSGuru listings")
    try:
        total, rows = read_deck_page(
            class_name=class_name, format_name=format_name, source_id=source_id,
            min_win_rate=min_win_rate, q=q, limit=limit, offset=offset,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Database query failed") from exc
    fetched_at = freshest_timestamp(rows, "updated_at", "fetched_at")
    result = Envelope[list[DeckRow]](
        data=[DeckRow.model_validate(row) for row in rows],
        meta=ApiMeta(
            source_id=source_id or "multiple",
            fetched_at=fetched_at,
            stale=timestamp_is_stale(fetched_at),
            count=total,
            limit=limit,
            offset=offset,
        ),
    )
    return slice_response(request, result.model_dump(mode="json", by_alias=True, exclude_none=True))


@router.get(
    "/deck-radar",
    response_model=Envelope[list[DeckRadarEventRow]],
    response_model_exclude_none=True,
)
def deck_radar(
    status: Literal["candidate", "confirmed"] | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=10_000),
) -> Envelope[list[DeckRadarEventRow]]:
    """Return exact deckstrings newly observed after the Radar baseline."""
    try:
        payload = list_deck_radar_events(status=status, limit=limit, offset=offset)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Deck Radar database query failed"
        ) from exc
    fetched_at = payload.get("fetched_at")
    return Envelope(
        data=[DeckRadarEventRow.model_validate(row) for row in payload["events"]],
        meta=ApiMeta(
            source_id=DECK_RADAR_SOURCE_ID,
            fetched_at=fetched_at,
            stale=timestamp_is_stale(fetched_at, max_age_hours=2),
            beta=True,
            count=int(payload["total"]),
            limit=limit,
            offset=offset,
        ),
    )


@router.get(
    "/archetypes",
    response_model=Envelope[list[ArchetypeRow]],
    response_model_exclude_none=True,
)
def archetypes(
    class_name: str | None = Query(None, min_length=1, max_length=80),
    q: str | None = Query(None, min_length=1, max_length=120),
    rank_range: str = Query("LEGEND", min_length=1, max_length=80),
    game_type: str = Query("RANKED_STANDARD", min_length=1, max_length=80),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0, le=10_000),
) -> Envelope[list[ArchetypeRow]]:
    from ..hsreplay_archetypes_db import list_archetype_snapshots

    payload = list_archetype_snapshots(
        rank_range=rank_range,
        game_type=game_type,
        class_name=class_name,
        q=q,
        limit=limit,
        offset=offset,
    )
    rows = list(payload.get("archetypes") or [])
    fetched_at = freshest_timestamp(rows, "fetched_at", "as_of_popularity")
    return Envelope(
        data=[ArchetypeRow.model_validate(row) for row in rows],
        meta=ApiMeta(
            source_id="hsreplay_archetypes",
            fetched_at=fetched_at,
            stale=timestamp_is_stale(fetched_at),
            count=int(payload.get("total") or 0),
            limit=limit,
            offset=offset,
        ),
    )
