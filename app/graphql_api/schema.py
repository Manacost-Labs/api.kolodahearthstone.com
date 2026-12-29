from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any

import strawberry
from fastapi import Request
from graphql import GraphQLError
from strawberry.extensions import MaxAliasesLimiter, MaxTokensLimiter, QueryDepthLimiter
from strawberry.fastapi import BaseContext
from strawberry.scalars import JSON
from strawberry.types import Info

from .. import config
from ..api_tokens import ApiTokenError, authenticate_api_token, extract_api_token
from .repository import (
    GraphQLRepository,
    PageResult,
    RepositoryUnavailable,
    RepositoryValidationError,
)

MAX_PAGE_SIZE = 200
MAX_OFFSET = 100_000


class GraphQLContext(BaseContext):
    def __init__(self, repository: GraphQLRepository, request: Request) -> None:
        self.repository = repository
        self.request = request


@strawberry.type
class PageInfo:
    limit: int
    offset: int
    total: int
    has_next_page: bool
    next_cursor: str | None = None


@strawberry.type
class ApiHealth:
    status: str
    database_connected: bool
    checked_at: datetime
    source_count: int
    unhealthy_source_count: int
    latest_sync_at: datetime | None


@strawberry.type
class Card:
    collection: str
    card_id: str
    dbf: int | None
    name_ru: str | None
    name_en: str | None
    card_type: str | None
    mana_cost: int | None
    attack: int | None
    health: int | None
    image_url: str | None
    horizontal_image_url: str | None
    is_active: bool | None
    updated_at: datetime | None


@strawberry.type
class CardConnection:
    items: list[Card]
    page_info: PageInfo


@strawberry.type
class BattlegroundHero:
    card_id: str
    dbf: int
    hero_id: int | None
    name_en: str
    name_ru: str | None
    health: int | None
    armor: int | None
    duos_armor: int | None
    armor_text: str | None
    race: str | None
    hero_description: str | None
    hero_image_url: str | None
    hero_full_art_url: str | None
    horizontal_image_url: str | None
    hero_power_dbf: int | None
    hero_power: JSON | None
    buddy_dbf: int | None
    buddy: JSON | None
    availability: JSON | None
    status: str
    fetched_at: datetime | None
    updated_at: datetime | None


@strawberry.type
class BattlegroundHeroConnection:
    items: list[BattlegroundHero]
    page_info: PageInfo


@strawberry.type
class GameStatistic:
    source_id: str
    dataset_version: str
    domain: str
    snapshot_entity_type: str
    format_name: str | None
    rank_range: str | None
    period: str | None
    mode: str | None
    rating_bracket: str | None
    patch: str | None
    snapshot_source_url: str | None
    fetched_at: datetime | None
    metadata: JSON | None
    entity_key: str
    entity_type: str
    card_id: str | None
    dbf_id: int | None
    name: str | None
    name_ru: str | None
    class_name: str | None
    tier: str | None
    games: int | None
    win_rate: float | None
    popularity: float | None
    pick_rate: float | None
    avg_placement: float | None
    score: float | None
    image_url: str | None
    source_url: str | None
    metrics: JSON | None
    snapshot_id: int | None


@strawberry.type
class GameStatisticConnection:
    items: list[GameStatistic]
    page_info: PageInfo


@strawberry.type
class PatchMetricDelta:
    metric: str
    before_value: float | None
    after_value: float | None
    absolute_change: float | None
    percent_change: float | None


@strawberry.type
class StatisticPatchComparison:
    entity_key: str
    from_patch: str
    to_patch: str
    before: GameStatistic | None
    after: GameStatistic | None
    deltas: list[PatchMetricDelta]


@strawberry.type
class Archetype:
    snapshot_id: int
    archetype_id: int
    name: str
    player_class: str | None
    game_type: str
    rank_range: str
    region: str
    total_games: int | None
    win_rate: float | None
    pct_of_class: float | None
    pct_of_total: float | None
    fetched_at: datetime | None


@strawberry.type
class ArchetypeConnection:
    items: list[Archetype]
    page_info: PageInfo


@strawberry.type
class BattlegroundMinion:
    snapshot_id: int
    dbf_id: int
    card_id: str | None
    name: str | None
    name_ru: str | None
    tavern_tier: int | None
    mmr_percentile: str
    time_range: str
    impact: float | None
    combat_winrate: float | None
    popularity: float | None
    games_with_minion: int | None
    avg_placement_with: float | None
    horizontal_image_url: str | None
    fetched_at: datetime | None


@strawberry.type
class BattlegroundMinionConnection:
    items: list[BattlegroundMinion]
    page_info: PageInfo


@strawberry.type
class DataSource:
    source_id: str
    display_name: str
    source_kind: str
    target_schema: str
    sync_mode: str
    is_enabled: bool
    last_synced_at: datetime | None
    last_run_started_at: datetime | None
    last_run_completed_at: datetime | None
    last_run_state: str | None
    last_rows_read: int | None
    last_rows_written: int | None
    last_error_code: str | None
    seconds_since_sync: int | None


@strawberry.type
class DataSourceConnection:
    items: list[DataSource]
    page_info: PageInfo


@strawberry.enum
class SearchEntityKind(str, Enum):
    CARD = "card"
    MINION = "minion"
    HERO = "hero"
    ARCHETYPE = "archetype"
    SOURCE = "source"


@strawberry.type
class SearchResult:
    kind: SearchEntityKind
    entity_id: str
    name: str
    name_ru: str | None
    subtitle: str | None
    image_url: str | None
    source_id: str
    updated_at: datetime | None
    metadata: JSON
    horizontal_image_url: str | None


@strawberry.type
class SearchResultConnection:
    items: list[SearchResult]
    page_info: PageInfo


@strawberry.type
class Dataset:
    source_id: str
    dataset_version: str
    fetched_at: datetime | None
    state: str | None
    imported_at: datetime
    payload_type: str | None
    payload_bytes: int


@strawberry.type
class DatasetConnection:
    items: list[Dataset]
    page_info: PageInfo


@strawberry.type
class DatasetSnapshot:
    source_id: str
    dataset_version: str
    fetched_at: datetime | None
    state: str | None
    imported_at: datetime
    payload_type: str | None
    payload_bytes: int
    payload: JSON


@strawberry.type
class CollectionColumn:
    name: str
    data_type: str
    database_type: str
    nullable: bool


@strawberry.type
class DataCollection:
    schema_name: str
    name: str
    collection: str
    table_type: str
    estimated_row_count: int
    columns: list[CollectionColumn]
    primary_key: list[str]


@strawberry.type
class DataCollectionConnection:
    items: list[DataCollection]
    page_info: PageInfo


@strawberry.type
class RecordConnection:
    items: list[JSON]
    page_info: PageInfo


def _validation_error(message: str) -> GraphQLError:
    return GraphQLError(message, extensions={"code": "VALIDATION_ERROR"})


def _normalize_page(limit: int, offset: int) -> tuple[int, int]:
    if limit < 1 or limit > MAX_PAGE_SIZE:
        raise _validation_error(f"limit must be between 1 and {MAX_PAGE_SIZE}")
    if offset < 0 or offset > MAX_OFFSET:
        raise _validation_error(f"offset must be between 0 and {MAX_OFFSET}")
    return limit, offset


