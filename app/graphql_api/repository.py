from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from ..db import RETIRED_DECK_SOURCES
from ..hsreplay_run_detail import read_run
from ..source_state import SourceState
from ..read_snapshot import read_connection, snapshot_read


class RepositoryUnavailable(RuntimeError):
    """Raised when the central data store cannot serve a GraphQL request."""


class RepositoryValidationError(ValueError):
    """Raised when a generic database query is outside the safe contract."""


@dataclass(frozen=True, slots=True)
class PageResult:
    items: list[dict[str, Any]]
    total: int
    has_next_page: bool | None = None
    next_cursor: dict[str, Any] | None = None


ALLOWED_DATABASE_SCHEMAS = frozenset({"catalog", "analytics", "raw", "platform", "hub"})
# The shadow sync copies the whole MariaDB database into `catalog`, including
# legacy application tables with user jobs and settings. They are not card data.
PRIVATE_COLLECTIONS = frozenset(
    {"catalog.jobs", "catalog.migration", "catalog.options"}
)
COLLECTION_RE = re.compile(r"^(?P<schema>[a-z][a-z0-9_]*)\.(?P<table>[a-z][a-z0-9_]*)$")


class GraphQLRepository(Protocol):
    async def health(self) -> dict[str, Any]: ...

    async def cards(self, **filters: Any) -> PageResult: ...

    async def card(
        self, card_id: str, collection: str | None
    ) -> dict[str, Any] | None: ...

    async def battleground_heroes(self, **filters: Any) -> PageResult: ...

    async def statistics(self, **filters: Any) -> PageResult: ...

    async def statistic_history(self, **filters: Any) -> PageResult: ...

    async def archetypes(self, **filters: Any) -> PageResult: ...

    async def battleground_minions(self, **filters: Any) -> PageResult: ...

    async def battleground_cards_by_dbf(
        self, dbf_ids: list[int]
    ) -> dict[int, dict[str, Any]]: ...

    async def battleground_minion_stats(
        self, *, dbf_id: int, mmr_percentile: str, time_range: str, composition_id: int
    ) -> dict[str, Any] | None: ...

    async def hsguru_statistics(self, **selector: Any) -> dict[str, Any] | None: ...

    async def hsreplay_mulligan(self, **selector: Any) -> dict[str, Any]: ...
    async def hsguru_streamer_rows(
        self, query: str, params: dict[str, Any]
    ) -> list[dict[str, Any]]: ...

    async def hsreplay_card_choices(self, **selector: Any) -> dict[str, Any]: ...

    async def sources(self, **filters: Any) -> PageResult: ...

    async def search(self, **filters: Any) -> PageResult: ...

    async def datasets(self, **filters: Any) -> PageResult: ...

    async def dataset(
        self, source_id: str, dataset_version: str | None
    ) -> dict[str, Any] | None: ...

    async def collections(self, **filters: Any) -> PageResult: ...

    async def records(self, **filters: Any) -> PageResult: ...

    async def close(self) -> None: ...


