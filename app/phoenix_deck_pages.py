"""Read immutable, all-rank Phoenix snapshots. Never use them as patch samples."""

from __future__ import annotations

import asyncio
import os
import re
from datetime import UTC, datetime

from . import phoenix_transport
from .graphql_api.repository import RepositoryUnavailable, get_graphql_repository
from .hsguru_meta_slices import meta_slice_repository

SOURCE = "hsguru_decks"
WINDOWS = ("past_day", "past_week", "past_30_days")
FORMATS = {"standard": 2, "wild": 1}


def enabled():
    return phoenix_transport.enabled() and bool(
        os.environ.get("HS_GRAPHQL_DATABASE_URL", "").strip()
    )


# One statement selects the newest observation per format, checks its
# receipt, counts all matching rows and returns a deterministic page.
_BASE = """
WITH latest AS MATERIALIZED (
    SELECT DISTINCT ON (format) format, period, collected_at, summary
    FROM phoenix_import.deck_listing_snapshots
    WHERE period = %(period)s AND format = ANY(%(formats)s)
    ORDER BY format, collected_at DESC
), checked AS (
    SELECT min(collected_at) AS stamp, count(*) AS formats,
        bool_and((summary->>'unique') IS NOT NULL AND (summary->>'source_repeats') IS NOT NULL
            AND (summary->>'unique')::int = (
            SELECT count(*) FROM phoenix_import.deck_listing d
            WHERE (d.format,d.period,d.collected_at)=(s.format,s.period,s.collected_at))
            AND (summary->>'source_repeats')::int >=
                coalesce(jsonb_array_length(summary->'recovered'),0) +
                coalesce(jsonb_array_length(summary->'corroborated'),0)) AS valid,
        sum((summary->>'source_repeats')::int -
            coalesce(jsonb_array_length(summary->'recovered'),0) -
            coalesce(jsonb_array_length(summary->'corroborated'),0)) AS unresolved,
        sum(jsonb_array_length(summary->'source_missing')) AS empty_positions
    FROM latest s
), eligible AS NOT MATERIALIZED (
    SELECT d.format, d.position, d.code, d.data, d.received_at, d.url
    FROM latest JOIN phoenix_import.deck_listing d USING(format,period,collected_at)
    WHERE d.quality='verified'
)
"""
_SORT = {
    "newest_deck": "position",
    "winrate": "(data->>'winrate')::float8",
    "total": "(data->>'games')::int",
    "turns": "(data->>'turns')::float8",
    "duration": "(data->>'duration_minutes')::float8",
    "dust": "(data->>'dust')::int",
}


def deck(item, period, *, details=True):
    data = item["data"]
    stamp = item["received_at"]
    result = {
        "id": int(data["id"]),
        "source_id": SOURCE,
        "class": data["hero_class"],
        "title": data["archetype"],
        "archetype": data["archetype"],
        "format": item["format"].title(),
        "deck_code": item["code"],
        "win_rate": data["winrate"],
        "games": data["games"],
        "url": "https://www.hsguru.com/deck/" + data["id"],
        "updated_at": stamp,
        "sample_rank": "all",
        "sample_period": period,
    }
    if details:
        result.update(
            added_at=item.get("added_at"),
            position=item["position"],
            source_url=item["url"],
            cards=data["cards"],
            sideboard=data["sideboard"],
            dust=data.get("dust"),
            turns=data.get("turns"),
            duration_minutes=data.get("duration_minutes"),
        )
    return result


async def _read(query, formats, period, *, examples_only=False, **params):
    if period not in WINDOWS or not formats or not set(formats) <= FORMATS.keys():
        raise ValueError("invalid scope")
    async with asyncio.timeout(9):
        result = await get_graphql_repository()._fetch_one(
            _BASE + query, {"formats": list(formats), "period": period, **params}
        )
    if (
        not result
        or result["formats"] != len(formats)
        or not result["valid"]
        or (result["unresolved"] and not examples_only)
        or not result["stamp"]
        or result["stamp"] > datetime.now(UTC)
    ):
        raise RepositoryUnavailable("Missing or incomplete Phoenix listing")
    return result


async def page(*, formats, period, order_by, direction, **params):
    predicates = ["(data->>'games')::int >= %(min_games)s"]
    for key, test in {
        "q": "(strpos(lower(data->>'archetype'),lower(%(q)s))>0 OR strpos(code,%(q)s)>0)",
        "class_name": "lower(data->>'hero_class')=lower(%(class_name)s)",
        "archetype": """(lower(data->>'archetype')=lower(%(archetype)s)
             OR (data->>'hero_class'='Death Knight' AND
                 lower(regexp_replace(data->>'archetype','^(XL )?[BFU]{3} ', E'\\\\1'))=lower(%(archetype)s)))""",
        "min_win_rate": "(data->>'winrate')::float8 >= %(min_win_rate)s",
    }.items():
        if params.get(key) is not None:
            predicates.append(test)
    field = _SORT[order_by]
    # The source position is ascending for newest first.
    order = "ASC" if (direction == "desc") == (order_by == "newest_deck") else "DESC"
    query = f"""
    , matches AS MATERIALIZED (
        SELECT format, position, {field} AS sort_key FROM eligible
        WHERE {" AND ".join(predicates)}
    ), chosen AS (
        SELECT * FROM matches ORDER BY sort_key {order} NULLS LAST, format, position
        LIMIT %(limit)s OFFSET %(offset)s
    )
    SELECT checked.*, (SELECT count(*) FROM matches) AS total,
        (SELECT jsonb_agg(to_jsonb(d) || jsonb_build_object('added_at', known.first_seen_at)
          ORDER BY c.sort_key {order} NULLS LAST, c.format, c.position)
         FROM chosen c JOIN eligible d USING (format,position) LEFT JOIN phoenix_import.decks known ON known.code=d.code) AS items
    FROM checked
    """
    result = await _read(query, formats, period, **params)
    return result, [deck(row, period) for row in result["items"] or []]


