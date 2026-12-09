"""Disk usage of ``data_dir()`` split by source and by shared storage.

Safe by construction: the walk uses ``os.scandir`` with ``follow_symlinks=False``,
never leaves ``data_dir()`` and never touches symlinks at all (the data tree may
hold links into an rclone FUSE S3 mount where a cold ``stat`` takes seconds).
Symlinks are neither counted nor followed. The result is cached in-process with
a TTL and recomputed single-flight; there are no background timers.
"""

from __future__ import annotations

import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from .config import data_dir
from .firestone_bg_sources import FIRESTONE_BG_SOURCE_IDS
from .sources import SOURCE_BY_ID, SOURCES

CACHE_TTL_SECONDS = 600.0
MAX_ENTRIES = 200_000
MAX_SECONDS = 5.0

# Top-level directories whose children are named after a source id.
_PER_SOURCE_DIRS = ("datasets", "statuses", "baselines", "publications")
_CATALOG_METADATA_DIR = "catalog-metadata"
UNATTRIBUTED_KEY = "unattributed_source_files"
_UNATTRIBUTED_LABEL = "Файлы наборов без источника"

# (key, label_ru, source_ids) for storages we know; matched by top-level name
# with SQLite ``-wal``/``-shm`` companions folded into the main file.
_KNOWN_SHARED: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "hs_parses.db": ("hs_parses", "База разборов (hs_parses.db)", ()),
    "hs-data-api.sqlite3": ("hs_data_api_db", "Основная база API", ()),
    "firestone-bg-matches.sqlite3": (
        "firestone_bg_matches",
        "Матчи Полей сражений Firestone",
        tuple(sorted(i for i in FIRESTONE_BG_SOURCE_IDS if i in SOURCE_BY_ID)),
    ),
    "blizzard_leaderboards.db": (
        "blizzard_leaderboards_db",
        "Лидерборды Blizzard",
        ("blizzard_leaderboards",) if "blizzard_leaderboards" in SOURCE_BY_ID else (),
    ),
    "provider-usage.sqlite3": ("provider_usage", "Учёт вызовов провайдеров", ()),
    "parser-telemetry.sqlite3": ("parser_telemetry", "Телеметрия парсеров", ()),
    "scrape-do-budget.sqlite3": ("scrape_do_budget", "Бюджет Scrape.do", ()),
    "meta-intelligence": ("meta_intelligence", "Мета-аналитика", ()),
    "backups": ("backups", "Бэкапы", ()),
    "cache": ("cache", "Кэши", ()),
    "logs": ("logs", "Логи", ()),
    _CATALOG_METADATA_DIR: ("catalog_metadata_other", "Метаданные каталога (вне источников)", ()),
}


@dataclass
class _Budget:
    entries: int = 0
    deadline: float = 0.0
    partial: bool = False

    def spend(self) -> bool:
        self.entries += 1
        if self.entries > MAX_ENTRIES or time.monotonic() > self.deadline:
            self.partial = True
        return not self.partial


def _walk(root: str, budget: _Budget) -> tuple[int, int]:
    """Return (bytes, files) under ``root`` without following symlinks."""
    total = files = 0
    stack = [root]
    while stack and not budget.partial:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if not budget.spend():
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, files


def _source_of(name: str) -> str | None:
    """Source id from ``<id>``, ``<id>.json`` or ``<id>.<label>.json`` names."""
    candidate = name.split(".", 1)[0]
    return candidate if candidate in SOURCE_BY_ID else None


