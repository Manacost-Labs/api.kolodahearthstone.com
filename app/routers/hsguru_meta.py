from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal

from anyio import from_thread
from fastapi import APIRouter, HTTPException, Query, Request

from .. import phoenix_deck_pages as listings
from .. import phoenix_transport as phoenix
from ..graphql_api.repository import RepositoryUnavailable
from ..hsguru_decks import is_patch_period
from ..hsguru_meta_matrix import (
    CATALOG_PERIODS,
    CURRENT_MIN_GAMES,
    MATRIX_STALE_GRACE_HOURS,
    MIN_GAMES,
    PERIODS,
    SOURCE_ID,
    matrix_publication,
    matrix_slice_cadence_hours,
)
from ..storage import load_dataset
from .models import ApiMeta, timestamp_is_stale

router = APIRouter(prefix="/v1/hsguru", tags=["v1-hsguru"])
ANALYSIS_SOURCE_ID = "hsguru_archetype_analysis"

def _published_matrix() -> dict[str, Any] | None:
    if not phoenix.enabled():
        return load_dataset(SOURCE_ID)
    current = matrix_publication()
    return current[1] if current else None


def _publication_flags(dataset: dict[str, Any]) -> dict[str, bool]:
    """The observation may be within its TTL even after a later failed attempt."""
    if not phoenix.enabled():
        return {}
    from ..storage import load_status

    try:
        status = load_status(SOURCE_ID)
    except (OSError, ValueError, RecursionError):
        status = None
    if (
        not isinstance(status, dict)
        or status.get("source_id") != SOURCE_ID
        or status.get("fetched_at") != dataset.get("fetched_at")
    ):
        return {"fresh_candidate_published": False}
    cached = bool(status.get("serving_cached_dataset") or status.get("cached_after_failure"))
    return {
        "serving_cached_dataset": cached,
        "cached_after_failure": cached,
        "fresh_candidate_published": (
            not cached and status.get("state") == "ok" and status.get("last_refresh_state") == "ok"
            and status.get("published") is True and status.get("fresh_candidate_published") is True
        ),
    }


class HsguruMetaSliceMeta(ApiMeta):
    expected_refresh_hours: int | None = None
    stale_after_hours: int | None = None


def _dataset_api_meta(
    *,
    source_id: str,
    fetched_at: str | None,
    dataset_fetched_at: str | None,
    count: int,
    max_age_hours: float,
    limit: int | None = None,
    offset: int | None = None,
) -> dict[str, Any]:
    """Describe both the published dataset and the latest refresh attempt."""
    from ..storage import load_status

    try:
        loaded_status = load_status(source_id)
    except (OSError, TypeError, ValueError, RecursionError):
        loaded_status = None
    status = loaded_status if isinstance(loaded_status, dict) else {}
    strict = source_id == ANALYSIS_SOURCE_ID and phoenix.enabled()
    if strict and status.get("source_id") != source_id:
        status = {}
    status_correlated = bool(
        dataset_fetched_at
        and status.get("fetched_at")
        and str(status.get("fetched_at")) == str(dataset_fetched_at)
    )
    cached_after_failure = bool(
        status.get("cached_after_failure") or status.get("serving_cached_dataset")
    )
    serving_cached_dataset = bool(
        status.get("serving_cached_dataset") or cached_after_failure
    )
    fresh_candidate_published = (
        status_correlated
        and not cached_after_failure
        and (
            status.get("fresh_candidate_published") is True
            or status.get("published") is True
        )
    )
    expired = timestamp_is_stale(fetched_at, max_age_hours=max_age_hours)
    if strict:
        fresh_candidate_published = (
            fresh_candidate_published
            and not expired
            and status.get("published") is True
            and status.get("state") == "ok"
            and status.get("last_refresh_state", "ok") == "ok"
            and status.get("fresh_candidate_published", True) is True
            and not status.get("failure_reason_code")
        )
    return ApiMeta(
        source_id=source_id,
        fetched_at=fetched_at,
        stale=(
            expired
            or cached_after_failure
            or not status_correlated
            or (strict and not fresh_candidate_published)
        ),
        serving_cached_dataset=serving_cached_dataset,
        cached_after_failure=cached_after_failure,
        fresh_candidate_published=fresh_candidate_published,
        count=count,
        limit=limit,
        offset=offset,
    ).model_dump(exclude_none=True)


