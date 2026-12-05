"""Fast local coverage analysis and deck-code resolution for archetype translations.

Reads HSGuru matchup matrices, meta slices, and archetype deck catalogs directly
from ``<HS_API_DATA_DIR>/datasets`` with file-identity caching so coverage checks
run in tens of milliseconds instead of tens of seconds over HTTP.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import threading
import weakref
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

from .archetype_labels import (
    archetype_class,
    archetype_label,
    archetype_translation_key,
    auto_label_fields,
    clean_name,
    match_archetype_translation,
)
from .archetype_translations import (
    DECK_CODE_RE,
    get_cached_deck_code,
    get_dictionary_snapshot,
    load_all_cached_deck_codes,
    save_cached_deck_code,
)
from .config import data_dir
from .db import get_db_connection, get_db_path

CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
MAX_NAME_LENGTH = 180
_STREAMER_TITLE_RE = re.compile(r"###\s+([^\n#]+?)\s+AAE[A-Za-z0-9+/=]{30,}")
_STREAMER_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9+/=])(AAE[A-Za-z0-9+/=]{37,})(?![A-Za-z0-9+/=])"
)

MATCHUP_DATASETS: tuple[tuple[str, str, str], ...] = (
    ("hsguru_matchups_legend", "standard", "Матчапы · Стандарт · Легенда"),
    ("hsguru_matchups_diamond_4to1", "standard", "Матчапы · Стандарт · Алмаз 4-1"),
    ("hsguru_matchups_wild_legend", "wild", "Матчапы · Вольный · Легенда"),
)

META_DATASETS: tuple[tuple[str, str, str], ...] = (
    ("hsguru_meta_standard_legend", "standard", "Мета · Стандарт · Легенда"),
    ("hsguru_meta_standard_diamond_4to1", "standard", "Мета · Стандарт · Алмаз 4–1"),
    ("hsguru_meta_standard_top_5k", "standard", "Мета · Стандарт · Топ 5000"),
    ("hsguru_meta_standard_top_legend", "standard", "Мета · Стандарт · Топ 1000"),
    ("hsguru_meta_wild_legend", "wild", "Мета · Вольный · Легенда"),
    ("hsguru_meta_wild_diamond_4to1", "wild", "Мета · Вольный · Алмаз 4–1"),
    ("hsguru_meta_wild_top_5k", "wild", "Мета · Вольный · Топ 5000"),
    ("hsguru_meta_wild_top_legend", "wild", "Мета · Вольный · Топ 1000"),
)

CATALOG_DECK_DATASETS: tuple[tuple[str, str, str], ...] = (
    ("hsguru_deck_catalog_standard_all", "standard", "Каталог · Стандарт"),
    ("hsguru_deck_catalog_standard_legend", "standard", "Каталог · Стандарт"),
    ("hsguru_deck_catalog_standard_fallback", "standard", "Каталог · Стандарт"),
    ("hsguru_deck_catalog_wild_all", "wild", "Каталог · Вольный"),
    ("hsguru_deck_catalog_wild_legend", "wild", "Каталог · Вольный"),
    ("hsguru_deck_catalog_wild_fallback", "wild", "Каталог · Вольный"),
)

EXTRA_DATASETS: tuple[tuple[str, str], ...] = (
    ("hsguru_brawl", "Потасовка"),
    ("hsguru_fun_decks", "Фан-колоды"),
    ("hsguru_streamer_decks_legend_1000", "Стримеры"),
)

_OBSERVED_CACHE_LOCK = threading.Lock()
_FILE_PARSE_CACHE: dict[str, tuple[tuple[int, int, int], Any]] = {}

# Per-event-loop state for bounded upstream HSGuru deck-code lookups.
_MAX_CONCURRENT_UPSTREAM = 3
_MAX_INFLIGHT_JOBS = 24
_LOOP_STATE: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop,
    tuple[dict[str, asyncio.Task[str | None]], asyncio.Semaphore],
] = weakref.WeakKeyDictionary()


def _loop_deck_jobs() -> tuple[dict[str, asyncio.Task[str | None]], asyncio.Semaphore]:
    loop = asyncio.get_running_loop()
    state = _LOOP_STATE.get(loop)
    if state is None:
        state = ({}, asyncio.Semaphore(_MAX_CONCURRENT_UPSTREAM))
        _LOOP_STATE[loop] = state
    return state


def _file_identity(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _cached_parse(path: Path, parser: Any) -> Any:
    ident = _file_identity(path)
    if ident is None:
        return None
    cache_key = str(path)
    with _OBSERVED_CACHE_LOCK:
        hit = _FILE_PARSE_CACHE.get(cache_key)
        if hit is not None and hit[0] == ident:
            return hit[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    parsed = parser(payload)
    with _OBSERVED_CACHE_LOCK:
        _FILE_PARSE_CACHE[cache_key] = (ident, parsed)
    return parsed


def _first_table(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    tables = data.get("tables") if isinstance(data, dict) else payload.get("tables")
    if isinstance(tables, list) and tables and isinstance(tables[0], dict):
        return tables[0]
    return None


def _parse_matchup_names(payload: Any) -> list[str]:
    table = _first_table(payload)
    if not table:
        return []
    headers = table.get("headers") if isinstance(table.get("headers"), list) else []
    rows = table.get("rows") if isinstance(table.get("rows"), list) else []
    names: list[str] = []
    for raw in headers[2:]:
        name = clean_name(str(raw or ""))
        if name:
            names.append(name)
    for row in rows[1:]:
        if isinstance(row, list) and len(row) > 1:
            name = clean_name(str(row[1] or ""))
            if name:
                names.append(name)
    return names


def _parse_meta_names(payload: Any) -> list[str]:
    table = _first_table(payload)
    if not table:
        return []
    rows = table.get("rows") if isinstance(table.get("rows"), list) else []
    names: list[str] = []
    for row in rows:
        if isinstance(row, list) and row:
            name = clean_name(str(row[0] or ""))
            if name:
                names.append(name)
    return names


def _parse_catalog_decks(payload: Any) -> dict[str, tuple[str, str | None]]:
    """Return archetype_key -> (display_name, best_deck_code)."""
    if not isinstance(payload, dict):
        return {}
    rows = payload.get("data")
    if not isinstance(rows, list):
        return {}
    best: dict[str, tuple[str, str | None, float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = clean_name(str(row.get("archetype") or row.get("title") or ""))
        if not name:
            continue
        code = str(row.get("deck_code") or "").strip()
        valid_code = code if DECK_CODE_RE.match(code) else None
        win_rate = (
            float(row.get("win_rate") or 0.0)
            if isinstance(row.get("win_rate"), (int, float))
            else 0.0
        )
        key = archetype_translation_key(name)
        prev = best.get(key)
        if prev is None or (valid_code and (not prev[1] or win_rate > prev[2])):
            best[key] = (name, valid_code or (prev[1] if prev else None), win_rate)
    return {k: (v[0], v[1]) for k, v in best.items()}


def _parse_matrix_catalog(payload: Any) -> list[tuple[str, str, str | None]]:
    """Return list of (archetype_name, format, best_deck_code) from hsguru_meta_matrix."""
    if not isinstance(payload, dict):
        return []
    structured = (payload.get("data") or {}).get("structured")
    if not isinstance(structured, dict):
        return []
    current_catalog = structured.get("current_catalog")
    if not isinstance(current_catalog, dict):
        return []
    archetypes = current_catalog.get("archetypes")
    if not isinstance(archetypes, list):
        return []
    out: list[tuple[str, str, str | None]] = []
    for row in archetypes:
        if not isinstance(row, dict):
            continue
        name = clean_name(str(row.get("archetype") or ""))
        if not name:
            continue
        fmt = "wild" if str(row.get("format") or "").lower() == "wild" else "standard"
        decks = row.get("decks") if isinstance(row.get("decks"), list) else []
        code: str | None = None
        for deck in decks:
            if isinstance(deck, dict):
                candidate = str(
                    deck.get("deck_code") or deck.get("deckCode") or ""
                ).strip()
                if DECK_CODE_RE.match(candidate):
                    code = candidate
                    break
        out.append((name, fmt, code))
    return out


def _extract_extra_row(row: Any) -> tuple[str, str | None] | None:
    if not isinstance(row, dict):
        return None
    name = clean_name(
        str(
            row.get("archetype")
            or row.get("title")
            or row.get("source_title")
            or row.get("name")
            or ""
        )
    )
    code = str(row.get("deck_code") or row.get("deckCode") or "").strip()
    if not name and isinstance(row.get("Deck"), str):
        deck_text = row["Deck"].strip()
        m_title = _STREAMER_TITLE_RE.search(deck_text)
        if m_title:
            name = clean_name(m_title.group(1))
        else:
            first_line = deck_text.splitlines()[0] if deck_text else ""
            stripped = _STREAMER_CODE_RE.sub("", first_line).lstrip("#").strip()
            candidate = clean_name(stripped)
            if candidate and not DECK_CODE_RE.match(candidate):
                name = candidate
        if not code:
            m_code = _STREAMER_CODE_RE.search(deck_text)
            if m_code:
                code = m_code.group(1)
    if not name:
        return None
    return name, (code if DECK_CODE_RE.match(code) else None)


def _parse_extra_names(payload: Any) -> list[tuple[str, str | None]]:
    """Parse real structured shapes of hsguru_brawl, hsguru_fun_decks, and streamer decks."""
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    candidates: list[Any] = []
    if isinstance(data, list):
        candidates.extend(data)
    elif isinstance(data, dict):
        structured = data.get("structured")
        sources = [data, structured] if isinstance(structured, dict) else [data]
        for container in sources:
            for key in ("archetypes", "decks", "items", "rows", "fresh_detected"):
                val = container.get(key)
                if not isinstance(val, list):
                    continue
                for entry in val:
                    if isinstance(entry, dict) and isinstance(entry.get("rows"), list):
                        candidates.extend(entry["rows"])
                    else:
                        candidates.append(entry)
            meta_slices = container.get("meta")
            if isinstance(meta_slices, list):
                for sl in meta_slices:
                    if isinstance(sl, dict) and isinstance(sl.get("rows"), list):
                        candidates.extend(sl["rows"])
    out: list[tuple[str, str | None]] = []
    for row in candidates:
        extracted = _extract_extra_row(row)
        if extracted:
            out.append(extracted)
    return out


def collect_observed_archetypes(
    *,
    datasets_root: Path | None = None,
    include_extra: bool = False,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Collect every observed English archetype name, ranks/sources, and known deck codes."""
    root = datasets_root or (data_dir() / "datasets")
    grouped: dict[str, dict[str, Any]] = {}
    deck_index: dict[str, str] = {}

    def record(name: str, rank_label: str, deck_code: str | None = None) -> None:
        cleaned = clean_name(name)
        if (
            not cleaned
            or len(cleaned) > MAX_NAME_LENGTH
            or CONTROL_CHARS_RE.search(cleaned)
        ):
            return
        if cleaned.lower() == "other":
            return
        key = archetype_translation_key(cleaned)
        entry = grouped.get(key)
        if entry is None:
            entry = {"nameEn": cleaned, "ranks": set(), "deckCode": None}
            grouped[key] = entry
        if rank_label:
            entry["ranks"].add(rank_label)
        if deck_code and DECK_CODE_RE.match(deck_code):
            if not entry["deckCode"]:
                entry["deckCode"] = deck_code
            deck_index.setdefault(key, deck_code)

    for dataset_id, _fmt, label in CATALOG_DECK_DATASETS:
        parsed = _cached_parse(root / f"{dataset_id}.json", _parse_catalog_decks)
        if not parsed:
            continue
        for key, (name, code) in parsed.items():
            if code:
                deck_index.setdefault(key, code)
            if dataset_id.endswith("_all"):
                record(name, label, code)

    matrix_rows = _cached_parse(root / "hsguru_meta_matrix.json", _parse_matrix_catalog)
    if matrix_rows:
        for name, fmt, code in matrix_rows:
            label = "Каталог · Вольный" if fmt == "wild" else "Каталог · Стандарт"
            record(name, label, code)

    for dataset_id, _fmt, label in MATCHUP_DATASETS:
        names = _cached_parse(root / f"{dataset_id}.json", _parse_matchup_names)
        if not names:
            continue
        for name in names:
            record(name, label, deck_index.get(archetype_translation_key(name)))

    for dataset_id, _fmt, label in META_DATASETS:
        names = _cached_parse(root / f"{dataset_id}.json", _parse_meta_names)
        if not names:
            continue
        for name in names:
            record(name, label, deck_index.get(archetype_translation_key(name)))

    if include_extra:
        for dataset_id, label in EXTRA_DATASETS:
            rows = _cached_parse(root / f"{dataset_id}.json", _parse_extra_names)
            if not rows:
                continue
            for name, code in rows:
                record(
                    name, label, code or deck_index.get(archetype_translation_key(name))
                )

    return grouped, deck_index


