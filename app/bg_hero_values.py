"""Validate a raw HSReplay solo or duos list before enriching or indexing by hero."""
from __future__ import annotations

from typing import Any


def placement_percentages(values: list[Any]) -> list[float]:
    """The unit applies to the whole distribution, including buckets of 1% or less."""
    numbers = [float(value) for value in values if value is not None]
    if numbers and max(numbers) <= 1:
        return [v * 100 for v in numbers]
    return numbers


def validated_rows(
    payload: dict[str, Any], *, duos: bool, mmr: str, period: str,
) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("Invalid Battlegrounds hero payload")
    expected = {
        "mmr_percentile": mmr, "BattlegroundsMMRPercentile": mmr,
        "time_range": period, "BattlegroundsTimeRange": period,
        "mode": "duos" if duos else "solo",
    }
    series = payload.get("series")
    for container in (payload, payload.get("metadata"), payload.get("meta"), series):
        if not isinstance(container, dict):
            continue
        for scope in (container, container.get("filters"), container.get("params")):
            if isinstance(scope, dict) and any(
                scope[key] != value for key, value in expected.items() if key in scope
            ):
                raise ValueError("Unexpected Battlegrounds hero filters")

    rows = payload.get("data", payload.get("results"))
    if rows is None and isinstance(series, dict):
        rows = series.get("data")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Empty Battlegrounds hero list")

    seen: set[int] = set()
    places = 4 if duos else 8
    has_placement = False
    checked = []
    for row in rows:
        hero = row.get("hero_dbf_id") if isinstance(row, dict) else None
        if type(hero) is not int or hero <= 0 or hero in seen:
            raise ValueError("Invalid or duplicate Battlegrounds hero identity")
        seen.add(hero)
        for field in ("avg_final_placement", "adjusted_avg_final_placement", "pick_rate"):
            value = row.get(field)
            low, high = (0, 100) if field == "pick_rate" else (1, places)
            if value is not None and (type(value) not in (int, float) or not low <= value <= high):
                raise ValueError("Invalid Battlegrounds hero statistic")
        has_placement |= row.get("avg_final_placement") is not None
        values = row.get("final_placement_distribution")
        if values is not None and values != []:
            if (
                not isinstance(values, list) or len(values) != places
                or any(type(v) not in (float, int) or not 0 <= v <= 100 for v in values)
            ):
                raise ValueError("Invalid placement distribution")
            shares = placement_percentages(values)
            if not 95 <= sum(shares) <= 105:
                raise ValueError("Invalid placement distribution total")
            row = {**row, "final_placement_distribution": shares}
        checked.append(row)
    if not has_placement:
        raise ValueError("Missing Battlegrounds placement statistics")
    return checked


def valid_daily_rows(rows: Any) -> bool:
    """Check normalized public or mirrored Solo rows, including numeric display strings."""
    if not isinstance(rows, list) or len(rows) < 30:
        return False
    seen = set()
    placed = 0
    for row in rows:
        hero = row.get("dbfId") if isinstance(row, dict) else None
        if (
            type(hero) is not int or hero <= 0 or hero in seen
            or not isinstance(row.get("hero"), str) or not row["hero"].strip()
            or row.get("tier") not in (None, "S", "A", "B", "C", "D", "E", "F")
        ):
            return False
        seen.add(hero)
        for key in ("avg_placement", "pick_rate"):
            value = row.get(key)
            if value is None:
                continue
            if type(value) not in (float, int, str):
                return False
            if key == "pick_rate" and isinstance(value, str):
                value = value.removesuffix("%")
            try:
                number = float(value)
            except (TypeError, ValueError, OverflowError):
                return False
            if key == "avg_placement":
                if not 1 <= number <= 8:
                    return False
                placed += 1
            elif not 0 <= number <= 100:
                return False
        distribution = row.get("placement_distribution")
        if distribution is None or distribution == []:
            continue
        if not isinstance(distribution, list) or len(distribution) != 8:
            return False
        try:
            values = [float(v[:-1]) for v in distribution if isinstance(v, str) and v.endswith("%")]
        except (ValueError, OverflowError):
            return False
        if len(values) != 8 or not all(0 <= v <= 100 for v in values) or not 95 <= sum(values) <= 105:
            return False
    return placed > 0