@router.get("/meta")
def hsguru_meta(
    format_name: Literal["standard", "wild"] = Query("standard", alias="format"),
    rank: Literal[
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
    ] = "all",
    period: str = Query("past_day", min_length=1, max_length=64),
    coin: Literal["any_player", "on_coin", "going_first"] = "any_player",
    min_games: int = Query(100),
) -> dict:
    if min_games not in MIN_GAMES:
        raise HTTPException(status_code=422, detail={"allowed_min_games": MIN_GAMES})
    dataset = _published_matrix()
    if not dataset:
        raise HTTPException(status_code=503, detail="HSGuru meta matrix is not available yet")
    structured = ((dataset.get("data") or {}).get("structured") or {})
    allowed_periods = list(
        (structured.get("dimensions") or {}).get("periods") or PERIODS
    )
    if period not in allowed_periods:
        raise HTTPException(
            status_code=422,
            detail={"allowed_periods": allowed_periods},
        )
    key = "|".join((format_name, rank, period, coin))
    selected = next(
        (item for item in structured.get("slices") or [] if item.get("key") == key),
        None,
    )
    if selected is None:
        raise HTTPException(status_code=503, detail="Requested HSGuru meta slice is unavailable")
    items = [
        row for row in selected.get("rows") or []
        if int(row.get("games") or 0) >= min_games
    ]
    fetched_at = selected.get("fetched_at") or dataset.get("fetched_at") or structured.get("fetched_at")
    discovered_patch = str(
        (structured.get("patch_discovery") or {}).get("selected_period") or ""
    )
    if discovered_patch not in allowed_periods or not discovered_patch.startswith("patch_"):
        discovered_patch = next(
            (
                candidate
                for candidate in reversed(allowed_periods)
                if str(candidate).startswith("patch_")
            ),
            "",
        )
    current_period = str(
        ((structured.get("current_catalog") or {}).get("criteria") or {}).get(
            "period"
        )
        or ""
    )
    if current_period not in allowed_periods:
        current_period = discovered_patch
    economy = structured.get("scheduled_economy")
    expected_refresh_hours = (
        matrix_slice_cadence_hours(
            period,
            current_period=current_period,
            patch_period=discovered_patch,
            rank=rank,
            coin=coin,
        )
        if economy
        else None
    )
    stale_after_hours = (
        expected_refresh_hours + MATRIX_STALE_GRACE_HOURS
        if expected_refresh_hours is not None
        else None
    )
    response_meta = HsguruMetaSliceMeta(
        source_id=SOURCE_ID,
        fetched_at=fetched_at,
        stale=timestamp_is_stale(fetched_at, max_age_hours=stale_after_hours or 36),
        count=len(items),
        expected_refresh_hours=expected_refresh_hours,
        stale_after_hours=stale_after_hours,
        **_publication_flags(dataset),
    ).model_dump(exclude_none=True)
    response_meta.update(
        {
            "available_periods": allowed_periods,
            "current_period": current_period or None,
            "current_patch_period": discovered_patch or None,
        }
    )
    if economy:
        response_meta["scheduled_economy"] = deepcopy(economy)
    return {
        "data": {
            "format": format_name,
            "rank": rank,
            "period": period,
            "coin": coin,
            "min_games": min_games,
            "source_url": selected.get("source_url"),
            "items": deepcopy(items),
        },
        "meta": response_meta,
    }