def analyze_coverage(
    *,
    datasets_root: Path | None = None,
    db_path: Path | None = None,
    include_extra: bool = False,
) -> dict[str, Any]:
    snapshot = get_dictionary_snapshot(db_path)
    grouped, deck_index = collect_observed_archetypes(
        datasets_root=datasets_root, include_extra=include_extra
    )
    cached_codes = load_all_cached_deck_codes(db_path)

    items: list[dict[str, Any]] = []
    partial: list[dict[str, Any]] = []

    for key, group in grouped.items():
        name_en = group["nameEn"]
        match = match_archetype_translation(name_en, snapshot.table_map)
        if match and not match.qualifier:
            continue
        ranks = sorted(group["ranks"])
        deck_code = group["deckCode"] or deck_index.get(key) or cached_codes.get(key)
        base: dict[str, Any] = {
            "nameEn": name_en,
            "classKey": archetype_class(name_en),
            "ranks": ranks,
        }
        if deck_code:
            base["deckCode"] = deck_code
        site_label = archetype_label(name_en, snapshot.layered_map)
        if match:
            partial.append(
                {
                    **base,
                    "siteLabel": site_label,
                    "borrowedFrom": snapshot.table_english.get(match.key, match.key),
                }
            )
        else:
            items.append(
                {
                    **base,
                    **auto_label_fields(name_en),
                    "siteLabel": site_label,
                }
            )

    items.sort(key=lambda row: row["nameEn"].lower())
    partial.sort(key=lambda row: row["nameEn"].lower())
    total_observed = len(grouped)
    translated = total_observed - len(items)
    exact = max(0, translated - len(partial))
    coverage_percent = (
        round((translated / total_observed) * 1000) / 10 if total_observed else 100.0
    )

    return {
        "items": items,
        "partial": partial,
        "totalObserved": total_observed,
        "translated": translated,
        "exact": exact,
        "missing": len(items),
        "coveragePercent": coverage_percent,
        "revision": snapshot.revision,
        "computedAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }


def _lookup_deck_in_parses_db(name_en: str) -> str | None:
    db_file = get_db_path()
    if not db_file.is_file():
        return None
    try:
        conn = get_db_connection()
        try:
            row = conn.execute(
                """
                SELECT deck_code FROM decks
                WHERE LOWER(archetype) = LOWER(?)
                  AND deck_code IS NOT NULL
                  AND LENGTH(deck_code) >= 40
                ORDER BY COALESCE(win_rate, 0) DESC, updated_at DESC
                LIMIT 1
                """,
                (name_en,),
            ).fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None
    if not row:
        return None
    code = str(row["deck_code"] or "").strip()
    return code if DECK_CODE_RE.match(code) else None


def _local_deck_code_lookup(
    cleaned: str,
    *,
    datasets_root: Path | None,
    db_path: Path | None,
) -> tuple[str | None, str | None]:
    cached = get_cached_deck_code(cleaned, db_path)
    if cached:
        return cached, "cache"

    key = archetype_translation_key(cleaned)
    _grouped, deck_index = collect_observed_archetypes(datasets_root=datasets_root)
    if key in deck_index:
        code = deck_index[key]
        save_cached_deck_code(cleaned, code, source="catalog", db_path=db_path)
        return code, "catalog"

    from_db = _lookup_deck_in_parses_db(cleaned)
    if from_db:
        save_cached_deck_code(cleaned, from_db, source="decks_db", db_path=db_path)
        return from_db, "decks_db"

    return None, None


async def _fetch_hsguru_deck_code(
    name_en: str,
    *,
    semaphore: asyncio.Semaphore,
    db_path: Path | None = None,
) -> str | None:
    from .hsguru_decks import exact_hsguru_decks

    async with semaphore:
        for fmt in ("standard", "wild"):
            try:
                rows = await exact_hsguru_decks(name_en, fmt, "legend")
            except Exception as exc:  # noqa: BLE001 - upstream HTTP/HTML errors must degrade cleanly
                logger.warning("hsguru deck-code lookup failed for %s (%s): %s", name_en, fmt, exc)
                rows = []
            for row in rows or []:
                code = str(row.get("deck_code") or "").strip()
                if DECK_CODE_RE.match(code):
                    await asyncio.to_thread(
                        save_cached_deck_code,
                        name_en,
                        code,
                        format_name=fmt,
                        rank_key="legend",
                        source="hsguru",
                        db_path=db_path,
                    )
                    return code
    return None


async def resolve_deck_code_for_archetype(
    name_en: str,
    *,
    wait_seconds: float = 20.0,
    allow_upstream: bool = True,
    datasets_root: Path | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    cleaned = clean_name(name_en)
    key = archetype_translation_key(cleaned)

    # 1-3: All synchronous disk/SQLite lookups run off the event loop.
    local_code, local_source = await asyncio.to_thread(
        _local_deck_code_lookup,
        cleaned,
        datasets_root=datasets_root,
        db_path=db_path,
    )
    if local_code:
        return {"nameEn": cleaned, "deckCode": local_code, "source": local_source}

    if not allow_upstream:
        return {"nameEn": cleaned, "deckCode": None}

    # 4. Bounded, per-loop deduplicated on-demand HSGuru lookup.
    jobs, semaphore = _loop_deck_jobs()
    task = jobs.get(key)
    if task is None or task.done():
        if len(jobs) >= _MAX_INFLIGHT_JOBS:
            return {"nameEn": cleaned, "deckCode": None, "pending": True}
        task = asyncio.create_task(
            _fetch_hsguru_deck_code(cleaned, semaphore=semaphore, db_path=db_path)
        )
        jobs[key] = task

        def _cleanup(done_task: asyncio.Task[str | None], _k: str = key) -> None:
            if jobs.get(_k) is done_task:
                jobs.pop(_k, None)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc is not None:
                    logger.warning("background hsguru deck-code task failed for %s: %s", _k, exc)

        task.add_done_callback(_cleanup)

    try:
        code = await asyncio.wait_for(asyncio.shield(task), timeout=wait_seconds)
    except TimeoutError:
        return {"nameEn": cleaned, "deckCode": None, "pending": True}
    return {"nameEn": cleaned, "deckCode": code, "source": "hsguru" if code else None}
