"""SQLite-backed unified archetype translation store for api.kolodahearthstone.com.

Dedicated WAL-mode SQLite database (``<HS_API_DATA_DIR>/archetype-translations.sqlite3``)
with monotonic revision tracking, atomic ``BEGIN IMMEDIATE`` write transactions,
ReDoS-safe bulk find-and-replace with dry-run preview, full audit history, and
one-click batch undo.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .archetype_auto import learn_terms_from_rows, make_term_resolver
from .archetype_labels import (
    FALLBACK_MAP,
    TranslationResult,
    archetype_class,
    archetype_ru_key,
    archetype_translation_key,
    clean_name,
    distinct_archetype_labels,
    find_duplicate_archetype_labels,
    latin_words,
    layer_archetype_translations,
    translate_archetype_detail,
)
from .config import data_dir

DB_FILENAME = "archetype-translations.sqlite3"
MAX_NAME_LENGTH = 180
MAX_REGEX_LENGTH = 200
MAX_REGEX_REPEAT = 100
MAX_BULK_ITEMS = 1_000
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
LATIN_RE = re.compile(r"[A-Za-z]")
DECK_CODE_RE = re.compile(r"^[A-Za-z0-9+/=]{40,}$")


class ArchetypeTranslationError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "VALIDATION_ERROR",
        status_code: int = 422,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def get_translations_db_path() -> Path:
    root = data_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root / DB_FILENAME


def _connect(db_path: Path | None = None, *, isolation_level: str | None = None) -> sqlite3.Connection:
    path = db_path or get_translations_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15.0, isolation_level=isolation_level)
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.row_factory = sqlite3.Row
    return conn


_INIT_LOCK = threading.Lock()
# Track (resolved_path, inode) so init runs once per physical DB file and never
# acquires a write lock on ordinary read requests.
_INITIALIZED_DBS: dict[Path, int] = {}


def _current_inode(path: Path) -> int | None:
    try:
        return path.stat().st_ino
    except OSError:
        return None


def init_translations_db(db_path: Path | None = None) -> None:
    target = (db_path or get_translations_db_path()).resolve()
    inode = _current_inode(target)
    with _INIT_LOCK:
        if inode is not None and _INITIALIZED_DBS.get(target) == inode:
            return
        conn = _connect(target, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS archetype_translations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        blizzcore_id INTEGER UNIQUE,
                        name_en TEXT NOT NULL,
                        name_en_key TEXT NOT NULL UNIQUE,
                        name_ru TEXT NOT NULL,
                        name_ru_key TEXT NOT NULL,
                        source TEXT NOT NULL DEFAULT 'manual' CHECK(source IN ('blizzcore', 'manual')),
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        synced_at TEXT,
                        updated_by TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_archetype_translations_source
                    ON archetype_translations(source, updated_at DESC)
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_archetype_translations_ru_key
                    ON archetype_translations(name_ru_key)
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS archetype_translation_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO archetype_translation_meta (key, value)
                    VALUES ('revision', '1')
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS archetype_translation_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        batch_id TEXT NOT NULL,
                        action TEXT NOT NULL,
                        translation_id INTEGER,
                        name_en_before TEXT,
                        name_ru_before TEXT,
                        source_before TEXT,
                        blizzcore_id_before INTEGER,
                        name_en_after TEXT,
                        name_ru_after TEXT,
                        source_after TEXT,
                        blizzcore_id_after INTEGER,
                        actor TEXT,
                        details_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL,
                        reverted_at TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_archetype_history_batch
                    ON archetype_translation_history(batch_id)
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_archetype_history_created
                    ON archetype_translation_history(created_at DESC, id DESC)
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS archetype_deck_codes (
                        name_en_key TEXT PRIMARY KEY,
                        name_en TEXT NOT NULL,
                        deck_code TEXT NOT NULL,
                        format TEXT,
                        rank_key TEXT,
                        source TEXT,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        final_inode = _current_inode(target)
        if final_inode is not None:
            _INITIALIZED_DBS[target] = final_inode


@contextmanager
def _write_tx(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    target = db_path or get_translations_db_path()
    init_translations_db(target)
    conn = _connect(target, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


@contextmanager
def _read_tx(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    target = db_path or get_translations_db_path()
    init_translations_db(target)
    conn = _connect(target, isolation_level=None)
    try:
        conn.execute("BEGIN DEFERRED")
        try:
            yield conn
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
    finally:
        conn.close()


def _normalize_text(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ArchetypeTranslationError(f"{label} должно быть строкой")
    cleaned = clean_name(value)
    if not cleaned:
        raise ArchetypeTranslationError(f"{label} обязательно")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ArchetypeTranslationError(
            f"{label} не может быть длиннее {MAX_NAME_LENGTH} символов"
        )
    if CONTROL_CHARS_RE.search(cleaned):
        raise ArchetypeTranslationError(f"{label} содержит недопустимые символы")
    return cleaned


def validate_translation_pair(
    name_en: Any,
    name_ru: Any,
) -> tuple[str, str, str, str]:
    en = _normalize_text(name_en, "Английское название")
    if not LATIN_RE.search(en):
        raise ArchetypeTranslationError(
            "Английское название должно содержать латинские буквы"
        )
    ru = _normalize_text(name_ru, "Русский перевод")
    return en, ru, archetype_translation_key(en), archetype_ru_key(ru)


def _row_to_dict(row: sqlite3.Row | Mapping[str, Any]) -> dict[str, Any]:
    blizzcore_id = row["blizzcore_id"]
    return {
        "id": int(row["id"]),
        "blizzcore_id": int(blizzcore_id) if blizzcore_id is not None else None,
        "name_en": str(row["name_en"]),
        "name_en_key": str(row["name_en_key"]),
        "name_ru": str(row["name_ru"]),
        "source": "manual" if str(row["source"]) == "manual" else "blizzcore",
        "class_key": archetype_class(str(row["name_en"])),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "synced_at": str(row["synced_at"]) if row["synced_at"] is not None else None,
        "updated_by": str(row["updated_by"]) if row["updated_by"] is not None else None,
    }


def public_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Strip internal attribution (``updated_by``) before returning rows publicly."""
    return {key: value for key, value in row.items() if key != "updated_by"}


