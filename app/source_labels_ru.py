"""Russian display labels for the source registry.

One place for the panel and docs: site, group, title and a plain-language
description of what each of the sources collects. Families of ids with
rank/period/mode suffixes are parsed by rules; singletons are listed
explicitly. ``tests/test_source_labels_ru.py`` fails when a source in
``SOURCES`` has no label, so a new source cannot ship without one.
"""

from __future__ import annotations

import re
from typing import Any

from .firestone_bg_sources import FIRESTONE_BG_SLICES

SITES: dict[str, tuple[str, str]] = {
    "hsguru": ("HSGuru", "https://www.hsguru.com"),
    "hsreplay": ("HSReplay", "https://hsreplay.net"),
    "firestone": ("Firestone", "https://www.firestoneapp.com"),
    "blizzard": ("Blizzard", "https://hearthstone.blizzard.com"),
    "heartharena": ("HearthArena", "https://www.heartharena.com"),
    "hearthstone-decks": ("Hearthstone-Decks", "https://hearthstone-decks.net"),
    "metastats": ("MetaStats", "https://metastats.net"),
    "vicious-syndicate": ("Vicious Syndicate", "https://www.vicioussyndicate.com"),
}

CATEGORIES: dict[str, str] = {
    "archetype_analysis": "Анализ архетипов",
    "arena": "Арена",
    "battlegrounds": "Поля сражений",
    "brawl": "Потасовка",
    "decks": "Колоды",
    "esports": "Киберспорт",
    "fun_decks": "Фановые колоды",
    "leaderboards": "Таблицы лидеров",
    "matchups": "Матчапы",
    "meta": "Мета",
    "meta_matrix": "Матрица меты",
    "ranked": "Рейтинговая игра",
    "ranked_cards": "Карты рейтинговой игры",
    "streamer_decks": "Колоды стримеров",
}

_RANKS = {
    "legend": "Легенда",
    "top_legend": "Топ легенды",
    "top_5k": "Топ-5000",
    "diamond_4to1": "Алмаз 4–1",
    "diamond_4_1": "Алмаз 4–1",
    "diamond": "Алмаз",
    "platinum": "Платина",
}
_FORMATS = {"standard": "Standard", "wild": "Wild"}
_CARD_PERIODS = {
    "1d": "1 день",
    "3d": "3 дня",
    "7d": "7 дней",
    "14d": "14 дней",
    "patch": "текущий патч",
}
_BG_PERIODS = {
    "last-patch": "прошлый патч",
    "past-three": "последние 3 дня",
    "past-seven": "последние 7 дней",
    "all-time": "всё время",
}
_BG_FEEDS = {
    "heroes": ("герои", "Статистика героев"),
    "cards": ("карты", "Статистика карт таверны"),
    "quests": ("задания", "Статистика заданий и наград"),
    "compositions": ("составы", "Статистика составов"),
    "trinkets": ("брелоки", "Статистика брелоков"),
    "mmr": ("пороги MMR", "Пороги MMR по перцентилям"),
}
_BG_MODES = {"solo": "соло", "duos": "дуэты"}
_TRINKET_BRACKETS = {
    "all": "все игроки",
    "top_50_percent": "лучшие 50%",
    "top_20_percent": "лучшие 20%",
    "top_5_percent": "лучшие 5%",
    "top_1_percent": "лучший 1%",
}
_TRINKET_PERIODS = {
    "current_battlegrounds_patch": "текущий патч",
    "last_7_days": "последние 7 дней",
}


def _mmr(percentile: int) -> str:
    return "все игроки" if percentile == 100 else f"лучшие {percentile}% по MMR"


def _firestone_bg(source_id: str) -> tuple[str, str] | None:
    spec = FIRESTONE_BG_SLICES.get(source_id)
    if spec is None:
        return None
    if spec.feed in _BG_FEEDS:
        noun, what = _BG_FEEDS[spec.feed]
        # Feeds without an explicit mode in the id (cards, quests, ...) are Solo.
        mode = _BG_MODES[spec.mode or "solo"]
        parts = [noun, mode]
        if spec.mmr is not None:
            parts.append(_mmr(spec.mmr))
        if spec.period:
            parts.append(_BG_PERIODS[spec.period.replace("_", "-")])
        slice_ = ", ".join(parts[1:])
        return (
            f"Поля сражений: {', '.join(parts)}",
            f"{what} в Firestone для Полей сражений. Срез: {slice_}.",
        )
    fixed = {
        "leaderboards": (
            "таблица лидеров",
            "Глобальная таблица лидеров Полей сражений по данным Firestone",
        ),
        "anomalies": ("аномалии", "Список аномалий Полей сражений"),
        "perfect_games": ("идеальные игры", "Идеальные игры Полей сражений"),
        "composition_strategies": (
            "стратегии составов",
            "Стратегии игры за составы в Полях сражений",
        ),
        "hero_strategies": (
            "стратегии героев",
            "Стратегии игры за героев Полей сражений",
        ),
        "trinket_strategies": (
            "стратегии брелоков",
            "Стратегии игры с брелоками в Полях сражений",
        ),
        "timewarped_catalog": (
            "каталог хрономальных карт",
            "Каталог хрономальных карт Полей сражений",
        ),
    }
    noun, what = fixed[spec.feed]
    if spec.feed == "leaderboards":
        mode = _BG_MODES[spec.mode or "solo"]
        return (
            f"Поля сражений: {noun}, {mode}",
            f"{what}, режим «{mode}».",
        )
    return f"Поля сражений: {noun}", f"{what} (Firestone)."