_DK_RUNES = re.compile(r"^(XL )?[BFU]{3} ")


def _examples(items, fmt, names, period):
    """Match only known labels from this format, preferring exact rune variants."""
    groups = {}
    for item in items:
        if item["format"] != fmt:
            continue
        data = item["data"]
        name = data.get("archetype") or ""
        if name not in names and data["hero_class"] == "Death Knight":
            name = _DK_RUNES.sub(r"\1", name)
        if not name or name not in names:
            continue
        example = deck(item, period, details=False)
        example["archetype"] = name
        groups.setdefault(name, []).append(example)
    result = {}
    for name, examples in groups.items():
        unique = {}
        for example in sorted(
            examples, key=lambda d: (-d["games"], -(d["win_rate"] or 0), d["id"])
        ):
            unique.setdefault(example["deck_code"], example)
            if len(unique) == 5:
                break
        result[name] = list(unique.values())
    return result


async def rolling_catalog(period, format_name):
    from .hsguru_meta_matrix import (
        CURRENT_MIN_GAMES,
        _current_catalog_coverage,
        _normalize_current_rows,
    )

    formats = list(FORMATS) if format_name == "all" else [format_name]
    query = """
    , ranked AS (
        SELECT format,position,
          row_number() OVER (PARTITION BY format,data->>'archetype'
            ORDER BY (data->>'games')::int DESC,(data->>'winrate')::float8 DESC NULLS LAST,(data->>'id')::bigint,position) AS n
        FROM eligible
    )
    SELECT checked.*, (SELECT jsonb_agg(to_jsonb(d) ORDER BY r.n)
        FROM ranked r JOIN eligible d USING (format,position) WHERE r.n <= 5) AS items
    FROM checked
    """
    urls = [
        f"https://www.hsguru.com/meta?format={FORMATS[f]}&period={period}&rank=all&min_games=10"
        for f in formats
    ]
    listing, *slices = await asyncio.gather(
        _read(query, formats, period, examples_only=True),
        *(meta_slice_repository.rows(url, CURRENT_MIN_GAMES) for url in urls),
    )
    rows, times = [], []
    for fmt, url, stats in zip(formats, urls, slices, strict=True):
        if not stats or not stats.items:
            raise RepositoryUnavailable("Missing matching meta slice")
        times.append(
            {
                "format": fmt,
                "fetched_at": min(stats.fetched_at, listing["stamp"]).isoformat(),
            }
        )
        normalized = _normalize_current_rows(
            stats.items, format_name=fmt, period=period, source_url=url
        )
        groups = _examples(
            listing["items"] or [],
            fmt,
            {row["archetype"] for row in normalized},
            period,
        )
        for row in normalized:
            examples = groups.get(row["archetype"], [])
            row.update(
                decks=examples,
                has_decks=bool(examples),
                deck_count=len(examples),
                decks_period=period if examples else None,
                decks_source="stats" if examples else None,
            )
            rows.append(row)
    return {
        "archetypes": rows,
        "acquisition": times,
        "coverage": _current_catalog_coverage(rows),
        "criteria": {
            "period": period,
            "rank": "all",
            "minimum_games": CURRENT_MIN_GAMES,
            "unresolved_boundaries": listing["unresolved"],
            "source_empty_positions": listing["empty_positions"],
            "formats": formats,
        },
    }


COLLECTION = "phoenix_collection"
_COLLECTION = """
WITH matches AS MATERIALIZED (
    SELECT code, first_seen_at, last_seen_at
    FROM phoenix_import.decks
    WHERE format = ANY(%(formats)s)
      AND (%(hero)s::text IS NULL OR lower(hero_class)=lower(%(hero)s::text))
      AND (%(q)s::text IS NULL OR strpos(code,%(q)s::text)>0)
), chosen AS (
    SELECT code FROM matches ORDER BY first_seen_at DESC, code COLLATE "C"
    LIMIT %(limit)s OFFSET %(offset)s
)
SELECT count(*) AS total, max(last_seen_at) AS stamp,
    (SELECT jsonb_agg(jsonb_build_object(
        'source_id','phoenix_collection','format',initcap(d.format),
        'class',d.hero_class,'deck_code',d.code,'cards',d.cards,'sideboard',d.sideboard,
        'hsguru_id',d.hsguru_id,'added_at',d.first_seen_at,'updated_at',d.last_seen_at,
        'quality',CASE WHEN (SELECT sum(value::int) FROM jsonb_each_text(d.cards)) IN (20,30,40)
                       THEN 'verified' ELSE 'unsupported_size' END
     ) ORDER BY d.first_seen_at DESC,d.code COLLATE "C")
     FROM chosen JOIN phoenix_import.decks d USING(code)) AS items
FROM matches
"""


async def collection(formats, hero, q, limit, offset):
    """Compositions only, including archived codes without rolling statistics."""
    async with asyncio.timeout(9):
        page = await get_graphql_repository()._fetch_one(
            _COLLECTION,
            {
                "formats": formats,
                "hero": hero,
                "q": q,
                "limit": limit,
                "offset": offset,
            },
        )
    if not page:
        raise RepositoryUnavailable("Collection unavailable")
    for item in page["items"] or ():
        # HSReplay can supply a reference to a build without a native deckstring.
        code = item.get("deck_code", "")
        item["collection_id"] = code
        if not code.startswith("AAE"):
            item.pop("deck_code", None)
            item["quality"] = "reference_only"
        elif not item.get("class"):
            item["quality"] = "missing_class"
    return page
