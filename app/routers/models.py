from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class ApiMeta(BaseModel):
    source_id: str
    fetched_at: str | None = None
    stale: bool
    beta: bool | None = None
    serving_cached_dataset: bool | None = None
    cached_after_failure: bool | None = None
    fresh_candidate_published: bool | None = None
    count: int = Field(ge=0)
    limit: int | None = Field(default=None, ge=1)
    offset: int | None = Field(default=None, ge=0)


class Envelope(BaseModel, Generic[T]):
    data: T
    meta: ApiMeta


class FlexibleRow(BaseModel):
    model_config = ConfigDict(extra="allow")


class DeckRow(FlexibleRow):
    id: int | None = None
    source_id: str | None = None
    title: str | None = None
    archetype: str | None = None
    class_name: str | None = Field(default=None, alias="class")
    format: str | None = None
    deck_code: str | None = None
    win_rate: float | None = None
    updated_at: str | None = None


class DeckRadarEventRow(BaseModel):
    fingerprint: str
    event_type: Literal["new_exact_deck"]
    status: Literal["candidate", "confirmed"]
    deck_code: str
    deck_name: str | None = None
    streamer: str | None = None
    format: str | None = None
    source_url: str | None = None
    first_seen_at: str
    last_seen_at: str
    observation_count: int = Field(ge=1)


class ArchetypeRow(FlexibleRow):
    archetype_id: int
    name: str
    player_class: str | None = None
    win_rate: float | None = None
    total_games: int | None = None
    fetched_at: str | None = None


class BgHeroRow(FlexibleRow):
    hero: str
    dbfId: int | None = None
    pick_rate: str | float | None = None
    avg_placement: str | float | None = None
    tier: str | None = None


M = TypeVar("M", bound=ApiMeta)


class MetaEnvelope(BaseModel, Generic[T, M]):
    """Envelope whose ``meta`` carries route-specific fields besides ApiMeta."""

    data: T
    meta: M


class BgHeroListMeta(ApiMeta):
    list_fetched_at: str | None = None
    details_fetched_at: str | None = None
    details_stale: bool = False
    list_source_id: str | None = None


class BgHeroCompositionRow(BaseModel):
    composition_id: int
    name: str | None = None
    tribes: list[str] = Field(default_factory=list)
    num_games: int = Field(ge=0)
    avg_placement: float | None = None
    placement_distribution: list[str] = Field(default_factory=list)


class BgHeroCompositionsRow(BaseModel):
    id: str | None = None
    dbfId: int
    hero: str | None = None
    compositions: list[BgHeroCompositionRow]


class BgHeroCompositionsMeta(ApiMeta):
    mmr: str | None = None
    time_range: str | None = None
    tribes_source_id: str | None = None
    tribes_fetched_at: str | None = None


class ArenaCardsMeta(ApiMeta):
    game_type: Literal["underground", "normal"] | None = None
    time_range: str | None = None
    fields: list[str]


class BgMinionRow(FlexibleRow):
    dbf_id: int
    name: str
    card_id: str | None = None
    tavern_tier: int | None = None
    popularity: float | None = None
    combat_winrate: float | None = None
    fetched_at: str | None = None


class ArenaClassRow(FlexibleRow):
    class_name: str = Field(alias="class")
    win_rate: float | None = None
    pick_rate: float | None = None
    pct_7_plus: float | None = None
    num_drafts: int | None = None


def freshest_timestamp(rows: list[dict[str, Any]], *fields: str) -> str | None:
    values = [str(row.get(field)) for row in rows for field in fields if row.get(field)]
    return max(values) if values else None


def timestamp_is_stale(fetched_at: str | None, *, max_age_hours: float = 24.0) -> bool:
    if not fetched_at:
        return True
    try:
        parsed = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
    except ValueError:
        return True
    return (
        datetime.now(UTC) - parsed.astimezone(UTC)
    ).total_seconds() > max_age_hours * 3600


class BgMinionStatsVariant(BaseModel):
    impact: float | None = None
    combat_winrate: float | None = None
    popularity: float | None = None
    games_with_minion: int | None = None
    games_without_minion: int | None = None
    avg_placement_with: float | None = None
    avg_placement_without: float | None = None
    wins: int | None = None
    losses: int | None = None


class BgMinionCardImages(BaseModel):
    card: str | None = None
    card_golden: str | None = None
    art: str | None = None
    horizontal: str | None = None


class BgMinionStatsRow(BaseModel):
    dbf_id: int
    card_id: str | None = None
    name: str | None = None
    name_ru: str | None = None
    tavern_tier: int | None = None
    images: BgMinionCardImages | None = None
    normal: BgMinionStatsVariant | None = None
    golden: BgMinionStatsVariant | None = None