class PostgresGraphQLRepository:
    """Small, read-only query layer over the stable ``hub`` views."""

    def __init__(self, database_url: str | None = None) -> None:
        self._database_url = database_url
        self._pool: AsyncConnectionPool[Any] | None = None
        self._pool_lock = asyncio.Lock()

    def _conninfo(self) -> str:
        value = self._database_url or os.environ.get("HS_GRAPHQL_DATABASE_URL", "")
        value = value.strip()
        if not value:
            raise RepositoryUnavailable("Central PostgreSQL is not configured")
        return value

    async def _get_pool(self) -> AsyncConnectionPool[Any]:
        async with self._pool_lock:
            if self._pool is None:
                self._pool = AsyncConnectionPool(
                    conninfo=self._conninfo(),
                    min_size=0,
                    max_size=8,
                    open=False,
                    kwargs={
                        "autocommit": True,
                        "row_factory": dict_row,
                        "options": "-c default_transaction_read_only=on -c statement_timeout=8000",
                    },
                )
                try:
                    await self._pool.open(wait=True, timeout=10)
                except Exception as exc:
                    await self._pool.close()
                    self._pool = None
                    raise RepositoryUnavailable(
                        "Central PostgreSQL is unavailable"
                    ) from exc
        return self._pool

    async def _fetch_one(
        self, query: Any, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        try:
            pool = await self._get_pool()
            async with (
                read_connection(pool) as connection,
                connection.cursor() as cursor,
            ):
                await cursor.execute(query, params or {})
                return await cursor.fetchone()
        except RepositoryUnavailable:
            raise
        except Exception as exc:
            raise RepositoryUnavailable("Central PostgreSQL query failed") from exc

    async def _fetch_page(
        self,
        *,
        count_query: Any,
        rows_query: Any,
        params: dict[str, Any],
    ) -> PageResult:
        try:
            pool = await self._get_pool()
            async with (
                pool.connection() as connection,
                connection.transaction(),
                connection.cursor() as cursor,
            ):
                await cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                await cursor.execute(count_query, params)
                count_row = await cursor.fetchone()
                await cursor.execute(rows_query, params)
                rows = await cursor.fetchall()
            return PageResult(
                items=list(rows), total=int(count_row["total"] if count_row else 0)
            )
        except RepositoryUnavailable:
            raise
        except Exception as exc:
            raise RepositoryUnavailable("Central PostgreSQL query failed") from exc

    @staticmethod
    def _keyset_result(
        result: PageResult,
        *,
        limit: int,
        cursor: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> PageResult:
        items = result.items[:limit]
        has_next_page = len(result.items) > limit
        return PageResult(
            items=items,
            total=result.total,
            has_next_page=has_next_page,
            next_cursor=cursor(items[-1]) if has_next_page and items else None,
        )

    @staticmethod
    def _page_sql(
        base: str,
        where: list[str],
        order_by: str,
        *,
        count_where: list[str] | None = None,
    ) -> tuple[str, str]:
        predicate = " AND ".join(where) if where else "TRUE"
        count_predicate = " AND ".join(count_where) if count_where else "TRUE"
        if count_where is None:
            count_predicate = predicate
        count_query = (
            f"SELECT count(*)::bigint AS total FROM {base} WHERE {count_predicate}"
        )
        rows_query = (
            f"SELECT * FROM {base} WHERE {predicate} ORDER BY {order_by} "
            "LIMIT %(limit)s OFFSET %(offset)s"
        )
        return count_query, rows_query

    async def health(self) -> dict[str, Any]:
        row = await self._fetch_one(
            """
            WITH source_ids AS (
                SELECT source_id FROM hub.integration_status
                UNION
                SELECT source_id FROM raw.datasets
            )
            SELECT
                now() AS checked_at,
                (SELECT count(*)::bigint FROM source_ids) AS source_count,
                (SELECT count(*)::bigint
                   FROM hub.integration_status
                  WHERE is_enabled
                    AND COALESCE(last_run_state, '') NOT IN ('success', 'ok')
                ) AS unhealthy_source_count,
                GREATEST(
                    (SELECT max(last_synced_at) FROM hub.integration_status),
                    (SELECT max(COALESCE(fetched_at, imported_at)) FROM raw.datasets)
                ) AS latest_sync_at
            """
        )
        return row or {}

    async def cards(
        self,
        *,
        search: str | None,
        collection: str | None,
        card_type: str | None,
        active: bool | None,
        after: tuple[str, str, str] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where: list[str] = []
        params: dict[str, Any] = {
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        if search:
            where.append(
                "(card_id ILIKE %(search)s OR name_ru ILIKE %(search)s OR name_en ILIKE %(search)s)"
            )
            params["search"] = f"%{search}%"
        if collection:
            where.append("collection = %(collection)s")
            params["collection"] = collection
        if card_type:
            where.append("card_type = %(card_type)s")
            params["card_type"] = card_type
        if active is not None:
            where.append("is_active = %(active)s")
            params["active"] = active
        predicate = " AND ".join(where) if where else "TRUE"
        count_query = (
            f"SELECT count(*)::bigint AS total FROM hub.card_catalog WHERE {predicate}"
        )
        rows_where = list(where)
        if after:
            rows_where.append(
                "(collection, COALESCE(name_ru, name_en, ''), card_id) "
                "> (%(after_collection)s, %(after_name)s, %(after_card_id)s)"
            )
            params.update(
                {
                    "after_collection": after[0],
                    "after_name": after[1],
                    "after_card_id": after[2],
                }
            )
        rows_predicate = " AND ".join(rows_where) if rows_where else "TRUE"
        rows_query = (
            "SELECT * FROM hub.card_catalog "
            f"WHERE {rows_predicate} "
            "ORDER BY collection, COALESCE(name_ru, name_en, ''), card_id "
            "LIMIT %(limit)s OFFSET %(offset)s"
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )
        return self._keyset_result(
            result,
            limit=limit,
            cursor=lambda row: {
                "values": [
                    str(row["collection"]),
                    str(row.get("name_ru") or row.get("name_en") or ""),
                    str(row["card_id"]),
                ]
            },
        )

    async def card(self, card_id: str, collection: str | None) -> dict[str, Any] | None:
        params: dict[str, Any] = {"card_id": card_id}
        collection_filter = ""
        if collection:
            collection_filter = " AND collection = %(collection)s"
            params["collection"] = collection
        return await self._fetch_one(
            "SELECT * FROM hub.card_catalog WHERE card_id = %(card_id)s"
            + collection_filter
            + " ORDER BY collection LIMIT 1",
            params,
        )

    async def battleground_heroes(
        self,
        *,
        search: str | None,
        status: str | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where: list[str] = []
        params: dict[str, Any] = {
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        if search:
            where.append(
                "(card_id ILIKE %(search)s OR name_ru ILIKE %(search)s OR name_en ILIKE %(search)s)"
            )
            params["search"] = f"%{search}%"
        if status:
            where.append("status = %(status)s")
            params["status"] = status
        base = """(
            SELECT hero.card_id, hero.dbf, hero.hero_id, hero.name_en, hero.name_ru,
                   hero.health, hero.armor, hero.duos_armor, hero.armor_text, hero.race,
                   hero.hero_description, hero.hero_image_url, hero.hero_full_art_url,
                   CASE
                       WHEN art.local_image_url LIKE 'http%%' THEN art.local_image_url
                       WHEN art.local_image_url IS NOT NULL THEN
                           'https://api.kolodahearthstone.com' || art.local_image_url
                           || '?v=' || extract(epoch FROM art.generated_at)::bigint
                       ELSE NULL
                   END AS horizontal_image_url,
                   hero.hero_power_dbf, hero.hero_power_json, hero.buddy_dbf,
                   hero.buddy_json, hero.availability_json, hero.status,
                   hero.fetched_at, hero.updated_at
            FROM catalog.battlegrounds_heroes AS hero
            LEFT JOIN catalog.horizontal_art_assets AS art
              ON art.entity_type = 'hero'
             AND art.entity_id = hero.card_id
             AND art.status = 'ready'
        ) AS bg_heroes"""
        count_where = list(where)
        if after:
            if len(after) != 2 or not all(isinstance(value, str) for value in after):
                raise RepositoryValidationError("after is not a valid heroes cursor")
            where.append(
                "(COALESCE(name_ru, name_en, ''), card_id) "
                "> (%(after_name)s, %(after_card_id)s)"
            )
            params.update({"after_name": after[0], "after_card_id": after[1]})
        count_query, rows_query = self._page_sql(
            base,
            where,
            "COALESCE(name_ru, name_en, ''), card_id",
            count_where=count_where,
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )
        return self._keyset_result(
            result,
            limit=limit,
            cursor=lambda row: {
                "values": [
                    str(row.get("name_ru") or row.get("name_en") or ""),
                    str(row["card_id"]),
                ]
            },
        )

    async def statistics(
        self,
        *,
        search: str | None,
        domain: str | None,
        entity_type: str | None,
        source_id: str | None,
        format_name: str | None,
        rank_range: str | None,
        mode: str | None,
        patch: str | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where: list[str] = []
        params: dict[str, Any] = {
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        for column, value in (
            ("domain", domain),
            ("entity_type", entity_type),
            ("source_id", source_id),
            ("format_name", format_name),
            ("rank_range", rank_range),
            ("mode", mode),
            ("patch", patch),
        ):
            if value:
                where.append(f"{column} = %({column})s")
                params[column] = value
        if search:
            where.append(
                "(entity_key ILIKE %(search)s OR card_id ILIKE %(search)s "
                "OR name ILIKE %(search)s OR name_ru ILIKE %(search)s)"
            )
            params["search"] = f"%{search}%"
        count_where = list(where)
        order_columns = (
            "source_id",
            "dataset_version",
            "domain",
            "snapshot_entity_type",
            "format_name",
            "rank_range",
            "period",
            "mode",
            "rating_bracket",
            "entity_key",
        )
        if after:
            if len(after) != 12 or not isinstance(after[0], bool):
                raise RepositoryValidationError(
                    "after is not a valid statistics cursor"
                )
            where.append(
                "(fetched_at IS NULL, COALESCE(-extract(epoch FROM fetched_at), 0), "
                + ", ".join(order_columns)
                + ") > (%(after_null)s, %(after_epoch)s, "
                + ", ".join(f"%(after_{column})s" for column in order_columns)
                + ")"
            )
            params.update({"after_null": after[0], "after_epoch": after[1]})
            params.update(
                {
                    f"after_{column}": after[index + 2]
                    for index, column in enumerate(order_columns)
                }
            )
        order_by = (
            "fetched_at IS NULL, COALESCE(-extract(epoch FROM fetched_at), 0), "
            + ", ".join(order_columns)
        )
        count_query, rows_query = self._page_sql(
            "hub.game_stat_latest",
            where,
            order_by,
            count_where=count_where,
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )

        def statistic_cursor(row: dict[str, Any]) -> dict[str, Any]:
            fetched_at = row.get("fetched_at")
            return {
                "values": [
                    fetched_at is None,
                    -fetched_at.timestamp() if fetched_at is not None else 0,
                    *(row.get(column) or "" for column in order_columns),
                ]
            }

        return self._keyset_result(result, limit=limit, cursor=statistic_cursor)

    async def statistic_history(
        self,
        *,
        entity_key: str,
        domain: str | None,
        entity_type: str | None,
        source_id: str | None,
        format_name: str | None,
        rank_range: str | None,
        mode: str | None,
        patch: str | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where = ["entity_key = %(entity_key)s"]
        params: dict[str, Any] = {
            "entity_key": entity_key,
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        for column, value in (
            ("domain", domain),
            ("entity_type", entity_type),
            ("source_id", source_id),
            ("format_name", format_name),
            ("rank_range", rank_range),
            ("mode", mode),
            ("patch", patch),
        ):
            if value:
                where.append(f"{column} = %({column})s")
                params[column] = value
        count_where = list(where)
        if after:
            if (
                len(after) != 3
                or not isinstance(after[0], bool)
                or isinstance(after[1], bool)
                or not isinstance(after[1], (int, float))
                or isinstance(after[2], bool)
                or not isinstance(after[2], int)
            ):
                raise RepositoryValidationError(
                    "after is not a valid statistic history cursor"
                )
            where.append(
                "(fetched_at IS NULL, COALESCE(-extract(epoch FROM fetched_at), 0), "
                "-snapshot_id) > (%(after_null)s, %(after_epoch)s, %(after_id)s)"
            )
            params.update(
                {
                    "after_null": after[0],
                    "after_epoch": after[1],
                    "after_id": after[2],
                }
            )
        base = """(
            SELECT
                snapshot.id AS snapshot_id,
                snapshot.source_id,
                snapshot.dataset_version,
                snapshot.domain,
                snapshot.entity_type AS snapshot_entity_type,
                snapshot.format_name,
                snapshot.rank_range,
                snapshot.period,
                snapshot.mode,
                snapshot.rating_bracket,
                snapshot.patch,
                snapshot.source_url AS snapshot_source_url,
                snapshot.fetched_at,
                snapshot.metadata,
                stat.entity_key,
                stat.entity_type,
                stat.card_id,
                stat.dbf_id,
                stat.name,
                stat.name_ru,
                stat.class_name,
                stat.tier,
                stat.games,
                stat.win_rate,
                stat.popularity,
                stat.pick_rate,
                stat.avg_placement,
                stat.score,
                stat.image_url,
                stat.source_url,
                stat.metrics
            FROM analytics.game_stat_snapshots AS snapshot
            JOIN analytics.game_stat_rows AS stat ON stat.snapshot_id = snapshot.id
        ) AS statistic_history"""
        count_query, rows_query = self._page_sql(
            base,
            where,
            "fetched_at IS NULL, COALESCE(-extract(epoch FROM fetched_at), 0), "
            "-snapshot_id",
            count_where=count_where,
        )
        result = await self._fetch_page(
            count_query=count_query,
            rows_query=rows_query,
            params=params,
        )

        def history_cursor(row: dict[str, Any]) -> dict[str, Any]:
            fetched_at = row.get("fetched_at")
            return {
                "values": [
                    fetched_at is None,
                    -fetched_at.timestamp() if fetched_at is not None else 0,
                    -int(row["snapshot_id"]),
                ]
            }

        return self._keyset_result(result, limit=limit, cursor=history_cursor)

    async def archetypes(
        self,
        *,
        search: str | None,
        player_class: str | None,
        game_type: str | None,
        rank_range: str | None,
        region: str | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where: list[str] = []
        params: dict[str, Any] = {
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        if search:
            where.append("name ILIKE %(search)s")
            params["search"] = f"%{search}%"
        for column, value in (
            ("player_class", player_class),
            ("game_type", game_type),
            ("rank_range", rank_range),
            ("region", region),
        ):
            if value:
                where.append(f"{column} = %({column})s")
                params[column] = value
        count_where = list(where)
        if after:
            if len(after) != 6 or not isinstance(after[0], bool):
                raise RepositoryValidationError(
                    "after is not a valid archetypes cursor"
                )
            where.append(
                "(total_games IS NULL, COALESCE(-total_games, 0), archetype_id, "
                "game_type, rank_range, region) > "
                "(%(after_null)s, %(after_games)s, %(after_id)s, "
                "%(after_game_type)s, %(after_rank)s, %(after_region)s)"
            )
            params.update(
                {
                    "after_null": after[0],
                    "after_games": after[1],
                    "after_id": after[2],
                    "after_game_type": after[3],
                    "after_rank": after[4],
                    "after_region": after[5],
                }
            )
        count_query, rows_query = self._page_sql(
            "hub.archetype_latest",
            where,
            "total_games IS NULL, COALESCE(-total_games, 0), archetype_id, "
            "game_type, rank_range, region",
            count_where=count_where,
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )
        return self._keyset_result(
            result,
            limit=limit,
            cursor=lambda row: {
                "values": [
                    row.get("total_games") is None,
                    -int(row["total_games"])
                    if row.get("total_games") is not None
                    else 0,
                    int(row["archetype_id"]),
                    str(row["game_type"]),
                    str(row["rank_range"]),
                    str(row["region"]),
                ]
            },
        )

    async def battleground_minions(
        self,
        *,
        search: str | None,
        tavern_tier: int | None,
        mmr_percentile: str | None,
        time_range: str | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where: list[str] = []
        params: dict[str, Any] = {
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        if search:
            where.append(
                "(card_id ILIKE %(search)s OR name ILIKE %(search)s OR name_ru ILIKE %(search)s)"
            )
            params["search"] = f"%{search}%"
        if tavern_tier is not None:
            where.append("tavern_tier = %(tavern_tier)s")
            params["tavern_tier"] = tavern_tier
        for column, value in (
            ("mmr_percentile", mmr_percentile),
            ("time_range", time_range),
        ):
            if value:
                where.append(f"{column} = %({column})s")
                params[column] = value
        count_where = list(where)
        if after:
            if len(after) != 7 or not isinstance(after[0], bool):
                raise RepositoryValidationError("after is not a valid minions cursor")
            where.append(
                "(tavern_tier IS NULL, COALESCE(tavern_tier, 0), impact IS NULL, "
                "COALESCE(-impact, 0), dbf_id, mmr_percentile, time_range) > "
                "(%(after_tier_null)s, %(after_tier)s, %(after_impact_null)s, "
                "%(after_impact)s, %(after_dbf)s, %(after_mmr)s, %(after_time)s)"
            )
            params.update(
                {
                    "after_tier_null": after[0],
                    "after_tier": after[1],
                    "after_impact_null": after[2],
                    # Bind text so PostgreSQL infers real or double precision
                    # from the matching sort key. A Python float would force
                    # float8 and move the boundary of existing float4 cursors.
                    "after_impact": str(after[3]),
                    "after_dbf": after[4],
                    "after_mmr": after[5],
                    "after_time": after[6],
                }
            )
        count_query, rows_query = self._page_sql(
            "hub.bg_minion_latest",
            where,
            "tavern_tier IS NULL, COALESCE(tavern_tier, 0), impact IS NULL, "
            "COALESCE(-impact, 0), dbf_id, mmr_percentile, time_range",
            count_where=count_where,
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )
        return self._keyset_result(
            result,
            limit=limit,
            cursor=lambda row: {
                "values": [
                    row.get("tavern_tier") is None,
                    int(row.get("tavern_tier") or 0),
                    row.get("impact") is None,
                    -float(row["impact"]) if row.get("impact") is not None else 0,
                    int(row["dbf_id"]),
                    str(row["mmr_percentile"]),
                    str(row["time_range"]),
                ]
            },
        )

    async def _fetch_all(self, query: Any, params: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            pool = await self._get_pool()
            async with (
                read_connection(pool) as connection,
                connection.cursor() as cursor,
            ):
                await cursor.execute(query, params)
                return list(await cursor.fetchall())
        except RepositoryUnavailable:
            raise
        except Exception as exc:
            raise RepositoryUnavailable("Central PostgreSQL query failed") from exc

    async def battleground_cards_by_dbf(self, dbf_ids: list[int]) -> dict[int, dict[str, Any]]:
        """Catalog identity and media of base Battlegrounds cards and their golden twin."""

        if not dbf_ids:
            return {}
        rows = await self._fetch_all(
            """
            SELECT base.dbf, base.card_id, base.name AS name_ru, base.name_en,
                   base.tavern_tier, base.creature_type, base.in_pool,
                   base.framed_image, base.card_image, base.art_image, base.golden_image,
                   golden.dbf AS golden_dbf, golden.card_id AS golden_card_id,
                   golden.framed_image AS golden_framed_image,
                   CASE
                       WHEN art.local_image_url LIKE 'http%%' THEN art.local_image_url
                       WHEN art.local_image_url IS NOT NULL THEN
                           'https://api.kolodahearthstone.com' || art.local_image_url
                           || '?v=' || extract(epoch FROM art.generated_at)::bigint
                       ELSE NULL
                   END AS horizontal_image_url
            FROM catalog.battlegrounds_cards AS base
            LEFT JOIN catalog.battlegrounds_cards AS golden
              ON golden.variant_kind = 'golden' AND golden.base_dbf = base.dbf
            LEFT JOIN catalog.horizontal_art_assets AS art
              ON art.entity_type = 'battleground_card'
             AND art.entity_id = base.card_id
             AND art.status = 'ready'
            WHERE base.variant_kind = 'base' AND base.dbf = ANY(%(dbf_ids)s)
            """,
            {"dbf_ids": [int(value) for value in dbf_ids]},
        )
        return {int(row["dbf"]): dict(row) for row in rows}

    @snapshot_read
    async def battleground_minion_stats(
        self, *, dbf_id: int, mmr_percentile: str, time_range: str, composition_id: int
    ) -> dict[str, Any] | None:
        """Stored rows of one minion in the latest mirrored snapshot of a slice."""

        snapshot = await self._fetch_one(
            """
            SELECT * FROM analytics.bg_minion_stat_snapshots
            WHERE mmr_percentile = %(mmr)s AND time_range = %(time_range)s
            ORDER BY id DESC LIMIT 1
            """,
            {"mmr": mmr_percentile, "time_range": time_range},
        )
        if not snapshot:
            return None
        params = {"snapshot_id": snapshot["id"], "dbf_id": dbf_id, "composition_id": composition_id}
        where = "snapshot_id = %(snapshot_id)s AND dbf_id = %(dbf_id)s"
        out: dict[str, Any] = {"snapshot": dict(snapshot)}
        for key, table, extra, order in (
            ("summaries", "bg_minion_stat_summaries", "", "variant"),
            ("rounds", "bg_minion_stat_rounds", "", "variant, combat_round"),
            (
                "positions",
                "bg_minion_stat_positions",
                " AND composition_id = %(composition_id)s",
                "board",
            ),
            ("purchases", "bg_minion_stat_purchases", "", "recruitment_round"),
            ("medians", "bg_minion_stat_medians", "", "variant, combat_round"),
        ):
            out[key] = await self._fetch_all(
                f"SELECT * FROM analytics.{table} WHERE {where}{extra} ORDER BY {order}",
                params,
            )
        compositions = await self._fetch_all(
            f"SELECT DISTINCT composition_id FROM analytics.bg_minion_stat_positions WHERE {where}",
            params,
        )
        out["position_compositions"] = [int(row["composition_id"]) for row in compositions]
        return out

    @snapshot_read
    async def hsguru_statistics(
        self,
        *,
        kind: str,
        subject_type: str,
        format_name: str | None,
        archetype: str | None,
        deck_id: int | None,
        rank: str,
        period: str,
        coin: str,
        opponent_class: str,
    ) -> dict[str, Any] | None:
        """The mirrored latest HSGuru mulligan or class-matchup page of one slice."""

        target = await self._fetch_one(
            """
            SELECT * FROM analytics.hsguru_stat_targets
            WHERE kind = %(kind)s AND subject_type = %(subject_type)s
              AND (%(format)s::text IS NULL OR format = %(format)s::text)
              AND CASE WHEN %(subject_type)s = 'deck' THEN deck_id = %(deck_id)s::bigint
                       ELSE lower(archetype) = lower(%(archetype)s::text) END
              AND rank = %(rank)s AND period = %(period)s AND coin = %(coin)s
              AND opponent_class = %(opponent_class)s AND latest_snapshot_id IS NOT NULL
            ORDER BY active DESC, id DESC LIMIT 1
            """,
            {
                "kind": kind,
                "subject_type": subject_type,
                "format": format_name,
                "archetype": archetype,
                "deck_id": deck_id,
                "rank": rank,
                "period": period,
                "coin": coin,
                "opponent_class": opponent_class,
            },
        )
        if not target:
            return None
        snapshot = await self._fetch_one(
            "SELECT * FROM analytics.hsguru_stat_snapshots WHERE id = %(id)s",
            {"id": target["latest_snapshot_id"]},
        )
        if (
            not snapshot
            or snapshot.get("target_id") != target["id"]
            or snapshot.get("kind") != kind
        ):
            raise RepositoryUnavailable("Inconsistent HSGuru statistics publication")
        table, order = (
            ("hsguru_mulligan_cards", "position")
            if kind == "cards"
            else ("hsguru_class_matchups", "opponent_class")
        )
        rows = await self._fetch_all(
            f"SELECT * FROM analytics.{table} WHERE snapshot_id = %(id)s ORDER BY {order}",
            {"id": snapshot["id"]},
        )
        return {"target": dict(target), "snapshot": dict(snapshot), "rows": rows}

    @snapshot_read
    async def hsreplay_mulligan(
        self,
        *,
        deck_id: str,
        format_name: str | None,
        rank: str,
        initiative: str,
        period: str,
        opponent_class: str,
    ) -> dict[str, Any]:
        """The mirrored latest HSReplay mulligan snapshot of one deck slice.

        Same keys as ``app.hsreplay_mulligan._load_slice`` so one resolver
        (``resolve_slice``) answers REST and GraphQL alike.
        """

        from .. import hsreplay_mulligan_public as public
        from ..hsreplay_mulligan import premium_session_from_run
        from ..hsreplay_mulligan_store import PUBLIC_AGGREGATE_BACKEND

        run = await self._fetch_one(
            """
            SELECT * FROM analytics.hsreplay_mulligan_runs
            WHERE finished_at IS NOT NULL AND state <> %(interrupted)s ORDER BY id DESC LIMIT 1
            """,
            {"interrupted": SourceState.TIMED_OUT.value},
        )
        if run:
            run = read_run(run)
        found: dict[str, Any] = {"premium_session": premium_session_from_run(run)}
        target = await self._fetch_one(
            """
            SELECT * FROM analytics.hsreplay_mulligan_targets
            WHERE deck_id = %(deck_id)s
              AND (%(format)s::text IS NULL OR format = %(format)s::text)
              AND rank = %(rank)s AND initiative = %(initiative)s AND period = %(period)s
            ORDER BY latest_snapshot_id IS NOT NULL DESC, active DESC,
                     last_success_at DESC NULLS LAST, id DESC
            LIMIT 1
            """,
            {
                "deck_id": deck_id,
                "format": format_name,
                "rank": rank,
                "initiative": initiative,
                "period": period,
            },
        )
        if not target:
            return found
        found["target"] = dict(target)
        found["deck"] = await self._fetch_one(
            """
            SELECT * FROM analytics.hsreplay_mulligan_decks
            WHERE deck_id = %(deck_id)s AND format = %(format)s
            ORDER BY active DESC, listed_at DESC, id DESC LIMIT 1
            """,
            {"deck_id": deck_id, "format": target["format"]},
        )
        snapshot = None
        item = public.read_reference(run, target, opponent_class)
        if item:
            sample = await self._fetch_one(
                """
                SELECT s.* FROM analytics.hsreplay_mulligan_snapshots s
                WHERE s.id = %(id)s AND s.backend = %(backend)s
                  AND EXISTS (SELECT 1 FROM analytics.hsreplay_mulligan_groups g
                              WHERE g.snapshot_id=s.id AND g.opponent_class='ALL')
                  AND s.rows_total=(SELECT COUNT(*) FROM analytics.hsreplay_mulligan_cards c
                                    WHERE c.snapshot_id=s.id AND c.opponent_class='ALL')
                """,
                {"id": item["snapshot_id"], "backend": PUBLIC_AGGREGATE_BACKEND},
            )
            view = public.public_view(target, item, sample)
            if view:
                found["target"], snapshot = view, sample
        if snapshot is None and target.get("latest_snapshot_id") is not None:
            snapshot = await self._fetch_one(
                "SELECT * FROM analytics.hsreplay_mulligan_snapshots WHERE id = %(id)s",
                {"id": target["latest_snapshot_id"]},
            )
        found["snapshot"] = dict(snapshot) if snapshot else None
        if snapshot:
            group_key = "ALL" if opponent_class == "any" else opponent_class
            found["groups"] = await self._fetch_all(
                """
                SELECT * FROM analytics.hsreplay_mulligan_groups
                WHERE snapshot_id = %(id)s ORDER BY opponent_class
                """,
                {"id": snapshot["id"]},
            )
            found["cards"] = await self._fetch_all(
                """
                SELECT dbf_id, card_id, card_name, keep_percentage, opening_hand_winrate,
                       winrate_when_drawn, winrate_when_played, avg_turns_in_hand,
                       avg_turn_played_on
                FROM analytics.hsreplay_mulligan_cards
                WHERE snapshot_id = %(id)s AND opponent_class = %(opponent)s
                ORDER BY position
                """,
                {"id": snapshot["id"], "opponent": group_key},
            )
        return found
    async def hsguru_streamer_rows(
        self, query: str, params: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Run one read of :mod:`app.hsguru_streamers` on the mirrored tables.

        The reads are written with ``:name`` parameters for SQLite and only
        address ``analytics.hsguru_streamer*`` here; values always travel as
        bound parameters.
        """

        if "analytics.hsguru_streamer" not in query or ";" in query:
            raise RepositoryValidationError("Unexpected streamer query")
        converted = re.sub(r"(?<![:\w]):([a-z_][a-z0-9_]*)", r"%(\1)s", query)
        return await self._fetch_all(converted, params)

    @snapshot_read
    async def hsreplay_card_choices(
        self, *, card_id: str, format_name: str, rank: str
    ) -> dict[str, Any]:
        """The mirrored latest HSReplay pick rows of one card, format and rank.

        Same keys as ``app.hsreplay_card_choices._load_stored`` so one assembler
        (``assemble``) answers REST and GraphQL alike.
        """

        from ..hsreplay_mulligan import premium_session_from_run

        run = await self._fetch_one(
            """
            SELECT * FROM analytics.hsreplay_card_choice_runs
            WHERE finished_at IS NOT NULL AND state <> %(interrupted)s ORDER BY id DESC LIMIT 1
            """,
            {"interrupted": SourceState.TIMED_OUT.value},
        )
        if run:
            run = read_run(run)
        targets = await self._fetch_all(
            """
            SELECT * FROM analytics.hsreplay_card_choice_targets
            WHERE card_id = %(card_id)s ORDER BY format, rank
            """,
            {"card_id": card_id},
        )
        found: dict[str, Any] = {
            "premium_session": premium_session_from_run(run),
            "available": [
                {"format": row["format"], "rank": row["rank"]}
                for row in targets
                if row.get("latest_snapshot_id") is not None
            ],
        }
        target = next(
            (
                dict(row)
                for row in targets
                if row["format"] == format_name and row["rank"] == rank
            ),
            None,
        )
        if target is None:
            return found
        found["target"] = target
        if target.get("latest_snapshot_id") is not None:
            snapshot = await self._fetch_one(
                "SELECT * FROM analytics.hsreplay_card_choice_snapshots WHERE id = %(id)s",
                {"id": target["latest_snapshot_id"]},
            )
            found["snapshot"] = dict(snapshot) if snapshot else None
            if snapshot:
                found["rows"] = await self._fetch_all(
                    """
                    SELECT position, dbf_id, card_id, popularity, win_rate
                    FROM analytics.hsreplay_card_choice_rows
                    WHERE snapshot_id = %(id)s ORDER BY position
                    """,
                    {"id": snapshot["id"]},
                )
        return found

    async def sources(
        self,
        *,
        enabled: bool | None,
        state: str | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where: list[str] = []
        params: dict[str, Any] = {
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        if enabled is not None:
            where.append("is_enabled = %(enabled)s")
            params["enabled"] = enabled
        if state:
            where.append("last_run_state = %(state)s")
            params["state"] = state
        base = """(
            WITH latest_datasets AS (
                SELECT DISTINCT ON (source_id)
                       source_id, fetched_at, imported_at, state
                FROM raw.datasets
                ORDER BY source_id, fetched_at DESC NULLS LAST, imported_at DESC
            )
            SELECT
                COALESCE(integration.source_id, dataset.source_id) AS source_id,
                COALESCE(integration.display_name, dataset.source_id) AS display_name,
                COALESCE(integration.source_kind, 'dataset') AS source_kind,
                COALESCE(integration.target_schema, 'raw') AS target_schema,
                COALESCE(integration.sync_mode, 'import') AS sync_mode,
                COALESCE(integration.is_enabled, TRUE) AS is_enabled,
                COALESCE(
                    integration.last_synced_at,
                    dataset.fetched_at,
                    dataset.imported_at
                ) AS last_synced_at,
                integration.last_run_started_at,
                integration.last_run_completed_at,
                COALESCE(integration.last_run_state, dataset.state) AS last_run_state,
                integration.last_rows_read,
                integration.last_rows_written,
                integration.last_error_code,
                floor(extract(epoch FROM now() - COALESCE(
                    integration.last_synced_at,
                    dataset.fetched_at,
                    dataset.imported_at
                )))::bigint AS seconds_since_sync
            FROM hub.integration_status AS integration
            FULL OUTER JOIN latest_datasets AS dataset USING (source_id)
        ) AS all_sources"""
        count_where = list(where)
        if after:
            if len(after) != 2 or not all(isinstance(value, str) for value in after):
                raise RepositoryValidationError("after is not a valid sources cursor")
            where.append(
                "(display_name, source_id) > (%(after_name)s, %(after_source)s)"
            )
            params.update({"after_name": after[0], "after_source": after[1]})
        count_query, rows_query = self._page_sql(
            base,
            where,
            "display_name, source_id",
            count_where=count_where,
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )
        return self._keyset_result(
            result,
            limit=limit,
            cursor=lambda row: {
                "values": [str(row["display_name"]), str(row["source_id"])]
            },
        )

    async def search(
        self,
        *,
        query: str,
        kinds: list[str] | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        escaped_query = (
            query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        params: dict[str, Any] = {
            "query": query,
            "prefix": f"{escaped_query}%",
            "pattern": f"%{escaped_query}%",
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        kind_filter = ""
        if kinds:
            kind_filter = "AND kind = ANY(%(kinds)s)"
            params["kinds"] = kinds
        base = f"""(
            SELECT searched.*,
                   lower(COALESCE(searched.name_ru, searched.name, '')) AS search_name,
                   CASE
                       WHEN lower(searched.entity_id) = lower(%(query)s)
                         OR lower(searched.name) = lower(%(query)s) THEN 0
                       WHEN searched.entity_id ILIKE %(prefix)s ESCAPE '\\'
                         OR searched.name ILIKE %(prefix)s ESCAPE '\\'
                         OR searched.name_ru ILIKE %(prefix)s ESCAPE '\\' THEN 1
                       ELSE 2
                   END AS search_rank
            FROM hub.unified_search AS searched
            WHERE (
                searched.entity_id ILIKE %(pattern)s ESCAPE '\\'
                OR searched.name ILIKE %(pattern)s ESCAPE '\\'
                OR searched.name_ru ILIKE %(pattern)s ESCAPE '\\'
                OR searched.subtitle ILIKE %(pattern)s ESCAPE '\\'
            )
            {kind_filter}
        ) AS unified_results"""
        where: list[str] = []
        if after:
            if (
                len(after) != 4
                or isinstance(after[0], bool)
                or not isinstance(after[0], int)
                or not all(isinstance(value, str) for value in after[1:])
            ):
                raise RepositoryValidationError("after is not a valid search cursor")
            where.append(
                "(search_rank, kind, search_name, entity_id) > "
                "(%(after_rank)s, %(after_kind)s, %(after_name)s, %(after_id)s)"
            )
            params.update(
                {
                    "after_rank": after[0],
                    "after_kind": after[1],
                    "after_name": after[2],
                    "after_id": after[3],
                }
            )
        count_query, rows_query = self._page_sql(
            base,
            where,
            "search_rank, kind, search_name, entity_id",
            count_where=[],
        )
        result = await self._fetch_page(
            count_query=count_query,
            rows_query=rows_query,
            params=params,
        )
        return self._keyset_result(
            result,
            limit=limit,
            cursor=lambda row: {
                "values": [
                    int(row["search_rank"]),
                    str(row["kind"]),
                    str(row["search_name"]),
                    str(row["entity_id"]),
                ]
            },
        )

    async def datasets(
        self,
        *,
        source_id: str | None,
        state: str | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where: list[str] = []
        params: dict[str, Any] = {
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        if source_id:
            where.append("source_id = %(source_id)s")
            params["source_id"] = source_id
        if state:
            where.append("state = %(state)s")
            params["state"] = state
        base = """(
            SELECT DISTINCT ON (source_id)
                   source_id, dataset_version, fetched_at, state, imported_at,
                   jsonb_typeof(payload) AS payload_type,
                   pg_column_size(payload)::bigint AS payload_bytes
            FROM raw.datasets
            ORDER BY source_id, fetched_at DESC NULLS LAST, imported_at DESC
        ) AS latest_datasets"""
        count_where = list(where)
        if after:
            if len(after) != 3 or not isinstance(after[0], bool):
                raise RepositoryValidationError("after is not a valid datasets cursor")
            where.append(
                "(fetched_at IS NULL, COALESCE(-extract(epoch FROM fetched_at), 0), "
                "source_id) > (%(after_null)s, %(after_epoch)s, %(after_source)s)"
            )
            params.update(
                {
                    "after_null": after[0],
                    "after_epoch": after[1],
                    "after_source": after[2],
                }
            )
        count_query, rows_query = self._page_sql(
            base,
            where,
            "fetched_at IS NULL, COALESCE(-extract(epoch FROM fetched_at), 0), source_id",
            count_where=count_where,
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )

        def dataset_cursor(row: dict[str, Any]) -> dict[str, Any]:
            fetched_at = row.get("fetched_at")
            return {
                "values": [
                    fetched_at is None,
                    -fetched_at.timestamp() if fetched_at is not None else 0,
                    str(row["source_id"]),
                ]
            }

        return self._keyset_result(result, limit=limit, cursor=dataset_cursor)

    async def dataset(
        self, source_id: str, dataset_version: str | None
    ) -> dict[str, Any] | None:
        params: dict[str, Any] = {"source_id": source_id}
        version_filter = ""
        if dataset_version:
            version_filter = " AND dataset_version = %(dataset_version)s"
            params["dataset_version"] = dataset_version
        return await self._fetch_one(
            """
            SELECT source_id, dataset_version, fetched_at, state, imported_at,
                   jsonb_typeof(payload) AS payload_type,
                   pg_column_size(payload)::bigint AS payload_bytes,
                   payload
              FROM raw.datasets
             WHERE source_id = %(source_id)s
            """
            + version_filter
            + " ORDER BY fetched_at DESC NULLS LAST, imported_at DESC LIMIT 1",
            params,
        )

    @staticmethod
    def _collection_parts(collection: str) -> tuple[str, str]:
        match = COLLECTION_RE.fullmatch(collection)
        if not match or match.group("schema") not in ALLOWED_DATABASE_SCHEMAS:
            allowed = ", ".join(sorted(ALLOWED_DATABASE_SCHEMAS))
            raise RepositoryValidationError(
                f"collection must be schema.table in one of: {allowed}"
            )
        if collection in PRIVATE_COLLECTIONS:
            raise RepositoryValidationError("collection does not exist")
        return match.group("schema"), match.group("table")

    async def _collection_metadata(
        self, collection: str
    ) -> tuple[list[dict[str, Any]], list[str], str]:
        schema_name, table_name = self._collection_parts(collection)
        try:
            pool = await self._get_pool()
            async with (
                read_connection(pool) as connection,
                connection.cursor() as cursor,
            ):
                await cursor.execute(
                    """
                    SELECT column_name, data_type, udt_name, is_nullable = 'YES' AS nullable,
                           ordinal_position
                      FROM information_schema.columns
                     WHERE table_schema = %(schema)s AND table_name = %(table)s
                     ORDER BY ordinal_position
                    """,
                    {"schema": schema_name, "table": table_name},
                )
                columns = list(await cursor.fetchall())
                await cursor.execute(
                    """
                    SELECT COALESCE(array_agg(attribute.attname ORDER BY key_position), '{}') AS keys
                      FROM pg_catalog.pg_constraint AS constraint_record
                      JOIN pg_catalog.pg_class AS relation
                        ON relation.oid = constraint_record.conrelid
                      JOIN pg_catalog.pg_namespace AS namespace
                        ON namespace.oid = relation.relnamespace
                      JOIN unnest(constraint_record.conkey) WITH ORDINALITY
                        AS key_column(attribute_number, key_position) ON TRUE
                      JOIN pg_catalog.pg_attribute AS attribute
                        ON attribute.attrelid = relation.oid
                       AND attribute.attnum = key_column.attribute_number
                     WHERE constraint_record.contype = 'p'
                       AND namespace.nspname = CASE
                             WHEN %(schema)s = 'analytics' AND EXISTS (
                               SELECT 1 FROM pg_catalog.pg_class v
                               JOIN pg_catalog.pg_namespace n ON n.oid = v.relnamespace
                               WHERE n.nspname = 'analytics' AND v.relname = %(table)s AND v.relkind = 'v'
                             ) THEN 'product' ELSE %(schema)s END
                       AND relation.relname = %(table)s
                    """,
                    {"schema": schema_name, "table": table_name},
                )
                primary_key_row = await cursor.fetchone()
                await cursor.execute(
                    """
                    SELECT table_type
                      FROM information_schema.tables
                     WHERE table_schema = %(schema)s AND table_name = %(table)s
                    """,
                    {"schema": schema_name, "table": table_name},
                )
                table_row = await cursor.fetchone()
        except RepositoryUnavailable:
            raise
        except Exception as exc:
            raise RepositoryUnavailable("Central PostgreSQL query failed") from exc
        if not columns or not table_row:
            raise RepositoryValidationError("collection does not exist")
        return (
            columns,
            list(primary_key_row["keys"] if primary_key_row else []),
            str(table_row["table_type"]),
        )

    async def collections(
        self,
        *,
        schema_name: str | None,
        search: str | None,
        after: list[Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        where = [
            "table_schema = ANY(%(schemas)s)",
            "table_schema || '.' || table_name <> ALL(%(private_collections)s)",
        ]
        params: dict[str, Any] = {
            "schemas": sorted(ALLOWED_DATABASE_SCHEMAS),
            "private_collections": sorted(PRIVATE_COLLECTIONS),
            "limit": limit + 1,
            "offset": 0 if after else offset,
        }
        if schema_name:
            if schema_name not in ALLOWED_DATABASE_SCHEMAS:
                raise RepositoryValidationError("schema is not available")
            where.append("table_schema = %(schema)s")
            params["schema"] = schema_name
        if search:
            where.append(
                "(table_name ILIKE %(search)s OR table_schema ILIKE %(search)s)"
            )
            params["search"] = f"%{search}%"
        count_predicate = " AND ".join(where)
        if after:
            if len(after) != 2 or not all(isinstance(value, str) for value in after):
                raise RepositoryValidationError(
                    "after is not a valid collections cursor"
                )
            where.append(
                "(table_schema, table_name) > (%(after_schema)s, %(after_table)s)"
            )
            params.update({"after_schema": after[0], "after_table": after[1]})
        predicate = " AND ".join(where)
        count_query = (
            "SELECT count(*)::bigint AS total FROM information_schema.tables WHERE "
            + count_predicate
        )
        rows_query = (
            """
            SELECT tables.table_schema AS schema_name,
                   tables.table_name AS name,
                   tables.table_schema || '.' || tables.table_name AS collection,
                   tables.table_type,
                   GREATEST(COALESCE(classes.reltuples, 0), 0)::bigint
                       AS estimated_row_count,
                   COALESCE(columns.columns, '[]'::jsonb) AS columns,
                   COALESCE(primary_keys.keys, '[]'::jsonb) AS primary_key
              FROM information_schema.tables AS tables
              LEFT JOIN pg_catalog.pg_namespace AS namespaces
                ON namespaces.nspname = CASE
                    WHEN tables.table_schema = 'analytics' AND tables.table_type = 'VIEW'
                    THEN 'product' ELSE tables.table_schema END
              LEFT JOIN pg_catalog.pg_class AS classes
                ON classes.relnamespace = namespaces.oid
               AND classes.relname = tables.table_name
              LEFT JOIN LATERAL (
                    SELECT jsonb_agg(jsonb_build_object(
                               'name', column_name,
                               'data_type', data_type,
                               'database_type', udt_name,
                               'nullable', is_nullable = 'YES'
                           ) ORDER BY ordinal_position) AS columns
                      FROM information_schema.columns
                     WHERE table_schema = tables.table_schema
                       AND table_name = tables.table_name
              ) AS columns ON TRUE
              LEFT JOIN LATERAL (
                    SELECT jsonb_agg(attribute.attname ORDER BY key_position) AS keys
                      FROM pg_catalog.pg_constraint AS constraint_record
                      JOIN unnest(constraint_record.conkey) WITH ORDINALITY
                        AS key_column(attribute_number, key_position) ON TRUE
                      JOIN pg_catalog.pg_attribute AS attribute
                        ON attribute.attrelid = constraint_record.conrelid
                       AND attribute.attnum = key_column.attribute_number
                     WHERE constraint_record.conrelid = classes.oid
                       AND constraint_record.contype = 'p'
              ) AS primary_keys ON TRUE
             WHERE """
            + predicate
            + " ORDER BY tables.table_schema, tables.table_name LIMIT %(limit)s OFFSET %(offset)s"
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )
        # The hot table's reltuples omit archived days. Estimate the entire
        # logical view without reading its 17M+ observations or exposing storage.
        for item in result.items[:limit]:
            if (
                item["collection"] == "analytics.card_popularity_history"
                and item["table_type"] == "VIEW"
            ):
                plan = await self._fetch_one(
                    "EXPLAIN (FORMAT JSON) SELECT * FROM analytics.card_popularity_history"
                )
                if plan:
                    item["estimated_row_count"] = int(plan["QUERY PLAN"][0]["Plan"]["Plan Rows"])
        return self._keyset_result(
            result,
            limit=limit,
            cursor=lambda row: {"values": [str(row["schema_name"]), str(row["name"])]},
        )

    async def records(
        self,
        *,
        collection: str,
        fields: list[str] | None,
        filters: dict[str, Any] | None,
        order_by: str | None,
        descending: bool,
        after: dict[str, Any] | None,
        limit: int,
        offset: int,
    ) -> PageResult:
        schema_name, table_name = self._collection_parts(collection)
        columns, primary_key, _table_type = await self._collection_metadata(collection)
        available_columns = [str(column["column_name"]) for column in columns]
        available_set = set(available_columns)

        selected_fields = fields or available_columns
        if not selected_fields or len(selected_fields) > 100:
            raise RepositoryValidationError(
                "fields must contain between 1 and 100 columns"
            )
        if len(selected_fields) != len(set(selected_fields)):
            raise RepositoryValidationError("fields must not contain duplicates")
        invalid_fields = sorted(set(selected_fields) - available_set)
        if invalid_fields:
            raise RepositoryValidationError(
                "unknown fields: " + ", ".join(invalid_fields[:5])
            )

        filters = filters or {}
        if len(filters) > 20:
            raise RepositoryValidationError("filters may contain at most 20 fields")
        invalid_filters = sorted(set(filters) - available_set)
        if invalid_filters:
            raise RepositoryValidationError(
                "unknown filter fields: " + ", ".join(invalid_filters[:5])
            )

        sort_field = order_by or (
            primary_key[0] if primary_key else available_columns[0]
        )
        if sort_field not in available_set:
            raise RepositoryValidationError("orderBy is not a collection field")

        table_identifier = sql.Identifier(schema_name, table_name)
        predicate = sql.SQL("TRUE")
        params: dict[str, Any] = {"limit": limit + 1, "offset": offset}
        history_by_id = (
            (schema_name, table_name) == ("analytics", "card_popularity_history")
            and _table_type == "VIEW"
            and not filters
            and sort_field == "id"
            and primary_key == ["id"]
        )
        # Push text equality through both branches of the history view before
        # expanding monthly arrays. JSON containment still handles nulls and numbers.
        if (schema_name, table_name) == ("analytics", "card_popularity_history"):
            filters = filters.copy()
            for field in ("card_name", "source_id", "class", "archetype", "recorded_at"):
                if isinstance(filters.get(field), str):
                    key = f"history_{field}"
                    predicate = sql.SQL("({}) AND {} = {}").format(
                        predicate, sql.Identifier(field), sql.Placeholder(key)
                    )
                    params[key] = filters.pop(field)
        if filters:
            predicate = sql.SQL("({}) AND to_jsonb(source_row) @> %(filters)s::jsonb").format(
                predicate
            )
            params["filters"] = json.dumps(filters, ensure_ascii=False)
        if (schema_name, table_name) == ("analytics", "decks"):
            predicate = sql.SQL("({}) AND source_id <> ALL(%(excluded_sources)s)").format(predicate)
            params["excluded_sources"] = list(RETIRED_DECK_SOURCES)
        count_predicate = predicate
        selected_identifiers = sql.SQL(", ").join(
            sql.Identifier(field) for field in selected_fields
        )
        direction = sql.SQL("DESC") if descending else sql.SQL("ASC")
        cursor_mode = str(after.get("mode")) if after else None
        if cursor_mode not in {None, "keyset", "offset"}:
            raise RepositoryValidationError("after is not a valid records cursor")
        if cursor_mode == "offset":
            cursor_offset = after.get("offset") if after else None
            if not isinstance(cursor_offset, int) or cursor_offset < 0:
                raise RepositoryValidationError("after is not a valid records cursor")
            params["offset"] = cursor_offset
            params["limit"] = limit + 1
        elif cursor_mode == "keyset":
            after_sort = after.get("sort") if after else None
            after_keys = after.get("keys") if after else None
            if not primary_key or not isinstance(after_keys, list):
                raise RepositoryValidationError("after is not a valid records cursor")
            if len(after_keys) != len(primary_key):
                raise RepositoryValidationError("after is not a valid records cursor")
            params["after_sort"] = after_sort
            params["after_sort_null"] = after_sort is None
            for index, value in enumerate(after_keys):
                params[f"after_key_{index}"] = value
            comparison = sql.SQL("<") if descending else sql.SQL(">")
            key_columns = sql.SQL(", ").join(
                sql.Identifier(column) for column in primary_key
            )
            key_parameters = sql.SQL(", ").join(
                sql.Placeholder(f"after_key_{index}")
                for index in range(len(primary_key))
            )
            keyset_predicate = sql.SQL(
                "((NOT %(after_sort_null)s AND ({} {} %(after_sort)s OR {} IS NULL)) "
                "OR ({} IS NOT DISTINCT FROM %(after_sort)s AND ({}) > ({})))"
            ).format(
                sql.Identifier(sort_field),
                comparison,
                sql.Identifier(sort_field),
                sql.Identifier(sort_field),
                key_columns,
                key_parameters,
            )
            predicate = sql.SQL("({}) AND ({})").format(predicate, keyset_predicate)
            params["offset"] = 0
            params["limit"] = limit + 1
        count_query = sql.SQL(
            "SELECT count(*)::bigint AS total FROM {} AS source_row WHERE {}"
        ).format(
            table_identifier,
            count_predicate,
        )
        # Older mirrors and imports lack the directory. Use the same generic
        # query for them and for all non-ID orders and filtered requests.
        if history_by_id:
            if type(params["offset"]) is not int or not 0 <= params["offset"] <= 100_000:
                raise RepositoryValidationError("after is not a valid history cursor")
            boundary = params.get("after_sort")
            if cursor_mode == "keyset" and (
                type(boundary) is not int
                or type(params["after_key_0"]) is not int
                or not -(2**63) <= boundary < 2**63
                or boundary != params["after_key_0"]
            ):
                raise RepositoryValidationError("after is not a valid history cursor")
            support = await self._fetch_one(
                "SELECT to_regprocedure('analytics.card_history_page(bigint,boolean,integer,integer)')"
                " IS NOT NULL AND to_regprocedure('analytics.card_history_size()')"
                " IS NOT NULL AS ready"
            )
            if support and support["ready"]:
                count_query = sql.SQL("SELECT analytics.card_history_size() AS total")
                table_identifier = sql.SQL(
                    "analytics.card_history_page(%(boundary)s::bigint, %(backwards)s,"
                    " %(limit)s::integer, %(page_offset)s::integer)"
                )
                params.update(
                    boundary=boundary, backwards=descending,
                    page_offset=params["offset"], offset=0,
                )
                # The function already applied both cursor and offset.
                predicate = sql.SQL("TRUE")
        cursor_fields = [sort_field, *primary_key]
        cursor_identifiers = sql.SQL(", ").join(
            sql.Identifier(field) for field in cursor_fields
        )
        tie_breakers = sql.SQL("")
        if primary_key:
            tie_breakers = sql.SQL(", ") + sql.SQL(", ").join(
                sql.Identifier(column) for column in primary_key
            )
        rows_query = sql.SQL(
            "SELECT to_jsonb(result_row) - '__cursor' AS item, "
            "result_row.__cursor AS cursor FROM ("
            "SELECT {}, jsonb_build_array({}) AS __cursor "
            "FROM {} AS source_row WHERE {} "
            "ORDER BY {} {} NULLS LAST{} LIMIT %(limit)s OFFSET %(offset)s"
            ") AS result_row"
        ).format(
            selected_identifiers,
            cursor_identifiers,
            table_identifier,
            predicate,
            sql.Identifier(sort_field),
            direction,
            tie_breakers,
        )
        result = await self._fetch_page(
            count_query=count_query, rows_query=rows_query, params=params
        )
        rows = result.items[:limit]
        items = [dict(row["item"]) for row in rows]
        has_next_page = len(result.items) > limit
        next_cursor: dict[str, Any] | None = None
        if has_next_page and rows:
            cursor_values = list(rows[-1]["cursor"])
            if primary_key:
                next_cursor = {
                    "mode": "keyset",
                    "sort": cursor_values[0],
                    "keys": cursor_values[1:],
                }
            else:
                next_cursor = {
                    "mode": "offset",
                    "offset": int(params["offset"]) + limit,
                }
        return PageResult(
            items=items,
            total=result.total,
            has_next_page=has_next_page,
            next_cursor=next_cursor,
        )

    async def close(self) -> None:
        async with self._pool_lock:
            if self._pool is not None:
                await self._pool.close()
                self._pool = None


_repository: GraphQLRepository = PostgresGraphQLRepository()


def get_graphql_repository() -> GraphQLRepository:
    return _repository


async def close_graphql_repository() -> None:
    await _repository.close()
