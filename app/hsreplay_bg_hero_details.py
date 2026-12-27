from __future__ import annotations

import asyncio
import json
import math
import threading
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from .bg_hero_values import valid_daily_rows, validated_rows
from .cards_index import card_label, cards_by_dbfid
from . import phoenix_transport as phoenix
from .hsreplay_bg_stats import BG_COMPOSITION_NAMES_API, _composition_names_from_text, _fetch_composition_names
from .hsreplay_client import fetch_hsreplay_json, fetch_text_via_flaresolverr
from .proxy_errors import ProxyPaymentRequiredError
from .resource_locks import ResourceLocked, ResourceLockSet
from .source_state import SourceState
from .storage import dataset_path, load_dataset, save_dataset, save_status

SOURCE_ID = "hsreplay_battlegrounds_hero_details"
HEROES_SOURCE_ID = "hsreplay_battlegrounds_heroes"
BG_MMR = "TOP_50_PERCENT"
BG_TIME_RANGE = "CURRENT_BATTLEGROUNDS_PATCH"
ANALYTICS_BASE = "https://hsreplay.net/api/v1/analytics/query"
HEROES_API = "https://hsreplay.net/api/v1/battlegrounds/heroes/"
DUOS_HEROES_API = "https://hsreplay.net/api/v1/battlegrounds/duos/heroes/"

DETAIL_ENDPOINTS = {
    "tavern_up": "battlegrounds_tavern_up_stats_by_hero_and_tier",
    "hero_power": "battlegrounds_hero_power_stats_by_hero_and_tier",
    "combat_winrate": "battlegrounds_combat_winrate_by_hero",
    "composition_stats": "battlegrounds_comp_stats_by_hero",
    "best_final_form": "battlegrounds_best_final_form_comps",
    "canonical_compositions": "battlegrounds_canonical_compositions_by_hero",
}
CORE_DETAIL_SECTIONS = (
    "tavern_up",
    "hero_power",
    "combat_winrate",
    "compositions",
)
# A detail request is only counted after all six HSReplay endpoints returned
# parseable JSON. Empty series are therefore valid post-patch data, not a fetch
# failure. Keep a lower non-empty-content floor to reject mass-empty payloads
# without rejecting newly reset statistics.
CORE_DETAIL_MIN_COVERAGE = 0.60