_HSGURU_META = re.compile(r"^hsguru_meta_(standard|wild)_(legend|diamond_4to1|top_5k|top_legend)$")
_HSREPLAY_CARDS = re.compile(
    r"^hsreplay_cards_(?:(wild)_)?(legend|diamond_4_1|diamond|platinum)_(1d|3d|7d|14d|patch)$"
)
_TRINKETS = re.compile(
    r"^hsreplay_battlegrounds_trinkets_(all|top_50_percent|top_20_percent|top_5_percent|top_1_percent)_"
    r"(current_battlegrounds_patch|last_7_days)$"
)


def _family(source_id: str) -> tuple[str, str] | None:
    if (match := _HSGURU_META.match(source_id)) is not None:
        fmt, rank = _FORMATS[match.group(1)], _RANKS[match.group(2)]
        return (
            f"Мета HSGuru: {fmt}, {rank}",
            f"Винрейт и популярность архетипов формата {fmt} на ранге «{rank}».",
        )
    if (match := _HSREPLAY_CARDS.match(source_id)) is not None:
        fmt = "Wild" if match.group(1) else "Standard"
        rank, period = _RANKS[match.group(2)], _CARD_PERIODS[match.group(3)]
        return (
            f"Карты HSReplay: {fmt}, {rank}, {period}",
            f"Статистика карт формата {fmt} на ранге «{rank}» за период: {period}.",
        )
    if (match := _TRINKETS.match(source_id)) is not None:
        bracket, period = _TRINKET_BRACKETS[match.group(1)], _TRINKET_PERIODS[match.group(2)]
        return (
            f"Брелоки Полей сражений HSReplay: {bracket}, {period}",
            f"Малые и большие брелоки Полей сражений. Игроки: {bracket}; период: {period}.",
        )
    return _firestone_bg(source_id)