class BgMinionStatsDetail(BaseModel):
    """One minion page: identity, slice, totals, per-round arrays, positions, purchases, medians."""

    minion: dict[str, Any]
    slice: dict[str, Any]
    normal: BgMinionStatsVariant | None = None
    golden: BgMinionStatsVariant | None = None
    rounds: list[dict[str, Any]]
    positions: dict[str, Any] | None = None
    purchases: list[dict[str, Any]]
    medians: list[dict[str, Any]]
    methodology: dict[str, Any]


class BgMinionStatsHistory(BaseModel):
    dbf_id: int
    mmr_percentile: str
    time_range: str
    points: list[dict[str, Any]]


class BgMinionStatsSlice(BaseModel):
    stale: bool
    mmr_percentile: str
    time_range: str
    snapshot_id: int
    fetched_at: str
    list_as_of: str | None = None
    has_positions: bool
    minions_total: int


class BgTimewarpedRow(BaseModel):
    """One HSReplay timewarped («хрономальная») card of a slice."""

    dbf_id: int
    card_id: str | None = None
    name: str | None = None
    name_ru: str | None = None
    text_ru: str | None = None
    card_type: Literal["minion", "spell"] | None = None
    timewarp: Literal["minor", "major"]
    tavern_tier: int | None = None
    chronum_cost: int | None = None
    minion_types: list[str] = Field(default_factory=list)
    mechanics: list[str] = Field(default_factory=list)
    golden_dbf_id: int | None = None
    golden_card_id: str | None = None
    tier: Literal["S", "A", "B", "C", "D", "F"] | None = None
    avg_placement: float | None = None
    top1_rate: float | None = None
    pick_rate: float
    popularity: float | None = None
    games: int = Field(ge=0)
    times_offered: int | None = None
    times_chosen: int | None = None
    placement_distribution: list[float] | None = None
    confidence_interval: float | None = None


class BgTimewarpedMeta(ApiMeta):
    mmr: str
    period: str
    stats_level: Literal["premium", "free"] | None = None
    upstream_at: str | None = None


class BgTimewarpedSlice(BaseModel):
    mmr: str
    period: str
    stats_level: Literal["premium", "free"] | None = None
    fetched_at: str | None = None
    count: int = Field(ge=0)
    stale: bool


class BgHeroPower(BaseModel):
    """Hero power card of a hero (HearthstoneJSON ruRU text with its markup)."""

    id: str | None = None
    dbf_id: int
    name_ru: str | None = None
    text_ru: str | None = None
    cost: int | None = None


class BgHeroKeyMinion(BaseModel):
    """One of HSReplay's top-3 key minions of a hero (upstream id, may be golden)."""

    id: str | None = None
    dbf_id: int
    name_en: str | None = None
    name_ru: str | None = None
    tech_level: int | None = None
    races: list[str] = Field(default_factory=list)


class BgHeroBestComposition(BaseModel):
    """Best composition of a hero; ``tribes`` as HearthstoneJSON race keys.

    ``tribes_source``: ``catalog`` (composition catalog), ``name`` (catalog name
    mapped to a tribe) or ``key_minions`` (majority race of the hero's key
    minions); ``null`` when no tribe is known.
    """

    id: int
    name_en: str | None = None
    name_ru: str | None = None
    tribes: list[str] = Field(default_factory=list)
    tribes_source: Literal["catalog", "name", "key_minions"] | None = None


class BgHeroStatsRow(BaseModel):
    """One HSReplay solo Battlegrounds hero of a slice."""

    hero_id: str | None = None
    dbf_id: int
    name_en: str | None = None
    name_ru: str | None = None
    tier: Literal["S", "A", "B", "C", "D", "F"] | None = None
    avg_placement: float | None = None
    adjusted_avg_placement: float | None = None
    anomaly_adjusted: bool = False
    top1_rate: float | None = None
    top4_rate: float | None = None
    pick_rate: float
    armor: int | None = None
    placement_distribution: list[float] | None = None
    hero_power: BgHeroPower | None = None
    key_minions: list[BgHeroKeyMinion] = Field(default_factory=list)
    best_composition: BgHeroBestComposition | None = None


class BgHeroStatsMeta(ApiMeta):
    mmr: str
    period: str
    stats_level: Literal["premium"] | None = None


class BgHeroStatsSlice(BaseModel):
    mmr: str
    period: str
    stats_level: Literal["premium"] | None = None
    fetched_at: str | None = None
    count: int = Field(ge=0)
    stale: bool