def _pct(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return f"{float(value):.2f}%"
    except (TypeError, ValueError):
        return None


def _round(value: Any, digits: int = 3) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _card(dbf_id: int | None) -> dict[str, Any]:
    if dbf_id is None:
        return {}
    return card_label(cards_by_dbfid().get(int(dbf_id)))


def _hero_name(dbf_id: int) -> str:
    return _card(dbf_id).get("name") or f"Hero {dbf_id}"


def _query_url(endpoint: str, params: dict[str, Any]) -> str:
    return f"{ANALYTICS_BASE}/{endpoint}/?{urlencode({**params, 'format': 'json'})}"


def _heroes_url(*, duos: bool, mmr: str, time_range: str) -> str:
    base = DUOS_HEROES_API if duos else HEROES_API
    return f"{base}?{urlencode({'BattlegroundsMMRPercentile': mmr, 'BattlegroundsTimeRange': time_range, 'format': 'json'})}"


def _rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = (payload.get("series") or {}).get("data")
    return data if isinstance(data, list) else []


def _series_dict(payload: dict[str, Any]) -> dict[str, Any]:
    data = (payload.get("series") or {}).get("data")
    return data if isinstance(data, dict) else {}


def _as_of(payload: dict[str, Any]) -> str | None:
    value = payload.get("as_of")
    return str(value) if value else None


async def _composition_names(source_id: str = SOURCE_ID) -> dict[int, str]:
    if phoenix.enabled():
        return await _fetch_composition_names(source_id)
    text = await fetch_text_via_flaresolverr(BG_COMPOSITION_NAMES_API, source_id=source_id)
    return _composition_names_from_text(text)


async def _fetch_json(url: str, *, cache_key: str) -> dict[str, Any]:
    return await fetch_hsreplay_json(url, source_id=SOURCE_ID, cache_key=cache_key)


async def fetch_hero_index(
    *,
    duos: bool = False,
    mmr: str = BG_MMR,
    time_range: str = BG_TIME_RANGE,
) -> dict[str, Any]:
    url = _heroes_url(duos=duos, mmr=mmr, time_range=time_range)
    payload = await _fetch_json(url, cache_key=f"bg:heroes:index:{'duos' if duos else 'solo'}:{mmr}:{time_range}")
    if phoenix.enabled():
        rows = validated_rows(payload, duos=duos, mmr=mmr, period=time_range)
    else:
        rows = payload.get("data") if isinstance(payload.get("data"), list) else []
    result = hero_index_rows(rows, duos=duos, mmr=mmr, time_range=time_range)
    if phoenix.enabled() and mmr == BG_MMR and time_range == BG_TIME_RANGE:
        from .bg_hero_slices import validate_hero_index

        validate_hero_index(result, mode=result["mode"], mmr=mmr)
    return result


def hero_index_rows(
    rows: list[dict[str, Any]], *, duos: bool, mmr: str, time_range: str,
    cards: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Use one contract and ordering for a response and a compatible saved slice."""
    url = _heroes_url(duos=duos, mmr=mmr, time_range=time_range)
    heroes = [
        _hero_row(row, cards=cards)
        for row in rows if isinstance(row, dict) and row.get("hero_dbf_id") is not None
    ]
    # A hero with too few games in the slice has no placement statistics; a
    # list where no hero has them is not a hero tier list at all.
    if heroes and not any(hero.get("avg_placement") is not None for hero in heroes):
        raise RuntimeError("HSReplay Battlegrounds hero index has no placement statistics")
    heroes.sort(key=lambda row: (_tier_sort(row.get("tier")), _num(row.get("avg_placement") or 99), row.get("hero") or ""))
    return {
        "mode": "duos" if duos else "solo",
        "count": len(heroes),
        "heroes": heroes,
        "filters": {"mmr_percentile": mmr, "time_range": time_range},
        "source": {"api_url": url, "backend": "hsreplay_json_api"},
    }


def _tier_sort(tier: Any) -> int:
    order = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6}
    return order.get(str(tier or "").upper(), 99)


def _hero_row(
    row: dict[str, Any], composition_names: dict[int, str] | None = None,
    *, cards: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    def label(value: int) -> dict[str, Any]:
        if cards is None:
            return _card(value)
        return card_label(cards.get(value) or {"dbfId": value})

    dbf_id = int(row["hero_dbf_id"])
    hero_card = label(dbf_id)
    best_comp = row.get("best_composition")
    best_comp_id = int(best_comp) if best_comp is not None else None
    return {
        "hero": hero_card.get("name") or f"Hero {dbf_id}",
        "dbfId": dbf_id,
        "id": hero_card.get("id"),
        "tier": str(row.get("tier_v2") or "").upper() or None,
        "pick_rate": _pct(row.get("pick_rate")),
        "pick_rate_value": _round(row.get("pick_rate"), 2),
        "avg_placement": _round(row.get("avg_final_placement"), 3),
        "adjusted_avg_placement": _round(row.get("adjusted_avg_final_placement"), 3),
        "placement_distribution": [_pct(value) for value in row.get("final_placement_distribution") or []],
        "best_composition_id": best_comp_id,
        "best_composition": composition_names.get(best_comp_id) if composition_names and best_comp_id else None,
        "key_minions_top3": [label(int(item)) for item in row.get("key_minions_top3") or []],
        "anomaly_adjusted": bool(row.get("anomaly_adjusted")),
    }


def _normalize_tavern_up(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in _rows(payload):
        turn = row.get("recruit_round")
        tier = row.get("end_of_recruit_round_tier")
        if turn is None or tier is None:
            continue
        out.append(
            {
                "turn": int(turn),
                "tavern_tier": int(tier),
                "occurrences": int(row.get("occurrences") or 0),
                "pct_at_tier": _round(row.get("pct_at_tier"), 2),
                "num_games": int(row.get("num_games") or 0),
            }
        )
    return sorted(out, key=lambda item: (item["turn"], item["tavern_tier"]))


def _tavern_recommendations(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_turn: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        if row["turn"] <= 16:
            by_turn.setdefault(int(row["turn"]), []).append(row)
    out = []
    for turn, items in sorted(by_turn.items()):
        best = max(items, key=lambda row: row.get("pct_at_tier") or 0)
        out.append(
            {
                "turn": turn,
                "recommended_tavern_tier": best["tavern_tier"],
                "pct_at_tier": best["pct_at_tier"],
                "num_games": best["num_games"],
            }
        )
    return out


def _normalize_hero_power(payload: dict[str, Any], *, time_range: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for row in _rows(payload):
        turn = row.get("recruit_round")
        tier = row.get("tavern_period")
        if turn is None or tier is None:
            continue
        rows.append(
            {
                "turn": int(turn),
                "tavern_tier": int(tier),
                "gold": int(row.get("gold") or 0),
                "end_of_round_median_tavern_tier": int(row.get("end_of_round_median_tavern_tier") or 0),
                "times_invoked": _round(row.get("times_invoked"), 2),
                "invoked_rate": _round(row.get("invoked_rate"), 2),
                "total_data_points": int(row.get("total_data_points") or 0),
            }
        )
    threshold = 50 if time_range == "LAST_7_DAYS" else 100
    by_turn: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        if row["total_data_points"] > threshold:
            by_turn.setdefault(row["turn"], []).append(row)
    aggregate = []
    for turn, items in sorted(by_turn.items()):
        total = sum(_num(item.get("total_data_points")) for item in items)
        if total <= 0:
            continue
        invoked = sum(_num(item.get("invoked_rate")) * _num(item.get("total_data_points")) for item in items) / total
        aggregate.append({"turn": turn, "invoked_rate": round(invoked, 2), "total_data_points": int(total)})
    return sorted(rows, key=lambda item: (item["turn"], item["tavern_tier"])), aggregate


def _normalize_composition_stats(payload: dict[str, Any], names: dict[int, str]) -> list[dict[str, Any]]:
    comps = []
    for row in _rows(payload):
        comp_id = row.get("friendly_composition")
        if comp_id is None:
            continue
        comp_id = int(comp_id)
        comps.append(
            {
                "composition_id": comp_id,
                "name": names.get(comp_id) or f"Composition {comp_id}",
                "num_games": int(row.get("num_games") or 0),
                "avg_placement": _round(row.get("avg_final_placement"), 3),
                "placement_distribution": [_pct(value) for value in row.get("final_placement_distribution") or []],
                "confidence_interval": _round(row.get("confidence_interval"), 3),
                "popularity": _pct(row.get("popularity")),
                "popularity_value": _round(row.get("popularity"), 2),
                "popularity_first_place": _pct(row.get("popularity_first_place")),
                "popularity_top_4": _pct(row.get("popularity_top_4")),
                "is_recent": bool(row.get("is_recent")),
                "num_days": row.get("num_days"),
            }
        )
    comps.sort(key=lambda item: (_num(item.get("avg_placement") or 99), -_num(item.get("popularity_value"))))
    return comps


def _normalize_lineups(payload: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    for row in _rows(payload):
        comp_id = row.get("friendly_composition")
        lineup = row.get("lineup")
        if comp_id is None or not isinstance(lineup, list):
            continue
        cards = []
        for item in lineup:
            if not isinstance(item, dict) or item.get("minion_dbf_id") is None:
                continue
            card = _card(int(item["minion_dbf_id"]))
            cards.append(
                {
                    **card,
                    "minion": card.get("name"),
                    "minion_dbf_id": int(item["minion_dbf_id"]),
                    "zone_position": item.get("zone_position"),
                    "premium": bool(item.get("premium")),
                    "attack": item.get("attack"),
                    "health": item.get("health"),
                    "taunt": bool(item.get("taunt")),
                    "poison": bool(item.get("poison")),
                    "divine_shield": bool(item.get("divine_shield")),
                }
            )
        out[int(comp_id)] = sorted(cards, key=lambda item: int(item.get("zone_position") or 99))
    return out


def _normalize_final_form(payload: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    by_comp: dict[int, list[dict[str, Any]]] = {}
    for row in _rows(payload):
        comp_id = row.get("friendly_composition")
        dbf_id = row.get("minion_dbf_id")
        if comp_id is None or dbf_id is None:
            continue
        card = _card(int(dbf_id))
        by_comp.setdefault(int(comp_id), []).append(
            {
                **card,
                "minion": card.get("name"),
                "minion_dbf_id": int(dbf_id),
                "tavern_tier": row.get("tier"),
                "at_least_one": _pct(row.get("at_least_one")),
                "more_than_one": _pct(row.get("more_than_one")),
                "at_least_one_premium": _pct(row.get("at_least_one_premium")),
                "normal_attack_avg": _round(row.get("normal_attack_avg"), 1),
                "normal_health_avg": _round(row.get("normal_health_avg"), 1),
                "premium_attack_avg": _round(row.get("premium_attack_avg"), 1),
                "premium_health_avg": _round(row.get("premium_health_avg"), 1),
                "divine_shield_buff_freq": _pct(row.get("divine_shield_buff_freq")),
                "taunt_buff_freq": _pct(row.get("taunt_buff_freq")),
                "poison_buff_freq": _pct(row.get("poison_buff_freq")),
                "position_freq": [_pct(value) for value in row.get("position_freq") or []],
            }
        )
    for rows in by_comp.values():
        rows.sort(key=lambda item: _num(str(item.get("at_least_one") or "0").rstrip("%")), reverse=True)
    return by_comp


def _combat_for_hero(payload: dict[str, Any], dbf_id: int) -> list[dict[str, Any]]:
    rows = _series_dict(payload).get(str(dbf_id)) or []
    if not isinstance(rows, list):
        return []
    return [
        {
            "combat_round": int(row.get("combat_round") or 0),
            "data_points": int(row.get("data_points") or 0),
            "combat_winrate": _round(row.get("combat_winrate"), 2),
        }
        for row in rows
        if isinstance(row, dict) and row.get("combat_round") is not None
    ]


async def fetch_hero_detail(
    dbf_id: int,
    *,
    hero_index_row: dict[str, Any] | None = None,
    composition_names: dict[int, str] | None = None,
    mmr: str = BG_MMR,
    time_range: str = BG_TIME_RANGE,
) -> dict[str, Any]:
    names = composition_names if composition_names is not None else await _composition_names()
    params = {"hero_dbf_id": int(dbf_id), "BattlegroundsMMRPercentile": mmr, "BattlegroundsTimeRange": time_range}
    payloads: dict[str, dict[str, Any]] = {}
    for key, endpoint in DETAIL_ENDPOINTS.items():
        payloads[key] = await _fetch_json(
            _query_url(endpoint, params),
            cache_key=f"bg:hero:{dbf_id}:{key}:{mmr}:{time_range}",
        )
    tavern_up = _normalize_tavern_up(payloads["tavern_up"])
    hero_power, hero_power_by_turn = _normalize_hero_power(payloads["hero_power"], time_range=time_range)
    comps = _normalize_composition_stats(payloads["composition_stats"], names)
    lineups = _normalize_lineups(payloads["canonical_compositions"])
    final_forms = _normalize_final_form(payloads["best_final_form"])
    hero = _hero_row(hero_index_row or {"hero_dbf_id": int(dbf_id)}, names)
    best_id = hero.get("best_composition_id") or (comps[0]["composition_id"] if comps else None)
    best_comp = next((comp for comp in comps if comp["composition_id"] == best_id), comps[0] if comps else None)
    if best_comp:
        best_comp = {
            **best_comp,
            "lineup": lineups.get(int(best_comp["composition_id"]), []),
            "final_form_minions": final_forms.get(int(best_comp["composition_id"]), []),
        }
    return {
        "hero": hero,
        "mode": "solo",
        "filters": {"mmr_percentile": mmr, "time_range": time_range},
        "source_url": f"https://hsreplay.net/battlegrounds/heroes/{dbf_id}/-?mmrPercentile={mmr}&timeRange={time_range}",
        "as_of": {key: _as_of(payload) for key, payload in payloads.items()},
        "tavern_up": tavern_up,
        "tavern_up_by_turn": _tavern_recommendations(tavern_up),
        "hero_power": hero_power,
        "hero_power_by_turn": hero_power_by_turn,
        "combat_winrate": _combat_for_hero(payloads["combat_winrate"], int(dbf_id)),
        "compositions": [
            {
                **comp,
                "lineup": lineups.get(int(comp["composition_id"]), []),
                "final_form_minions": final_forms.get(int(comp["composition_id"]), [])[:12],
            }
            for comp in comps
        ],
        "best_composition": best_comp,
    }


async def _refresh_bg_hero_details_unlocked(
    *,
    limit: int | None = None,
    mmr: str = BG_MMR,
    time_range: str = BG_TIME_RANGE,
    concurrency: int = 3,
) -> dict[str, Any]:
    fetched_at = datetime.now(UTC).isoformat()
    errors: list[dict[str, Any]] = []
    try:
        solo_index = await fetch_hero_index(
            duos=False,
            mmr=mmr,
            time_range=time_range,
        )
        duos_index = await fetch_hero_index(
            duos=True,
            mmr=mmr,
            time_range=time_range,
        )
    except Exception as exc:  # noqa: BLE001 - bootstrap boundary preserves LKG
        return _preserve_bg_hero_details_after_failure(
            exc,
            refreshed_at=fetched_at,
        )
    # Optional labels must not trigger a request if the required index is unavailable.
    try:
        names = await _composition_names()
    except Exception as exc:  # noqa: BLE001 - optional labels may have a bad schema
        if phoenix.batch_stop(exc):
            return _preserve_bg_hero_details_after_failure(exc, refreshed_at=fetched_at)
        names = {}
        errors.append(
            {
                "stage": "composition_names",
                "error": type(exc).__name__,
            }
        )

    index_rows = solo_index["heroes"][:limit]
    source_rows = {
        int(row["dbfId"]): {
            "hero_dbf_id": int(row["dbfId"]),
            "tier_v2": row.get("tier"),
            "pick_rate": row.get("pick_rate_value"),
            "avg_final_placement": row.get("avg_placement"),
            "adjusted_avg_final_placement": row.get("adjusted_avg_placement"),
            "final_placement_distribution": [
                _num(str(value).rstrip("%")) for value in row.get("placement_distribution") or []
            ],
            "best_composition": row.get("best_composition_id"),
            "key_minions_top3": [item.get("dbfId") for item in row.get("key_minions_top3") or [] if item.get("dbfId")],
        }
        for row in index_rows
    }
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _one(dbf_id: int) -> dict[str, Any] | None:
        async with sem:
            try:
                return await fetch_hero_detail(
                    dbf_id,
                    hero_index_row=source_rows[dbf_id],
                    composition_names=names,
                    mmr=mmr,
                    time_range=time_range,
                )
            except Exception as exc:
                if phoenix.batch_stop(exc):
                    raise
                errors.append({"dbfId": dbf_id, "error": f"{type(exc).__name__}: {str(exc)[:240]}"})
                return None

    try:
        fetched = await phoenix.gather_pages(_one(int(row["dbfId"])) for row in index_rows)
    except phoenix.PhoenixError as exc:
        # A stopped batch is not eligible for partial publication.
        return _preserve_bg_hero_details_after_failure(exc, refreshed_at=fetched_at)
    if phoenix.enabled() and any(
        item is not None and (
            not _is_valid_cached_hero_detail(item) or type(item["hero"]["dbfId"]) is not int
            or item["hero"]["dbfId"] != row["dbfId"]
        )
        for row, item in zip(index_rows, fetched, strict=True)
    ):
        return _preserve_bg_hero_details_after_failure(
            ValueError("Hero detail disagrees with the requested index"), refreshed_at=fetched_at,
        )
    details = [item for item in fetched if item]
    heroes_by_dbf = {int(item["hero"]["dbfId"]): item for item in details}
    heroes = []
    for row in solo_index["heroes"]:
        detail = heroes_by_dbf.get(int(row["dbfId"]))
        heroes.append(
            {
                **row,
                "detail_available": detail is not None,
                "best_composition": (detail or {}).get("best_composition") or {
                    "composition_id": row.get("best_composition_id"),
                    "name": row.get("best_composition"),
                },
            }
        )
    payload = {
        "type": "bg_hero_details",
        "fetched_at": fetched_at,
        "mode": "solo",
        "filters": {"mmr_percentile": mmr, "time_range": time_range},
        "heroes": heroes,
        "details": {str(item["hero"]["dbfId"]): item for item in details},
        "duos": duos_index,
        "errors": errors,
        "source": {
            "backend": "hsreplay_json_api",
            "hero_count": len(heroes),
            "detail_count": len(details),
            "duos_hero_count": len(duos_index.get("heroes") or []),
            "composition_names": len(names),
        },
    }
    solo_count = len(solo_index.get("heroes") or [])
    duos_count = len(duos_index.get("heroes") or [])
    requested_details = len(index_rows)
    detail_coverage = len(details) / max(requested_details, 1)
    core_section_counts = {
        section: sum(bool(item.get(section)) for item in details)
        for section in CORE_DETAIL_SECTIONS
    }
    quality_errors: list[str] = []
    if limit is not None:
        quality_errors.append("limited refresh is diagnostic and cannot replace the production snapshot")
    if solo_count < 30:
        quality_errors.append(f"solo hero index too small ({solo_count} < 30)")
    if duos_count < 20:
        quality_errors.append(f"duos hero index too small ({duos_count} < 20)")
    minimum_details = max(20, math.ceil(requested_details * 0.70))
    if len(details) < minimum_details:
        quality_errors.append(
            f"hero detail coverage too low ({len(details)}/{requested_details}; minimum {minimum_details})"
        )
    minimum_core_sections = max(
        20,
        math.ceil(requested_details * CORE_DETAIL_MIN_COVERAGE),
    )
    for section, count in core_section_counts.items():
        if count < minimum_core_sections:
            quality_errors.append(
                f"{section} coverage too low "
                f"({count}/{requested_details}; minimum {minimum_core_sections})"
            )
    dataset = {
        "state": SourceState.OK,
        "fetched_at": fetched_at,
        "http_status": 200,
        "final_url": HEROES_API,
        "content_length": None,
        "backend": "hsreplay_json_api",
        "data": {"structured": payload},
    }
    if not quality_errors and phoenix.enabled() and _validated_snapshot(dataset) is None:
        quality_errors.append("Incomplete or inconsistent hero detail publication")
    quality_ok = not quality_errors
    cached_snapshot = None if quality_ok else _load_valid_bg_hero_details_snapshot()
    if quality_ok:
        save_dataset(SOURCE_ID, dataset)
        heroes_dataset = {
            "state": SourceState.OK,
            "fetched_at": fetched_at,
            "http_status": 200,
            "final_url": HEROES_API,
            "content_length": None,
            "backend": "hsreplay_json_api",
            "data": {
                "structured": {
                    "type": "bg_heroes",
                    "fetched_at": fetched_at,
                    "heroes": heroes,
                    "blocked": False,
                    "filters": payload["filters"],
                    "source": {
                        "backend": "hsreplay_json_api",
                        "url": solo_index.get("source", {}).get("api_url") or HEROES_API,
                        "mirrored_from": SOURCE_ID,
                    },
                }
            },
        }
        save_dataset(HEROES_SOURCE_ID, heroes_dataset)
        save_status(
            HEROES_SOURCE_ID,
            {
                "source_id": HEROES_SOURCE_ID,
                "site": "hsreplay",
                "category": "battlegrounds",
                "url": HEROES_API,
                "state": SourceState.OK,
                "fetched_at": fetched_at,
                "http_status": 200,
                "backend": "hsreplay_json_api",
                "rows_total": len(heroes),
                "detail": (
                    f"BG hero index mirrored from {SOURCE_ID}: "
                    f"{len(heroes)} solo heroes."
                ),
                "serving_cached_dataset": False,
                "last_refresh_state": SourceState.OK,
                "last_refresh_at": fetched_at,
            },
        )
    serving_cached = cached_snapshot is not None and not quality_ok
    cached_dataset, cached_structured = cached_snapshot or ({}, {})
    if serving_cached:
        status_fetched_at = str(cached_dataset["fetched_at"])
        status_rows = len(cached_structured.get("details") or {})
    elif quality_ok or not phoenix.enabled():
        status_fetched_at, status_rows = fetched_at, len(details)
    else:
        status_fetched_at, status_rows = None, 0
    status: dict[str, Any] = {
        "source_id": SOURCE_ID,
        "site": "hsreplay",
        "category": "battlegrounds",
        "url": HEROES_API,
        "state": (
            SourceState.OK
            if quality_ok or serving_cached
            else SourceState.PARTIAL
        ),
        "fetched_at": status_fetched_at,
        "http_status": 200,
        "backend": (
            str(cached_dataset.get("backend") or "hsreplay_json_api")
            if serving_cached
            else "hsreplay_json_api"
        ),
        "rows_total": status_rows,
        "detail": (
            f"BG hero details: {len(details)}/{requested_details} requested, "
            f"{solo_count} solo heroes, {duos_count} duos heroes."
            + (f" Quality gate: {'; '.join(quality_errors)}" if quality_errors else "")
        ),
        "errors": errors[:10],
        "quality_errors": quality_errors,
        "detail_coverage": round(detail_coverage, 4),
        "core_section_counts": core_section_counts,
        "serving_cached_dataset": serving_cached,
        "last_refresh_state": SourceState.OK if quality_ok else SourceState.PARTIAL,
        "last_refresh_at": fetched_at,
    }
    if not quality_ok:
        status["last_refresh_failure_class"] = "quality_rejected"
        status["last_refresh_error"] = "; ".join(quality_errors)[:700]
    save_status(
        SOURCE_ID,
        status,
    )
    return {
        "ok": quality_ok,
        "state": SourceState.OK if quality_ok else SourceState.PARTIAL,
        "published": quality_ok,
        "serving_cached_dataset": serving_cached,
        "source_id": SOURCE_ID,
        "fetched_at": status_fetched_at if phoenix.enabled() else fetched_at,
        "last_refresh_at": fetched_at,
        "heroes": len(heroes),
        "details": len(details),
        "duos_heroes": len(duos_index.get("heroes") or []),
        "errors": errors,
        "quality_errors": quality_errors,
        "detail_coverage": round(detail_coverage, 4),
        "core_section_counts": core_section_counts,
    }


async def refresh_bg_hero_details(
    *,
    limit: int | None = None,
    mmr: str = BG_MMR,
    time_range: str = BG_TIME_RANGE,
    concurrency: int = 3,
) -> dict[str, Any]:
    """Refresh hero details unless another process owns this source."""
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 500):
        raise ValueError("Hero detail limit must be an integer from 1 to 500")
    if phoenix.enabled() and limit is None and (mmr != BG_MMR or time_range != BG_TIME_RANGE):
        # The scheduled artifact has a single well-defined population.
        return {
            "ok": False, "state": SourceState.PARTIAL, "published": False,
            "source_id": SOURCE_ID, "serving_cached_dataset": False,
            "fetched_at": None, "last_refresh_at": datetime.now(UTC).isoformat(),
            "quality_errors": ["Non-default hero filters require a diagnostic limit"],
            "failure_reason_code": "contract",
        }
    locks = ResourceLockSet(
        [SOURCE_ID, HEROES_SOURCE_ID],
        metadata={"operation": "refresh_bg_hero_details"},
    )
    try:
        locks.acquire()
    except ResourceLocked as exc:
        return {
            "ok": True,
            "published": False,
            "source_id": SOURCE_ID,
            **exc.as_outcome(),
        }

    try:
        from .hsreplay_client import reset_hsreplay_refresh_state

        reset_hsreplay_refresh_state()
        return await _refresh_bg_hero_details_unlocked(
            limit=limit,
            mmr=mmr,
            time_range=time_range,
            concurrency=concurrency,
        )
    finally:
        locks.release()


def _load_valid_bg_hero_details_snapshot(
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    try:
        cached_dataset = load_dataset(SOURCE_ID) or {}
    except (OSError, UnicodeError, ValueError, RecursionError, OverflowError):
        return None
    return _validated_snapshot(cached_dataset)


def _matching_bundle(dataset: dict, data: dict, published_at: datetime) -> bool:
    """Verify one snapshot as a whole before publication, fallback, or a detail lookup."""
    from .bg_hero_slices import validate_hero_index, validate_hero_rows

    expected = {"mmr_percentile": BG_MMR, "time_range": BG_TIME_RANGE}
    if (
        dataset.get("source_id", SOURCE_ID) != SOURCE_ID
        or dataset.get("backend") != "hsreplay_json_api"
        or dataset.get("fetched_at") != data.get("fetched_at")
        or published_at > datetime.now(UTC)
        or data.get("filters") != expected
        or data.get("mode") != "solo"
        or data.get("blocked", False) is not False
    ):
        return False

    heroes = data["heroes"]
    details = data["details"]
    index = data["duos"]
    source = data.get("source")
    counts = {
        "hero_count": len(heroes), "detail_count": len(details), "duos_hero_count": len(index["heroes"]),
    }
    if (
        not isinstance(source, dict) or source.get("backend") != "hsreplay_json_api"
        or any(type(source.get(key)) is not int or source[key] != count for key, count in counts.items())
    ):
        return False

    try:
        validate_hero_rows(heroes, mode="solo")
        validate_hero_index(index, mode="duos", mmr=BG_MMR)
    except (TypeError, ValueError, RecursionError, OverflowError):
        return False
    found = 0
    for hero in heroes:
        key = str(hero["dbfId"])
        if hero.get("detail_available") is not (key in details):
            return False
        if key not in details:
            continue
        detail = details[key]
        if (
            type(detail["hero"]["dbfId"]) is not int
            or detail["hero"]["dbfId"] != hero["dbfId"]
            or detail.get("mode") != "solo"
            or detail.get("filters") != expected
            or any(not isinstance(item, dict) for name in CORE_DETAIL_SECTIONS for item in detail[name])
        ):
            return False
        found += 1
    return found == len(details)


def _validated_snapshot(
    cached_dataset: Any,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if not isinstance(cached_dataset, dict):
        return None
    if cached_dataset.get("state") != SourceState.OK:
        return None
    published_at = cached_dataset.get("fetched_at")
    if not isinstance(published_at, str) or not published_at.strip():
        return None
    try:
        parsed_published_at = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed_published_at.tzinfo is None or parsed_published_at.utcoffset() is None:
        return None
    cached_data = cached_dataset.get("data")
    if not isinstance(cached_data, dict):
        return None
    cached_structured = cached_data.get("structured") or {}
    if not isinstance(cached_structured, dict):
        return None
    cached_heroes = cached_structured.get("heroes")
    cached_details = cached_structured.get("details")
    cached_duos = cached_structured.get("duos")
    cached_duos_heroes = cached_duos.get("heroes") if isinstance(cached_duos, dict) else None
    minimum_details = (
        max(20, math.ceil(len(cached_heroes) * 0.70))
        if isinstance(cached_heroes, list)
        else 20
    )
    minimum_core_sections = (
        max(20, math.ceil(len(cached_heroes) * CORE_DETAIL_MIN_COVERAGE))
        if isinstance(cached_heroes, list)
        else 20
    )
    if not (
        cached_structured.get("type") == "bg_hero_details"
        and isinstance(cached_heroes, list)
        and len(cached_heroes) >= 30
        and all(_is_valid_cached_hero(hero) for hero in cached_heroes)
        and isinstance(cached_details, dict)
        and len(cached_details) >= minimum_details
        and all(
            _is_valid_cached_hero_detail(detail)
            for detail in cached_details.values()
        )
        and isinstance(cached_duos_heroes, list)
        and len(cached_duos_heroes) >= 20
        and all(_is_valid_cached_hero(hero) for hero in cached_duos_heroes)
    ):
        return None
    if any(
        sum(bool(detail[section]) for detail in cached_details.values())
        < minimum_core_sections
        for section in CORE_DETAIL_SECTIONS
    ):
        return None
    if phoenix.enabled() and not _matching_bundle(cached_dataset, cached_structured, parsed_published_at):
        return None
    return cached_dataset, cached_structured


def _is_valid_cached_hero(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("dbfId"), int)


def _is_valid_cached_hero_detail(value: Any) -> bool:
    if not isinstance(value, dict) or not _is_valid_cached_hero(value.get("hero")):
        return False
    return all(isinstance(value.get(section), list) for section in CORE_DETAIL_SECTIONS)


def _preserve_bg_hero_details_after_failure(
    exc: Exception,
    *,
    refreshed_at: str,
) -> dict[str, Any]:
    """Record a failed refresh without replacing a valid published snapshot."""

    cached_snapshot = _load_valid_bg_hero_details_snapshot()
    cached_dataset, cached_structured = cached_snapshot or ({}, {})
    cached_heroes = cached_structured.get("heroes")
    cached_details = cached_structured.get("details")
    serving_cached = cached_snapshot is not None
    failure_class = (
        f"proxy_{exc.status_code}"
        if isinstance(exc, ProxyPaymentRequiredError)
        else type(exc).__name__
    )
    published_at = (
        str(cached_dataset["fetched_at"])
        if serving_cached
        else None
    )
    stop = phoenix.batch_stop(exc)
    fields = phoenix.slice_stop_fields(
        stop.reason if stop else None, [phoenix.observed_stop_http(exc)]
    )
    if stop:
        failure_class = stop.reason
    rows_total = len(cached_details) if serving_cached else 0
    safe_error = failure_class if stop else f"{type(exc).__name__}: {str(exc)[:700]}"
    save_status(
        SOURCE_ID,
        {
            "source_id": SOURCE_ID,
            "site": "hsreplay",
            "category": "battlegrounds",
            "url": HEROES_API,
            "state": SourceState.OK if serving_cached else SourceState.FETCH_ERROR,
            "fetched_at": published_at,
            "backend": (
                str(cached_dataset.get("backend") or "hsreplay_json_api")
                if serving_cached
                else "hsreplay_json_api"
            ),
            "rows_total": rows_total,
            "detail": (
                f"BG hero detail refresh failed; serving {rows_total} cached details."
                if serving_cached
                else "BG hero detail refresh failed and no valid cached snapshot exists."
            ),
            "serving_cached_dataset": serving_cached,
            "last_refresh_state": SourceState.FETCH_ERROR,
            "last_refresh_at": refreshed_at,
            "last_refresh_failure_class": failure_class,
            "last_refresh_error": safe_error,
            **fields,
        },
    )
    return {
        "ok": False,
        "state": SourceState.FETCH_ERROR,
        "published": False,
        "serving_cached_dataset": serving_cached,
        "source_id": SOURCE_ID,
        "fetched_at": published_at,
        "last_refresh_at": refreshed_at,
        **fields,
        "heroes": len(cached_heroes) if serving_cached else 0,
        "details": rows_total,
        "duos_heroes": (
            len((cached_structured.get("duos") or {}).get("heroes") or [])
            if serving_cached
            else 0
        ),
        "errors": [{"error": safe_error}],
        "quality_errors": ["refresh failed before the publication quality gate"],
        "detail_coverage": None,
    }


def _checked_daily_list() -> dict[str, Any] | None:
    try:
        return validated_daily_list(load_dataset(HEROES_SOURCE_ID))
    except (OSError, ValueError, RecursionError, OverflowError):
        return None


def validated_daily_list(dataset: Any) -> dict[str, Any] | None:
    try:
        if not isinstance(dataset, dict) or not isinstance(dataset.get("data"), dict):
            return None
        structured = dataset["data"].get("structured")
        if not isinstance(structured, dict) or structured.get("type") != "bg_heroes":
            return None
        source = structured.get("source", {})
        if not isinstance(source, dict) or source.get("status", 200) != 200:
            return None
        # The daily fetcher stores the source ID on the dataset and state separately.
        # The mirror emitted by this module stores an explicit OK state instead.
        if "state" not in dataset and (
            dataset.get("source_id") != HEROES_SOURCE_ID or source.get("status") != 200
            or source.get("backend") != "hsreplay_json_api"
        ):
            return None
        stamp = dataset.get("fetched_at")
        date = _parse_timestamp(stamp)
        if (
            dataset.get("source_id", HEROES_SOURCE_ID) != HEROES_SOURCE_ID
            or dataset.get("state", SourceState.OK) != SourceState.OK
            or date is None or date > datetime.now(UTC)
            or structured.get("fetched_at", stamp) != stamp
            or structured.get("blocked", False) is not False
            or structured.get("mode", "solo") != "solo"
            or structured.get("filters") != {"mmr_percentile": BG_MMR, "time_range": BG_TIME_RANGE}
            or not valid_daily_rows(structured.get("heroes"))
        ):
            return None
        json.dumps(structured, allow_nan=False)
        return {**structured, "fetched_at": stamp}
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return None


def _fallback_heroes_dataset() -> dict[str, Any] | None:
    if phoenix.enabled():
        return _checked_daily_list()
    dataset = load_dataset(HEROES_SOURCE_ID) or {}
    structured = (dataset.get("data") or {}).get("structured") or {}
    if structured.get("type") != "bg_heroes":
        return None
    return structured


def load_bg_hero_details() -> dict[str, Any]:
    if phoenix.enabled():
        snapshot = _load_valid_bg_hero_details_snapshot()
        if snapshot is not None:
            return snapshot[1]
        dataset = {}
    else:
        dataset = load_dataset(SOURCE_ID) or {}
        structured = (dataset.get("data") or {}).get("structured") or {}
        if structured.get("type") == "bg_hero_details":
            return structured
    fallback = _fallback_heroes_dataset()
    heroes = fallback.get("heroes") if fallback else []
    return {
        "type": "bg_hero_details",
        "fetched_at": dataset.get("fetched_at"),
        "mode": "fallback",
        "list_fetched_at": fallback.get("fetched_at") if fallback else None,
        "filters": fallback.get("filters") if fallback else {},
        "heroes": heroes or [],
        "details": {},
        "duos": {"mode": "duos", "count": 0, "heroes": []},
        "source": {"backend": "fallback_hsreplay_battlegrounds_heroes", "detail_count": 0},
    }


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _percent_value(value: Any) -> float | None:
    try:
        return round(float(str(value).strip().rstrip("%").replace(",", ".")), 2)
    except (TypeError, ValueError):
        return None


def _fresher_hero_list(
    payload: dict[str, Any],
) -> tuple[dict[int, dict[str, Any]], str] | None:
    """Rows of the daily hero list when it is newer than the detail bundle.

    The detail bundle is rebuilt twice a week, the list source every day. The
    list is used only for the same MMR/time-range slice: mixing slices would
    publish numbers of another population under the bundle filters.
    """

    if phoenix.enabled():
        structured = _checked_daily_list()
        if structured is None:
            return None
        dataset = structured
    else:
        try:
            dataset = load_dataset(HEROES_SOURCE_ID) or {}
        except (OSError, UnicodeError, ValueError):
            return None
        structured = (dataset.get("data") or {}).get("structured") or {}
    if not isinstance(structured, dict) or structured.get("type") != "bg_heroes":
        return None
    if structured.get("blocked"):
        return None
    filters = payload.get("filters") or {}
    if not filters or (structured.get("filters") or {}) != filters:
        return None
    list_at = _parse_timestamp(dataset.get("fetched_at"))
    if list_at is None:
        return None
    details_at = _parse_timestamp(payload.get("fetched_at"))
    if details_at is not None and list_at <= details_at:
        return None
    rows: dict[int, dict[str, Any]] = {}
    for row in structured.get("heroes") or []:
        if not isinstance(row, dict):
            continue
        try:
            rows[int(row["dbfId"])] = row
        except (KeyError, TypeError, ValueError):
            continue
    # Same floor as the publication check of the list source itself.
    if len(rows) < 30:
        return None
    return rows, str(dataset["fetched_at"])


def _best_composition_for(
    payload: dict[str, Any], dbf_id: int, composition_id: int
) -> dict[str, Any] | None:
    detail = (payload.get("details") or {}).get(str(dbf_id)) or {}
    for comp in detail.get("compositions") or []:
        if isinstance(comp, dict) and comp.get("composition_id") == composition_id:
            return comp
    return None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _overlay_hero_list(
    payload: dict[str, Any],
    rows: list[dict[str, Any]],
    fresh: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Take the list numbers from the fresher list; keep detail-only fields."""

    merged: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row in rows:
        dbf_id = _int_or_none(row.get("dbfId"))
        source = fresh.get(dbf_id) if dbf_id is not None else None
        if dbf_id is not None:
            seen.add(dbf_id)
        if dbf_id is None or source is None:
            merged.append(row)
            continue
        item = dict(row)
        if source.get("tier"):
            item["tier"] = str(source["tier"]).upper()
        pick_rate = _percent_value(source.get("pick_rate"))
        if pick_rate is not None:
            item["pick_rate"] = _pct(pick_rate)
            item["pick_rate_value"] = pick_rate
        avg_placement = _round(source.get("avg_placement"), 3)
        if avg_placement is not None:
            item["avg_placement"] = avg_placement
        if source.get("placement_distribution"):
            item["placement_distribution"] = list(source["placement_distribution"])
        best_id = _int_or_none(source.get("best_composition_id"))
        if best_id is not None and best_id != item.get("best_composition_id"):
            item["best_composition_id"] = best_id
            item["best_composition"] = _best_composition_for(payload, dbf_id, best_id)
        merged.append(item)
    for dbf_id, source in fresh.items():
        if dbf_id in seen:
            continue
        # A hero added after the last detail build: list numbers only.
        pick_rate = _percent_value(source.get("pick_rate"))
        merged.append(
            {
                "hero": source["hero"] if phoenix.enabled() else _hero_name(dbf_id),
                "dbfId": dbf_id,
                "id": source.get("id") if phoenix.enabled() else source.get("id") or _card(dbf_id).get("id"),
                "tier": str(source.get("tier") or "").upper() or None,
                "pick_rate": _pct(pick_rate),
                "pick_rate_value": pick_rate,
                "avg_placement": _round(source.get("avg_placement"), 3),
                "adjusted_avg_placement": None,
                "placement_distribution": list(
                    source.get("placement_distribution") or []
                ),
                "best_composition_id": _int_or_none(source.get("best_composition_id")),
                "best_composition": None,
                "key_minions_top3": [],
                "anomaly_adjusted": False,
            }
        )
    return merged


_list_lock = threading.Lock()
_list_cache: dict[tuple[Any, ...], dict[str, dict[str, Any]]] = {}


def _list_revisions() -> tuple[Any, ...]:
    return _file_revision(SOURCE_ID), _file_revision(HEROES_SOURCE_ID)


def _published_lists() -> dict[str, dict[str, Any]]:
    """One compact projection of both lists. Never retain all the detail charts."""
    with _list_lock:
        for _ in range(2):
            key = _list_revisions()
            cached = _list_cache.get(key)
            if cached is not None:
                now = datetime.now(UTC)
                if all(
                    (stamp := _parse_timestamp(result.get("fetched_at"))) is not None and stamp <= now
                    for result in cached.values()
                ):
                    return cached
            _list_cache.clear()
            payload = load_bg_hero_details()
            result = {mode: _project_heroes(payload, mode) for mode in ("solo", "duos")}
            if key != _list_revisions():
                continue
            if (
                key[0] is not None and payload.get("mode") == "solo"
                and (key[1] is None or result["solo"]["list_source_id"] == HEROES_SOURCE_ID)
            ):
                _list_cache[key] = result
            break
        return result


def list_bg_heroes(*, mode: str = "solo", q: str | None = None) -> dict[str, Any]:
    if phoenix.enabled():
        result = _published_lists()[mode]
    else:
        result = _project_heroes(load_bg_hero_details(), mode)
    if q:
        needle = q.lower()
        rows = [row for row in result["heroes"] if needle in str(row.get("hero") or "").lower()]
        result = {**result, "heroes": rows, "count": len(rows)}
    return deepcopy(result)


def _project_heroes(payload: dict[str, Any], mode: str) -> dict[str, Any]:
    details_fetched_at = payload.get("fetched_at")
    list_fetched_at = details_fetched_at
    list_source_id = SOURCE_ID
    if mode == "duos":
        rows = list((payload.get("duos") or {}).get("heroes") or [])
    else:
        rows = list(payload.get("heroes") or [])
        fallback = phoenix.enabled() and payload.get("mode") == "fallback"
        if fallback:
            list_fetched_at = payload.get("list_fetched_at")
            list_source_id = HEROES_SOURCE_ID
        fresher = None if fallback else _fresher_hero_list(payload)
        if fresher is not None:
            fresh_rows, list_fetched_at = fresher
            rows = _overlay_hero_list(payload, rows, fresh_rows)
            list_source_id = HEROES_SOURCE_ID
    rows.sort(key=lambda row: (_tier_sort(row.get("tier")), _num(row.get("avg_placement") or 99), row.get("hero") or ""))
    return {
        "type": "bg_heroes",
        "mode": mode,
        "count": len(rows),
        # Date of the list numbers (tier, pick rate, placement); the detail
        # bundle keeps its own date in details_fetched_at.
        "fetched_at": list_fetched_at,
        "list_fetched_at": list_fetched_at,
        "details_fetched_at": details_fetched_at,
        "list_source_id": list_source_id,
        "filters": payload.get("filters"),
        "source": payload.get("source"),
        "heroes": rows,
    }


# Composition names HSReplay returns (English) and the Russian labels this
# service stores, mapped to HearthstoneJSON race keys. A composition that is
# not a single-tribe build ("Aberrations", menagerie) has no entry.
_COMPOSITION_TRIBES: dict[str, str] = {
    "beasts": "BEAST",
    "звери": "BEAST",
    "demons": "DEMON",
    "демоны": "DEMON",
    "dragons": "DRAGON",
    "драконы": "DRAGON",
    "elementals": "ELEMENTAL",
    "элементали": "ELEMENTAL",
    "mechs": "MECHANICAL",
    "механизмы": "MECHANICAL",
    "murlocs": "MURLOC",
    "мурлоки": "MURLOC",
    "naga": "NAGA",
    "нага": "NAGA",
    "pirates": "PIRATE",
    "пираты": "PIRATE",
    "quilboar": "QUILBOAR",
    "свинобраз": "QUILBOAR",
    "свинобразы": "QUILBOAR",
    "undead": "UNDEAD",
    "нежить": "UNDEAD",
}
COMPOSITIONS_SOURCE_ID = "hsreplay_battlegrounds_compositions"


def composition_tribes(name: Any) -> list[str]:
    tribe = _COMPOSITION_TRIBES.get(str(name or "").strip().casefold())
    return [tribe] if tribe else []


def _composition_types() -> tuple[dict[int, str], str | None]:
    """Composition id -> type label of the composition statistics set."""

    try:
        dataset = load_dataset(COMPOSITIONS_SOURCE_ID) or {}
    except (OSError, UnicodeError, ValueError):
        return {}, None
    if not isinstance(dataset, dict) or not isinstance(dataset.get("data"), dict):
        return {}, None
    structured = dataset["data"].get("structured")
    if (
        not isinstance(structured, dict) or structured.get("type") != "bg_compositions"
        or not isinstance(structured.get("compositions"), list)
    ):
        return {}, None
    types: dict[int, str] = {}
    for row in structured.get("compositions") or []:
        if not isinstance(row, dict) or not row.get("type"):
            continue
        comp_id = _int_or_none(row.get("composition_id"))
        if comp_id is not None:
            types[comp_id] = str(row["type"])
    fetched_at = dataset.get("fetched_at")
    return types, str(fetched_at) if types and fetched_at else None


_hero_compositions_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
_hero_compositions_lock = threading.Lock()


def _file_revision(source_id: str) -> tuple[str, int, int, int, int, int] | None:
    path = dataset_path(source_id)
    try:
        stat = path.stat()
    except OSError:
        return None
    return str(path), stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


def list_bg_hero_compositions() -> dict[str, Any]:
    """Compact per-hero composition statistics of the stored detail bundle.

    Only the first reader of a new publication parses the complete bundle.
    """

    with _hero_compositions_lock:
        key = (_file_revision(SOURCE_ID), _file_revision(COMPOSITIONS_SOURCE_ID))
        cached = _hero_compositions_cache.get(key)
        if cached is None:
            cached = _project_compositions()
            _hero_compositions_cache.clear()
            if key[0] and cached["count"] and key == (
                _file_revision(SOURCE_ID), _file_revision(COMPOSITIONS_SOURCE_ID),
            ):
                _hero_compositions_cache[key] = cached
    return deepcopy(cached)


def _project_compositions() -> dict[str, Any]:
    payload = load_bg_hero_details()
    types, tribes_fetched_at = _composition_types()
    rows: list[dict[str, Any]] = []
    for dbf_key, detail in (payload.get("details") or {}).items():
        if not isinstance(detail, dict):
            continue
        hero = detail.get("hero") if isinstance(detail.get("hero"), dict) else {}
        dbf_id = _int_or_none(hero.get("dbfId") or dbf_key)
        if dbf_id is None:
            continue
        compositions: list[dict[str, Any]] = []
        for comp in detail.get("compositions") or []:
            comp_id = (
                _int_or_none(comp.get("composition_id"))
                if isinstance(comp, dict)
                else None
            )
            if comp_id is None:
                continue
            compositions.append(
                {
                    "composition_id": comp_id,
                    "name": comp.get("name"),
                    "tribes": composition_tribes(types.get(comp_id))
                    or composition_tribes(comp.get("name")),
                    "num_games": int(comp.get("num_games") or 0),
                    "avg_placement": comp.get("avg_placement"),
                    "placement_distribution": list(
                        comp.get("placement_distribution") or []
                    ),
                }
            )
        rows.append(
            {
                "id": hero.get("id") or _card(dbf_id).get("id"),
                "dbfId": dbf_id,
                "hero": hero.get("hero"),
                "compositions": compositions,
            }
        )
    rows.sort(key=lambda row: row["dbfId"])
    result = {
        "type": "bg_hero_compositions",
        "count": len(rows),
        "fetched_at": payload.get("fetched_at"),
        "filters": payload.get("filters") or {},
        "tribes_source_id": COMPOSITIONS_SOURCE_ID if types else None,
        "tribes_fetched_at": tribes_fetched_at,
        "heroes": rows,
    }
    return result


def get_bg_hero(dbf_id: int) -> dict[str, Any] | None:
    payload = load_bg_hero_details()
    details = payload.get("details") or {}
    detail = details.get(str(int(dbf_id)))
    if detail:
        return detail
    for row in payload.get("heroes") or []:
        if int(row.get("dbfId") or 0) == int(dbf_id):
            return {
                "hero": row,
                "mode": "fallback",
                "filters": payload.get("filters"),
                "source_url": f"https://hsreplay.net/battlegrounds/heroes/{dbf_id}/-",
                "tavern_up": [],
                "tavern_up_by_turn": [],
                "hero_power": [],
                "hero_power_by_turn": [],
                "combat_winrate": [],
                "compositions": [],
                "best_composition": row.get("best_composition"),
            }
    return None
