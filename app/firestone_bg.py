from __future__ import annotations

import gzip
import io
import json
from typing import Any

from .config import source_operationally_enabled
from .firestone_bg_sources import (
    FIRESTONE_BG_SLICES,
    TIMEWARPED_CATALOG_ID,
    snapshot_from_payload,
)
from .firestone_comps import _get_static_json
from .sources import Source

_MAX_JSON_BYTES = 16 * 1024 * 1024
_MAX_LARGE_JSON_BYTES = 128 * 1024 * 1024
_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "KolodaHS BattlegroundsCrawler/1.0 (+https://kolodahs.ru)",
}


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON numeric constant: {value}")


def _timewarped_catalog(payload: object) -> list[dict[str, Any]]:
    """Keep only Timewarped Tavern cards from the client's reference data."""
    if not isinstance(payload, list):
        raise TypeError("Invalid Firestone card reference")
    cards = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        mechanics = row.get("mechanics")
        if not isinstance(mechanics, list) or "BACON_TIMEWARPED" not in mechanics:
            continue
        cards.append({
            "cardId": row.get("id"),
            **{
                key: row[key]
                for key in ("name", "dbfId", "type", "techLevel", "isBaconPool", "battlegroundsPremiumDbfId")
                if key in row
            },
        })
    if not cards:
        raise ValueError("No Timewarped Tavern cards in Firestone card reference")
    return cards


async def fetch_firestone_bg_snapshot(source: Source) -> dict[str, Any]:
    if not source_operationally_enabled(source.id):
        raise PermissionError("Firestone Battlegrounds refresh is disabled")
    spec = FIRESTONE_BG_SLICES[source.id]
    max_bytes = (
        _MAX_LARGE_JSON_BYTES
        if spec.feed in {"compositions", "timewarped_catalog"}
        else _MAX_JSON_BYTES
    )
    response = await _get_static_json(spec.url, headers=_HEADERS, source_id=source.id)
    content = response.content
    if content.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(content)) as stream:
            content = stream.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValueError("Firestone Battlegrounds response exceeds the JSON size limit")
    payload = json.loads(content, parse_constant=_invalid_constant)
    if source.id == TIMEWARPED_CATALOG_ID:
        payload = _timewarped_catalog(payload)
    return {**snapshot_from_payload(source.id, payload), "_fetch_backend": "proxyless_direct"}