@router.get("/archetypes")
def hsguru_current_archetypes(
    format_name: Literal["all", "standard", "wild"] = Query("all", alias="format"),
    period: str | None = Query(
        None,
        min_length=1,
        max_length=64,
        description=(
            "Catalog window: the current one by default, or a window listed in "
            "meta.available_periods such as the Bans window or the current patch"
        ),
    ),
    q: str | None = Query(None, min_length=1, max_length=120),
    min_games: int = Query(CURRENT_MIN_GAMES, ge=CURRENT_MIN_GAMES),
    has_decks: bool | None = Query(
        None,
        description="Filter to archetypes with or without cached HSGuru builds",
    ),
    sort: Literal["games", "winrate", "popularity", "name"] = Query("games"),
    order: Literal["asc", "desc"] = Query("desc"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0, le=10_000),
    request: Request = None,
) -> dict[str, Any]:
    rolling = listings.enabled() and period in listings.WINDOWS
    if rolling and request is not None and any(
        key in request.query_params for key in ("region", "region[]", "rank", "coin",
                                                "player_has_coin", "opponent_class", "opponent_class[]")
    ):
        raise HTTPException(422, detail="Only aggregate rolling archetypes are available")
    dataset = _published_matrix() or {}
    if not dataset and not rolling:
        raise HTTPException(status_code=503, detail="HSGuru meta matrix is not available yet")
    structured = ((dataset.get("data") or {}).get("structured") or {})
    current_catalog = structured.get("current_catalog") or {}
    current_period = str((current_catalog.get("criteria") or {}).get("period") or "")
    period_catalogs = {
        name: value
        for name, value in (structured.get("period_catalogs") or {}).items()
        if (name in CATALOG_PERIODS or is_patch_period(name))
        and name != current_period
        and isinstance(value, dict)
    }
    # The patch window has a catalog of its own only while a named release is
    # current; its number is whatever the last matrix run selected.
    current_patch_period = next(
        (name for name in period_catalogs if is_patch_period(name)), None
    )
    available_periods = [name for name in (current_period, *period_catalogs) if name]
    if listings.enabled():
        available_periods.extend(p for p in listings.WINDOWS if p not in available_periods)
    if rolling:
        try:
            catalog = from_thread.run(listings.rolling_catalog, period, format_name)
        except (RepositoryUnavailable, TimeoutError) as exc:
            raise HTTPException(503, detail="Matching meta and deck snapshots unavailable") from exc
    elif period is None or period == current_period:
        catalog = current_catalog
    elif period in period_catalogs:
        catalog = period_catalogs[period]
    else:
        raise HTTPException(
            status_code=422,
            detail={"allowed_periods": available_periods},
        )
    if not catalog.get("archetypes"):
        raise HTTPException(
            status_code=503, detail="Requested HSGuru catalog is unavailable"
        )
    rows = [
        dict(row)
        for row in catalog.get("archetypes") or []
        if isinstance(row, dict)
        and int(row.get("games") or 0) >= min_games
        and (format_name == "all" or row.get("format") == format_name)
        and (q is None or q.casefold() in str(row.get("archetype") or "").casefold())
        and (has_decks is None or bool(row.get("decks")) is has_decks)
    ]
    sort_field = {
        "games": "games",
        "winrate": "winrate",
        "popularity": "popularity_pct",
        "name": "archetype",
    }[sort]

    def sort_key(row: dict[str, Any]) -> tuple[bool, Any]:
        value = row.get(sort_field)
        normalized = str(value).casefold() if sort == "name" else value
        return value is None, normalized if normalized is not None else 0

    rows.sort(key=sort_key, reverse=order == "desc")
    total = len(rows)
    catalog_period = period or current_period
    acquisition_times = [
        item["fetched_at"]
        for item in catalog.get("acquisition") or []
        if item.get("fetched_at")
        and (format_name == "all" or item.get("format") == format_name)
    ]
    fetched_at = (
        min(acquisition_times)
        if acquisition_times
        else dataset.get("fetched_at") or structured.get("fetched_at")
    )
    max_age_hours = 24 if rolling else 36
    if not rolling and structured.get("scheduled_economy"):
        max_age_hours = matrix_slice_cadence_hours(
            catalog_period,
            current_period=current_period,
            patch_period=current_patch_period or "",
        ) + MATRIX_STALE_GRACE_HOURS
    response_meta = ApiMeta(
        source_id="phoenix_hsguru_meta" if rolling else SOURCE_ID,
        fetched_at=fetched_at,
        stale=timestamp_is_stale(fetched_at, max_age_hours=max_age_hours),
        count=total,
        limit=limit,
        offset=offset,
        **({} if rolling else _publication_flags(dataset)),
    ).model_dump(exclude_none=True)
    response_meta.update(
        {
            "available_periods": available_periods,
            "current_period": current_period or None,
            "current_patch_period": current_patch_period,
        }
    )
    return {
        "data": deepcopy(rows[offset : offset + limit]),
        "criteria": deepcopy(catalog.get("criteria")),
        "coverage": deepcopy(catalog.get("coverage")),
        "meta": response_meta,
    }


