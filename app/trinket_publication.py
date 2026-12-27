"""Validate the one selected BG trinket snapshot before composing a public response."""

from __future__ import annotations

import json
import math
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any

from .trinket_slices import (
    DEFAULT_TRINKET_MMR,
    DEFAULT_TRINKET_TIME_RANGE,
    LEGACY_DEFAULT_TRINKET_SOURCE_IDS,
    TRINKET_SLICE_BY_SOURCE_ID,
)

SOURCE_IDS = (
    frozenset(LEGACY_DEFAULT_TRINKET_SOURCE_IDS) | TRINKET_SLICE_BY_SOURCE_ID.keys()
)


# Only a small fraction of the full card list is needed for this route. Keep
# per-file projections, never the two full catalogs or any network dependency.
@lru_cache(maxsize=4)
def _trinket_cards(path: Path, identity: tuple[int, ...]) -> dict[str, dict[str, Any]]:
    from .cards_index import _read_cache_file

    payload = _read_cache_file(path) or {}
    if _identity(path) != identity:
        raise OSError("Catalog changed during read")
    return {
        str(c["id"]): {"name": c.get("name"), "text": c.get("text")}
        for c in payload.get("cards", [])
        if isinstance(c, dict)
        and c.get("type") == "BATTLEGROUND_TRINKET"
        and c.get("id")
    }


def _identity(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


_catalog_lock = Lock()


def local_card_labels() -> dict[str, dict[str, dict[str, Any]]]:
    from .cards_index import CACHE_PATH_EN, CACHE_PATH_RU

    result = {}
    with _catalog_lock:
        for locale, path in (("enUS", CACHE_PATH_EN), ("ruRU", CACHE_PATH_RU)):
            try:
                result[locale] = _trinket_cards(path, _identity(path))
            except (OSError, ValueError, TypeError, RecursionError, OverflowError):
                # The published fields remain usable even on a cold API host.
                result[locale] = {}
    return result


def _validate_rows(source_id: str, rows: list[Any]) -> None:
    from .structured import trinket_variant_key

    expected = {"lesser", "greater"}
    if source_id in LEGACY_DEFAULT_TRINKET_SOURCE_IDS:
        expected = {source_id.rsplit("_", 1)[-1]}
    seen = set()
    for row in rows:
        kind = str(row.get("trinket_tier") or row.get("type") or "").strip().lower()
        if kind not in expected or str(row.get("type") or kind).strip().lower() != kind:
            raise ValueError("Wrong tier")
        if not isinstance(row.get("name"), str) or not row["name"].strip():
            raise ValueError("Missing name")
        key = trinket_variant_key(row)
        if key in seen:
            raise ValueError("Duplicate variant")
        seen.add(key)
        avg = row.get("avg_placement")
        if avg not in (None, "") and (
            isinstance(avg, bool) or not math.isfinite(float(avg))
        ):
            raise ValueError("Invalid average placement")


def _validate_selected(source_id: str, d: dict[str, Any], now: datetime) -> None:
    from .parser_control import dataset_publication_mode
    from .scrapers.quality import validate_parsed_data
    from .sources import SOURCE_BY_ID

    if d.get("source_id", source_id) != source_id:
        raise ValueError("Wrong publication")
    timestamp = datetime.fromisoformat(d["fetched_at"].replace("Z", "+00:00"))
    if timestamp.tzinfo is None or timestamp > now:
        raise ValueError("Invalid capture date")
    data = d["data"]
    s = data["structured"]
    rows = s["trinkets"]
    if s["type"] != "bg_trinkets" or not isinstance(rows, list) or not rows:
        raise ValueError("Missing trinkets")
    if data.get("hsreplay_extracted", s) != s:
        raise ValueError("Inconsistent structured data")
    mmr, period = TRINKET_SLICE_BY_SOURCE_ID.get(
        source_id, (DEFAULT_TRINKET_MMR, DEFAULT_TRINKET_TIME_RANGE)
    )
    source = s.get("source", {})
    evidence = s.get("row_retrieval", {})
    scope = f"hsreplay_trinkets:{mmr}:{period}"
    if (
        source.get("mmr_percentile", mmr) != mmr
        or source.get("time_range", period) != period
        or evidence.get("scope", scope) != scope
    ):
        raise ValueError("Wrong MMR or period")
    for counts, field in [
        (source, "rows"),
        (evidence, "normalized_rows"),
        (evidence, "eligible_rows"),
    ]:
        n = counts.get(field, len(rows))
        if type(n) is not int or n != len(rows):
            raise ValueError("Incorrect trinket count")
    if s.get("dropped_rows", 0) != 0 or evidence.get("unexplained_drops", 0) != 0:
        raise ValueError("Unexplained missing rows")
    _validate_rows(source_id, rows)
    # Early publications are deliberately smaller. Reapply the stable row
    # floor only to a document selected as stable by the publication policy.
    if dataset_publication_mode(d) == "stable":
        ok, _ = validate_parsed_data(
            SOURCE_BY_ID[source_id], data, emit_telemetry=False
        )
        if not ok:
            raise ValueError("Invalid stable publication")
    json.dumps(d, allow_nan=False, ensure_ascii=False).encode("utf-8")


def selected(source_id: str, *, now: datetime) -> dict[str, Any] | None:
    """Select exactly once so filters, capture dates and validators cannot diverge."""
    from .parser_control import load_resolved_public_dataset

    if source_id not in SOURCE_IDS:
        return None
    try:
        dataset = load_resolved_public_dataset(source_id, at=now)
        if dataset is not None:
            _validate_selected(source_id, dataset, now)
        return dataset
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        OverflowError,
        KeyError,
        RecursionError,
    ):
        return None