def _shared_group(name: str) -> tuple[str, str, tuple[str, ...]]:
    base = name
    for suffix in ("-wal", "-shm"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    known = _KNOWN_SHARED.get(base)
    if known:
        return known
    key = "other_" + "".join(c if c.isalnum() else "_" for c in base).strip("_").lower()
    return key, f"Прочее: {base}", ()


def _compute(root: Path) -> dict[str, Any]:
    budget = _Budget(deadline=time.monotonic() + MAX_SECONDS)
    by_source: dict[str, list[int]] = {s.id: [0, 0] for s in SOURCES}
    shared: dict[str, list[Any]] = {}

    def add_shared(group: tuple[str, str, tuple[str, ...]], size: int, count: int) -> None:
        key, label, ids = group
        slot = shared.setdefault(key, [label, list(ids), 0, 0])
        slot[2] += size
        slot[3] += count

    def add_entry(path: str, name: str, is_dir: bool, source: str | None, group) -> None:
        if is_dir:
            size, count = _walk(path, budget)
        else:
            try:
                size, count = os.lstat(path).st_size, 1
            except OSError:
                return
        if source is not None:
            by_source[source][0] += size
            by_source[source][1] += count
        else:
            add_shared(group, size, count)

    unattributed = (UNATTRIBUTED_KEY, _UNATTRIBUTED_LABEL, ())

    def scan_children(directory: str, group_for_unknown, *, per_source: bool) -> None:
        try:
            with os.scandir(directory) as it:
                entries = list(it)
        except OSError:
            return
        for entry in entries:
            if budget.partial:
                return
            budget.spend()
            try:
                if entry.is_symlink():
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                if not is_dir and not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            source = _source_of(entry.name) if per_source else None
            add_entry(entry.path, entry.name, is_dir, source, group_for_unknown)

    try:
        top = list(os.scandir(root))
    except OSError:
        top = []
    for entry in top:
        if budget.partial:
            break
        budget.spend()
        try:
            if entry.is_symlink():
                continue
            is_dir = entry.is_dir(follow_symlinks=False)
            if not is_dir and not entry.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        if is_dir and entry.name in _PER_SOURCE_DIRS:
            scan_children(entry.path, unattributed, per_source=True)
        elif is_dir and entry.name == _CATALOG_METADATA_DIR:
            for sub in ("datasets", "baselines"):
                scan_children(
                    os.path.join(entry.path, sub), _shared_group(entry.name), per_source=True
                )
            # Anything else directly inside catalog-metadata stays shared.
            try:
                with os.scandir(entry.path) as it:
                    others = [e for e in it if e.name not in ("datasets", "baselines")]
            except OSError:
                others = []
            for other in others:
                try:
                    if other.is_symlink():
                        continue
                    other_dir = other.is_dir(follow_symlinks=False)
                    if not other_dir and not other.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                add_entry(other.path, other.name, other_dir, None, _shared_group(entry.name))
        else:
            add_entry(entry.path, entry.name, is_dir, None, _shared_group(entry.name))

    by_source_rows = [
        {"source_id": s.id, "bytes": by_source[s.id][0], "files": by_source[s.id][1]}
        for s in SOURCES
    ]
    shared_rows = [
        {
            "key": key,
            "label_ru": slot[0],
            "bytes": slot[2],
            "files": slot[3],
            "source_ids": slot[1],
        }
        for key, slot in sorted(shared.items(), key=lambda kv: (-kv[1][2], kv[0]))
    ]
    total_bytes = sum(r["bytes"] for r in by_source_rows) + sum(r["bytes"] for r in shared_rows)
    total_files = sum(r["files"] for r in by_source_rows) + sum(r["files"] for r in shared_rows)
    return {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "total_bytes": total_bytes,
        "total_files": total_files,
        "partial": budget.partial,
        "by_source": by_source_rows,
        "shared": shared_rows,
    }


_clock: Callable[[], float] = time.monotonic
_compute_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def storage_usage() -> dict[str, Any]:
    """Cached, single-flight usage report for the current ``data_dir()``."""
    root = data_dir()
    key = str(root)
    hit = _cache.get(key)
    if hit and _clock() - hit[0] < CACHE_TTL_SECONDS:
        return hit[1]
    with _compute_lock:
        hit = _cache.get(key)
        if hit and _clock() - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]
        report = _compute(root)
        _cache[key] = (_clock(), report)
        return report


def reset_cache() -> None:
    _cache.clear()