_EXPLICIT: dict[str, tuple[str, str]] = {
    "hsguru_streamer_decks_legend_1000": (
        "Колоды стримеров HSGuru: топ-1000 легенды",
        "Колоды стримеров из топ-1000 легенды за последний час, без Violet Hold.",
    ),
    "hsguru_matchups_legend": (
        "Матчапы HSGuru: Standard, Легенда",
        "Таблица матчапов архетипов Standard на ранге «Легенда».",
    ),
    "hsguru_matchups_wild_legend": (
        "Матчапы HSGuru: Wild, Легенда",
        "Таблица матчапов архетипов Wild на ранге «Легенда».",
    ),
    "hsguru_matchups_diamond_4to1": (
        "Матчапы HSGuru: Алмаз 4–1",
        "Таблица матчапов архетипов на ранге «Алмаз 4–1».",
    ),
    "hsguru_meta_matrix": (
        "Матрица меты HSGuru",
        "Сводная матрица меты Standard и Wild по девяти рангам, обновляется каждые 12 часов.",
    ),
    "hsguru_fun_decks": (
        "Фановые колоды HSGuru",
        "Необычные колоды, собранные из колод стримеров и каталога HSGuru.",
    ),
    "hsguru_archetype_analysis": (
        "Анализ архетипов HSGuru",
        "Матчапы и статистика карт для каждого архетипа.",
    ),
    "hsguru_mulligan": (
        "Муллиган HSGuru",
        "Руководство по муллигану: влияние карт при оставлении, добор и счётчики.",
    ),
    "hsguru_streamers": (
        "Стримеры HSGuru",
        "Все строки раздела колод стримеров: стример, колода, формат, ранг и окно.",
    ),
    "hsguru_matchups": (
        "Матчапы HSGuru: все срезы",
        "Матрицы матчапов «архетип против архетипа» для всех публичных срезов Standard и Wild.",
    ),
    "hsguru_brawl": (
        "Потасовка HSGuru",
        "Статистика текущей Потасовки: винрейт, популярность и число игр архетипов.",
    ),
    "hsguru_esports_tournaments": (
        "Турниры HSGuru",
        "Предстоящие и недавние киберспортивные турниры и этапы официального тура.",
    ),
    "hsguru_esports_points": (
        "Очки HSEsports",
        "Очки HSEsports за каждый сезон и таблицу лидеров (Standard, Поля сражений).",
    ),
    "hsguru_esports_legacy": (
        "Архив Masters Tour HSGuru",
        "Архивные страницы Masters Tour: статистика игроков и квалификаций по годам.",
    ),
    "hsreplay_battlegrounds_comps": (
        "Составы Полей сражений HSReplay",
        "Общая страница составов Полей сражений.",
    ),
    "hsreplay_battlegrounds_heroes": (
        "Герои Полей сражений HSReplay: тир-лист",
        "Премиум-тир-лист героев Полей сражений.",
    ),
    "hsreplay_battlegrounds_minions": (
        "Существа Полей сражений HSReplay: расширенная статистика",
        "Премиум-статистика существ Полей сражений.",
    ),
    "hsreplay_battlegrounds_compositions": (
        "Составы Полей сражений HSReplay: статистика",
        "Премиум-статистика составов Полей сражений.",
    ),
    "hsreplay_battlegrounds_trinkets_lesser": (
        "Малые брелоки Полей сражений HSReplay",
        "Малые брелоки: лучший 1% по MMR, последние 7 дней.",
    ),
    "hsreplay_battlegrounds_trinkets_greater": (
        "Большие брелоки Полей сражений HSReplay",
        "Большие брелоки: лучший 1% по MMR, последние 7 дней.",
    ),
    "hsreplay_battlegrounds_hero_details": (
        "Детали героев Полей сражений HSReplay",
        "Кэш подробностей героев Полей сражений, собирается дважды в неделю.",
    ),
    "hsreplay_battlegrounds_minion_stats": (
        "Существа Полей сражений HSReplay: полная статистика",
        "Влияние, винрейт в бою и популярность существ Полей сражений.",
    ),
    "hsreplay_battlegrounds_timewarped": (
        "Хрономальные карты Полей сражений HSReplay",
        "Хрономальные карты малого 3-го и большого 5-го уровня: итоговое место.",
    ),
    "hsreplay_battlegrounds_hero_stats": (
        "Статистика героев Полей сражений HSReplay",
        "Тир, среднее и скорректированное итоговое место героев в соло.",
    ),
    "hsreplay_battlegrounds_compositions_screenshot": (
        "Составы Полей сражений HSReplay: скриншот",
        "Проверенный скриншот составов Полей сражений, обновляется ежедневно.",
    ),
    "hsreplay_arena": (
        "Арена HSReplay: обзор",
        "Общий обзор Арены.",
    ),
    "hsreplay_arena_legendaries": (
        "Арена HSReplay: легендарные карты",
        "Статистика легендарных карт Арены.",
    ),
    "hsreplay_arena_winning_decks": (
        "Арена HSReplay: победные колоды",
        "Победные колоды Арены.",
    ),
    "hsreplay_arena_cards_advanced": (
        "Арена HSReplay: статистика карт",
        "Расширенная статистика карт Арены.",
    ),
    "hsreplay_arena_class_pages_firecrawl": (
        "Арена HSReplay: страницы классов",
        "Винрейт классов Арены, доля 7+ побед, частота выбора и число забегов.",
    ),
    "hsreplay_decks_trending": (
        "Колоды HSReplay: набирающие популярность",
        "Колоды, которые сейчас растут в популярности.",
    ),
    "hsreplay_cards_legend_included_winrate": (
        "Карты HSReplay: Золото, 14 дней, по винрейту",
        "Карты ранга «Золото» за 14 дней, отсортированные по винрейту в колодах.",
    ),
    "hsreplay_cards_legend_included_popularity": (
        "Карты HSReplay: Золото, 14 дней, по популярности",
        "Карты ранга «Золото» за 14 дней, отсортированные по популярности в колодах.",
    ),
    "hsreplay_meta_archetypes_legend_eu_1d": (
        "Мета HSReplay: Легенда, Европа, 1 день",
        "Архетипы меты по классам: ранг «Легенда», регион Европа, последний день.",
    ),
    "hsreplay_meta_top_1000_legend_1d_firecrawl": (
        "Мета HSReplay: топ-1000 легенды, 1 день",
        "Архетипы меты: топ-1000 легенды за последний день.",
    ),
    "hsreplay_meta_legend_1d_firecrawl": (
        "Мета HSReplay: Легенда, 1 день",
        "Архетипы меты: ранг «Легенда», последний день.",
    ),
    "hsreplay_meta_diamond_4to1_1d_firecrawl": (
        "Мета HSReplay: Алмаз 4–1, 1 день",
        "Архетипы меты: ранг «Алмаз 4–1», последний день.",
    ),
    "hsreplay_archetypes": (
        "Архетипы HSReplay: база Standard",
        "База архетипов Standard, собирается дважды в неделю.",
    ),
    "hsreplay_mulligan": (
        "Муллиган HSReplay",
        "Руководство по муллигану колод: доля оставления, винрейт стартовой руки и добора.",
    ),
    "hsreplay_card_choices": (
        "Выбор карт HSReplay",
        "Как часто игроки выбирают каждую из карт в эффектах «выбери одну».",
    ),
    "hsreplay_assemble": (
        "Сборка HSReplay: пулы «Собирает»",
        "Пулы «Собирает» для 13 карт дополнения «Правление Чёрной Империи».",
    ),
    "hsreplay_streamer_decks": (
        "Колоды стримеров HSReplay",
        "Колоды, которые стримеры Twitch играли в эфире, с кодом колоды и архетипом.",
    ),
    "firestone_battlegrounds_comps": (
        "Поля сражений Firestone: составы (страница)",
        "Составы Полей сражений со страницы Firestone.",
    ),
    "firestone_battlegrounds_cards": (
        "Поля сражений Firestone: существа по уровням таверны",
        "Статистика существ по уровням таверны.",
    ),
    "firestone_battlegrounds_spells": (
        "Поля сражений Firestone: заклинания по уровням таверны",
        "Статистика заклинаний по уровням таверны.",
    ),
    "firestone_standard": (
        "Колоды и архетипы Firestone: Standard",
        "Колоды и архетипы меты Standard: ранг «Легенда», прошлый патч.",
    ),
    "firestone_wild": (
        "Колоды и архетипы Firestone: Wild",
        "Колоды и архетипы меты Wild: ранг «Легенда», прошлый патч.",
    ),
    "firestone_arena_cards_normal": (
        "Арена Firestone: карты, обычная",
        "Статистика карт обычной Арены.",
    ),
    "firestone_arena_cards_underground": (
        "Арена Firestone: карты, подпольная",
        "Статистика карт подпольной Арены.",
    ),
    "firestone_arena_legendaries_normal": (
        "Арена Firestone: легендарные карты, обычная",
        "Статистика легендарных карт обычной Арены.",
    ),
    "firestone_arena_legendaries_underground": (
        "Арена Firestone: легендарные карты, подпольная",
        "Статистика легендарных карт подпольной Арены.",
    ),
    "heartharena_tierlist": (
        "Тир-лист карт HearthArena",
        "Оценки карт для драфта Арены.",
    ),
    "metastats_decks": (
        "Колоды MetaStats",
        "Архетипы и колоды всех классов.",
    ),
    "metastats_matchups": (
        "Матчапы MetaStats",
        "Матчапы между архетипами.",
    ),
    "hearthstone_decks": (
        "Колоды Hearthstone-Decks",
        "Последние 20 колод Standard и 20 колод Wild с сайта.",
    ),
    "vicious_syndicate_radars": (
        "Радары Vicious Syndicate",
        "Радары Data Reaper: граф связей карт.",
    ),
    "vicious_syndicate_live_beta": (
        "Live-данные Vicious Syndicate",
        "Распределение классов и колод и тир-лист силы (Data Reaper Live).",
    ),
    "blizzard_leaderboards": (
        "Таблицы лидеров Blizzard",
        "Официальные таблицы лидеров: Standard, Wild, Поля сражений, Арена и другие.",
    ),
}

DISABLED_LABEL = "Отключён"
NO_SCHEDULE_LABEL = "Расписание не задано"


def source_labels(source: Any) -> dict[str, str]:
    """Return Russian site/group/title/description for a source.

    Raises ``KeyError`` for an unlabelled source so the completeness test
    (and a request, loudly) notices a source added without a label.
    """

    site_name, site_url = SITES[source.site]
    pair = _EXPLICIT.get(source.id) or _family(source.id)
    if pair is None:
        raise KeyError(f"No Russian label for source {source.id!r}")
    title, description = pair
    return {
        "site_name": site_name,
        "site_url": site_url,
        "group_ru": CATEGORIES[source.category],
        "title_ru": title,
        "description_ru": description,
    }