@router.get("/archetypes/history")
def hsguru_archetype_history(
    archetype: str = Query(..., min_length=1, max_length=120),
    format_name: Literal["standard", "wild"] = Query(..., alias="format"),
    limit: int = Query(180, ge=1, le=1000),
) -> dict[str, Any]:
    from ..db import get_db_connection

    conn = get_db_connection()
    try:
        from ..product_db import uses_postgres
        exists = uses_postgres() or conn.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type='table' AND name='hsguru_archetype_history'
            """
        ).fetchone()
        rows = [] if not exists else [
            dict(row)
            for row in conn.execute(
                """
                SELECT * FROM hsguru_archetype_history
                WHERE format = ? AND archetype = ?
                ORDER BY recorded_at DESC
                LIMIT ?
                """,
                (format_name, archetype, limit),
            ).fetchall()
        ]
    finally:
        conn.close()
    return {
        "data": rows,
        "meta": {
            "source_id": SOURCE_ID,
            "format": format_name,
            "archetype": archetype,
            "count": len(rows),
        },
    }
@router.get("/archetypes/analysis")
def hsguru_archetype_analysis(
    archetype: str = Query(..., min_length=1, max_length=120),
    format_name: Literal["standard", "wild"] = Query(..., alias="format"),
) -> dict[str, Any]:
    if phoenix.enabled():
        from ..hsguru_analysis_publication import lookup

        if not archetype.strip():
            raise HTTPException(status_code=422, detail="A nonblank archetype is required")
        found = lookup(format_name, archetype)
        if found is None:
            raise HTTPException(status_code=503, detail="HSGuru archetype analysis is unavailable")
        dataset_fetched_at, selected = found
    else:
        dataset = load_dataset(ANALYSIS_SOURCE_ID)
        if not dataset:
            raise HTTPException(
                status_code=503,
                detail="HSGuru archetype analysis is not available",
            )
        structured = ((dataset.get("data") or {}).get("structured") or {})
        if structured.get("type") != ANALYSIS_SOURCE_ID:
            raise HTTPException(
                status_code=503,
                detail="HSGuru archetype analysis has an invalid schema",
            )
        selected = next(
            (
                dict(row)
                for row in structured.get("archetypes") or []
                if isinstance(row, dict)
                and row.get("format") == format_name
                and str(row.get("archetype") or "").casefold() == archetype.casefold()
            ),
            None,
        )
        dataset_fetched_at = dataset.get("fetched_at")
    if selected is None:
        raise HTTPException(
            status_code=404,
            detail="Archetype analysis is not available for the requested filters",
        )
    fetched_at = selected.get("updated_at") or dataset_fetched_at
    return {
        "data": selected,
        "meta": _dataset_api_meta(
            source_id=ANALYSIS_SOURCE_ID,
            fetched_at=fetched_at,
            dataset_fetched_at=(
                str(dataset_fetched_at) if dataset_fetched_at is not None else None
            ),
            count=1,
            max_age_hours=36,
        ),
    }