def _normalize_text(value: str | None, field: str, max_length: int = 120) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > max_length:
        raise _validation_error(f"{field} must be at most {max_length} characters")
    return normalized


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _cursor_scope(kind: str, filters: dict[str, Any]) -> str:
    encoded = json.dumps(
        {"kind": kind, "filters": filters},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()[:24]


def _encode_cursor(kind: str, data: dict[str, Any], scope: str) -> str:
    payload = json.dumps(
        {"v": 2, "kind": kind, "scope": scope, "data": data},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def _decode_cursor(value: str, kind: str, scope: str) -> dict[str, Any]:
    if not value or len(value) > 1_024:
        raise _validation_error(f"after is not a valid {kind} cursor")
    try:
        padding = "=" * (-len(value) % 4)
        payload = json.loads(
            base64.b64decode(value + padding, altchars=b"-_", validate=True)
        )
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError):
        raise _validation_error(f"after is not a valid {kind} cursor") from None
    if (
        not isinstance(payload, dict)
        or payload.get("v") != 2
        or payload.get("kind") != kind
        or payload.get("scope") != scope
        or not isinstance(payload.get("data"), dict)
    ):
        raise _validation_error(f"after is not a valid {kind} cursor")
    return payload["data"]


def _decode_values_cursor(value: str, kind: str, scope: str) -> list[Any]:
    data = _decode_cursor(value, kind, scope)
    values = data.get("values")
    if not isinstance(values, list) or len(values) > 20:
        raise _validation_error(f"after is not a valid {kind} cursor")
    return values


def _normalize_after(after: str | None, offset: int) -> str | None:
    normalized = _normalize_text(after, "after", 1_024)
    if normalized is not None and offset != 0:
        raise _validation_error("after and a non-zero offset cannot be combined")
    return normalized


def _result_cursor(
    result: PageResult,
    *,
    kind: str,
    scope: str,
    fallback: dict[str, Any] | None = None,
) -> str | None:
    data = result.next_cursor or fallback
    return _encode_cursor(kind, data, scope) if data else None


def _page_info(
    result: PageResult,
    limit: int,
    offset: int,
    *,
    next_cursor: str | None = None,
) -> PageInfo:
    has_next_page = (
        result.has_next_page
        if result.has_next_page is not None
        else offset + len(result.items) < result.total
    )
    return PageInfo(
        limit=limit,
        offset=offset,
        total=result.total,
        has_next_page=has_next_page,
        next_cursor=next_cursor if has_next_page else None,
    )


def _repository(info: Info[GraphQLContext, None]) -> GraphQLRepository:
    return info.context.repository


def _require_full_access(info: Info[GraphQLContext, None]) -> None:
    try:
        supplied = extract_api_token(
            info.context.request.headers.get("Authorization"),
            info.context.request.headers.get("X-API-Key"),
        )
        authenticate_api_token(
            supplied,
            required_scope="database:read",
            legacy_key=config.api_key(),
        )
    except ApiTokenError as error:
        code = "FORBIDDEN" if error.status_code == 403 else "UNAUTHORIZED"
        raise GraphQLError(
            "Missing or invalid X-API-Key",
            extensions={"code": code},
        ) from None


async def _hsguru_statistics(
    info: Info[GraphQLContext, None],
    *,
    kind: str,
    archetype: str | None,
    deck_id: int | None,
    format_name: str | None,
    rank: str,
    period: str,
    coin: str,
    opponent_class: str,
    min_mull_count: int = 0,
    min_drawn_count: int = 0,
) -> Any:
    from ..hsguru_mulligan import (
        ANY_OPPONENT,
        COINS,
        FORMAT_IDS,
        OPPONENT_CLASSES,
        RANKS,
        assemble_statistics,
        current_period,
    )

    name = _normalize_text(archetype, "archetype", 200)
    if (name is None) == (deck_id is None):
        raise _validation_error("Pass exactly one of archetype or deckId")
    if deck_id is not None and not 1 <= deck_id <= 2_000_000_000:
        raise _validation_error("deckId is out of range")
    brawl = format_name == "brawl" and kind == "cards"
    if format_name is not None and format_name not in FORMAT_IDS and not brawl:
        raise _validation_error("unsupported HSGuru statistics format")
    if name is not None and format_name is None:
        raise _validation_error("format is required with archetype")
    if rank not in RANKS:
        raise _validation_error(f"rank must be one of {', '.join(RANKS)}")
    if coin not in COINS:
        raise _validation_error(f"coin must be one of {', '.join(COINS)}")
    if opponent_class not in {ANY_OPPONENT, *OPPONENT_CLASSES}:
        raise _validation_error("opponentClass must be any or an upper-case class key")
    resolved_period = _normalize_text(period, "period", 64)
    if resolved_period == "current" and brawl:
        resolved_period = "brawl"
    elif resolved_period == "current":
        resolved_period = await asyncio.to_thread(current_period)
        if not resolved_period:
            raise GraphQLError(
                "The current HSGuru period is temporarily unavailable",
                extensions={"code": "SERVICE_UNAVAILABLE"},
            )
    if not resolved_period:
        raise _validation_error("period is required")
    found = await _call_repository(
        _repository(info).hsguru_statistics(
            kind=kind,
            subject_type="archetype" if name is not None else "deck",
            format_name=format_name,
            archetype=name,
            deck_id=deck_id,
            rank=rank,
            period=resolved_period,
            coin=coin,
            opponent_class=opponent_class,
        )
    )
    if not found:
        return None
    return assemble_statistics(
        found["target"],
        found["snapshot"],
        found["rows"],
        min_mull_count=min_mull_count,
        min_drawn_count=min_drawn_count,
    )


def _streamer_fetch(info: Info[GraphQLContext, None]) -> Any:
    repository = _repository(info)

    async def fetch(query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        return await _call_repository(repository.hsguru_streamer_rows(query, params))

    return fetch


def _streamer_filters(
    format_name: str | None,
    player_class: str | None,
    language: str | None = None,
) -> None:
    from ..hsguru_streamers import CLASSES, FORMATS

    if format_name is not None and format_name not in FORMATS:
        raise _validation_error(f"format must be one of {', '.join(FORMATS)}")
    if player_class is not None and player_class not in CLASSES:
        raise _validation_error("playerClass must be an upper-case class key")
    if language is not None and not (len(language) == 2 and language.isalpha()):
        raise _validation_error("language must be a two-letter code")


def _streamer_page(limit: int, offset: int, maximum: int) -> None:
    if not 1 <= limit <= maximum:
        raise _validation_error(f"limit must be between 1 and {maximum}")
    if not 0 <= offset <= 100_000:
        raise _validation_error("offset must be between 0 and 100000")


async def _hsreplay_mulligan(
    info: Info[GraphQLContext, None],
    *,
    deck: str,
    format_name: str | None,
    rank: str,
    initiative: str,
    period: str,
    opponent_class: str,
) -> Any:
    from ..hsreplay_mulligan import (
        ANY_OPPONENT,
        FORMATS,
        INITIATIVES,
        OPPONENT_CLASSES,
        PERIODS,
        RANKS,
        Selector,
        SliceUnavailable,
        resolve_slice,
    )

    deck_id = _normalize_text(deck, "deck", 40)
    if not deck_id or not deck_id.isalnum() or len(deck_id) < 8:
        raise _validation_error("deck must be an HSReplay deck shortid")
    if format_name is not None and format_name not in FORMATS:
        raise _validation_error("format must be standard or wild")
    if rank not in RANKS:
        raise _validation_error(f"rank must be one of {', '.join(RANKS)}")
    if initiative not in INITIATIVES:
        raise _validation_error(f"initiative must be one of {', '.join(INITIATIVES)}")
    if period not in PERIODS:
        raise _validation_error(f"period must be one of {', '.join(PERIODS)}")
    if opponent_class not in {ANY_OPPONENT, *OPPONENT_CLASSES}:
        raise _validation_error("opponentClass must be any or an upper-case class key")
    selector = Selector(
        deck_id=deck_id,
        format_name=format_name,
        rank=rank,
        initiative=initiative,
        period=period,
        opponent_class=opponent_class,
    )
    found = await _call_repository(
        _repository(info).hsreplay_mulligan(
            deck_id=deck_id,
            format_name=format_name,
            rank=rank,
            initiative=initiative,
            period=period,
            opponent_class=opponent_class,
        )
    )
    try:
        return resolve_slice(found, selector)
    except SliceUnavailable as exc:
        if exc.status == 404:
            return None
        raise GraphQLError(
            exc.detail,
            extensions={
                "code": "PREMIUM_SESSION_UNAVAILABLE",
                "premiumSession": exc.premium_session,
            },
        ) from None


async def _hsguru_dataset_view(
    info: Info[GraphQLContext, None], source_id: str, select: Any
) -> Any:
    """Select from the latest imported HSGuru Brawl/esports dataset (REST shape)."""

    from ..hsguru_coverage_views import structured_of

    row = await _call_repository(_repository(info).dataset(source_id, None))
    structured = structured_of((row or {}).get("payload"))
    if not structured:
        return None
    try:
        return select(structured)
    except ValueError as exc:
        raise _validation_error(str(exc)) from None
    except LookupError:
        return None


def _leaderboard_selector(region: str, mode: str, season: int | None) -> None:
    from ..blizzard_leaderboards import MODES, REGIONS

    if region not in REGIONS:
        raise _validation_error(f"region must be one of {', '.join(REGIONS)}")
    if mode not in MODES:
        raise _validation_error(f"mode must be one of {', '.join(MODES)}")
    if season is not None and not 0 <= season <= 100_000:
        raise _validation_error("season is out of range")


async def _hsreplay_card_choices(
    info: Info[GraphQLContext, None],
    *,
    card: str,
    format_name: str | None,
    rank: str,
) -> Any:
    from ..card_choice_pools import load_card_base
    from ..hsreplay_card_choices import (
        FORMATS,
        RANKS,
        CardNotFound,
        assemble,
        default_format,
        resolve_card,
    )

    ref = _normalize_text(card, "card", 40)
    if not ref:
        raise _validation_error("card must be a card id or dbf id")
    if format_name is not None and format_name not in FORMATS:
        raise _validation_error("format must be standard or wild")
    if rank not in RANKS:
        raise _validation_error(f"rank must be one of {', '.join(RANKS)}")
    base = await asyncio.to_thread(load_card_base)
    try:
        found_card = resolve_card(base, ref)
    except CardNotFound:
        return None
    chosen = format_name or default_format(base, found_card)
    stored = await _call_repository(
        _repository(info).hsreplay_card_choices(
            card_id=str(found_card["id"]), format_name=chosen, rank=rank
        )
    )
    return await asyncio.to_thread(assemble, base, found_card, chosen, rank, stored)


async def _call_repository(operation: Any) -> Any:
    try:
        return await operation
    except RepositoryValidationError as exc:
        raise _validation_error(str(exc)) from None
    except RepositoryUnavailable:
        raise GraphQLError(
            "The central data store is temporarily unavailable",
            extensions={"code": "SERVICE_UNAVAILABLE"},
        ) from None


def _card(row: dict[str, Any]) -> Card:
    return Card(**row)


def _hero(row: dict[str, Any]) -> BattlegroundHero:
    return BattlegroundHero(
        card_id=row["card_id"],
        dbf=row["dbf"],
        hero_id=row.get("hero_id"),
        name_en=row["name_en"],
        name_ru=row.get("name_ru"),
        health=row.get("health"),
        armor=row.get("armor"),
        duos_armor=row.get("duos_armor"),
        armor_text=row.get("armor_text"),
        race=row.get("race"),
        hero_description=row.get("hero_description"),
        hero_image_url=row.get("hero_image_url"),
        hero_full_art_url=row.get("hero_full_art_url"),
        horizontal_image_url=row.get("horizontal_image_url"),
        hero_power_dbf=row.get("hero_power_dbf"),
        hero_power=row.get("hero_power_json"),
        buddy_dbf=row.get("buddy_dbf"),
        buddy=row.get("buddy_json"),
        availability=row.get("availability_json"),
        status=row["status"],
        fetched_at=row.get("fetched_at"),
        updated_at=row.get("updated_at"),
    )


def _statistic(row: dict[str, Any]) -> GameStatistic:
    return GameStatistic(
        **{
            **row,
            "snapshot_id": row.get("snapshot_id"),
            "win_rate": _optional_float(row.get("win_rate")),
            "popularity": _optional_float(row.get("popularity")),
            "pick_rate": _optional_float(row.get("pick_rate")),
            "avg_placement": _optional_float(row.get("avg_placement")),
            "score": _optional_float(row.get("score")),
        }
    )


def _search_result(row: dict[str, Any]) -> SearchResult:
    return SearchResult(
        kind=SearchEntityKind(str(row["kind"])),
        entity_id=str(row["entity_id"]),
        name=str(row["name"]),
        name_ru=row.get("name_ru"),
        subtitle=row.get("subtitle"),
        image_url=row.get("image_url"),
        source_id=str(row["source_id"]),
        updated_at=row.get("updated_at"),
        metadata=row.get("metadata") or {},
        horizontal_image_url=row.get("horizontal_image_url"),
    )


def _metric_delta(
    metric: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> PatchMetricDelta:
    before_value = _optional_float(before.get(metric)) if before else None
    after_value = _optional_float(after.get(metric)) if after else None
    absolute_change = (
        after_value - before_value
        if before_value is not None and after_value is not None
        else None
    )
    percent_change = (
        absolute_change / abs(before_value) * 100
        if absolute_change is not None and before_value not in {None, 0.0}
        else None
    )
    return PatchMetricDelta(
        metric=metric,
        before_value=before_value,
        after_value=after_value,
        absolute_change=absolute_change,
        percent_change=percent_change,
    )


def _archetype(row: dict[str, Any]) -> Archetype:
    return Archetype(
        **{
            **row,
            "win_rate": _optional_float(row.get("win_rate")),
            "pct_of_class": _optional_float(row.get("pct_of_class")),
            "pct_of_total": _optional_float(row.get("pct_of_total")),
        }
    )


def _minion(row: dict[str, Any]) -> BattlegroundMinion:
    return BattlegroundMinion(
        **{
            **row,
            "impact": _optional_float(row.get("impact")),
            "combat_winrate": _optional_float(row.get("combat_winrate")),
            "popularity": _optional_float(row.get("popularity")),
            "avg_placement_with": _optional_float(row.get("avg_placement_with")),
        }
    )


@strawberry.type
class Query:
    @strawberry.field(
        description="Availability and freshness of the central data store."
    )
    async def health(self, info: Info[GraphQLContext, None]) -> ApiHealth:
        row = await _call_repository(_repository(info).health())
        checked_at = row.get("checked_at")
        if not isinstance(checked_at, datetime):
            checked_at = datetime.now().astimezone()
        unhealthy = int(row.get("unhealthy_source_count") or 0)
        return ApiHealth(
            status="ok" if unhealthy == 0 else "degraded",
            database_connected=True,
            checked_at=checked_at,
            source_count=int(row.get("source_count") or 0),
            unhealthy_source_count=unhealthy,
            latest_sync_at=row.get("latest_sync_at"),
        )

    @strawberry.field(
        description="Unified catalog of constructed and Battlegrounds cards."
    )
    async def cards(
        self,
        info: Info[GraphQLContext, None],
        search: str | None = None,
        collection: str | None = None,
        card_type: str | None = None,
        active: bool | None = None,
        after: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> CardConnection:
        limit, offset = _normalize_page(limit, offset)
        normalized_search = _normalize_text(search, "search")
        normalized_collection = _normalize_text(collection, "collection", 40)
        normalized_card_type = _normalize_text(card_type, "cardType", 40)
        scope = _cursor_scope(
            "cards",
            {
                "search": normalized_search,
                "collection": normalized_collection,
                "cardType": normalized_card_type,
                "active": active,
            },
        )
        normalized_after = _normalize_after(after, offset)
        decoded_values = (
            _decode_values_cursor(normalized_after, "cards", scope)
            if normalized_after
            else None
        )
        decoded_after: tuple[str, str, str] | None = None
        if decoded_values is not None:
            if len(decoded_values) != 3 or not all(
                isinstance(item, str) for item in decoded_values
            ):
                raise _validation_error("after is not a valid cards cursor")
            decoded_after = (decoded_values[0], decoded_values[1], decoded_values[2])
        result = await _call_repository(
            _repository(info).cards(
                search=normalized_search,
                collection=normalized_collection,
                card_type=normalized_card_type,
                active=active,
                after=decoded_after,
                limit=limit,
                offset=offset,
            )
        )
        return CardConnection(
            items=[_card(row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=(
                    _result_cursor(
                        result,
                        kind="cards",
                        scope=scope,
                        fallback=(
                            {
                                "values": [
                                    str(result.items[-1]["collection"]),
                                    str(
                                        result.items[-1].get("name_ru")
                                        or result.items[-1].get("name_en")
                                        or ""
                                    ),
                                    str(result.items[-1]["card_id"]),
                                ]
                            }
                            if result.items
                            else None
                        ),
                    )
                ),
            ),
        )

    @strawberry.field(description="One card by stable Blizzard card ID.")
    async def card(
        self,
        info: Info[GraphQLContext, None],
        card_id: str,
        collection: str | None = None,
    ) -> Card | None:
        normalized_id = _normalize_text(card_id, "cardId", 64)
        if normalized_id is None:
            raise _validation_error("cardId is required")
        row = await _call_repository(
            _repository(info).card(
                normalized_id, _normalize_text(collection, "collection", 40)
            )
        )
        return _card(row) if row else None

    @strawberry.field(
        description="Battlegrounds heroes with hero-shaped artwork and details."
    )
    async def battleground_heroes(
        self,
        info: Info[GraphQLContext, None],
        search: str | None = None,
        status: str | None = "ok",
        after: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> BattlegroundHeroConnection:
        limit, offset = _normalize_page(limit, offset)
        normalized_search = _normalize_text(search, "search")
        normalized_status = _normalize_text(status, "status", 32)
        scope = _cursor_scope(
            "heroes", {"search": normalized_search, "status": normalized_status}
        )
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).battleground_heroes(
                search=normalized_search,
                status=normalized_status,
                after=(
                    _decode_values_cursor(normalized_after, "heroes", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return BattlegroundHeroConnection(
            items=[_hero(row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="heroes", scope=scope),
            ),
        )

    @strawberry.field(description="Normalized statistics from every integrated source.")
    async def statistics(
        self,
        info: Info[GraphQLContext, None],
        search: str | None = None,
        domain: str | None = None,
        entity_type: str | None = None,
        source_id: str | None = None,
        format_name: str | None = None,
        rank_range: str | None = None,
        mode: str | None = None,
        patch: str | None = None,
        after: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> GameStatisticConnection:
        limit, offset = _normalize_page(limit, offset)
        normalized_filters = {
            "search": _normalize_text(search, "search"),
            "domain": _normalize_text(domain, "domain", 64),
            "entityType": _normalize_text(entity_type, "entityType", 64),
            "sourceId": _normalize_text(source_id, "sourceId", 120),
            "formatName": _normalize_text(format_name, "formatName", 64),
            "rankRange": _normalize_text(rank_range, "rankRange", 64),
            "mode": _normalize_text(mode, "mode", 64),
            "patch": _normalize_text(patch, "patch", 64),
        }
        scope = _cursor_scope("statistics", normalized_filters)
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).statistics(
                search=normalized_filters["search"],
                domain=normalized_filters["domain"],
                entity_type=normalized_filters["entityType"],
                source_id=normalized_filters["sourceId"],
                format_name=normalized_filters["formatName"],
                rank_range=normalized_filters["rankRange"],
                mode=normalized_filters["mode"],
                patch=normalized_filters["patch"],
                after=(
                    _decode_values_cursor(normalized_after, "statistics", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return GameStatisticConnection(
            items=[_statistic(row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="statistics", scope=scope),
            ),
        )

    @strawberry.field(
        description=(
            "Stored snapshots for one statistic entity across patches: every snapshot "
            "of the last 14 days, the last one of each day before that."
        )
    )
    async def statistic_history(
        self,
        info: Info[GraphQLContext, None],
        entity_key: str,
        domain: str | None = None,
        entity_type: str | None = None,
        source_id: str | None = None,
        format_name: str | None = None,
        rank_range: str | None = None,
        mode: str | None = None,
        patch: str | None = None,
        after: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> GameStatisticConnection:
        limit, offset = _normalize_page(limit, offset)
        normalized_entity = _normalize_text(entity_key, "entityKey", 160)
        if normalized_entity is None:
            raise _validation_error("entityKey is required")
        normalized_filters = {
            "entityKey": normalized_entity,
            "domain": _normalize_text(domain, "domain", 64),
            "entityType": _normalize_text(entity_type, "entityType", 64),
            "sourceId": _normalize_text(source_id, "sourceId", 120),
            "formatName": _normalize_text(format_name, "formatName", 64),
            "rankRange": _normalize_text(rank_range, "rankRange", 64),
            "mode": _normalize_text(mode, "mode", 64),
            "patch": _normalize_text(patch, "patch", 64),
        }
        scope = _cursor_scope("statistic_history", normalized_filters)
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).statistic_history(
                entity_key=normalized_entity,
                domain=normalized_filters["domain"],
                entity_type=normalized_filters["entityType"],
                source_id=normalized_filters["sourceId"],
                format_name=normalized_filters["formatName"],
                rank_range=normalized_filters["rankRange"],
                mode=normalized_filters["mode"],
                patch=normalized_filters["patch"],
                after=(
                    _decode_values_cursor(normalized_after, "statistic_history", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return GameStatisticConnection(
            items=[_statistic(row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(
                    result,
                    kind="statistic_history",
                    scope=scope,
                ),
            ),
        )

    @strawberry.field(
        description="Compare the latest stored values for one entity in two patches."
    )
    async def compare_statistic_patches(
        self,
        info: Info[GraphQLContext, None],
        entity_key: str,
        from_patch: str,
        to_patch: str,
        domain: str | None = None,
        entity_type: str | None = None,
        source_id: str | None = None,
        format_name: str | None = None,
        rank_range: str | None = None,
        mode: str | None = None,
    ) -> StatisticPatchComparison:
        normalized_entity = _normalize_text(entity_key, "entityKey", 160)
        normalized_from = _normalize_text(from_patch, "fromPatch", 64)
        normalized_to = _normalize_text(to_patch, "toPatch", 64)
        if normalized_entity is None:
            raise _validation_error("entityKey is required")
        if normalized_from is None or normalized_to is None:
            raise _validation_error("fromPatch and toPatch are required")
        filters = {
            "entity_key": normalized_entity,
            "domain": _normalize_text(domain, "domain", 64),
            "entity_type": _normalize_text(entity_type, "entityType", 64),
            "source_id": _normalize_text(source_id, "sourceId", 120),
            "format_name": _normalize_text(format_name, "formatName", 64),
            "rank_range": _normalize_text(rank_range, "rankRange", 64),
            "mode": _normalize_text(mode, "mode", 64),
            "after": None,
            "limit": 1,
            "offset": 0,
        }
        before_result, after_result = await asyncio.gather(
            _call_repository(
                _repository(info).statistic_history(
                    **filters,
                    patch=normalized_from,
                )
            ),
            _call_repository(
                _repository(info).statistic_history(
                    **filters,
                    patch=normalized_to,
                )
            ),
        )
        before_row = before_result.items[0] if before_result.items else None
        after_row = after_result.items[0] if after_result.items else None
        metrics = (
            "games",
            "win_rate",
            "popularity",
            "pick_rate",
            "avg_placement",
            "score",
        )
        return StatisticPatchComparison(
            entity_key=normalized_entity,
            from_patch=normalized_from,
            to_patch=normalized_to,
            before=_statistic(before_row) if before_row else None,
            after=_statistic(after_row) if after_row else None,
            deltas=[_metric_delta(metric, before_row, after_row) for metric in metrics],
        )

    @strawberry.field(
        description="Latest archetype statistics by rank, format and region."
    )
    async def archetypes(
        self,
        info: Info[GraphQLContext, None],
        search: str | None = None,
        player_class: str | None = None,
        game_type: str | None = None,
        rank_range: str | None = None,
        region: str | None = None,
        after: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ArchetypeConnection:
        limit, offset = _normalize_page(limit, offset)
        normalized_filters = {
            "search": _normalize_text(search, "search"),
            "playerClass": _normalize_text(player_class, "playerClass", 64),
            "gameType": _normalize_text(game_type, "gameType", 64),
            "rankRange": _normalize_text(rank_range, "rankRange", 64),
            "region": _normalize_text(region, "region", 32),
        }
        scope = _cursor_scope("archetypes", normalized_filters)
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).archetypes(
                search=normalized_filters["search"],
                player_class=normalized_filters["playerClass"],
                game_type=normalized_filters["gameType"],
                rank_range=normalized_filters["rankRange"],
                region=normalized_filters["region"],
                after=(
                    _decode_values_cursor(normalized_after, "archetypes", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return ArchetypeConnection(
            items=[_archetype(row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="archetypes", scope=scope),
            ),
        )

    @strawberry.field(
        description="Battlegrounds minion performance by tier and MMR slice."
    )
    async def battleground_minions(
        self,
        info: Info[GraphQLContext, None],
        search: str | None = None,
        tavern_tier: int | None = None,
        mmr_percentile: str | None = None,
        time_range: str | None = None,
        after: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> BattlegroundMinionConnection:
        limit, offset = _normalize_page(limit, offset)
        if tavern_tier is not None and not 1 <= tavern_tier <= 7:
            raise _validation_error("tavernTier must be between 1 and 7")
        normalized_filters = {
            "search": _normalize_text(search, "search"),
            "tavernTier": tavern_tier,
            "mmrPercentile": _normalize_text(mmr_percentile, "mmrPercentile", 64),
            "timeRange": _normalize_text(time_range, "timeRange", 64),
        }
        scope = _cursor_scope("minions", normalized_filters)
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).battleground_minions(
                search=normalized_filters["search"],
                tavern_tier=tavern_tier,
                mmr_percentile=normalized_filters["mmrPercentile"],
                time_range=normalized_filters["timeRange"],
                after=(
                    _decode_values_cursor(normalized_after, "minions", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return BattlegroundMinionConnection(
            items=[_minion(row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="minions", scope=scope),
            ),
        )

    @strawberry.field(
        description=(
            "Full HSReplay statistics of one Battlegrounds minion for an MMR/time-range "
            "slice: normal and golden totals, per-round arrays, board positions, copy "
            "purchase rates and median stats. Same shape as REST "
            "/v1/battlegrounds/minions/{minion}/stats."
        )
    )
    async def battleground_minion_stats(
        self,
        info: Info[GraphQLContext, None],
        minion: str,
        mmr_percentile: str = "TOP_50_PERCENT",
        time_range: str = "LAST_7_DAYS",
        composition_id: int = 0,
    ) -> JSON | None:
        from ..hsreplay_bg_minion_stats import (
            assemble_mirrored_stats,
            normalize_mmr,
            normalize_time_range,
            resolve_minion,
        )

        try:
            mmr = normalize_mmr(mmr_percentile)
            period = normalize_time_range(time_range)
        except ValueError as exc:
            raise _validation_error(str(exc)) from None
        if not 0 <= composition_id <= 10_000:
            raise _validation_error("compositionId must be between 0 and 10000")
        dbf_id = await asyncio.to_thread(resolve_minion, _normalize_text(minion, "minion", 40) or "")
        if dbf_id is None:
            return None
        repository = _repository(info)
        rows = await _call_repository(
            repository.battleground_minion_stats(
                dbf_id=dbf_id,
                mmr_percentile=mmr,
                time_range=period,
                composition_id=composition_id,
            )
        )
        if not rows:
            return None
        try:
            catalog = await repository.battleground_cards_by_dbf([dbf_id])
        except (RepositoryUnavailable, RepositoryValidationError):
            catalog = {}  # names and images are optional, as in REST
        return assemble_mirrored_stats(
            rows, dbf_id=dbf_id, composition_id=composition_id, catalog=catalog.get(dbf_id)
        )

    @strawberry.field(
        description=(
            "HSGuru mulligan guide of an archetype or deck for one slice: per card "
            "mulligan, drawn, not drawn and kept impact with counts. Pass exactly one of "
            "archetype (with format) or deckId; period 'current' is the current HSGuru "
            "window. Same shape as REST /v1/hsguru/mulligan."
        )
    )
    async def hsguru_mulligan(
        self,
        info: Info[GraphQLContext, None],
        archetype: str | None = None,
        deck_id: int | None = None,
        format: str | None = None,
        rank: str = "all",
        period: str = "current",
        coin: str = "any_player",
        opponent_class: str = "any",
        min_mull_count: int = 0,
        min_drawn_count: int = 0,
    ) -> JSON | None:
        if not 0 <= min_mull_count <= 1_000_000 or not 0 <= min_drawn_count <= 1_000_000:
            raise _validation_error("minimum counts must be between 0 and 1000000")
        return await _hsguru_statistics(
            info,
            kind="cards",
            archetype=archetype,
            deck_id=deck_id,
            format_name=format,
            rank=rank,
            period=period,
            coin=coin,
            opponent_class=opponent_class,
            min_mull_count=min_mull_count,
            min_drawn_count=min_drawn_count,
        )

    @strawberry.field(
        description=(
            "HSGuru winrate of an archetype or deck against each class, with the Total "
            "row. Same arguments as hsguruMulligan without the card filters; same shape "
            "as REST /v1/hsguru/class-matchups."
        )
    )
    async def hsguru_class_matchups(
        self,
        info: Info[GraphQLContext, None],
        archetype: str | None = None,
        deck_id: int | None = None,
        format: str | None = None,
        rank: str = "all",
        period: str = "current",
        coin: str = "any_player",
    ) -> JSON | None:
        return await _hsguru_statistics(
            info,
            kind="matchups",
            archetype=archetype,
            deck_id=deck_id,
            format_name=format,
            rank=rank,
            period=period,
            coin=coin,
            opponent_class="any",
        )

    @strawberry.field(
        description=(
            "HSGuru streamers who played a deck in the last `days` (0 = ever), live "
            "ones first: Twitch/YouTube/X links, avatar, live stream and the last "
            "`decks` decks. Sort: active, followers, decks or rank. Same shape as REST "
            "/v1/hsguru/streamers (`items`, `total`). Read from the central mirror, "
            "which trails the five-minute refresh by up to 15 minutes."
        )
    )
    async def hsguru_streamers(
        self,
        info: Info[GraphQLContext, None],
        q: str | None = None,
        format: str | None = None,
        player_class: str | None = None,
        language: str | None = None,
        live: bool = False,
        days: int = 30,
        sort: str = "active",
        limit: int = 24,
        offset: int = 0,
        decks: int = 3,
    ) -> JSON:
        from ..hsguru_streamers import POSTGRES_TABLES, SORTS, list_streamers

        _streamer_filters(format, player_class, language)
        _streamer_page(limit, offset, 100)
        if sort not in SORTS:
            raise _validation_error(f"sort must be one of {', '.join(SORTS)}")
        if not 0 <= days <= 3650 or not 0 <= decks <= 10:
            raise _validation_error("days must be 0-3650 and decks 0-10")
        return await list_streamers(
            _streamer_fetch(info),
            POSTGRES_TABLES,
            q=_normalize_text(q, "q", 64),
            format_name=format,
            player_class=player_class,
            language=language,
            live_only=live,
            days=days or None,
            sort=sort,
            limit=limit,
            offset=offset,
            decks_per_streamer=decks,
        )

    @strawberry.field(
        description=(
            "One HSGuru streamer by Twitch login, display name or Twitch user id: "
            "profile, links, live stream, deck counts by format and class, past "
            "broadcasts. Same shape as REST /v1/hsguru/streamers/{streamer} `data`."
        )
    )
    async def hsguru_streamer(
        self, info: Info[GraphQLContext, None], streamer: str
    ) -> JSON | None:
        from ..hsguru_streamers import POSTGRES_TABLES, get_streamer

        key = _normalize_text(streamer, "streamer", 64)
        if not key:
            raise _validation_error("streamer is required")
        return await get_streamer(_streamer_fetch(info), POSTGRES_TABLES, streamer=key)

    @strawberry.field(
        description=(
            "Decks of one HSGuru streamer, newest game first, with VOD links where "
            "known; optional format, playerClass and days. Same shape as REST "
            "/v1/hsguru/streamers/{streamer}/decks (`streamer`, `items`, `total`)."
        )
    )
    async def hsguru_streamer_decks(
        self,
        info: Info[GraphQLContext, None],
        streamer: str,
        format: str | None = None,
        player_class: str | None = None,
        days: int = 0,
        limit: int = 50,
        offset: int = 0,
    ) -> JSON | None:
        from ..hsguru_streamers import POSTGRES_TABLES, streamer_decks

        key = _normalize_text(streamer, "streamer", 64)
        if not key:
            raise _validation_error("streamer is required")
        _streamer_filters(format, player_class)
        _streamer_page(limit, offset, MAX_PAGE_SIZE)
        if not 0 <= days <= 3650:
            raise _validation_error("days must be between 0 and 3650")
        return await streamer_decks(
            _streamer_fetch(info),
            POSTGRES_TABLES,
            streamer=key,
            format_name=format,
            player_class=player_class,
            days=days or None,
            limit=limit,
            offset=offset,
        )

    @strawberry.field(
        description=(
            "Live Hearthstone streams HSGuru lists, with the deck played on the current "
            "broadcast and the mode (HSGuru's, or the deck's format). Same shape as REST "
            "/v1/hsguru/streaming-now (`items`, `observed_at`, `stale`); the mirror "
            "trails the five-minute refresh by up to 15 minutes."
        )
    )
    async def hsguru_streaming_now(
        self,
        info: Info[GraphQLContext, None],
        language: str | None = None,
        mode: str | None = None,
        known: bool = False,
        limit: int = 100,
    ) -> JSON:
        from ..hsguru_streamers import POSTGRES_TABLES, streaming_now

        _streamer_filters(None, None, language)
        _streamer_page(limit, 0, 300)
        return await streaming_now(
            _streamer_fetch(info),
            POSTGRES_TABLES,
            language=language,
            mode=_normalize_text(mode, "mode", 32),
            known_only=known,
            limit=limit,
        )

    @strawberry.field(
        description=(
            "HSReplay mulligan guide (mulligan v2) of one deck slice: per card keep %, "
            "opening-hand, drawn and played winrate, turns held, turn played and "
            "*_impact versus the base winrate. deck is the HSReplay shortid; rank "
            "legend, diamond_4to1, diamond or bronze_gold; initiative all, first or "
            "coin; period last_30_days, current_patch or current_expansion; "
            "opponentClass any or a class key. Null when not collected; a "
            "PREMIUM_SESSION_UNAVAILABLE error when a premium slice cannot be served "
            "because the HSReplay session is rejected. Same shape as REST "
            "/v1/hsreplay/mulligan data."
        )
    )
    async def hsreplay_mulligan(
        self,
        info: Info[GraphQLContext, None],
        deck: str,
        format: str | None = None,
        rank: str = "legend",
        initiative: str = "all",
        period: str = "last_30_days",
        opponent_class: str = "any",
    ) -> JSON | None:
        return await _hsreplay_mulligan(
            info,
            deck=deck,
            format_name=format,
            rank=rank,
            initiative=initiative,
            period=period,
            opponent_class=opponent_class,
        )

    @strawberry.field(
        description=(
            "HSGuru archetype-versus-archetype matchup matrix of one slice: archetypes "
            "with games, winrate and popularity, and every matchup cell with winrate and "
            "games. period defaults to the Bans window; coin is any_player only because "
            "HSGuru publishes no coin split. Same shape as REST /v1/hsguru/matchups data."
        )
    )
    async def hsguru_matchups(
        self,
        format: str = "standard",
        rank: str = "all",
        period: str | None = None,
        coin: str = "any_player",
        min_games: int = 1,
        min_archetype_games: int = 1,
        limit: int | None = None,
    ) -> JSON | None:
        from ..hsguru_matchups import (
            COLLECTED_COINS,
            FORMAT_IDS,
            RANKS,
            default_period,
            get_matchups,
            summary,
        )

        if format not in FORMAT_IDS:
            raise _validation_error("format must be standard or wild")
        if rank not in RANKS:
            raise _validation_error(f"rank must be one of {', '.join(RANKS)}")
        if coin not in COLLECTED_COINS:
            raise _validation_error("HSGuru publishes no coin split; coin must be any_player")
        if not 1 <= min_games <= 1_000_000 or not 1 <= min_archetype_games <= 10_000_000:
            raise _validation_error("minimum games are out of range")
        if limit is not None and not 1 <= limit <= 200:
            raise _validation_error("limit must be between 1 and 200")
        structured = await asyncio.to_thread(summary)
        periods = list((structured.get("dimensions") or {}).get("periods") or [])
        resolved = _normalize_text(period, "period", 64) or default_period(
            periods, structured.get("current_period")
        )
        if not resolved or (periods and resolved not in periods):
            raise _validation_error(f"period must be one of {', '.join(periods)}")
        return await asyncio.to_thread(
            get_matchups,
            format_name=format,
            rank=rank,
            period=resolved,
            min_games=min_games,
            min_archetype_games=min_archetype_games,
            limit=limit,
        )

    @strawberry.field(
        description=(
            "Archetype meta of the current Tavern Brawl on HSGuru for a rank, coin and "
            "opponent class; same shape as REST /v1/hsguru/brawl/meta data."
        )
    )
    async def hsguru_brawl_meta(
        self,
        info: Info[GraphQLContext, None],
        rank: str = "all",
        coin: str = "any_player",
        opponent_class: str = "any",
        min_games: int = 10,
    ) -> JSON | None:
        from ..hsguru_coverage_views import brawl_meta

        return await _hsguru_dataset_view(
            info,
            "hsguru_brawl",
            lambda structured: brawl_meta(
                structured,
                rank=rank,
                coin=coin,
                opponent_class=opponent_class,
                min_games=max(0, min_games),
            ),
        )

    @strawberry.field(
        description=(
            "Most played decks of the current Tavern Brawl with codes; same shape as "
            "REST /v1/hsguru/brawl/decks data."
        )
    )
    async def hsguru_brawl_decks(
        self,
        info: Info[GraphQLContext, None],
        rank: str = "all",
        class_name: str | None = None,
        archetype: str | None = None,
    ) -> JSON | None:
        from ..hsguru_coverage_views import brawl_decks

        return await _hsguru_dataset_view(
            info,
            "hsguru_brawl",
            lambda structured: brawl_decks(
                structured, rank=rank, class_name=class_name, archetype=archetype
            ),
        )

    @strawberry.field(
        description=(
            "HSGuru tournaments: summaries (kind tour_stop or community) or, with "
            "tournamentId, one tournament with stage standings, lineups and lineup "
            "archetype popularity; upcoming=true lists /esports upcoming tournaments."
        )
    )
    async def hsguru_esports_tournaments(
        self,
        info: Info[GraphQLContext, None],
        tournament_id: str | None = None,
        kind: str | None = None,
        upcoming: bool = False,
    ) -> JSON | None:
        from ..hsguru_coverage_views import tournament, tournament_summaries

        def select(structured: dict[str, Any]) -> Any:
            if upcoming:
                return list(structured.get("upcoming") or [])
            if tournament_id:
                return tournament(structured, tournament_id)
            return tournament_summaries(structured, kind=kind)

        return await _hsguru_dataset_view(info, "hsguru_esports_tournaments", select)

    @strawberry.field(
        description=(
            "HSEsports points of one season and leaderboard (STD or BG_LL; default "
            "season is the current year); same shape as REST /v1/hsguru/esports/points."
        )
    )
    async def hsguru_esports_points(
        self,
        info: Info[GraphQLContext, None],
        season: str | None = None,
        leaderboard: str = "STD",
        region: str | None = None,
    ) -> JSON | None:
        from ..hsguru_coverage_views import points

        return await _hsguru_dataset_view(
            info,
            "hsguru_esports_points",
            lambda structured: points(
                structured, season=season, leaderboard=leaderboard, region=region
            ),
        )

    @strawberry.field(
        description=(
            "Archived Masters Tour tables: mt-stats, qualifier-stats (selector: period) "
            "or mt-points (selector: season); same shape as REST "
            "/v1/hsguru/esports/legacy/{table}."
        )
    )
    async def hsguru_esports_legacy(
        self,
        info: Info[GraphQLContext, None],
        table: str,
        selector: str | None = None,
    ) -> JSON | None:
        from ..hsguru_coverage_views import legacy

        return await _hsguru_dataset_view(
            info,
            "hsguru_esports_legacy",
            lambda structured: legacy(structured, table, selector=selector),
        )

    @strawberry.field(
        description=(
            "Modes, regions and seasons of the official Blizzard leaderboards and what is "
            "stored for each. Same shape as REST /v1/leaderboards/seasons data."
        )
    )
    async def leaderboard_seasons(self) -> JSON:
        from ..blizzard_leaderboards import get_catalog

        return await asyncio.to_thread(get_catalog)

    @strawberry.field(
        description=(
            "One page of an official Blizzard leaderboard snapshot (rank, name, rating, "
            "previous day's rank), optionally searched by a name substring. season and "
            "day default to the newest stored. Same shape as REST /v1/leaderboards data."
        )
    )
    async def leaderboard(
        self,
        mode: str = "standard",
        region: str = "EU",
        season: int | None = None,
        day: str | None = None,
        query: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> JSON | None:
        from ..blizzard_leaderboards import get_table

        _leaderboard_selector(region, mode, season)
        if not 1 <= limit <= 100 or not 0 <= offset <= 200_000:
            raise _validation_error("limit must be 1..100 and offset 0..200000")
        if day is not None:
            try:
                date.fromisoformat(day)
            except ValueError:
                raise _validation_error("day must be YYYY-MM-DD") from None
        return await asyncio.to_thread(
            get_table,
            region=region,
            mode=mode,
            season_id=season,
            day=day,
            query=_normalize_text(query, "query", 64),
            limit=limit,
            offset=offset,
        )

    @strawberry.field(
        description=(
            "Aggregates of an official Blizzard leaderboard: rating at top 100/1000/5000, "
            "player count and thresholds by day, Battlegrounds/Arena rating distribution. "
            "Same shape as REST /v1/leaderboards/stats data."
        )
    )
    async def leaderboard_stats(
        self,
        mode: str = "standard",
        region: str = "EU",
        season: int | None = None,
        bucket: float | None = None,
    ) -> JSON | None:
        from ..blizzard_leaderboards import get_stats

        _leaderboard_selector(region, mode, season)
        if bucket is not None and not 0 < bucket <= 10_000:
            raise _validation_error("bucket must be between 0 and 10000")
        return await asyncio.to_thread(
            get_stats, region=region, mode=mode, season_id=season, bucket=bucket
        )

    @strawberry.field(
        description=(
            "Players of the official Blizzard leaderboards whose name starts with query, "
            "with their places on the live boards. Same shape as REST "
            "/v1/leaderboards/players data."
        )
    )
    async def leaderboard_players(
        self, query: str, region: str | None = None, limit: int = 20
    ) -> JSON:
        from ..blizzard_leaderboards import REGIONS, search_players

        name = _normalize_text(query, "query", 64)
        if not name or len(name) < 2:
            raise _validation_error("query needs at least 2 characters")
        if region is not None and region not in REGIONS:
            raise _validation_error(f"region must be one of {', '.join(REGIONS)}")
        if not 1 <= limit <= 50:
            raise _validation_error("limit must be 1..50")
        return await asyncio.to_thread(search_players, query=name, region=region, limit=limit)

    @strawberry.field(
        description=(
            "Every stored season of a leaderboard player (name without the BattleTag "
            "number, per region): best and last rank and the rank by day. Same shape as "
            "REST /v1/leaderboards/player data."
        )
    )
    async def leaderboard_player(
        self, name: str, region: str = "EU", mode: str | None = None
    ) -> JSON | None:
        from ..blizzard_leaderboards import get_player

        _leaderboard_selector(region, mode or "standard", None)
        player = _normalize_text(name, "name", 64)
        if not player:
            raise _validation_error("name is required")
        return await asyncio.to_thread(get_player, region=region, name=player, mode=mode)

    @strawberry.field(
        description=(
            "One mode of a leaderboard player as one rank/rating series by day across "
            "seasons (points), with per-season best rank, peak rating and final "
            "standing (seasons). from/to are UTC days YYYY-MM-DD. Same shape as REST "
            "/v1/leaderboards/player/history data."
        )
    )
    async def leaderboard_player_history(
        self,
        name: str,
        mode: str,
        region: str = "EU",
        from_day: Annotated[str | None, strawberry.argument(name="from")] = None,
        to_day: Annotated[str | None, strawberry.argument(name="to")] = None,
    ) -> JSON | None:
        from ..blizzard_leaderboards import get_player_history

        _leaderboard_selector(region, mode, None)
        player = _normalize_text(name, "name", 64)
        if not player:
            raise _validation_error("name is required")
        for value in (from_day, to_day):
            if value is not None:
                try:
                    date.fromisoformat(value)
                except ValueError:
                    raise _validation_error("from and to must be YYYY-MM-DD") from None
        return await asyncio.to_thread(
            get_player_history,
            region=region,
            name=player,
            mode=mode,
            day_from=from_day,
            day_to=to_day,
        )

    @strawberry.field(
        description=(
            "What players pick from one choice card (Discover, Adapt, Dredge) on "
            "HSReplay plus its full option pool from the card base: per option "
            "popularity (taken when offered), win_rate, low_sample and undervalued; "
            "pool.resolved is false when the pool depends on the game. card is a card "
            "id or dbf id; format standard or wild (default: Standard when legal); rank "
            "legend or bronze_gold (diamond_4to1, diamond when enabled). Choose One and "
            "Excavate cards return the pool (Excavate: treasures by tier) without "
            "statistics. Null for an unknown card or a card without a choice. Same "
            "shape as REST /v1/hsreplay/card-choices data."
        )
    )
    async def hsreplay_card_choices(
        self,
        info: Info[GraphQLContext, None],
        card: str,
        format: str | None = None,
        rank: str = "legend",
    ) -> JSON | None:
        return await _hsreplay_card_choices(
            info, card=card, format_name=format, rank=rank
        )

    @strawberry.field(
        description="Integrated data sources and their last refresh state."
    )
    async def sources(
        self,
        info: Info[GraphQLContext, None],
        enabled: bool | None = None,
        state: str | None = None,
        after: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> DataSourceConnection:
        limit, offset = _normalize_page(limit, offset)
        normalized_state = _normalize_text(state, "state", 32)
        scope = _cursor_scope(
            "sources", {"enabled": enabled, "state": normalized_state}
        )
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).sources(
                enabled=enabled,
                state=normalized_state,
                after=(
                    _decode_values_cursor(normalized_after, "sources", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return DataSourceConnection(
            items=[DataSource(**row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="sources", scope=scope),
            ),
        )

    @strawberry.field(
        description=(
            "Search cards, minions, heroes, archetypes and data sources together."
        )
    )
    async def search(
        self,
        info: Info[GraphQLContext, None],
        query: str,
        kinds: list[SearchEntityKind] | None = None,
        after: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> SearchResultConnection:
        limit, offset = _normalize_page(limit, offset)
        normalized_query = _normalize_text(query, "query", 120)
        if normalized_query is None or len(normalized_query) < 2:
            raise _validation_error("query must contain at least 2 characters")
        normalized_kinds = (
            sorted({kind.value for kind in kinds}) if kinds is not None else None
        )
        scope = _cursor_scope(
            "search",
            {"query": normalized_query, "kinds": normalized_kinds},
        )
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).search(
                query=normalized_query,
                kinds=normalized_kinds,
                after=(
                    _decode_values_cursor(normalized_after, "search", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return SearchResultConnection(
            items=[_search_result(row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="search", scope=scope),
            ),
        )

    @strawberry.field(description="Latest imported dataset version for every source.")
    async def datasets(
        self,
        info: Info[GraphQLContext, None],
        source_id: str | None = None,
        state: str | None = None,
        after: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> DatasetConnection:
        limit, offset = _normalize_page(limit, offset)
        normalized_source = _normalize_text(source_id, "sourceId", 120)
        normalized_state = _normalize_text(state, "state", 32)
        scope = _cursor_scope(
            "datasets", {"sourceId": normalized_source, "state": normalized_state}
        )
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).datasets(
                source_id=normalized_source,
                state=normalized_state,
                after=(
                    _decode_values_cursor(normalized_after, "datasets", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return DatasetConnection(
            items=[Dataset(**row) for row in result.items],
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="datasets", scope=scope),
            ),
        )

    @strawberry.field(
        description="One complete imported dataset for compatibility migrations."
    )
    async def dataset(
        self,
        info: Info[GraphQLContext, None],
        source_id: str,
        dataset_version: str | None = None,
    ) -> DatasetSnapshot | None:
        normalized_source = _normalize_text(source_id, "sourceId", 120)
        if normalized_source is None:
            raise _validation_error("sourceId is required")
        row = await _call_repository(
            _repository(info).dataset(
                normalized_source,
                _normalize_text(dataset_version, "datasetVersion", 128),
            )
        )
        return DatasetSnapshot(**row) if row else None

    @strawberry.field(
        description=("Every table and view in the central store. Requires X-API-Key.")
    )
    async def collections(
        self,
        info: Info[GraphQLContext, None],
        schema_name: str | None = None,
        search: str | None = None,
        after: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> DataCollectionConnection:
        _require_full_access(info)
        limit, offset = _normalize_page(limit, offset)
        normalized_schema = _normalize_text(schema_name, "schemaName", 32)
        normalized_search = _normalize_text(search, "search", 120)
        scope = _cursor_scope(
            "collections",
            {"schemaName": normalized_schema, "search": normalized_search},
        )
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).collections(
                schema_name=normalized_schema,
                search=normalized_search,
                after=(
                    _decode_values_cursor(normalized_after, "collections", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        items = [
            DataCollection(
                schema_name=row["schema_name"],
                name=row["name"],
                collection=row["collection"],
                table_type=row["table_type"],
                estimated_row_count=int(row["estimated_row_count"]),
                columns=[CollectionColumn(**column) for column in row["columns"]],
                primary_key=list(row["primary_key"]),
            )
            for row in result.items
        ]
        return DataCollectionConnection(
            items=items,
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="collections", scope=scope),
            ),
        )

    @strawberry.field(
        description=(
            "Read rows from any central collection with safe fields, filters and "
            "pagination. Requires X-API-Key."
        )
    )
    async def records(
        self,
        info: Info[GraphQLContext, None],
        collection: str,
        fields: list[str] | None = None,
        filters: JSON | None = None,
        order_by: str | None = None,
        descending: bool = False,
        after: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> RecordConnection:
        _require_full_access(info)
        limit, offset = _normalize_page(limit, offset)
        normalized_collection = _normalize_text(collection, "collection", 128)
        if normalized_collection is None:
            raise _validation_error("collection is required")
        normalized_fields: list[str] | None = None
        if fields is not None:
            normalized_fields = []
            for field in fields:
                normalized = _normalize_text(field, "fields", 64)
                if normalized is None:
                    raise _validation_error("fields must not contain empty values")
                normalized_fields.append(normalized)
        if filters is not None and not isinstance(filters, dict):
            raise _validation_error("filters must be a JSON object")
        normalized_order = _normalize_text(order_by, "orderBy", 64)
        scope = _cursor_scope(
            "records",
            {
                "collection": normalized_collection,
                "fields": normalized_fields,
                "filters": filters,
                "orderBy": normalized_order,
                "descending": descending,
            },
        )
        normalized_after = _normalize_after(after, offset)
        result = await _call_repository(
            _repository(info).records(
                collection=normalized_collection,
                fields=normalized_fields,
                filters=filters,
                order_by=normalized_order,
                descending=descending,
                after=(
                    _decode_cursor(normalized_after, "records", scope)
                    if normalized_after
                    else None
                ),
                limit=limit,
                offset=offset,
            )
        )
        return RecordConnection(
            items=result.items,
            page_info=_page_info(
                result,
                limit,
                offset,
                next_cursor=_result_cursor(result, kind="records", scope=scope),
            ),
        )


schema = strawberry.Schema(
    query=Query,
    extensions=[
        lambda: QueryDepthLimiter(max_depth=8),
        lambda: MaxAliasesLimiter(max_alias_count=20),
        lambda: MaxTokensLimiter(max_token_count=1_500),
    ],
)
