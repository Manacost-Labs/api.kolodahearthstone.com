from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urldefrag

from .firestone_bg_sources import FIRESTONE_BG_SLICES
from .firestone_constructed_sources import FIRESTONE_CONSTRUCTED_FORMATS, constructed_overview_url
from .hsreplay_card_periods import HSREPLAY_CARD_PERIOD_SOURCE_SPECS
from .trinket_slices import TRINKET_SLICE_PARAMETERS, trinket_slice_source_id


@dataclass(frozen=True)
class Source:
    id: str
    url: str
    site: str
    category: str
    parser: str = "generic_html"
    description: str = ""
    # Per-source freshness threshold in hours; None => global HS_STALE_HOURS
    # (config.stale_dataset_hours()). Set for sources refreshed on slow cadences
    # (e.g. weekly systemd timers) so they are not reported stale between runs.
    stale_hours: float | None = None
    # "scrape" — fetched by the generic refresh pipeline (fetcher tiers);
    # "pipeline" — refreshed by a dedicated command/systemd timer, never scraped
    # by the tier planner.
    kind: str = "scrape"

    @property
    def fetch_url(self) -> str:
        return urldefrag(self.url).url

    @property
    def fragment(self) -> str:
        return urldefrag(self.url).fragment


SOURCES: tuple[Source, ...] = (
    Source(
        "hsguru_streamer_decks_legend_1000",
        "https://www.hsguru.com/streamer-decks?last_played=min_ago_60&legend=1000&violet_hold=no&limit=100",
        "hsguru",
        "streamer_decks",
        description="Streamer decks filtered to top 1000 legend, last 60 minutes, excluding Violet Hold, limit 100.",
    ),
    Source(
        "hsguru_meta_standard_legend",
        "https://www.hsguru.com/meta?format=2&min_games=100&rank=legend",
        "hsguru",
        "meta",
        description="HSGuru meta, format=2, legend (min_games=100 for full table SSR).",
    ),
    Source(
        "hsguru_meta_standard_diamond_4to1",
        "https://www.hsguru.com/meta?format=2&rank=diamond_4to1",
        "hsguru",
        "meta",
        description="HSGuru meta, format=2, diamond 4-1.",
    ),
    Source(
        "hsguru_meta_wild_legend",
        "https://www.hsguru.com/meta?format=1&min_games=100&rank=legend",
        "hsguru",
        "meta",
        description="HSGuru meta, format=1, legend (min_games=100 for full table SSR).",
    ),
    Source(
        "hsguru_meta_wild_diamond_4to1",
        "https://www.hsguru.com/meta?format=1&min_games=100&rank=diamond_4to1",
        "hsguru",
        "meta",
        description="HSGuru meta, format=1, diamond 4-1 (min_games=100 for full table SSR).",
    ),
    Source(
        "hsguru_meta_standard_top_5k",
        "https://www.hsguru.com/meta?format=2&min_games=100&rank=top_5k",
        "hsguru",
        "meta",
        description="HSGuru meta, format=2, top 5k (min_games=100).",
    ),
    Source(
        "hsguru_meta_standard_top_legend",
        "https://www.hsguru.com/meta?format=2&min_games=100&rank=top_legend",
        "hsguru",
        "meta",
        description="HSGuru meta, format=2, top legend (min_games=100).",
    ),
    Source(
        "hsguru_meta_wild_top_legend",
        "https://www.hsguru.com/meta?format=1&min_games=100&rank=top_legend",
        "hsguru",
        "meta",
        description="HSGuru meta, format=1, min_games=100, top legend.",
    ),
    Source(
        "hsguru_meta_wild_top_5k",
        "https://www.hsguru.com/meta?format=1&min_games=100&rank=top_5k",
        "hsguru",
        "meta",
        description="HSGuru meta, format=1, min_games=100, top 5k.",
    ),
    Source(
        "hsguru_matchups_legend",
        "https://www.hsguru.com/matchups?min_archetype_sample=100&min_matchup_sample=25&rank=legend",
        "hsguru",
        "matchups",
        description="HSGuru Standard matchup matrix, legend, min archetype sample 100, min matchup sample 25.",
        stale_hours=36,
    ),
    Source(
        "hsguru_matchups_wild_legend",
        "https://www.hsguru.com/matchups?format=1&min_archetype_sample=100&min_matchup_sample=25&rank=legend",
        "hsguru",
        "matchups",
        description="HSGuru Wild matchup matrix, legend, min archetype sample 100, min matchup sample 25.",
        stale_hours=36,
    ),
    Source(
        "hsguru_matchups_diamond_4to1",
        "https://www.hsguru.com/matchups?rank=diamond_4to1",
        "hsguru",
        "matchups",
        description="HSGuru matchup matrix, diamond 4-1.",
    ),
    Source(
        "hsreplay_battlegrounds_comps",
        "https://hsreplay.net/battlegrounds/comps/",
        "hsreplay",
        "battlegrounds",
        description="HSReplay Battlegrounds comps.",
    ),
    Source(
        "hsreplay_battlegrounds_heroes",
        "https://hsreplay.net/battlegrounds/heroes/",
        "hsreplay",
        "battlegrounds",
        description="HSReplay premium Battlegrounds heroes tier list.",
    ),
    Source(
        "hsreplay_battlegrounds_minions",
        "https://hsreplay.net/battlegrounds/minions/#view=advanced",
        "hsreplay",
        "battlegrounds",
        description="HSReplay premium Battlegrounds minions advanced stats.",
    ),
    Source(
        "hsreplay_battlegrounds_compositions",
        "https://hsreplay.net/battlegrounds/compositions/",
        "hsreplay",
        "battlegrounds",
        description="HSReplay premium Battlegrounds compositions stats.",
    ),
    Source(
        "hsreplay_battlegrounds_trinkets_lesser",
        "https://hsreplay.net/api/v1/battlegrounds/trinkets/"
        "?format=json&hl=en&BattlegroundsMMRPercentile=TOP_1_PERCENT"
        "&BattlegroundsTimeRange=LAST_7_DAYS",
        "hsreplay",
        "battlegrounds",
        description="HSReplay lesser trinkets, Top 1% MMR, last 7 days.",
    ),
    Source(
        "hsreplay_battlegrounds_trinkets_greater",
        "https://hsreplay.net/api/v1/battlegrounds/trinkets/"
        "?format=json&hl=en&BattlegroundsMMRPercentile=TOP_1_PERCENT"
        "&BattlegroundsTimeRange=LAST_7_DAYS",
        "hsreplay",
        "battlegrounds",
        description="HSReplay greater trinkets, Top 1% MMR, last 7 days.",
    ),
    *tuple(
        Source(
            trinket_slice_source_id(mmr, time_range),
            "https://hsreplay.net/api/v1/battlegrounds/trinkets/"
            f"?format=json&hl=en&BattlegroundsMMRPercentile={mmr}"
            f"&BattlegroundsTimeRange={time_range}",
            "hsreplay",
            "battlegrounds",
            description=(
                "HSReplay lesser and greater trinkets, "
                f"{mmr}, {time_range}."
            ),
        )
        for mmr, time_range in TRINKET_SLICE_PARAMETERS
    ),
    Source(
        "hsreplay_arena",
        "https://hsreplay.net/arena/",
        "hsreplay",
        "arena",
        description="HSReplay Arena overview.",
    ),
    Source(
        "hsreplay_arena_legendaries",
        "https://hsreplay.net/arena/legendaries/",
        "hsreplay",
        "arena",
        description="HSReplay Arena legendaries.",
    ),
    Source(
        "hsreplay_arena_winning_decks",
        "https://hsreplay.net/arena/winning_decks/#playerClass=ALL",
        "hsreplay",
        "arena",
        description="HSReplay Arena winning decks. Fragment is client-side.",
    ),
    Source(
        "hsreplay_arena_cards_advanced",
        "https://hsreplay.net/arena/cards/#view=advanced",
        "hsreplay",
        "arena",
        description="HSReplay Arena cards. Fragment is client-side.",
    ),
    Source(
        "hsreplay_decks_trending",
        "https://hsreplay.net/decks/trending/",
        "hsreplay",
        "ranked",
        description="HSReplay trending decks.",
    ),
    Source(
        "hsreplay_cards_legend_included_winrate",
        "https://hsreplay.net/cards/#rankRange=GOLD&sortBy=includedWinrate&timeRange=LAST_14_DAYS",
        "hsreplay",
        "ranked",
        description="HSReplay cards, Gold rank, 14 days, sorted by included winrate.",
    ),
    Source(
        "hsreplay_cards_legend_included_popularity",
        "https://hsreplay.net/cards/#rankRange=GOLD&sortBy=includedPopularity&timeRange=LAST_14_DAYS",
        "hsreplay",
        "ranked",
        description="HSReplay cards, Gold rank, 14 days, sorted by included popularity.",
    ),
    *tuple(
        Source(
            spec.source_id,
            spec.url,
            "hsreplay",
            "ranked",
            description=spec.description,
        )
        for spec in HSREPLAY_CARD_PERIOD_SOURCE_SPECS
    ),
    Source(
        "hsreplay_meta_archetypes_legend_eu_1d",
        "https://hsreplay.net/meta/#rankRange=LEGEND&tab=archetypes&region=REGION_EU&timeFrame=LAST_1_DAY&popularitySortBy=rank51",
        "hsreplay",
        "ranked",
        description="HSReplay meta archetypes grouped by class, Legend EU, last 1 day.",
        stale_hours=36,
    ),
    Source(
        "hsreplay_meta_top_1000_legend_1d_firecrawl",
        "https://hsreplay.net/meta/#rankRange=TOP_1000_LEGEND&timeFrame=LAST_1_DAY",
        "hsreplay",
        "ranked",
        description="HSReplay meta archetypes, Top 1000 Legend, last 1 day, Firecrawl page scrape + analytics.",
        stale_hours=36,
    ),
    Source(
        "hsreplay_meta_legend_1d_firecrawl",
        "https://hsreplay.net/meta/#rankRange=LEGEND&timeFrame=LAST_1_DAY",
        "hsreplay",
        "ranked",
        description="HSReplay meta archetypes, Legend, last 1 day, Firecrawl page scrape + analytics.",
        stale_hours=36,
    ),
    Source(
        "hsreplay_meta_diamond_4to1_1d_firecrawl",
        "https://hsreplay.net/meta/#rankRange=DIAMOND_FOUR_THROUGH_DIAMOND_ONE&timeFrame=LAST_1_DAY",
        "hsreplay",
        "ranked",
        description="HSReplay meta archetypes, Diamond 4-1, last 1 day, Firecrawl page scrape + analytics.",
        stale_hours=36,
    ),
    Source(
        "hsreplay_arena_class_pages_firecrawl",
        "https://hsreplay.net/arena/deathknight/",
        "hsreplay",
        "arena",
        description="HSReplay Arena class pages via Firecrawl, with class winrate, 7+ wins, pick rate and runs.",
    ),
    Source(
        "firestone_battlegrounds_comps",
        "https://www.firestoneapp.com/battlegrounds/comps",
        "firestone",
        "battlegrounds",
        description="Firestone Battlegrounds compositions.",
    ),
    *(
        Source(
            source_id,
            constructed_overview_url(source_id, "decks"),
            "firestone",
            "ranked",
            description=(
                f"Firestone {game_format.title()} meta decks and archetypes, Legend, last patch; "
                "two direct ZeroToHeroes CDN snapshots."
            ),
            stale_hours=36,
        )
        for source_id, game_format in FIRESTONE_CONSTRUCTED_FORMATS.items()
    ),
    Source(
        "firestone_battlegrounds_cards",
        "https://www.firestoneapp.com/battlegrounds/cards?time=past-three&tavernTiers=1,7,2,3,4,5,6&turns=10",
        "firestone",
        "battlegrounds",
        description="Firestone Battlegrounds minion/card statistics by tavern tier.",
    ),
    Source(
        "firestone_battlegrounds_spells",
        "https://www.firestoneapp.com/battlegrounds/cards?time=past-three&tavernTiers=1,7,2,3,4,5,6&turns=10&type=spell",
        "firestone",
        "battlegrounds",
        description="Firestone Battlegrounds spell statistics by tavern tier.",
    ),
    *tuple(
        Source(
            source_id,
            spec.url,
            "firestone",
            "battlegrounds",
            description=f"Firestone Battlegrounds {spec.feed.replace('_', ' ')}.",
        )
        for source_id, spec in FIRESTONE_BG_SLICES.items()
    ),
    Source(
        "firestone_arena_cards_normal",
        "https://www.firestoneapp.com/arena/cards?arenaActiveTimeFilter=past-three&arenaActiveMode=arena",
        "firestone",
        "arena",
        description="Firestone Regular Arena card stats.",
    ),
    Source(
        "firestone_arena_cards_underground",
        "https://www.firestoneapp.com/arena/cards?arenaActiveTimeFilter=past-three",
        "firestone",
        "arena",
        description="Firestone Underground Arena card stats.",
    ),
    Source(
        "firestone_arena_legendaries_underground",
        "https://www.firestoneapp.com/arena/cards?arenaActiveTimeFilter=past-three&arenaActiveCardTypeFilter=legendary",
        "firestone",
        "arena",
        description="Firestone Underground Arena legendary card stats.",
    ),
    Source(
        "firestone_arena_legendaries_normal",
        "https://www.firestoneapp.com/arena/cards?arenaActiveTimeFilter=past-three&arenaActiveCardTypeFilter=legendary&arenaActiveMode=arena",
        "firestone",
        "arena",
        description="Firestone Regular Arena legendary card stats.",
    ),
    Source(
        "heartharena_tierlist",
        "https://www.heartharena.com/ru/tierlist",
        "heartharena",
        "arena",
        description="HearthArena card tier-list.",
    ),
    Source(
        "metastats_decks",
        "https://metastats.net/hearthstone/class/decks/DeathKnight/",
        "metastats",
        "ranked",
        description="MetaStats archetypes and decks for all classes.",
    ),
    Source(
        "metastats_matchups",
        "https://metastats.net/hearthstone/archetype/matchup/",
        "metastats",
        "matchups",
        description="MetaStats archetype matchups.",
    ),
    Source(
        "hearthstone_decks",
        "https://hearthstone-decks.net/standard-decks/",
        "hearthstone-decks",
        "ranked",
        description=(
            "Latest 20 Standard and 20 Wild deck posts from hearthstone-decks.net; "
            "WordPress REST first with validated HTML fallback."
        ),
    ),
    Source(
        "vicious_syndicate_radars",
        "https://www.vicioussyndicate.com/deck-library/death-knight-decks/",
        "vicious-syndicate",
        "matchups",
        description="Vicious Syndicate Data Reaper's Radars (network graph of cards).",
    ),
    Source(
        "vicious_syndicate_live_beta",
        "https://www.vicioussyndicate.com/data-reaper-live-beta/",
        "vicious-syndicate",
        "meta",
        description="Vicious Syndicate Data Reaper Live class/deck distribution and power tier list.",
    ),
    # --- Pipeline sources (kind="pipeline") -----------------------------------
    # Refreshed by dedicated systemd timers, NOT by the generic scrape planner
    # (fetcher tiers). stale_hours = timer period + ~24h slack.
    Source(
        id="hsguru_meta_matrix",
        url="https://www.hsguru.com/meta",
        site="hsguru",
        category="meta_matrix",
        description=(
            "Unified Standard/Wild HSGuru matrix refreshed every twelve hours: nine ranks "
            "(including ALL, Top-500 and Top-100), seven rolling periods (3 hours to 30 "
            "days), the latest patch, the black_empire expansion window, the Bans "
            "window (black_empire_ban), Any Player plus On Coin and Going First for "
            "the six ranks HearthPulse serves, and six locally "
            "derived min-games filters. It also publishes the current 50-game archetype "
            "catalog with cached HSGuru builds and history."
        ),
        stale_hours=36,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_battlegrounds_hero_details",
        url="https://hsreplay.net/battlegrounds/heroes/",
        site="hsreplay",
        category="battlegrounds",
        description=(
            "BG hero detail cache built twice weekly by the systemd timer "
            "hs-data-api-docker-refresh-bg-hero-details.timer (Mon,Thu 04:35 Europe/Warsaw); "
            "stale_hours = 96h maximum gap + 24h slack."
        ),
        stale_hours=120,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_battlegrounds_minion_stats",
        url="https://hsreplay.net/battlegrounds/minions/",
        site="hsreplay",
        category="battlegrounds",
        description=(
            "Full HSReplay Battlegrounds minion statistics (impact, combat win rate and "
            "popularity per combat round for normal and golden versions, board positions "
            "by composition, copy purchase rates, median attack/health) for every minion. "
            "Four analytics JSON queries per MMR/time-range slice, refreshed daily by "
            "hs-data-api-docker-refresh-bg-minion-stats.timer (16:20 Europe/Warsaw) into "
            "SQLite snapshot history mirrored to PostgreSQL; stale_hours = 24h + 24h slack."
        ),
        stale_hours=48,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_battlegrounds_timewarped",
        url="https://hsreplay.net/battlegrounds/timewarp/",
        site="hsreplay",
        category="battlegrounds",
        description=(
            "HSReplay Battlegrounds timewarped cards (minor tier 3 and major tier 5): "
            "average final placement, placement distribution, first-place rate, pick rate, "
            "popularity and HSReplay tier for 4 MMR x 2 time-range slices. One premium "
            "/api/v1/battlegrounds/timewarped/ JSON read per slice (free endpoint only when "
            "no premium snapshot younger than 72 h exists) every 6 h through "
            "hs-data-api-docker-refresh-bg-timewarped.timer; a slice that fails a "
            "publication check keeps its last good snapshot. stale_hours = 6h cadence x2 + 6h slack."
        ),
        stale_hours=18,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_battlegrounds_hero_stats",
        url="https://hsreplay.net/battlegrounds/heroes/",
        site="hsreplay",
        category="battlegrounds",
        description=(
            "HSReplay Battlegrounds solo hero statistics: HSReplay tier, average and "
            "adjusted final placement, placement distribution (top-1 and top-4 rates), "
            "pick rate, armor, best composition and top-3 key minions for 4 MMR x 2 "
            "time-range slices. One premium /api/v1/battlegrounds/heroes/ JSON read per "
            "slice every 6 h through hs-data-api-docker-refresh-bg-hero-stats.timer; a "
            "slice that fails a publication check keeps its last good snapshot. "
            "stale_hours = 6h cadence x2 + 6h slack."
        ),
        stale_hours=18,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_archetypes",
        url="https://hsreplay.net/meta/",
        site="hsreplay",
        category="meta",
        description=(
            "HSReplay Standard archetype SQLite database built twice per week by the "
            "systemd timer hs-data-api-docker-refresh-hsreplay-archetypes.timer "
            "(Mon,Thu 03:20 Europe/Warsaw); stale_hours = 96h max gap + 24h slack."
        ),
        stale_hours=120,
        kind="pipeline",
    ),
    Source(
        id="hsguru_fun_decks",
        url="https://www.hsguru.com/streamer-decks",
        site="hsguru",
        category="fun_decks",
        description=(
            "Fun decks (concept-v8) derived from streamer-deck and HSGuru catalog candidates, "
            "compared with every catalog list of the same format and class. Ladder lists are "
            "turned away first (close to a ladder-archetype list, a ladder-archetype title, a "
            "bare style name); a deck is a brew (concept, spicy package or unique list) or "
            "off_meta (variant of a named non-ladder archetype). "
            "A published deck has a real sample (games, win rate, at least 30 games) and a "
            "95% Wilson win-rate interval not entirely below 45%; near-identical lists of one "
            "format and class collapse into one, and every class with a candidate is represented. "
            "Refreshed after streamer Firecrawl runs, plus a dedicated Standard-focused refresh every 2 hours (refresh-fun-decks --format standard)."
        ),
        stale_hours=36,
        kind="pipeline",
    ),
    Source(
        id="hsguru_archetype_analysis",
        url="https://www.hsguru.com/matchups",
        site="hsguru",
        category="archetype_analysis",
        description=(
            "HSGuru per-archetype matchup and card-stat analysis refreshed on odd "
            "days of the month by a checkpointed dedicated pipeline; incomplete "
            "provider runs preserve the last-known-good publication and are resumed "
            "by the recovery timer. stale_hours = 48h maximum gap + 24h slack."
        ),
        stale_hours=72,
        kind="pipeline",
    ),
    Source(
        id="hsguru_mulligan",
        url="https://www.hsguru.com/card-stats",
        site="hsguru",
        category="archetype_analysis",
        description=(
            "HSGuru mulligan guide (mulligan, drawn, not drawn and kept impact with counts "
            "per card) and class matchups for every archetype and catalog deck with enough "
            "games, by format, rank, period (including the Bans window), coin and, for the "
            "most played archetypes, opponent class. An incremental queue reads the most "
            "overdue pages every hour through hs-data-api-docker-refresh-hsguru-mulligan.timer "
            "(plain Scrape.do with 40 parallel pages, FlareSolverr fallback) into SQLite snapshots mirrored "
            "to PostgreSQL; stale_hours = 1h cadence + 150 min run + slack."
        ),
        stale_hours=12,
        kind="pipeline",
    ),
    Source(
        id="hsguru_streamers",
        url="https://www.hsguru.com/streamer-decks",
        site="hsguru",
        category="decks",
        description=(
            "HSGuru streamers: every /streamer-decks row (all formats, ranks and windows; "
            "streamer, deck code, archetype, class, legend peak/latest/worst, win-loss, "
            "last played), who is live on /streaming-now, and the Twitch channel profile "
            "(avatar, YouTube, X and other links, past broadcasts for VOD links). "
            "hs-data-api-docker-refresh-hsguru-streamers.timer runs every five minutes "
            "(plain Scrape.do, at most five pages in parallel); stale_hours = 5 min "
            "cadence + backfill run + slack."
        ),
        stale_hours=2,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_mulligan",
        url="https://hsreplay.net/decks/",
        site="hsreplay",
        category="archetype_analysis",
        description=(
            "HSReplay deck mulligan guide (mulligan v2: keep rate, opening-hand, drawn and "
            "played winrate, turns held, turn played per card) for the top decks of "
            "list_decks_by_win_rate_v2 in Standard and Wild at Legend, Diamond 4-1, Diamond "
            "and Bronze-Gold, for ALL/FIRST/COIN and three time ranges, with the split by "
            "opponent class from the premium session. An incremental queue reads due "
            "slices every three hours through hs-data-api-docker-refresh-hsreplay-mulligan.timer "
            "(plain Scrape.do, at most 5 parallel, ~150 credits a UTC day) into SQLite "
            "snapshots mirrored to PostgreSQL; stale_hours = 3h cadence + 9h slack."
        ),
        stale_hours=12,
        kind="pipeline",
    ),
    Source(
        id="hsguru_matchups",
        url="https://www.hsguru.com/matchups",
        site="hsguru",
        category="matchups",
        description=(
            "HSGuru archetype-versus-archetype matchup matrices for every public slice: "
            "Standard and Wild, seven ranks and every advertised period including the "
            "Bans window, read with the lowest sample filters and filtered on request. "
            "Short windows are re-read hourly, wide ones every 6-48 hours, through "
            "hs-data-api-docker-refresh-hsguru-matchups.timer (plain Scrape.do, five "
            "pages in parallel, FlareSolverr fallback) into SQLite; stale_hours = 1h "
            "cadence + 30 min run + slack."
        ),
        stale_hours=6,
        kind="pipeline",
    ),
    Source(
        id="hsguru_brawl",
        url="https://www.hsguru.com/meta?format=-1&period=brawl&rank=all",
        site="hsguru",
        category="brawl",
        description=(
            "HSGuru Tavern Brawl statistics of the current Brawl: archetype winrate, "
            "popularity, games, turns, duration and climbing speed for seven ranks by "
            "coin and, for all ranks, by opponent class, plus the most played Brawl "
            "decks with codes. Plain Scrape.do pages refreshed twice a day by "
            "hs-data-api-docker-refresh-hsguru-brawl.timer; freshness includes DST and job margin."
        ),
        stale_hours=16,
        kind="pipeline",
    ),
    Source(
        id="hsguru_esports_tournaments",
        url="https://www.hsguru.com/mt/tour-stops",
        site="hsguru",
        category="esports",
        description=(
            "HSGuru esports: upcoming and recent tournaments of /esports and every "
            "official tour stop with stage standings, player lineups (deck codes) and "
            "lineup archetype popularity. Finished tournaments are reused from the "
            "previous snapshot. Daily hs-data-api-docker-refresh-hsguru-esports.timer; "
            "stale_hours = 24h + 24h slack."
        ),
        stale_hours=48,
        kind="pipeline",
    ),
    Source(
        id="hsguru_esports_points",
        url="https://www.hsguru.com/leaderboard/points",
        site="hsguru",
        category="esports",
        description=(
            "HSEsports points from HSGuru for every season and leaderboard (Standard, "
            "Battlegrounds): rank, player, region, country, per-month points and total. "
            "Daily hs-data-api-docker-refresh-hsguru-esports.timer; stale_hours = 48."
        ),
        stale_hours=48,
        kind="pipeline",
    ),
    Source(
        id="hsguru_esports_legacy",
        url="https://www.hsguru.com/legacy-hsesports/mt/stats",
        site="hsguru",
        category="esports",
        description=(
            "Archived HSGuru Masters Tour pages: player MT statistics, qualifier "
            "statistics per year and tour stop, and legacy season points or earnings. "
            "Read at most weekly by the daily esports timer; stale_hours = 7 days + 1 day."
        ),
        stale_hours=192,
        kind="pipeline",
    ),
    Source(
        id="blizzard_leaderboards",
        url="https://hearthstone.blizzard.com/en-us/community/leaderboards",
        site="blizzard",
        category="leaderboards",
        description=(
            "Official Blizzard leaderboards (Standard, Wild, Battlegrounds solo and duos, "
            "Arena, Underground Arena, Twist) for EU, US and AP from the keyless community "
            "API. Live seasons are re-read in full every six hours into one SQLite snapshot "
            "per board and UTC day; past seasons are read once by an hourly backfill. "
            "Timers hs-data-api-docker-refresh-blizzard-leaderboards(-history); "
            "stale_hours = 6h cadence + 6h slack."
        ),
        stale_hours=12,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_card_choices",
        url="https://hsreplay.net/cards/",
        site="hsreplay",
        category="ranked_cards",
        description=(
            "HSReplay pick statistics of choice cards (single_card_choices_by_winrate_v2: "
            "how often each Discover/Adapt/Dredge option is taken when offered and its "
            "winrate) for the most played choice cards of Standard (50) and Wild (10) at "
            "Legend and Bronze-Gold. Each target is re-read weekly and once a day after a "
            "patch; a daily queue runs through hs-data-api-docker-refresh-hsreplay-card-choices.timer "
            "(plain Scrape.do, at most 5 parallel, <= 60 credits a UTC day) into SQLite "
            "snapshots mirrored to PostgreSQL. Full option pools (and Excavate treasures "
            "by tier) come from the card base; stale_hours = daily cadence + 12h slack."
        ),
        stale_hours=36,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_assemble",
        url="https://hsreplay.net/cards/assemble-pools/",
        site="hsreplay",
        category="ranked_cards",
        description=(
            "HSReplay Assemble Pools of the 13 Reign of the Black Empire cards "
            "(assemble_choices_by_middle: how often each base minion comes up, which "
            "donors are offered with it and how often their effect or trigger half is "
            "taken, with winrates). One plain Scrape.do read (1 credit) per format, "
            "re-read when the last good one is older than 20 h, through "
            "hs-data-api-docker-refresh-hsreplay-assemble.timer every 6 h (<= 6 credits "
            "a UTC day). A candidate that breaks a publication check keeps the last "
            "good snapshot. Texts of assembled minions come from the card base; "
            "stale_hours = daily cadence + 12h slack."
        ),
        stale_hours=36,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_streamer_decks",
        url="https://hsreplay.net/decks/streamers/",
        site="hsreplay",
        category="streamer_decks",
        description=(
            "HSReplay Streamer Decks: decks Twitch streamers played on stream with "
            "deckstring, archetype, wins/games, peak/latest/floor Legend rank and VOD. "
            "One /api/v1/streamer-decks/ JSON read per format (Standard, Wild, Tavern "
            "Brawl) through Phoenix when configured. No paid fallback. Standard and Wild "
            "keep ranked decks that peaked in Legend top 1000, "
            "Brawl keeps every deck, all limited to the last 72 h. Phoenix stops the "
            "batch on a host refusal and retains the previous observation. Refreshed by "
            "hs-data-api-docker-refresh-hsreplay-streamer-decks.timer every 15 min; "
            "stale_hours = cadence + slack."
        ),
        stale_hours=3,
        kind="pipeline",
    ),
    Source(
        id="hsreplay_battlegrounds_compositions_screenshot",
        url="https://hsreplay.net/battlegrounds/compositions/",
        site="hsreplay",
        category="battlegrounds",
        description=(
            "Validated HSReplay Battlegrounds compositions screenshot refreshed daily; "
            "only a decoded image with a supported MIME type and valid dimensions is "
            "published as a fresh capture."
        ),
        stale_hours=36,
        kind="pipeline",
    ),
)


# Pipeline sources whose publication is not datasets/*.json (the screenshot is
# an image plus its own metadata). Their freshness is the status timestamp, and
# no writer may create a dataset file for them: an orphaned legacy file would
# otherwise pin freshness to its old fetched_at.
STATUS_ONLY_SOURCE_IDS: frozenset[str] = frozenset(
    {"hsreplay_battlegrounds_compositions_screenshot"}
)

SOURCE_BY_ID = {source.id: source for source in SOURCES}