def _bump_revision(conn: sqlite3.Connection, timestamp: str) -> int:
    row = conn.execute(
        "SELECT value FROM archetype_translation_meta WHERE key = 'revision'"
    ).fetchone()
    next_rev = (int(row["value"]) if row else 0) + 1
    conn.execute(
        """
        INSERT INTO archetype_translation_meta (key, value)
        VALUES ('revision', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(next_rev),),
    )
    conn.execute(
        """
        INSERT INTO archetype_translation_meta (key, value)
        VALUES ('updated_at', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (timestamp,),
    )
    return next_rev


def _read_revision(conn: sqlite3.Connection) -> tuple[int, str | None]:
    rows = {
        str(r["key"]): str(r["value"])
        for r in conn.execute(
            "SELECT key, value FROM archetype_translation_meta WHERE key IN ('revision', 'updated_at')"
        ).fetchall()
    }
    return int(rows.get("revision", "1")), rows.get("updated_at")


def _record_history(
    conn: sqlite3.Connection,
    *,
    batch_id: str,
    action: str,
    translation_id: int | None,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    actor: str,
    timestamp: str,
    details: Mapping[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO archetype_translation_history (
            batch_id, action, translation_id,
            name_en_before, name_ru_before, source_before, blizzcore_id_before,
            name_en_after, name_ru_after, source_after, blizzcore_id_after,
            actor, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            batch_id,
            action,
            translation_id,
            before["name_en"] if before else None,
            before["name_ru"] if before else None,
            before["source"] if before else None,
            before["blizzcore_id"] if before else None,
            after["name_en"] if after else None,
            after["name_ru"] if after else None,
            after["source"] if after else None,
            after["blizzcore_id"] if after else None,
            actor,
            json.dumps(dict(details or {}), ensure_ascii=False),
            timestamp,
        ),
    )


@dataclass(frozen=True)
class DictionarySnapshot:
    revision: int
    updated_at: str | None
    items: tuple[dict[str, Any], ...]
    layered_map: dict[str, str]
    table_map: dict[str, str]
    table_sources: dict[str, str]
    table_english: dict[str, str]
    stats: dict[str, Any]
    duplicates: tuple[dict[str, Any], ...]
    learned_terms: Mapping[str, Mapping[str, str]]


class _SnapshotCache:
    """Revision- and inode-keyed in-memory snapshot; stays consistent across processes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rebuild_lock = threading.Lock()
        self._path: Path | None = None
        self._inode: int | None = None
        self._revision: int = -1
        self._snapshot: DictionarySnapshot | None = None

    def get(self, db_path: Path | None = None) -> DictionarySnapshot:
        target = (db_path or get_translations_db_path()).resolve()
        with self._lock:
            has_cached = self._snapshot is not None and self._path == target
        if has_cached:
            before_inode = _current_inode(target)
            with _read_tx(target) as conn:
                revision, _updated_at = _read_revision(conn)
            after_inode = _current_inode(target)
            if before_inode is not None and before_inode == after_inode:
                with self._lock:
                    if (
                        self._snapshot is not None
                        and self._path == target
                        and self._inode == before_inode
                        and self._revision == revision
                    ):
                        return self._snapshot

        # Single-flight rebuild prevents concurrent readers from stampeding after a write.
        with self._rebuild_lock:
            before_inode = _current_inode(target)
            with _read_tx(target) as conn:
                revision, updated_at = _read_revision(conn)
                inode = _current_inode(target)
                if before_inode is not None and before_inode == inode:
                    with self._lock:
                        if (
                            self._snapshot is not None
                            and self._path == target
                            and self._inode == inode
                            and self._revision == revision
                        ):
                            return self._snapshot
                rows = [
                    _row_to_dict(row)
                    for row in conn.execute(
                        "SELECT * FROM archetype_translations ORDER BY LOWER(name_en) ASC, id ASC"
                    ).fetchall()
                ]
            after_inode = _current_inode(target)
            stable_inode = (
                inode
                if inode is not None and (before_inode is None or before_inode == inode) and inode == after_inode
                else None
            )

            table_map: dict[str, str] = {}
            table_sources: dict[str, str] = {}
            table_english: dict[str, str] = {}
            manual_count = 0
            blizzcore_count = 0
            last_synced_at: str | None = None
            latest_updated_at = updated_at
            for item in rows:
                key = item["name_en_key"]
                table_map[key] = item["name_ru"]
                table_sources[key] = item["source"]
                table_english[key] = item["name_en"]
                if item["source"] == "manual":
                    manual_count += 1
                else:
                    blizzcore_count += 1
                if item["synced_at"] and (
                    last_synced_at is None or item["synced_at"] > last_synced_at
                ):
                    last_synced_at = item["synced_at"]
                if item["updated_at"] and (
                    latest_updated_at is None or item["updated_at"] > latest_updated_at
                ):
                    latest_updated_at = item["updated_at"]

            layered_map = layer_archetype_translations(rows)
            duplicates = tuple(find_duplicate_archetype_labels(rows))
            learned_terms = learn_terms_from_rows(rows)
            stats = {
                "total": len(rows),
                "manual": manual_count,
                "blizzcore": blizzcore_count,
                "last_synced_at": last_synced_at,
            }
            snapshot = DictionarySnapshot(
                revision=revision,
                updated_at=latest_updated_at,
                items=tuple(rows),
                layered_map=layered_map,
                table_map=table_map,
                table_sources=table_sources,
                table_english=table_english,
                stats=stats,
                duplicates=duplicates,
                learned_terms=learned_terms,
            )
            if stable_inode is not None:
                with self._lock:
                    if (
                        self._path != target
                        or self._inode != stable_inode
                        or revision > self._revision
                    ):
                        self._path = target
                        self._inode = stable_inode
                        self._revision = revision
                        self._snapshot = snapshot
                    elif self._snapshot is not None:
                        return self._snapshot
            return snapshot

    def invalidate(self) -> None:
        with self._lock:
            self._inode = None
            self._revision = -1
            self._snapshot = None


_CACHE = _SnapshotCache()


def get_dictionary_snapshot(db_path: Path | None = None) -> DictionarySnapshot:
    return _CACHE.get(db_path)


def invalidate_translations_cache() -> None:
    _CACHE.invalidate()


def translate_names(
    names: Sequence[str],
    *,
    mode: str = "layered",
    disambiguate: bool = False,
    snapshot: DictionarySnapshot | None = None,
    db_path: Path | None = None,
) -> tuple[list[TranslationResult], int]:
    snap = snapshot or get_dictionary_snapshot(db_path)
    cleaned_names = [clean_name(name) for name in names if clean_name(name)]
    resolver = make_term_resolver(snap.learned_terms)
    details = [
        translate_archetype_detail(
            name,
            layered_map=snap.layered_map,
            table_map=snap.table_map,
            table_sources=snap.table_sources,
            table_english=snap.table_english,
            mode=mode,
            term_resolver=resolver,
        )
        for name in cleaned_names
    ]
    if disambiguate and len(details) > 1:
        label_by_source = {item.source: item.translated for item in details}
        distinct = distinct_archetype_labels(
            cleaned_names, lambda n: label_by_source.get(n, n)
        )
        details = [
            TranslationResult(
                source=item.source,
                translated=distinct.get(item.source, item.translated),
                match=item.match,
                source_type=item.source_type,
                borrowed_from=item.borrowed_from,
            )
            for item in details
        ]
    return details, snap.revision


def list_translations(
    *,
    search: str | None = None,
    source: str | None = None,
    class_key: str | None = None,
    has_latin: bool | None = None,
    only_duplicates: bool = False,
    sort: str = "name",
    limit: int = 2_000,
    offset: int = 0,
    include_actor: bool = False,
    snapshot: DictionarySnapshot | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    snap = snapshot or get_dictionary_snapshot(db_path)
    items: list[dict[str, Any]] = list(snap.items)
    if source in ("manual", "blizzcore"):
        items = [item for item in items if item["source"] == source]
    if class_key:
        ck = class_key.strip().lower()
        items = [item for item in items if item["class_key"] == ck]
    if has_latin is not None:
        items = [
            item for item in items if bool(latin_words(item["name_ru"])) is has_latin
        ]
    if only_duplicates:
        dup_ru_keys = {archetype_ru_key(d["name_ru"]) for d in snap.duplicates}
        items = [
            item for item in items if archetype_ru_key(item["name_ru"]) in dup_ru_keys
        ]
    if search:
        needle = clean_name(search).lower()
        items = [
            item
            for item in items
            if needle in item["name_en"].lower() or needle in item["name_ru"].lower()
        ]
    if sort == "recent":
        items.sort(
            key=lambda item: (item["updated_at"], item["id"]),
            reverse=True,
        )
    else:
        items.sort(key=lambda item: (item["name_en"].lower(), item["id"]))
    total = len(items)
    page_items = items[offset : offset + limit]
    if not include_actor:
        page_items = [public_row(item) for item in page_items]
    return {
        "revision": snap.revision,
        "updated_at": snap.updated_at,
        "total": total,
        "count": len(page_items),
        "items": page_items,
        "stats": snap.stats,
        "duplicates": list(snap.duplicates),
    }


def create_translation(
    *,
    name_en: str,
    name_ru: str,
    actor: str = "admin",
    token_id: str | None = None,
    source: str = "manual",
    db_path: Path | None = None,
) -> tuple[dict[str, Any], int, str]:
    en, ru, en_key, ru_key = validate_translation_pair(name_en, name_ru)
    now = _utc_now()
    batch_id = uuid.uuid4().hex[:16]
    details = {"token_id": token_id} if token_id else {}
    with _write_tx(db_path) as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO archetype_translations (
                    blizzcore_id, name_en, name_en_key, name_ru, name_ru_key,
                    source, created_at, updated_at, synced_at, updated_by
                ) VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (en, en_key, ru, ru_key, source, now, now, actor),
            )
        except sqlite3.IntegrityError as exc:
            raise ArchetypeTranslationError(
                "Перевод для этого английского названия уже существует",
                code="ALREADY_EXISTS",
                status_code=409,
            ) from exc
        row = conn.execute(
            "SELECT * FROM archetype_translations WHERE id = ?",
            (int(cur.lastrowid),),
        ).fetchone()
        item = _row_to_dict(row)
        _record_history(
            conn,
            batch_id=batch_id,
            action="create",
            translation_id=item["id"],
            before=None,
            after=item,
            actor=actor,
            timestamp=now,
            details=details,
        )
        revision = _bump_revision(conn, now)
    invalidate_translations_cache()
    return item, revision, batch_id


def update_translation(
    item_id: int,
    *,
    name_en: str | None = None,
    name_ru: str | None = None,
    actor: str = "admin",
    token_id: str | None = None,
    db_path: Path | None = None,
) -> tuple[dict[str, Any], int, str]:
    now = _utc_now()
    batch_id = uuid.uuid4().hex[:16]
    details = {"token_id": token_id} if token_id else {}
    with _write_tx(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM archetype_translations WHERE id = ?", (item_id,)
        ).fetchone()
        if existing is None:
            raise ArchetypeTranslationError(
                "Перевод не найден", code="NOT_FOUND", status_code=404
            )
        before = _row_to_dict(existing)
        en, ru, en_key, ru_key = validate_translation_pair(
            name_en if name_en is not None else before["name_en"],
            name_ru if name_ru is not None else before["name_ru"],
        )
        try:
            conn.execute(
                """
                UPDATE archetype_translations
                SET name_en = ?, name_en_key = ?, name_ru = ?, name_ru_key = ?,
                    source = 'manual', updated_at = ?, updated_by = ?
                WHERE id = ?
                """,
                (en, en_key, ru, ru_key, now, actor, item_id),
            )
        except sqlite3.IntegrityError as exc:
            raise ArchetypeTranslationError(
                "Перевод для этого английского названия уже существует",
                code="ALREADY_EXISTS",
                status_code=409,
            ) from exc
        row = conn.execute(
            "SELECT * FROM archetype_translations WHERE id = ?", (item_id,)
        ).fetchone()
        after = _row_to_dict(row)
        _record_history(
            conn,
            batch_id=batch_id,
            action="update",
            translation_id=item_id,
            before=before,
            after=after,
            actor=actor,
            timestamp=now,
            details=details,
        )
        revision = _bump_revision(conn, now)
    invalidate_translations_cache()
    return after, revision, batch_id


def delete_translation(
    item_id: int,
    *,
    actor: str = "admin",
    token_id: str | None = None,
    db_path: Path | None = None,
) -> tuple[dict[str, Any], int, str]:
    now = _utc_now()
    batch_id = uuid.uuid4().hex[:16]
    details = {"token_id": token_id} if token_id else {}
    with _write_tx(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM archetype_translations WHERE id = ?", (item_id,)
        ).fetchone()
        if existing is None:
            raise ArchetypeTranslationError(
                "Перевод не найден", code="NOT_FOUND", status_code=404
            )
        before = _row_to_dict(existing)
        conn.execute("DELETE FROM archetype_translations WHERE id = ?", (item_id,))
        _record_history(
            conn,
            batch_id=batch_id,
            action="delete",
            translation_id=item_id,
            before=before,
            after=None,
            actor=actor,
            timestamp=now,
            details=details,
        )
        revision = _bump_revision(conn, now)
    invalidate_translations_cache()
    return before, revision, batch_id


def bulk_upsert(
    entries: Sequence[Mapping[str, Any]],
    *,
    actor: str = "admin",
    token_id: str | None = None,
    overwrite_manual: bool = True,
    dry_run: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    if not entries:
        raise ArchetypeTranslationError("Список переводов пуст")
    if len(entries) > MAX_BULK_ITEMS:
        raise ArchetypeTranslationError(
            f"За один запрос можно передать не более {MAX_BULK_ITEMS} строк"
        )
    normalized: list[tuple[str, str, str, str]] = []
    seen_keys: dict[str, int] = {}
    for index, raw in enumerate(entries, start=1):
        try:
            en, ru, en_key, ru_key = validate_translation_pair(
                raw.get("name_en") if "name_en" in raw else raw.get("nameEn"),
                raw.get("name_ru") if "name_ru" in raw else raw.get("nameRu"),
            )
        except ArchetypeTranslationError as exc:
            raise ArchetypeTranslationError(
                f"Строка {index}: {exc.message}",
                code=exc.code,
                status_code=exc.status_code,
            ) from None
        if en_key in seen_keys:
            normalized[seen_keys[en_key]] = (en, ru, en_key, ru_key)
        else:
            seen_keys[en_key] = len(normalized)
            normalized.append((en, ru, en_key, ru_key))

    now = _utc_now()
    batch_id = uuid.uuid4().hex[:16]
    details = {"token_id": token_id} if token_id else {}
    created_items: list[dict[str, Any]] = []
    updated_items: list[dict[str, Any]] = []
    skipped = 0
    preview: list[dict[str, Any]] = []

    if dry_run:
        snap = get_dictionary_snapshot(db_path)
        existing_rows = {row["name_en_key"]: row for row in snap.items}
        for en, ru, en_key, _ru_key in normalized:
            existing = existing_rows.get(en_key)
            if existing is None:
                preview.append(
                    {"action": "create", "name_en": en, "before": None, "after": ru}
                )
            else:
                if not overwrite_manual and existing["source"] == "manual":
                    skipped += 1
                    continue
                if (
                    existing["name_ru"] == ru
                    and existing["name_en"] == en
                    and existing["source"] == "manual"
                ):
                    skipped += 1
                    continue
                preview.append(
                    {
                        "action": "update",
                        "id": existing["id"],
                        "name_en": en,
                        "before": existing["name_ru"],
                        "after": ru,
                    }
                )
        return {
            "dry_run": True,
            "batch_id": None,
            "created": len([p for p in preview if p["action"] == "create"]),
            "updated": len([p for p in preview if p["action"] == "update"]),
            "skipped": skipped,
            "preview": preview,
            "items": [],
            "revision": snap.revision,
        }

    with _write_tx(db_path) as conn:
        existing_rows = {
            str(r["name_en_key"]): _row_to_dict(r)
            for r in conn.execute("SELECT * FROM archetype_translations").fetchall()
        }
        try:
            for en, ru, en_key, ru_key in normalized:
                existing = existing_rows.get(en_key)
                if existing is None:
                    preview.append(
                        {"action": "create", "name_en": en, "before": None, "after": ru}
                    )
                    cur = conn.execute(
                        """
                        INSERT INTO archetype_translations (
                            blizzcore_id, name_en, name_en_key, name_ru, name_ru_key,
                            source, created_at, updated_at, synced_at, updated_by
                        ) VALUES (NULL, ?, ?, ?, ?, 'manual', ?, ?, NULL, ?)
                        """,
                        (en, en_key, ru, ru_key, now, now, actor),
                    )
                    row = conn.execute(
                        "SELECT * FROM archetype_translations WHERE id = ?",
                        (int(cur.lastrowid),),
                    ).fetchone()
                    after = _row_to_dict(row)
                    created_items.append(after)
                    _record_history(
                        conn,
                        batch_id=batch_id,
                        action="bulk_upsert",
                        translation_id=after["id"],
                        before=None,
                        after=after,
                        actor=actor,
                        timestamp=now,
                        details=details,
                    )
                else:
                    if not overwrite_manual and existing["source"] == "manual":
                        skipped += 1
                        continue
                    if (
                        existing["name_ru"] == ru
                        and existing["name_en"] == en
                        and existing["source"] == "manual"
                    ):
                        skipped += 1
                        continue
                    preview.append(
                        {
                            "action": "update",
                            "id": existing["id"],
                            "name_en": en,
                            "before": existing["name_ru"],
                            "after": ru,
                        }
                    )
                    conn.execute(
                        """
                        UPDATE archetype_translations
                        SET name_en = ?, name_ru = ?, name_ru_key = ?,
                            source = 'manual', updated_at = ?, updated_by = ?
                        WHERE id = ?
                        """,
                        (en, ru, ru_key, now, actor, existing["id"]),
                    )
                    row = conn.execute(
                        "SELECT * FROM archetype_translations WHERE id = ?",
                        (existing["id"],),
                    ).fetchone()
                    if row is None:
                        skipped += 1
                        continue
                    after = _row_to_dict(row)
                    updated_items.append(after)
                    _record_history(
                        conn,
                        batch_id=batch_id,
                        action="bulk_upsert",
                        translation_id=after["id"],
                        before=existing,
                        after=after,
                        actor=actor,
                        timestamp=now,
                        details=details,
                    )
        except sqlite3.IntegrityError as exc:
            raise ArchetypeTranslationError(
                "Конфликт уникальности при пакетном сохранении; повторите попытку",
                code="CONFLICT",
                status_code=409,
            ) from exc

        revision, _ = _read_revision(conn)
        if created_items or updated_items:
            revision = _bump_revision(conn, now)

    if created_items or updated_items:
        invalidate_translations_cache()

    return {
        "dry_run": False,
        "batch_id": None if not (created_items or updated_items) else batch_id,
        "created": len(created_items),
        "updated": len(updated_items),
        "skipped": skipped,
        "preview": preview,
        "items": [*created_items, *updated_items],
        "revision": revision,
    }


def _check_regex_ast_safe(parsed: Any, *, inside_repeat: bool = False) -> None:
    """Fail-closed AST check rejecting ReDoS-prone regex constructs."""
    import re._constants as sre_const

    safe_leaves = {
        sre_const.LITERAL,
        sre_const.NOT_LITERAL,
        sre_const.ANY,
        sre_const.AT,
        sre_const.CATEGORY,
        sre_const.IN,
    }
    repeat_ops = {
        sre_const.MAX_REPEAT,
        sre_const.MIN_REPEAT,
        *(
            (sre_const.POSSESSIVE_REPEAT,)
            if hasattr(sre_const, "POSSESSIVE_REPEAT")
            else ()
        ),
    }
    atomic_op = getattr(sre_const, "ATOMIC_GROUP", None)

    for op, av in parsed:
        if op in safe_leaves:
            continue
        if op in (sre_const.GROUPREF, sre_const.GROUPREF_EXISTS):
            raise ArchetypeTranslationError(
                "Обратные ссылки в регулярных выражениях не поддерживаются"
            )
        if op in (sre_const.ASSERT, sre_const.ASSERT_NOT):
            raise ArchetypeTranslationError(
                "Lookahead/lookbehind в регулярных выражениях не поддерживаются"
            )
        if op in repeat_ops:
            min_r, max_r, subpattern = av
            if inside_repeat:
                raise ArchetypeTranslationError(
                    "Вложенные квантификаторы в регулярном выражении запрещены (защита от зависания)"
                )
            if min_r > MAX_REGEX_REPEAT or (
                max_r != sre_const.MAXREPEAT and max_r > MAX_REGEX_REPEAT
            ):
                raise ArchetypeTranslationError(
                    f"Слишком большой квантификатор (максимум {MAX_REGEX_REPEAT})"
                )
            _check_regex_ast_safe(subpattern, inside_repeat=True)
        elif op == sre_const.SUBPATTERN:
            _check_regex_ast_safe(av[3], inside_repeat=inside_repeat)
        elif atomic_op is not None and op == atomic_op:
            _check_regex_ast_safe(av, inside_repeat=inside_repeat)
        elif op == sre_const.BRANCH:
            if inside_repeat:
                raise ArchetypeTranslationError(
                    "Альтернации (a|b) внутри квантификаторов запрещены (защита от зависания)"
                )
            for branch in av[1]:
                _check_regex_ast_safe(branch, inside_repeat=inside_repeat)
        else:
            raise ArchetypeTranslationError(
                "Неподдерживаемая конструкция регулярного выражения"
            )


def _compile_replace_pattern(
    find: str,
    *,
    use_regex: bool,
    match_case: bool,
    whole_word: bool,
) -> re.Pattern[str]:
    if not find:
        raise ArchetypeTranslationError("Укажите текст для поиска")
    if len(find) > MAX_REGEX_LENGTH:
        raise ArchetypeTranslationError(
            f"Строка поиска не длиннее {MAX_REGEX_LENGTH} символов"
        )
    if CONTROL_CHARS_RE.search(find):
        raise ArchetypeTranslationError("Строка поиска содержит недопустимые символы")

    flags = 0 if match_case else re.IGNORECASE
    if use_regex:
        import re._parser as sre_parser

        try:
            ast = sre_parser.parse(find, flags)
        except re.error as exc:
            raise ArchetypeTranslationError(
                f"Некорректное регулярное выражение: {exc}"
            ) from None
        _check_regex_ast_safe(ast)
        pattern_text = find
    else:
        pattern_text = re.escape(find)

    if whole_word:
        pattern_text = (
            rf"(?<![0-9A-Za-zА-Яа-яЁё_])(?:{pattern_text})(?![0-9A-Za-zА-Яа-яЁё_])"
        )
    try:
        return re.compile(pattern_text, flags)
    except re.error as exc:
        raise ArchetypeTranslationError(
            f"Некорректное регулярное выражение: {exc}"
        ) from None


def _plan_bulk_replace(
    all_rows: Sequence[Mapping[str, Any]],
    *,
    pattern: re.Pattern[str],
    replace: str,
    field: str,
    use_regex: bool,
    source: str | None,
    class_key: str | None,
    allowed_ids: set[int] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute replacement diffs & conflicts on a read snapshot (no write lock)."""
    candidates: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    ck = class_key.strip().lower() if class_key else None

    for row in all_rows:
        if allowed_ids is not None and row["id"] not in allowed_ids:
            continue
        if source in ("manual", "blizzcore") and row["source"] != source:
            continue
        if ck and row["class_key"] != ck:
            continue

        before_val = str(row[field])
        try:
            if use_regex:
                replaced = pattern.sub(replace, before_val)
            else:
                replaced = pattern.sub(lambda _m: replace, before_val)
        except (re.error, IndexError) as exc:
            raise ArchetypeTranslationError(
                f"Ошибка шаблона замены: {exc}"
            ) from None
        after_val = clean_name(replaced)
        if after_val == before_val:
            continue

        new_en = after_val if field == "name_en" else str(row["name_en"])
        new_ru = after_val if field == "name_ru" else str(row["name_ru"])
        try:
            en, ru, en_key, ru_key = validate_translation_pair(new_en, new_ru)
        except ArchetypeTranslationError as exc:
            conflicts.append(
                {
                    "id": row["id"],
                    "name_en": row["name_en"],
                    "before": before_val,
                    "after": after_val,
                    "reason": exc.message,
                }
            )
            continue

        candidates.append(
            {
                "id": row["id"],
                "name_en": row["name_en"],
                "name_ru": row["name_ru"],
                "source": row["source"],
                "class_key": row["class_key"],
                "field": field,
                "before": before_val,
                "after": ru if field == "name_ru" else en,
                "_new": (en, ru, en_key, ru_key, row),
            }
        )

    if field != "name_en" or not candidates:
        return candidates, conflicts

    # Resolve name_en uniqueness to a fixed point so partial shifting chains
    # (e.g., Deck X -> Deck XX, Deck XX -> Deck XXX while Deck XXX already exists)
    # cascade conflicts cleanly in both dry-run and apply without IntegrityError.
    remaining = list(candidates)
    while remaining:
        changing_ids = {entry["id"] for entry in remaining}
        untouched_en_keys = {
            str(row["name_en_key"]): int(row["id"])
            for row in all_rows
            if row["id"] not in changing_ids
        }
        claimed_new_keys: dict[str, int] = {}
        next_remaining: list[dict[str, Any]] = []
        dropped = False
        for entry in remaining:
            en, _ru, en_key, _ru_key, _before = entry["_new"]
            if en_key in untouched_en_keys or en_key in claimed_new_keys:
                conflicts.append(
                    {
                        "id": entry["id"],
                        "name_en": entry["name_en"],
                        "before": entry["before"],
                        "after": en,
                        "reason": "Конфликт: такое английское название уже существует",
                    }
                )
                dropped = True
                continue
            claimed_new_keys[en_key] = entry["id"]
            next_remaining.append(entry)
        remaining = next_remaining
        if not dropped:
            break
    return remaining, conflicts


def bulk_replace(
    *,
    find: str,
    replace: str,
    field: str = "name_ru",
    use_regex: bool = False,
    match_case: bool = False,
    whole_word: bool = False,
    source: str | None = None,
    class_key: str | None = None,
    ids: Sequence[int] | None = None,
    actor: str = "admin",
    token_id: str | None = None,
    dry_run: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    if field not in ("name_ru", "name_en"):
        raise ArchetypeTranslationError("Поле замены должно быть name_ru или name_en")
    if not isinstance(replace, str) or len(replace) > MAX_NAME_LENGTH:
        raise ArchetypeTranslationError("Некорректный текст замены")
    if CONTROL_CHARS_RE.search(replace):
        raise ArchetypeTranslationError("Текст замены содержит недопустимые символы")
    pattern = _compile_replace_pattern(
        find, use_regex=use_regex, match_case=match_case, whole_word=whole_word
    )
    allowed_ids = set(ids) if ids is not None else None

    if dry_run:
        snap = get_dictionary_snapshot(db_path)
        changes, conflicts = _plan_bulk_replace(
            snap.items,
            pattern=pattern,
            replace=replace,
            field=field,
            use_regex=use_regex,
            source=source,
            class_key=class_key,
            allowed_ids=allowed_ids,
        )
        public_changes = [
            {k: v for k, v in entry.items() if k != "_new"} for entry in changes
        ]
        return {
            "dry_run": True,
            "batch_id": None,
            "matched": len(public_changes),
            "applied": 0,
            "conflicts": conflicts,
            "changes": public_changes,
            "items": [],
            "revision": snap.revision,
        }

    now = _utc_now()
    batch_id = uuid.uuid4().hex[:16]
    updated_items: list[dict[str, Any]] = []

    # Pre-run regex on a read snapshot first so any heavy match happens outside
    # the write lock; then re-verify inside BEGIN IMMEDIATE against current rows.
    initial_snap = get_dictionary_snapshot(db_path)
    _plan_bulk_replace(
        initial_snap.items,
        pattern=pattern,
        replace=replace,
        field=field,
        use_regex=use_regex,
        source=source,
        class_key=class_key,
        allowed_ids=allowed_ids,
    )

    with _write_tx(db_path) as conn:
        all_rows = [
            _row_to_dict(r)
            for r in conn.execute(
                "SELECT * FROM archetype_translations ORDER BY LOWER(name_en) ASC, id ASC"
            ).fetchall()
        ]
        changes, conflicts = _plan_bulk_replace(
            all_rows,
            pattern=pattern,
            replace=replace,
            field=field,
            use_regex=use_regex,
            source=source,
            class_key=class_key,
            allowed_ids=allowed_ids,
        )
        revision, _ = _read_revision(conn)
        if changes:
            details: dict[str, Any] = {
                "find": find,
                "replace": replace,
                "field": field,
                "use_regex": use_regex,
                "match_case": match_case,
                "whole_word": whole_word,
                "count": len(changes),
            }
            if token_id:
                details["token_id"] = token_id
            try:
                if field == "name_en":
                    # Two-phase key update avoids intermediate UNIQUE collisions on A->B, B->C.
                    for entry in changes:
                        before = entry["_new"][4]
                        conn.execute(
                            "UPDATE archetype_translations SET name_en_key = ? WHERE id = ?",
                            (f"__pending__{batch_id}_{before['id']}", before["id"]),
                        )
                for entry in changes:
                    en, ru, en_key, ru_key, before = entry["_new"]
                    conn.execute(
                        """
                        UPDATE archetype_translations
                        SET name_en = ?, name_en_key = ?, name_ru = ?, name_ru_key = ?,
                            source = 'manual', updated_at = ?, updated_by = ?
                        WHERE id = ?
                        """,
                        (en, en_key, ru, ru_key, now, actor, before["id"]),
                    )
                    updated_row = conn.execute(
                        "SELECT * FROM archetype_translations WHERE id = ?",
                        (before["id"],),
                    ).fetchone()
                    if updated_row is None:
                        continue
                    after = _row_to_dict(updated_row)
                    updated_items.append(after)
                    _record_history(
                        conn,
                        batch_id=batch_id,
                        action="bulk_replace",
                        translation_id=after["id"],
                        before=before,
                        after=after,
                        actor=actor,
                        timestamp=now,
                        details=details,
                    )
            except sqlite3.IntegrityError as exc:
                raise ArchetypeTranslationError(
                    "Конфликт уникальности при массовой замене; повторите попытку",
                    code="CONFLICT",
                    status_code=409,
                ) from exc
            if updated_items:
                revision = _bump_revision(conn, now)

    if updated_items:
        invalidate_translations_cache()

    public_changes = [
        {k: v for k, v in entry.items() if k != "_new"} for entry in changes
    ]
    return {
        "dry_run": False,
        "batch_id": None if not updated_items else batch_id,
        "matched": len(public_changes),
        "applied": len(updated_items),
        "conflicts": conflicts,
        "changes": public_changes,
        "items": updated_items,
        "revision": revision,
    }


def list_history(
    *,
    limit: int = 50,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    capped = max(1, min(limit, 200))
    with _read_tx(db_path) as conn:
        batch_rows = conn.execute(
            """
            SELECT batch_id, COUNT(*) AS cnt, MAX(id) AS max_id
            FROM archetype_translation_history
            GROUP BY batch_id
            ORDER BY max_id DESC
            LIMIT ?
            """,
            (capped,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for brow in batch_rows:
            bid = str(brow["batch_id"])
            samples_rows = conn.execute(
                """
                SELECT * FROM archetype_translation_history
                WHERE batch_id = ?
                ORDER BY id ASC
                LIMIT 8
                """,
                (bid,),
            ).fetchall()
            if not samples_rows:
                continue
            first = samples_rows[0]
            try:
                details = json.loads(str(first["details_json"] or "{}"))
            except ValueError:
                details = {}
            out.append(
                {
                    "batch_id": bid,
                    "action": str(first["action"]),
                    "actor": str(first["actor"] or ""),
                    "created_at": str(first["created_at"]),
                    "reverted_at": str(first["reverted_at"])
                    if first["reverted_at"]
                    else None,
                    "can_undo": first["reverted_at"] is None
                    and str(first["action"]) != "undo",
                    "details": details,
                    "count": int(brow["cnt"]),
                    "samples": [
                        {
                            "translation_id": sample["translation_id"],
                            "name_en_before": sample["name_en_before"],
                            "name_ru_before": sample["name_ru_before"],
                            "name_en_after": sample["name_en_after"],
                            "name_ru_after": sample["name_ru_after"],
                        }
                        for sample in samples_rows
                    ],
                }
            )
    return out


def undo_batch(
    batch_id: str,
    *,
    actor: str = "admin",
    token_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    cleaned_id = clean_name(batch_id)
    if not cleaned_id:
        raise ArchetypeTranslationError("batch_id обязателен")
    now = _utc_now()
    undo_id = uuid.uuid4().hex[:16]
    restored = 0
    deleted = 0
    skipped = 0

    with _write_tx(db_path) as conn:
        entries = conn.execute(
            """
            SELECT * FROM archetype_translation_history
            WHERE batch_id = ?
            ORDER BY id DESC
            """,
            (cleaned_id,),
        ).fetchall()
        if not entries:
            raise ArchetypeTranslationError(
                "Операция в истории не найдена", code="NOT_FOUND", status_code=404
            )
        if any(row["reverted_at"] is not None for row in entries):
            raise ArchetypeTranslationError(
                "Эта операция уже была отменена",
                code="ALREADY_REVERTED",
                status_code=409,
            )
        if str(entries[0]["action"]) == "undo":
            raise ArchetypeTranslationError(
                "Операцию отката нельзя откатить повторно",
                code="CANNOT_UNDO_UNDO",
                status_code=409,
            )

        # Pre-compute the closed, conflict-free restorable subset before Phase 1
        # so no row's name_en_key is ever left on a temporary __undo__ sentinel.
        current_by_id: dict[int, str] = {
            int(row["id"]): str(row["name_en_key"])
            for row in conn.execute(
                "SELECT id, name_en_key FROM archetype_translations"
            ).fetchall()
        }
        freed_delete_ids: set[int] = {
            int(entry["translation_id"])
            for entry in entries
            if entry["translation_id"] is not None
            and entry["name_en_before"] is None
            and entry["name_en_after"] is not None
            and int(entry["translation_id"]) in current_by_id
        }
        candidate_updates: list[tuple[int, str]] = [
            (
                int(entry["translation_id"]),
                archetype_translation_key(str(entry["name_en_before"])),
            )
            for entry in entries
            if entry["translation_id"] is not None
            and entry["name_en_before"] is not None
            and entry["name_ru_before"] is not None
            and int(entry["translation_id"]) in current_by_id
        ]
        # Fixed-point resolution: any row that conflicts keeps its current key,
        # which stays occupied for other shifting rows in the same batch.
        while candidate_updates:
            active_ids = freed_delete_ids | {tid for tid, _ in candidate_updates}
            occupied_keys = {
                key for rid, key in current_by_id.items() if rid not in active_ids
            }
            claimed_keys: set[str] = set()
            next_candidates: list[tuple[int, str]] = []
            dropped = False
            for tid, target_key in candidate_updates:
                if target_key in occupied_keys or target_key in claimed_keys:
                    dropped = True
                    continue
                claimed_keys.add(target_key)
                next_candidates.append((tid, target_key))
            candidate_updates = next_candidates
            if not dropped:
                break

        restorable_update_ids = {tid for tid, _ in candidate_updates}

        # Phase 1a: execute all DELETE undos first so their name_en_keys are freed
        # before any Phase 2 UPDATE or INSERT claims those keys.
        for entry in entries:
            if entry["name_en_before"] is None and entry["name_en_after"] is not None:
                cur = conn.execute(
                    "DELETE FROM archetype_translations WHERE id = ?",
                    (entry["translation_id"],),
                )
                if cur.rowcount:
                    deleted += 1
                else:
                    skipped += 1

        # Phase 1b: move only validated shifting rows onto temporary keys.
        for tid, target_key in candidate_updates:
            if current_by_id.get(tid) != target_key:
                conn.execute(
                    "UPDATE archetype_translations SET name_en_key = ? WHERE id = ?",
                    (f"__undo__{undo_id}_{tid}", tid),
                )

        for entry in entries:
            tid = entry["translation_id"]
            before_en = entry["name_en_before"]
            before_ru = entry["name_ru_before"]
            before_source = entry["source_before"] or "manual"
            before_blizzcore = entry["blizzcore_id_before"]
            after_en = entry["name_en_after"]

            if before_en is None and after_en is not None:
                continue
            elif before_en is not None and before_ru is not None:
                en_key = archetype_translation_key(before_en)
                ru_key = archetype_ru_key(before_ru)
                if tid is not None and int(tid) in current_by_id:
                    if int(tid) not in restorable_update_ids:
                        skipped += 1
                        continue
                    conn.execute(
                        """
                        UPDATE archetype_translations
                        SET name_en = ?, name_en_key = ?, name_ru = ?, name_ru_key = ?,
                            source = ?, updated_at = ?, updated_by = ?
                        WHERE id = ?
                        """,
                        (
                            before_en,
                            en_key,
                            before_ru,
                            ru_key,
                            before_source,
                            now,
                            actor,
                            tid,
                        ),
                    )
                    restored += 1
                else:
                    conflict = conn.execute(
                        "SELECT id FROM archetype_translations WHERE name_en_key = ?",
                        (en_key,),
                    ).fetchone()
                    if conflict is not None:
                        skipped += 1
                        continue
                    try:
                        conn.execute(
                            """
                            INSERT INTO archetype_translations (
                                id, blizzcore_id, name_en, name_en_key, name_ru, name_ru_key,
                                source, created_at, updated_at, synced_at, updated_by
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                            """,
                            (
                                tid,
                                before_blizzcore,
                                before_en,
                                en_key,
                                before_ru,
                                ru_key,
                                before_source,
                                now,
                                now,
                                actor,
                            ),
                        )
                    except sqlite3.IntegrityError:
                        conn.execute(
                            """
                            INSERT INTO archetype_translations (
                                blizzcore_id, name_en, name_en_key, name_ru, name_ru_key,
                                source, created_at, updated_at, synced_at, updated_by
                            ) VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                            """,
                            (
                                before_en,
                                en_key,
                                before_ru,
                                ru_key,
                                before_source,
                                now,
                                now,
                                actor,
                            ),
                        )
                    restored += 1

        conn.execute(
            "UPDATE archetype_translation_history SET reverted_at = ? WHERE batch_id = ?",
            (now, cleaned_id),
        )
        details: dict[str, Any] = {
            "reverted_batch_id": cleaned_id,
            "restored": restored,
            "deleted": deleted,
            "skipped": skipped,
        }
        if token_id:
            details["token_id"] = token_id
        _record_history(
            conn,
            batch_id=undo_id,
            action="undo",
            translation_id=None,
            before=None,
            after=None,
            actor=actor,
            timestamp=now,
            details=details,
        )
        revision = _bump_revision(conn, now)

    invalidate_translations_cache()
    return {
        "reverted_batch_id": cleaned_id,
        "restored": restored,
        "deleted": deleted,
        "skipped": skipped,
        "revision": revision,
    }


def get_cached_deck_code(name_en: str, db_path: Path | None = None) -> str | None:
    key = archetype_translation_key(name_en)
    if not key:
        return None
    with _read_tx(db_path) as conn:
        row = conn.execute(
            "SELECT deck_code FROM archetype_deck_codes WHERE name_en_key = ?", (key,)
        ).fetchone()
    if not row:
        return None
    code = str(row["deck_code"] or "").strip()
    return code if DECK_CODE_RE.match(code) else None


def load_all_cached_deck_codes(db_path: Path | None = None) -> dict[str, str]:
    with _read_tx(db_path) as conn:
        rows = conn.execute(
            "SELECT name_en_key, deck_code FROM archetype_deck_codes"
        ).fetchall()
    out: dict[str, str] = {}
    for row in rows:
        code = str(row["deck_code"] or "").strip()
        if DECK_CODE_RE.match(code):
            out[str(row["name_en_key"])] = code
    return out


def save_cached_deck_code(
    name_en: str,
    deck_code: str,
    *,
    format_name: str | None = None,
    rank_key: str | None = None,
    source: str = "hsguru",
    db_path: Path | None = None,
) -> None:
    cleaned = clean_name(name_en)
    code = str(deck_code or "").strip()
    if not cleaned or not DECK_CODE_RE.match(code):
        return
    now = _utc_now()
    with _write_tx(db_path) as conn:
        conn.execute(
            """
            INSERT INTO archetype_deck_codes (
                name_en_key, name_en, deck_code, format, rank_key, source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name_en_key) DO UPDATE SET
                name_en = excluded.name_en,
                deck_code = excluded.deck_code,
                format = COALESCE(excluded.format, archetype_deck_codes.format),
                rank_key = COALESCE(excluded.rank_key, archetype_deck_codes.rank_key),
                source = excluded.source,
                updated_at = excluded.updated_at
            """,
            (
                archetype_translation_key(cleaned),
                cleaned,
                code,
                format_name,
                rank_key,
                source,
                now,
            ),
        )


def import_from_hearthpulse_sqlite(
    source_sqlite_path: Path,
    *,
    actor: str = "migration:hearthpulse",
    overwrite_existing: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Losslessly import archetype_translations and archetype_deck_codes from HearthPulse SQLite."""
    src_path = Path(source_sqlite_path).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Source SQLite not found: {src_path}")
    src = sqlite3.connect(f"{src_path.as_uri()}?mode=ro", uri=True, timeout=15.0)
    src.row_factory = sqlite3.Row
    try:
        translations = [
            dict(row)
            for row in src.execute(
                "SELECT * FROM archetype_translations ORDER BY id ASC"
            ).fetchall()
        ]
        has_deck_codes = bool(
            src.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archetype_deck_codes'"
            ).fetchone()
        )
        deck_codes = (
            [
                dict(row)
                for row in src.execute("SELECT * FROM archetype_deck_codes").fetchall()
            ]
            if has_deck_codes
            else []
        )
    finally:
        src.close()

    now = _utc_now()
    imported = 0
    updated = 0
    skipped = 0
    decks_imported = 0

    with _write_tx(db_path) as conn:
        for row in translations:
            en = clean_name(str(row.get("name_en") or ""))
            ru = clean_name(str(row.get("name_ru") or ""))
            if not en or not ru:
                skipped += 1
                continue
            en_key = archetype_translation_key(en)
            ru_key = archetype_ru_key(ru)
            source = "manual" if str(row.get("source")) == "manual" else "blizzcore"
            blizzcore_id = row.get("blizzcore_id")
            created_at = str(row.get("created_at") or now)
            updated_at = str(row.get("updated_at") or now)
            synced_at = row.get("synced_at")
            updated_by = row.get("updated_by") or actor

            existing = conn.execute(
                "SELECT * FROM archetype_translations WHERE name_en_key = ?",
                (en_key,),
            ).fetchone()
            if existing is None:
                try:
                    conn.execute(
                        """
                        INSERT INTO archetype_translations (
                            blizzcore_id, name_en, name_en_key, name_ru, name_ru_key,
                            source, created_at, updated_at, synced_at, updated_by
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            blizzcore_id,
                            en,
                            en_key,
                            ru,
                            ru_key,
                            source,
                            created_at,
                            updated_at,
                            synced_at,
                            updated_by,
                        ),
                    )
                except sqlite3.IntegrityError:
                    conn.execute(
                        """
                        INSERT INTO archetype_translations (
                            blizzcore_id, name_en, name_en_key, name_ru, name_ru_key,
                            source, created_at, updated_at, synced_at, updated_by
                        ) VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            en,
                            en_key,
                            ru,
                            ru_key,
                            source,
                            created_at,
                            updated_at,
                            synced_at,
                            updated_by,
                        ),
                    )
                imported += 1
            elif overwrite_existing or (
                existing["source"] != "manual" and source == "manual"
            ):
                conn.execute(
                    """
                    UPDATE archetype_translations
                    SET name_en = ?, name_ru = ?, name_ru_key = ?,
                        source = ?, updated_at = ?, synced_at = COALESCE(?, synced_at),
                        updated_by = ?
                    WHERE id = ?
                    """,
                    (
                        en,
                        ru,
                        ru_key,
                        source,
                        updated_at,
                        synced_at,
                        updated_by,
                        existing["id"],
                    ),
                )
                updated += 1
            else:
                skipped += 1

        for drow in deck_codes:
            code = str(drow.get("deck_code") or "").strip()
            en = clean_name(str(drow.get("name_en") or ""))
            if not en or not DECK_CODE_RE.match(code):
                continue
            conn.execute(
                """
                INSERT INTO archetype_deck_codes (
                    name_en_key, name_en, deck_code, format, rank_key, source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name_en_key) DO UPDATE SET
                    deck_code = excluded.deck_code,
                    updated_at = excluded.updated_at
                """,
                (
                    archetype_translation_key(en),
                    en,
                    code,
                    drow.get("format"),
                    drow.get("rank_key"),
                    drow.get("source") or "hearthpulse",
                    str(drow.get("updated_at") or now),
                ),
            )
            decks_imported += 1

        revision = _bump_revision(conn, now)

    invalidate_translations_cache()
    return {
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "deck_codes_imported": decks_imported,
        "revision": revision,
    }


def live_layered_labels(db_path: Path | None = None) -> dict[str, str]:
    """Convenience helper for internal consumers (e.g., Balance Radar)."""
    try:
        snapshot = get_dictionary_snapshot(db_path)
        if snapshot.items:
            return dict(snapshot.layered_map)
    except (sqlite3.Error, OSError):
        return dict(FALLBACK_MAP)
    return dict(FALLBACK_MAP)
