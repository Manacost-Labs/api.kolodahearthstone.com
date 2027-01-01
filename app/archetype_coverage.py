"""Fast local coverage analysis, expanded deck-code resolution, and smart suggestions.

Reads HSGuru matchup matrices, meta slices, all deck catalogs (including period/patch
snapshots), esports/fun/brawl/streamer datasets, and ``hs_parses.db`` with
file-identity/TTL caching so coverage and deck lookups stay fast and achieve high hit
rates without blocking the event loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import threading
import time
import weakref
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .archetype_auto import (
    auto_translate_smart,
    decode_deck_dbf_ids,
    make_term_resolver,
)
from .archetype_labels import (
    archetype_class,
    archetype_identity,
    archetype_label,
    archetype_translation_key,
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
from .db import get_db_connection, get_db_path, uses_postgres
from .manacost_corpus import (
    get_corpus_stats,
    suggest_manacost_translations,
    top_manacost_hint,
)

logger = logging.getLogger(__name__)

CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
MAX_NAME_LENGTH = 180
_STREAMER_TITLE_RE = re.compile(r"###\s+([^\n#]+?)\s+AAE[A-Za-z0-9+/=]{30,}")
_STREAMER_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9+/=])(AAE[A-Za-z0-9+/=]{37,})(?![A-Za-z0-9+/=])"
)
_RELAX_QUALIFIER_RE = re.compile(
    r"\b(?:std|xl|renathal|hl|highlander|higlander|lc|jtu|sou|att|old|"
    r"uu|bb|ff|bf|bu|fu|bbu|bbf|ffu|ffb|fff|uuu|uuf|uub|bbb)\b",
    re.IGNORECASE,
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

EXTRA_DECK_LOOKUP_DATASETS: tuple[tuple[str, str], ...] = (
    ("hsguru_archetype_analysis", "hsguru_analysis"),
    ("hsguru_streamer_decks_legend_1000", "hsguru_streamers"),
    ("hsguru_fun_decks", "hsguru_fun"),
    ("hsguru_brawl", "hsguru_brawl"),
    ("hsguru_esports_legacy", "hsguru_esports"),
    ("hsguru_esports_points", "hsguru_esports"),
    ("hsguru_esports_tournaments", "hsguru_esports"),
)

_OBSERVED_CACHE_LOCK = threading.Lock()
_FILE_PARSE_CACHE: dict[str, tuple[tuple[int, int, int], Any]] = {}

# TTL-cached read-only index of deck tables in hs_parses.db so repeated coverage /
# deck-code lookups never rescan tens of thousands of rows.
_PARSES_DB_TTL_SECONDS = 120.0
_PARSES_DB_LOCK = threading.Lock()
_PARSES_DB_CACHE: tuple[
    str, float, dict[str, tuple[str, str, str]], dict[str, tuple[str, str, str]]
] | None = None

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
    """Parse structured shapes of hsguru_brawl, fun_decks, analysis, esports, streamer decks."""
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
            for key in ("archetypes", "decks", "items", "rows", "fresh_detected", "tournaments"):
                val = container.get(key)
                if not isinstance(val, list):
                    continue
                for entry in val:
                    if isinstance(entry, dict) and isinstance(entry.get("rows"), list):
                        candidates.extend(entry["rows"])
                    elif isinstance(entry, dict) and isinstance(entry.get("decks"), list):
                        parent_name = clean_name(
                            str(entry.get("archetype") or entry.get("name") or "")
                        )
                        for deck in entry["decks"]:
                            if isinstance(deck, dict):
                                if parent_name and not (
                                    deck.get("archetype") or deck.get("name")
                                ):
                                    candidates.append({**deck, "archetype": parent_name})
                                else:
                                    candidates.append(deck)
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


def _catalog_file_priority(path: Path) -> tuple[int, str]:
    stem = path.stem
    if stem in (
        "hsguru_deck_catalog_standard_all",
        "hsguru_deck_catalog_wild_all",
    ):
        return (0, stem)
    if stem in (
        "hsguru_deck_catalog_standard_legend",
        "hsguru_deck_catalog_wild_legend",
    ):
        return (1, stem)
    if "fallback" not in stem:
        return (2, stem)
    return (3, stem)


def _load_parses_db_deck_index() -> (
    tuple[dict[str, tuple[str, str, str]], dict[str, tuple[str, str, str]]]
):
    """Load read-only deck indexes from hs_parses.db with a 120s in-memory TTL."""
    global _PARSES_DB_CACHE
    try:
        db_file = get_db_path()
    except OSError:
        return {}, {}
    pg = uses_postgres()
    if not pg and not db_file.is_file():
        return {}, {}
    target_key = "postgres" if pg else str(db_file.resolve())
    now = time.monotonic()
    with _PARSES_DB_LOCK:
        if (
            _PARSES_DB_CACHE is not None
            and _PARSES_DB_CACHE[0] == target_key
            and now - _PARSES_DB_CACHE[1] < _PARSES_DB_TTL_SECONDS
        ):
            return _PARSES_DB_CACHE[2], _PARSES_DB_CACHE[3]

    by_key: dict[str, tuple[str, str, str]] = {}
    by_ident: dict[str, tuple[str, str, str]] = {}

    def _add(raw_name: Any, raw_code: Any, source: str) -> None:
        name = clean_name(str(raw_name or ""))
        code = str(raw_code or "").strip()
        if not name or not code or not DECK_CODE_RE.match(code):
            return
        k = archetype_translation_key(name)
        ident = archetype_identity(name)
        by_key.setdefault(k, (code, source, name))
        by_ident.setdefault(ident, (code, source, name))

    queries = (
        (
            """
            SELECT archetype, deck_code FROM decks
            WHERE source_id NOT IN ('hearthstone_decks', 'metastats_decks')
              AND archetype IS NOT NULL
              AND deck_code IS NOT NULL
              AND LENGTH(deck_code) >= 40
              AND COALESCE(format, '') != 'Arena'
            ORDER BY COALESCE(win_rate, 0) DESC, updated_at DESC
            LIMIT 5000
            """,
            "decks_db",
        ),
        (
            """
            SELECT archetype, deck_code FROM hsguru_streamer_decks
            WHERE archetype IS NOT NULL AND deck_code IS NOT NULL AND LENGTH(deck_code) >= 40
            ORDER BY last_played_at DESC, updated_at DESC
            LIMIT 5000
            """,
            "streamer_db",
        ),
        (
            """
            SELECT deck_name, deck_code FROM hsguru_deck_radar_observations
            WHERE deck_name IS NOT NULL AND deck_code IS NOT NULL AND LENGTH(deck_code) >= 40
            ORDER BY rowid DESC
            LIMIT 5000
            """,
            "radar_db",
        ),
    )

    try:
        conn = get_db_connection() if pg else sqlite3.connect(
            f"{db_file.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0
        )
        try:
            conn.execute("BEGIN" if pg else "PRAGMA query_only = ON")
            for sql, src in queries:
                try:
                    if pg:
                        sql = sql.replace("rowid DESC", "source_fetched_at DESC, deck_fingerprint")
                    for row in conn.execute(sql):
                        _add(row[0], row[1], src)
                except sqlite3.Error:
                    continue
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return {}, {}

    with _PARSES_DB_LOCK:
        _PARSES_DB_CACHE = (target_key, now, by_key, by_ident)
    return by_key, by_ident


def _collect_extended_deck_indexes(
    datasets_root: Path,
    *,
    base_deck_index: dict[str, str] | None = None,
    base_name_map: dict[str, str] | None = None,
    cached_codes: dict[str, str] | None = None,
    include_parses_db: bool = True,
) -> tuple[dict[str, tuple[str, str, str]], dict[str, tuple[str, str, str]]]:
    """Build priority-ordered ``(by_key, by_ident)`` maps: ``-> (code, source, matched_name)``."""
    by_key: dict[str, tuple[str, str, str]] = {}
    by_ident: dict[str, tuple[str, str, str]] = {}

    def _add(name: str, code: str | None, source: str) -> None:
        if not name or not code or not DECK_CODE_RE.match(code):
            return
        cleaned = clean_name(name)
        k = archetype_translation_key(cleaned)
        ident = archetype_identity(cleaned)
        by_key.setdefault(k, (code, source, cleaned))
        by_ident.setdefault(ident, (code, source, cleaned))

    if base_deck_index:
        names = base_name_map or {}
        for k, code in base_deck_index.items():
            _add(names.get(k, k), code, "catalog")
    if cached_codes:
        names = base_name_map or {}
        for k, code in cached_codes.items():
            _add(names.get(k, k), code, "cache")

    # 1. All HSGuru deck catalogs including period/patch snapshots (black_empire_ban, patch_*, etc.).
    if datasets_root.is_dir():
        catalog_files = sorted(
            datasets_root.glob("hsguru_deck_catalog_*.json"),
            key=_catalog_file_priority,
        )
        for path in catalog_files:
            parsed = _cached_parse(path, _parse_catalog_decks)
            if not parsed:
                continue
            src = "catalog" if _catalog_file_priority(path)[0] <= 1 else "catalog_archive"
            for name, code in parsed.values():
                if code:
                    _add(name, code, src)

        # 2. Extra structured HSGuru datasets (analysis, streamers, fun, brawl, esports).
        for dataset_id, src in EXTRA_DECK_LOOKUP_DATASETS:
            rows = _cached_parse(datasets_root / f"{dataset_id}.json", _parse_extra_names)
            if not rows:
                continue
            for name, code in rows:
                if code:
                    _add(name, code, src)

    # 3. Read-only hs_parses.db deck tables (decks, streamer decks, radar).
    if include_parses_db:
        db_by_key, db_by_ident = _load_parses_db_deck_index()
        for k, val in db_by_key.items():
            by_key.setdefault(k, val)
        for ident, val in db_by_ident.items():
            by_ident.setdefault(ident, val)

    return by_key, by_ident


def _match_local_deck(
    name_en: str,
    by_key: dict[str, tuple[str, str, str]],
    by_ident: dict[str, tuple[str, str, str]],
    *,
    allow_approximate: bool = True,
) -> tuple[str | None, str | None, str | None, bool]:
    """Return ``(deck_code, source, matched_archetype, approximate)``."""
    cleaned = clean_name(name_en)
    key = archetype_translation_key(cleaned)
    hit = by_key.get(key)
    if hit:
        return hit[0], hit[1], hit[2], False
    ident = archetype_identity(cleaned)
    hit = by_ident.get(ident)
    if hit:
        return hit[0], hit[1], hit[2], False

    if not allow_approximate:
        return None, None, None, False

    # Tier 3: Strip format/size/set/rune qualifiers (STD, XL, HL, LC, SoU, JtU, UU...)
    # and match within the exact same class, requiring at least one non-class modifier token.
    from .archetype_labels import _split_class, _words

    target_class = archetype_class(cleaned)
    relaxed = clean_name(_RELAX_QUALIFIER_RE.sub(" ", cleaned))
    if relaxed and relaxed.lower() != cleaned.lower():
        relaxed_modifiers, _cls_ru, _had_cls = _split_class(_words(relaxed))
        if relaxed_modifiers:
            r_key = archetype_translation_key(relaxed)
            r_ident = archetype_identity(relaxed)
            candidate = by_key.get(r_key) or by_ident.get(r_ident)
            if candidate and (
                not target_class or archetype_class(candidate[2]) == target_class
            ):
                return candidate[0], candidate[1], candidate[2], True

    return None, None, None, False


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
    corpus_path: Path | None = None,
) -> dict[str, Any]:
    root = datasets_root or (data_dir() / "datasets")
    snapshot = get_dictionary_snapshot(db_path)
    grouped, deck_index = collect_observed_archetypes(
        datasets_root=root, include_extra=include_extra
    )
    cached_codes = load_all_cached_deck_codes(db_path)
    base_name_map = {k: str(g["nameEn"]) for k, g in grouped.items()}
    ext_by_key, ext_by_ident = _collect_extended_deck_indexes(
        root,
        base_deck_index=deck_index,
        base_name_map=base_name_map,
        cached_codes=cached_codes,
        include_parses_db=datasets_root is None,
    )
    term_resolver = make_term_resolver(snapshot.learned_terms)

    items: list[dict[str, Any]] = []
    partial: list[dict[str, Any]] = []

    for key, group in grouped.items():
        name_en = group["nameEn"]
        match = match_archetype_translation(name_en, snapshot.table_map)
        if match and not match.qualifier:
            continue
        ranks = sorted(group["ranks"])
        deck_code = group["deckCode"] or deck_index.get(key)
        deck_source: str | None = "catalog" if deck_code else None
        if not deck_code and key in cached_codes:
            deck_code = cached_codes[key]
            deck_source = "cache"
        if not deck_code:
            found_code, found_src, _matched, _approx = _match_local_deck(
                name_en, ext_by_key, ext_by_ident, allow_approximate=False
            )
            if found_code:
                deck_code = found_code
                deck_source = found_src

        base: dict[str, Any] = {
            "nameEn": name_en,
            "classKey": archetype_class(name_en),
            "ranks": ranks,
        }
        if deck_code:
            base["deckCode"] = deck_code
            if deck_source:
                base["deckSource"] = deck_source

        dbfs = decode_deck_dbf_ids(deck_code) if deck_code else ()
        site_label = archetype_label(
            name_en, snapshot.layered_map, term_resolver=term_resolver
        )
        if match:
            hint = top_manacost_hint(
                name_en,
                deck_dbf_ids=dbfs,
                auto_label=site_label,
                corpus_path=corpus_path,
            )
            if hint:
                base["manacostHint"] = hint
            partial.append(
                {
                    **base,
                    "siteLabel": site_label,
                    "borrowedFrom": snapshot.table_english.get(match.key, match.key),
                }
            )
        else:
            smart = auto_translate_smart(
                name_en,
                learned_terms=snapshot.learned_terms,
                deck_dbf_ids=dbfs,
            )
            auto_fields: dict[str, Any] = {}
            if smart:
                auto_fields = {
                    "autoLabel": smart.label,
                    "autoComplete": smart.complete,
                    "autoSources": list(smart.sources),
                }
            hint = top_manacost_hint(
                name_en,
                deck_dbf_ids=dbfs,
                auto_label=smart.label if smart else site_label,
                corpus_path=corpus_path,
            )
            if hint:
                base["manacostHint"] = hint
            items.append(
                {
                    **base,
                    **auto_fields,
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


def _local_deck_code_lookup(
    cleaned: str,
    *,
    datasets_root: Path | None,
    db_path: Path | None,
    allow_approximate: bool = True,
) -> tuple[str | None, str | None, str | None, bool]:
    cached = get_cached_deck_code(cleaned, db_path)
    if cached:
        return cached, "cache", cleaned, False

    root = datasets_root or (data_dir() / "datasets")
    grouped, deck_index = collect_observed_archetypes(datasets_root=root)
    base_name_map = {k: str(g["nameEn"]) for k, g in grouped.items()}
    by_key, by_ident = _collect_extended_deck_indexes(
        root,
        base_deck_index=deck_index,
        base_name_map=base_name_map,
        include_parses_db=datasets_root is None,
    )
    code, source, matched, approximate = _match_local_deck(
        cleaned, by_key, by_ident, allow_approximate=allow_approximate
    )
    if code and not approximate:
        save_cached_deck_code(
            cleaned, code, source=source or "catalog", db_path=db_path
        )
    return code, source, matched, approximate


def _hsguru_name_variants(name_en: str) -> list[str]:
    cleaned = clean_name(name_en)
    variants = [cleaned]
    swaps = (
        (r"\bDH\b", "Demon Hunter"),
        (r"\bDemon Hunter\b", "DH"),
        (r"\bDK\b", "Death Knight"),
        (r"\bDeath Knight\b", "DK"),
    )
    for pat, repl in swaps:
        alt = clean_name(re.sub(pat, repl, cleaned, flags=re.IGNORECASE))
        if alt and alt.lower() != cleaned.lower() and alt not in variants:
            variants.append(alt)
    return variants[:2]


async def _fetch_hsguru_deck_code(
    name_en: str,
    *,
    semaphore: asyncio.Semaphore,
    db_path: Path | None = None,
) -> str | None:
    from . import phoenix_transport as phoenix
    from .hsguru_decks import exact_hsguru_decks

    variants = _hsguru_name_variants(name_en)
    async with semaphore:
        for variant in variants:
            for fmt in ("standard", "wild"):
                # exact_hsguru_decks(..., "legend") already falls back to rank="all"
                # internally when legend is empty, so one call per (variant, fmt) covers both.
                try:
                    rows = await exact_hsguru_decks(variant, fmt, "legend")
                except Exception as exc:  # noqa: BLE001 - upstream errors degrade cleanly
                    if phoenix.batch_stop(exc):
                        return None
                    logger.warning(
                        "hsguru deck-code lookup failed for %s (%s): %s",
                        variant,
                        fmt,
                        exc,
                    )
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

    # 1. Local exact & identity lookup (off the event loop).
    local_code, local_source, matched_name, approximate = await asyncio.to_thread(
        _local_deck_code_lookup,
        cleaned,
        datasets_root=datasets_root,
        db_path=db_path,
        allow_approximate=True,
    )
    if local_code and not approximate:
        return {
            "nameEn": cleaned,
            "deckCode": local_code,
            "source": local_source,
            "matchedArchetype": matched_name,
            "approximate": False,
        }

    # Keep any approximate local match as fallback if upstream HSGuru finds nothing.
    approx_fallback = (
        {
            "nameEn": cleaned,
            "deckCode": local_code,
            "source": local_source,
            "matchedArchetype": matched_name,
            "approximate": True,
        }
        if local_code and approximate
        else None
    )

    if not allow_upstream:
        return approx_fallback or {"nameEn": cleaned, "deckCode": None}

    # 2. Bounded, per-loop deduplicated on-demand HSGuru lookup (legend + all).
    jobs, semaphore = _loop_deck_jobs()
    task = jobs.get(key)
    if task is None or task.done():
        if len(jobs) >= _MAX_INFLIGHT_JOBS:
            return approx_fallback or {"nameEn": cleaned, "deckCode": None, "pending": True}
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
                    logger.warning(
                        "background hsguru deck-code task failed for %s: %s", _k, exc
                    )

        task.add_done_callback(_cleanup)

    try:
        code = await asyncio.wait_for(asyncio.shield(task), timeout=wait_seconds)
    except TimeoutError:
        return approx_fallback or {"nameEn": cleaned, "deckCode": None, "pending": True}
    if code:
        return {
            "nameEn": cleaned,
            "deckCode": code,
            "source": "hsguru",
            "matchedArchetype": cleaned,
            "approximate": False,
        }
    return approx_fallback or {"nameEn": cleaned, "deckCode": None, "source": None}


def resolve_archetype_suggestions(
    name_en: str,
    *,
    deck_code: str | None = None,
    limit: int = 6,
    datasets_root: Path | None = None,
    db_path: Path | None = None,
    corpus_path: Path | None = None,
) -> dict[str, Any]:
    """Fast local suggestions combining smart auto-translation and hs-manacost.ru corpus."""
    cleaned = clean_name(name_en)
    snapshot = get_dictionary_snapshot(db_path)

    resolved_code = deck_code.strip() if deck_code and DECK_CODE_RE.match(deck_code.strip()) else None
    deck_source: str | None = "provided" if resolved_code else None
    matched_archetype: str | None = cleaned if resolved_code else None
    deck_approximate = False

    if not resolved_code:
        local_code, local_src, local_matched, approx = _local_deck_code_lookup(
            cleaned,
            datasets_root=datasets_root,
            db_path=db_path,
            allow_approximate=True,
        )
        if local_code:
            resolved_code = local_code
            deck_source = local_src
            matched_archetype = local_matched
            deck_approximate = approx

    dbfs = decode_deck_dbf_ids(resolved_code) if resolved_code else ()
    smart = auto_translate_smart(
        cleaned,
        learned_terms=snapshot.learned_terms,
        deck_dbf_ids=dbfs,
    )
    auto_payload = (
        {
            "label": smart.label,
            "complete": smart.complete,
            "unknown": list(smart.unknown),
            "sources": list(smart.sources),
            "resolvedTerms": list(smart.resolved_terms),
        }
        if smart
        else None
    )

    extra_ru = [t["ru"] for t in smart.resolved_terms] if smart else []
    manacost = suggest_manacost_translations(
        cleaned,
        deck_dbf_ids=dbfs,
        auto_label=smart.label if smart else None,
        extra_ru_terms=extra_ru,
        limit=limit,
        corpus_path=corpus_path,
    )

    return {
        "success": True,
        "nameEn": cleaned,
        "classKey": archetype_class(cleaned),
        "deckCode": resolved_code,
        "deckSource": deck_source,
        "deckApproximate": deck_approximate,
        "matchedArchetype": matched_archetype,
        "auto": auto_payload,
        "manacost": manacost,
        "corpusStats": get_corpus_stats(corpus_path),
    }
