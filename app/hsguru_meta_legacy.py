"""Publish an explicitly scoped legacy Meta view from a validated matrix slice."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .hsguru_meta_matrix import (
    RANKS,
    SLICE_QUERY_MIN_GAMES,
    SOURCE_ID,
    _parse_checkpoint_time,
    iter_slice_specs,
    matrix_slice_cadence_hours,
    validated_published_slice,
)
from .post_patch_policy import HSGURU_EARLY_SOURCE_IDS
from .source_state import SourceState
from .sources import Source
from .structured import build_structured

BACKEND = "hsguru_meta_matrix_projection"
HEADERS = ("Archetype", "Winrate↓", "Popularity", "Turns", "Duration", "Climbing Speed")


def legacy_meta_scope(source: Source) -> tuple[str, str, str, int] | None:
    if (
        source.site != "hsguru"
        or source.category != "meta"
        or source.id not in HSGURU_EARLY_SOURCE_IDS
    ):
        return None
    url = urlsplit(source.url)
    if (url.scheme, url.netloc, url.path) != ("https", "www.hsguru.com", "/meta"):
        return None
    params = parse_qs(url.query, keep_blank_values=True)
    # Omitted periods or thresholds are upstream defaults, not exact matches.
    if params.keys() != {"format", "rank", "period", "min_games"} or any(
        len(values) != 1 for values in params.values()
    ):
        return None
    format_name = {"2": "standard", "1": "wild"}.get(params["format"][0])
    rank, period = params["rank"][0], params["period"][0]
    try:
        minimum = int(params["min_games"][0])
    except ValueError:
        return None
    if (
        not format_name
        or rank not in RANKS
        or not period
        or minimum < SLICE_QUERY_MIN_GAMES
    ):
        return None
    return format_name, rank, period, minimum


def _project_slice(
    source: Source, matrix: dict[str, Any] | None, now: datetime
) -> tuple[dict[str, Any], str, str, bool] | None:
    scope = legacy_meta_scope(source)
    if scope is None or not matrix or matrix.get("source_id") != SOURCE_ID:
        return None
    format_name, rank, period, minimum = scope
    structured = (matrix.get("data") or {}).get("structured") or {}
    if (
        matrix.get("state") != SourceState.OK
        or structured.get("type") != SOURCE_ID
        or period not in (structured.get("dimensions") or {}).get("periods", ())
    ):
        return None
    key = f"{format_name}|{rank}|{period}|any_player"
    matches = [
        item
        for item in structured.get("slices") or []
        if isinstance(item, dict) and item.get("key") == key
    ]
    if len(matches) != 1:
        return None
    item = matches[0]
    spec = next(spec for spec in iter_slice_specs((period,)) if spec.key == key)
    if not validated_published_slice(item, spec) or item["quality"].get(
        "archived_by_cadence"
    ):
        return None
    captured = _parse_checkpoint_time(item["fetched_at"])
    current = ((structured.get("current_catalog") or {}).get("criteria") or {}).get(
        "period"
    )
    patch = (structured.get("patch_discovery") or {}).get("selected_patch_period")
    cadence = matrix_slice_cadence_hours(
        period, current_period=current, patch_period=patch
    )
    if captured is None or not timedelta(0) <= now - captured <= timedelta(
        hours=cadence
    ):
        return None
    rows = []
    for row in item["rows"]:
        if not (
            isinstance(row["climbing_speed"], (int, float))
            and math.isfinite(row["climbing_speed"])
        ):
            return None
        if row["games"] < minimum:
            continue
        rows.append(
            [
                row["archetype"],
                f"{row['winrate']:g}%",
                f"{row['popularity']:g}% ({row['games']:,})",
                f"{row['turns']:g}",
                f"{row['duration_minutes']:g} min",
                f"{row['climbing_speed']:g}",
            ]
        )
    table = {
        "index": 0,
        "headers": list(HEADERS),
        "rows": rows,
        "objects": [dict(zip(HEADERS, row, strict=True)) for row in rows],
    }
    parsed = {
        "source_id": source.id,
        "site": source.site,
        "category": source.category,
        "url": source.url,
        "fetch_url": source.fetch_url,
        "fragment": source.fragment,
        "title": None,
        "tables": [table],
        "json_scripts": [],
        "hsreplay_bootstrap": None,
        "hsreplay_extracted": {},
        "deck_codes": [],
        "links": [],
        "text_preview": [],
        "counts": {
            "tables": 1,
            "json_scripts": 0,
            "deck_codes": 0,
            "links": 0,
            "text_lines": 0,
        },
    }
    parsed["structured"] = build_structured(source, parsed)
    return (
        parsed,
        item["fetched_at"],
        key,
        item["quality"].get("reused_by_cadence") is True,
    )


async def publish_scheduled_legacy_meta(
    source: Source, matrix: dict[str, Any] | None
) -> dict[str, Any]:
    # Use the same candidate and regression gates as the live fetcher.
    from .fetcher import (
        _attach_provisional_status,
        _review_candidate_with_ai,
        _save_dataset_with_checks,
        _save_failure_status,
        _status_payload,
        ai_review_mode,
        load_dataset,
        quality_metrics,
        save_status,
        validate_candidate_for_publish,
    )

    now = datetime.now(UTC)
    projection = _project_slice(source, matrix, now)
    if projection is None:
        status = _status_payload(
            source,
            SourceState.QUALITY_ERROR,
            fetched_at=now.isoformat(),
            detail="No current, validated equivalent HSGuru matrix slice",
            backend=BACKEND,
        )
        status["fresh_candidate_published"] = False
        return _save_failure_status(source, status)

    parsed, captured_at, key, cadence_reused = projection
    previous = load_dataset(source.id) or {}
    previous_time = _parse_checkpoint_time(previous.get("fetched_at"))
    captured = _parse_checkpoint_time(captured_at)
    if previous_time is not None and captured is not None and previous_time >= captured:
        return {
            "source_id": source.id,
            "state": "skipped",
            "skipped": True,
            "reason": "matrix_slice_not_newer",
            "fetched_at": previous["fetched_at"],
            "fresh_candidate_published": False,
            "matrix_slice_key": key,
        }

    quality = quality_metrics(source, parsed)
    gate = validate_candidate_for_publish(source, parsed, backend=BACKEND)
    rejected, detail, provisional = not gate.ok, gate.reason, {}
    if gate.ok and ai_review_mode() == "quarantine":
        _, rejected, ai_reason = await _review_candidate_with_ai(
            source,
            parsed,
            backend=BACKEND,
            deterministic_reason=gate.reason,
            deterministic_extra=gate.extra,
            quality=quality,
        )
        if rejected:
            detail = ai_reason or "AI semantic review quarantined candidate"
    if not rejected:
        dataset = {
            "state": SourceState.OK,
            "source_id": source.id,
            "fetched_at": captured_at,
            "http_status": 200,
            "final_url": source.url,
            "backend": BACKEND,
            "matrix_slice_key": key,
            "data": parsed,
        }
        rejected, detail, provisional = _save_dataset_with_checks(
            source,
            dataset,
            fetched_at=captured_at,
        )

    status = _status_payload(
        source,
        SourceState.PARTIAL if rejected else SourceState.OK,
        fetched_at=captured_at,
        detail=detail if rejected else None,
        backend=BACKEND,
        final_url=source.url,
        quality=quality,
    )
    status.update(
        {
            "fresh_candidate_published": not rejected and not cadence_reused,
            "matrix_slice_key": key,
        }
    )
    _attach_provisional_status(status, provisional)
    if rejected:
        return _save_failure_status(source, status)
    save_status(source.id, status)
    if cadence_reused:
        # A new derived representation does not mean a new upstream capture.
        return {**status, "skipped": True, "reason": "matrix_slice_reused"}
    return status
