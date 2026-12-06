#!/usr/bin/env python3
"""Build a read-only SQLite corpus of Russian archetype names from hs-manacost.ru & VS meta-reports.

Reads ONLY published WordPress posts (``post``, ``hs_deck``, ``archetype``) from
``hsmanaco_sep1616`` (hs-manacost.ru) and ``kldhs`` (kolodahearthstone.com) via the
local MariaDB unix socket and writes an atomic SQLite snapshot to
``/srv/hs-data-api/data/manacost-archetype-corpus.sqlite3`` (or ``--output``).

Zero WordPress credentials are hardcoded or copied into the container.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

# Optional hearthstone deckstrings decode (available inside hs-data-api venv/container
# or falls back to lightweight pure-Python varint deckstring decoder so it runs on host!).
try:
    from hearthstone.deckstrings import Deck as _HsDeck
except ImportError:
    _HsDeck = None

_DB_IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")
_VS_NUM_RE = re.compile(
    r"(?:vicious\s+syndicate|vs)[^0-9]{0,24}[#№]\s*(\d{1,4})\b", re.IGNORECASE
)
# Balanced quote match so titles containing apostrophes (e.g. title="К'Тун Воин") are preserved.
_SU_TAB_RE = re.compile(
    r'\[su_tab\b[^\]]*title=(?:"([^"]{2,100})"|\'([^\']{2,100})\')[^\]]*\](.*?)\[/su_tab\]',
    re.IGNORECASE | re.DOTALL,
)
_HS_DECK_SC_RE = re.compile(r'\[hs_deck\b[^\]]*id=["\']?(\d+)["\']?', re.IGNORECASE)
_COLORED_STRONG_RE = re.compile(
    r'(?:<span[^>]*color\s*:[^>]*>\s*<strong>([^<]{3,70})</strong>\s*</span>|'
    r'<strong>\s*<span[^>]*color\s*:[^>]*>([^<]{3,70})</span>\s*</strong>)',
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"<h[234][^>]*>(.*?)</h[234]>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_SHORTCODE_RE = re.compile(r"\[[^\]]+\]")
_EMOJI_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+")
_RAW_DECK_RE = re.compile(r"\bAAE[A-Za-z0-9+/=]{37,320}\b")
_WHITESPACE_RE = re.compile(r"\s+")
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_BAD_LABEL_RE = re.compile(
    r"[?!:;•|]|(?:\b(?:или|но|что|как|где|когда|почему|топ|лучш[а-я]*|"
    r"колод(?:а|ы|е|у|ой|ам|ами|ах)?|сборк[а-я]*|гайд[а-я]*|"
    r"мет(?:а|ы|е|у|ой|овый|овая|овые|овых|а-?отч[её]т[а-я]*)|"
    r"патч[а-я]*|обзор[а-я]*|таблиц[а-я]*|"
    r"график[а-я]*|разбор[а-я]*|недел[а-я]*|месяц[а-я]*|легенд[а-я]*|"
    r"винрейт[а-я]*|матч-?ап[а-я]*)\b)",
    re.IGNORECASE,
)

# Russian class patterns (including oblique grammatical cases) -> (class_key, nominative_ru)
# Ordered from multi-word & full class names first; short slang ("лок", "дх", "дк") last.
_CLASS_FORMS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "demonhunter",
        "Охотник на демонов",
        re.compile(
            r"\bохотник(?:а|у|ом|е|и|ов|ам|ами|ах)?\s+на\s+демонов\b", re.IGNORECASE
        ),
    ),
    (
        "deathknight",
        "Рыцарь смерти",
        re.compile(
            r"\bрыцар(?:ь|я|ю|ем|е|и|ей|ям|ями|ях)\s+смерти\b", re.IGNORECASE
        ),
    ),
    (
        "warlock",
        "Чернокнижник",
        re.compile(
            r"\bчернокнижник(?:а|у|ом|е|и|ов|ам|ами|ах)?\b", re.IGNORECASE
        ),
    ),
    (
        "warrior",
        "Воин",
        re.compile(r"\bвоин(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b", re.IGNORECASE),
    ),
    (
        "druid",
        "Друид",
        re.compile(r"\bдруид(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b", re.IGNORECASE),
    ),
    (
        "hunter",
        "Охотник",
        re.compile(r"\bохотник(?:а|у|ом|е|и|ов|ам|ами|ах)?\b", re.IGNORECASE),
    ),
    (
        "mage",
        "Маг",
        re.compile(r"\bмаг(?:а|у|ом|е|и|ов|ам|ами|ах)?\b", re.IGNORECASE),
    ),
    (
        "paladin",
        "Паладин",
        re.compile(r"\bпаладин(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b", re.IGNORECASE),
    ),
    (
        "priest",
        "Жрец",
        re.compile(r"\bжрец(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b", re.IGNORECASE),
    ),
    (
        "rogue",
        "Разбойник",
        re.compile(
            r"\bразбойник(?:а|у|ом|е|и|ов|ам|ами|ах)?\b", re.IGNORECASE
        ),
    ),
    (
        "shaman",
        "Шаман",
        re.compile(r"\bшаман(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b", re.IGNORECASE),
    ),
    (
        "demonhunter",
        "Охотник на демонов",
        re.compile(r"\bдх\b(?![-'’])", re.IGNORECASE),
    ),
    (
        "deathknight",
        "Рыцарь смерти",
        re.compile(r"\bдк\b(?![-'’])", re.IGNORECASE),
    ),
    (
        "warlock",
        "Чернокнижник",
        re.compile(r"\bлок(?:а|у|ом|е|и|ов|ам|ами|ах)?\b(?![-'’])", re.IGNORECASE),
    ),
)

_OBLIQUE_ADJ_RE = re.compile(
    r"(?:ого|его|ому|ему|ым|им|ых|их|ую|юю|ей|ой)$", re.IGNORECASE
)
_LEADING_NOISE_RE = re.compile(
    r"^(?:\(\s*(?:тир[-–—\s]*[0-9s]+|\d+(?:[.,]\d+)?\s*%?)\s*\)\s*|\d+(?:[.,]\d+)?\s*%\s*|"
    r"тир[-–—\s]*[0-9s]+\s*[-–—:]?\s*|\d+\s*[.)]\s*)+",
    re.IGNORECASE,
)
_TRAILING_NOISE_RE = re.compile(
    r"\s*(?:\([^)]*(?:патч|обнов|верс|сборк|топ|легенд|тир|\d+%|от\s+\w+)[^)]*\)|"
    r"\s+от\s+[A-Za-zА-Яа-яЁё0-9_.-]+(?:\s+[A-Za-zА-Яа-яЁё0-9_.-]+)?$|"
    r"#\d+|№\d+|\s+[-–—]\s+.*$)",
    re.IGNORECASE,
)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    result = 0
    while pos < len(buf):
        if shift > 63:
            raise ValueError("varint overflow")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
    raise ValueError("truncated varint")


def decode_deck_dbfs_pure(code: str) -> tuple[int, ...]:
    """Decode Hearthstone deckstring dbfIds (works with or without python-hearthstone)."""
    cleaned = code.strip()
    if not cleaned or len(cleaned) > 320:
        return ()
    if _HsDeck is not None:
        try:
            deck = _HsDeck.from_deckstring(cleaned)
            return tuple(sorted({int(dbf) for dbf, _cnt in deck.get_dbf_id_list()}))
        except (ValueError, TypeError, KeyError, IndexError, EOFError):
            return ()
    try:
        pad = "=" * ((4 - len(cleaned) % 4) % 4)
        raw = base64.b64decode(cleaned + pad, validate=True)
        if len(raw) < 4 or raw[0] != 0:
            return ()
        pos = 1
        version, pos = _read_varint(raw, pos)
        if version != 1:
            return ()
        fmt, pos = _read_varint(raw, pos)
        if fmt not in (1, 2, 3, 4):
            return ()
        num_heroes, pos = _read_varint(raw, pos)
        if num_heroes < 1 or num_heroes > 2:
            return ()
        for _ in range(num_heroes):
            _, pos = _read_varint(raw, pos)
        dbfs: set[int] = set()
        # 1x cards, 2x cards, nx cards
        for mode in (1, 2, 0):
            count, pos = _read_varint(raw, pos)
            if count > 60:
                return ()
            for _ in range(count):
                dbf, pos = _read_varint(raw, pos)
                if dbf > 0:
                    dbfs.add(dbf)
                if mode == 0:
                    _, pos = _read_varint(raw, pos)
        return tuple(sorted(dbfs))
    except (ValueError, TypeError, IndexError, EOFError):
        return ()


def _clean_text(raw: str) -> str:
    text = html.unescape(raw or "")
    text = _TAG_RE.sub(" ", text)
    text = _SHORTCODE_RE.sub(" ", text)
    text = _EMOJI_RE.sub(" ", text)
    text = text.replace("\xa0", " ").replace("«", "").replace("»", "")
    return _WHITESPACE_RE.sub(" ", text).strip(" \t\r\n-–—·,:;.\"'")


def _build_post_url(site_origin: str, path_prefix: str, raw_slug: str) -> str:
    slug = (raw_slug or "").strip().strip("/")
    if not slug or any(ord(ch) < 32 or ch.isspace() for ch in slug):
        return ""
    safe_slug = quote(slug, safe="-._~%")
    if path_prefix:
        return f"{site_origin}/{path_prefix}/{safe_slug}/"
    return f"{site_origin}/{safe_slug}/"


def _decode_b64_text(raw_b64: str) -> str:
    if not raw_b64:
        return ""
    try:
        return base64.b64decode(raw_b64).decode("utf-8", errors="replace")
    except (ValueError, TypeError):
        return ""


def normalize_archetype_ru(raw: str) -> tuple[str, str] | None:
    """Return ``(nominative_label_ru, class_key)`` or ``None`` if not a valid archetype name."""
    text = _clean_text(raw)
    text = _LEADING_NOISE_RE.sub("", text)
    text = _TRAILING_NOISE_RE.sub("", text).strip(" \t\r\n-–—·,:;.\"'")
    if not text or len(text) < 4 or len(text) > 64:
        return None
    if not _CYRILLIC_RE.search(text):
        return None
    words = text.split(" ")
    if len(words) < 2 or len(words) > 7:
        return None
    if _BAD_LABEL_RE.search(text):
        return None

    for class_key, nom_class, pat in _CLASS_FORMS:
        match = pat.search(text)
        if not match:
            continue
        prefix_part = text[: match.start()].strip()
        # Reject plural mentions with multiple archetypes ("Зи и Граб Шаманов").
        if re.search(r"\bи\b", prefix_part, re.IGNORECASE):
            return None
        matched_class = match.group(0)
        # If the class noun itself is in an oblique case AND the immediately preceding
        # word is an inflected Russian adjective ("Большого Шамана", "Ледяного Рыцаря смерти"),
        # skip rather than producing ungrammatical "Большого Шаман".
        if matched_class.lower() != nom_class.lower() and prefix_part:
            prev_word = prefix_part.split(" ")[-1].strip("-\"'")
            if len(prev_word) >= 5 and _OBLIQUE_ADJ_RE.search(prev_word):
                return None
        # Normalize inflected class form to clean nominative.
        normalized = (text[: match.start()] + nom_class + text[match.end() :]).strip()
        normalized = _WHITESPACE_RE.sub(" ", normalized)
        # Ensure first letter capitalized.
        if normalized and normalized[0].islower():
            normalized = normalized[0].upper() + normalized[1:]
        # Make sure there's an actual archetype qualifier besides just the class name.
        if normalized.lower() == nom_class.lower():
            return None
        return normalized, class_key
    return None


def _label_key(label_ru: str) -> str:
    return _WHITESPACE_RE.sub(" ", label_ru.strip().lower().replace("ё", "е"))


def _iter_mariadb_tsv(mariadb_bin: str, db_name: str, sql: str) -> Iterator[list[str]]:
    if not _DB_IDENT_RE.match(db_name):
        raise ValueError(f"Invalid database identifier: {db_name!r}")
    proc = subprocess.Popen(
        [mariadb_bin, "--batch", "--raw", "--skip-column-names", "-e", sql, "--", db_name],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    assert proc.stderr is not None
    try:
        for raw_line in proc.stdout:
            yield raw_line.rstrip(b"\n").decode("utf-8", errors="replace").split("\t")
    finally:
        stderr_out = proc.stderr.read().decode("utf-8", errors="replace")
        rc = proc.wait()
        if rc != 0:
            raise subprocess.CalledProcessError(rc, proc.args, stderr=stderr_out)


def _extract_from_wp_db(
    mariadb_bin: str,
    db_name: str,
    prefix: str,
    site_origin: str,
    *,
    is_secondary: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    if not _DB_IDENT_RE.match(prefix):
        raise ValueError(f"Invalid table prefix: {prefix!r}")
    entries: list[dict[str, Any]] = []
    stats = {"vs_reports": 0, "articles": 0, "decks": 0}

    # 1. Load all published, non-password-protected hs_deck posts + _deck_code meta.
    # All free-text columns are base64-encoded in SQL so \r/\n/\t never break TSV framing.
    deck_rows = _iter_mariadb_tsv(
        mariadb_bin,
        db_name,
        f"""
        SELECT p.ID,
               REPLACE(REPLACE(TO_BASE64(p.post_title), CHAR(13), ''), CHAR(10), ''),
               LEFT(p.post_date, 10),
               REPLACE(REPLACE(TO_BASE64(p.post_name), CHAR(13), ''), CHAR(10), ''),
               COALESCE(
                 MAX(
                   CASE WHEN pm.meta_key = '_deck_code'
                   THEN REPLACE(REPLACE(TO_BASE64(pm.meta_value), CHAR(13), ''), CHAR(10), '')
                   END
                 ),
                 ''
               )
        FROM {prefix}posts p
        LEFT JOIN {prefix}postmeta pm ON pm.post_id = p.ID AND pm.meta_key = '_deck_code'
        WHERE p.post_type = 'hs_deck'
          AND p.post_status = 'publish'
          AND (p.post_password IS NULL OR p.post_password = '')
        GROUP BY p.ID, p.post_title, p.post_date, p.post_name
        """,
    )
    hs_decks_by_id: dict[str, dict[str, Any]] = {}
    for row in deck_rows:
        if len(row) < 5:
            continue
        pid = row[0]
        title = _decode_b64_text(row[1])
        pdate = row[2]
        slug = _decode_b64_text(row[3])
        raw_code_text = _decode_b64_text(row[4]).strip()
        code = ""
        if raw_code_text:
            code_m = _RAW_DECK_RE.search(raw_code_text)
            code = code_m.group(0) if code_m else raw_code_text.splitlines()[0].strip()
        dbfs = decode_deck_dbfs_pure(code) if code else ()
        hs_decks_by_id[pid] = {
            "id": int(pid),
            "title": title,
            "date": pdate,
            "slug": slug,
            "code": code if dbfs else "",
            "dbfs": dbfs,
        }
        parsed = normalize_archetype_ru(title)
        if parsed and (dbfs or not is_secondary):
            label_ru, class_key = parsed
            stats["decks"] += 1
            entries.append(
                {
                    "label_ru": label_ru,
                    "label_key": _label_key(label_ru),
                    "class_key": class_key,
                    "source_kind": "hs_deck",
                    "post_id": int(pid),
                    "post_title": _clean_text(title),
                    "post_url": _build_post_url(site_origin, "decks", slug),
                    "post_date": pdate,
                    "is_vs": 0,
                    "vs_number": None,
                    "deck_code": code if dbfs else None,
                    "dbfs": dbfs,
                }
            )

    # 2. Load canonical `archetype` CPT pages (hs-manacost.ru only).
    if not is_secondary:
        arch_rows = _iter_mariadb_tsv(
            mariadb_bin,
            db_name,
            f"""
            SELECT ID,
                   REPLACE(REPLACE(TO_BASE64(post_title), CHAR(13), ''), CHAR(10), ''),
                   LEFT(post_date, 10),
                   REPLACE(REPLACE(TO_BASE64(post_name), CHAR(13), ''), CHAR(10), '')
            FROM {prefix}posts
            WHERE post_type = 'archetype'
              AND post_status = 'publish'
              AND (post_password IS NULL OR post_password = '')
            """,
        )
        for row in arch_rows:
            if len(row) < 4:
                continue
            pid = row[0]
            title = _decode_b64_text(row[1])
            pdate = row[2]
            slug = _decode_b64_text(row[3])
            parsed = normalize_archetype_ru(title)
            if not parsed:
                continue
            label_ru, class_key = parsed
            entries.append(
                {
                    "label_ru": label_ru,
                    "label_key": _label_key(label_ru),
                    "class_key": class_key,
                    "source_kind": "archetype_page",
                    "post_id": int(pid),
                    "post_title": _clean_text(title),
                    "post_url": _build_post_url(site_origin, "deck-archetype", slug),
                    "post_date": pdate,
                    "is_vs": 0,
                    "vs_number": None,
                    "deck_code": None,
                    "dbfs": (),
                }
            )

    # 3. Load published, non-password-protected articles
    # (all VS/meta-reports + articles with hs_deck / su_tab / raw codes).
    post_rows = _iter_mariadb_tsv(
        mariadb_bin,
        db_name,
        f"""
        SELECT ID,
               REPLACE(REPLACE(TO_BASE64(post_title), CHAR(13), ''), CHAR(10), ''),
               LEFT(post_date, 10),
               REPLACE(REPLACE(TO_BASE64(post_name), CHAR(13), ''), CHAR(10), ''),
               REPLACE(REPLACE(TO_BASE64(post_content), CHAR(13), ''), CHAR(10), '')
        FROM {prefix}posts
        WHERE post_type = 'post'
          AND post_status = 'publish'
          AND (post_password IS NULL OR post_password = '')
          AND (
            post_title LIKE '%Vicious%'
            OR post_title LIKE '%VS%'
            OR post_title LIKE '%мета-отчет%'
            OR post_title LIKE '%мета-отчёт%'
            OR post_title LIKE '%мета отчет%'
            OR post_content LIKE '%[hs_deck%'
            OR post_content LIKE '%[su_tab%'
            OR post_content LIKE '%AAE%'
          )
        ORDER BY post_date DESC
        """,
    )

    for row in post_rows:
        if len(row) < 5:
            continue
        pid_str = row[0]
        title = _decode_b64_text(row[1])
        pdate = row[2]
        slug = _decode_b64_text(row[3])
        content_b64 = row[4]
        try:
            content = base64.b64decode(content_b64).decode("utf-8", errors="replace")
        except (ValueError, TypeError) as exc:
            print(f"warning: skipping post {pid_str} base64 error: {exc}", file=sys.stderr)
            continue
        title_clean = _clean_text(title)
        post_url = _build_post_url(site_origin, "", slug)
        vs_match = _VS_NUM_RE.search(title_clean)
        is_vs = int(
            bool(vs_match)
            or "vicious syndicate" in title_clean.lower()
            or "мета-отчет" in title_clean.lower()
            or "мета-отчёт" in title_clean.lower()
            or "мета отчет" in title_clean.lower()
        )
        # Exclude Battlegrounds & Arena meta-reports from Constructed archetype corpus.
        low_title = title_clean.lower()
        if any(
            skip in low_title
            for skip in ("полям сражений", "поля сражений", "по арене", "арены")
        ):
            continue
        vs_num = int(vs_match.group(1)) if vs_match else None
        if is_vs:
            stats["vs_reports"] += 1
        stats["articles"] += 1

        seen_in_post: set[tuple[str, str, str]] = set()
        used_deck_ids: set[str] = set()
        post_meta = (int(pid_str), title_clean, post_url, pdate, is_vs, vs_num)

        def _record_entry(
            label_ru: str,
            class_key: str,
            source_kind: str,
            code: str | None = None,
            dbfs: tuple[int, ...] = (),
            *,
            _seen: set[tuple[str, str, str]] = seen_in_post,
            _meta: tuple[int, str, str, str, int, int | None] = post_meta,
        ) -> None:
            lkey = _label_key(label_ru)
            dedup = (class_key, lkey, code or "")
            if dedup in _seen:
                return
            _seen.add(dedup)
            pid_val, p_title, p_url, p_date, p_is_vs, p_vs_num = _meta
            entries.append(
                {
                    "label_ru": label_ru,
                    "label_key": lkey,
                    "class_key": class_key,
                    "source_kind": source_kind,
                    "post_id": pid_val,
                    "post_title": p_title,
                    "post_url": p_url,
                    "post_date": p_date,
                    "is_vs": p_is_vs,
                    "vs_number": p_vs_num,
                    "deck_code": code or None,
                    "dbfs": dbfs,
                }
            )

        # 3a. [su_tab title="..."]...[/su_tab] paired with embedded [hs_deck id=...] or raw AAE...
        for tab_m in _SU_TAB_RE.finditer(content):
            tab_title = tab_m.group(1) or tab_m.group(2) or ""
            tab_body = tab_m.group(3)
            parsed = normalize_archetype_ru(tab_title)
            deck_id_m = _HS_DECK_SC_RE.search(tab_body)
            code = ""
            dbfs: tuple[int, ...] = ()
            if deck_id_m:
                did = deck_id_m.group(1)
                used_deck_ids.add(did)
                d_info = hs_decks_by_id.get(did)
                if d_info:
                    code = d_info["code"]
                    dbfs = d_info["dbfs"]
                    if not parsed:
                        parsed = normalize_archetype_ru(d_info["title"])
            if not code:
                raw_m = _RAW_DECK_RE.search(tab_body)
                if raw_m:
                    cand = raw_m.group(0)
                    dbfs = decode_deck_dbfs_pure(cand)
                    if dbfs:
                        code = cand
            if parsed:
                _record_entry(
                    parsed[0],
                    parsed[1],
                    "vs_tab" if is_vs else "article_deck",
                    code,
                    dbfs,
                )

        # 3b. Standalone [hs_deck id=...] inside the article not already inside [su_tab].
        for dm in _HS_DECK_SC_RE.finditer(content):
            did = dm.group(1)
            if did in used_deck_ids:
                continue
            d_info = hs_decks_by_id.get(did)
            if not d_info:
                continue
            parsed = normalize_archetype_ru(d_info["title"])
            if parsed:
                _record_entry(
                    parsed[0],
                    parsed[1],
                    "vs_tab" if is_vs else "article_deck",
                    d_info["code"],
                    d_info["dbfs"],
                )

        # 3c. Colored bold archetype mentions in VS & meta reports.
        if is_vs:
            for cm in _COLORED_STRONG_RE.finditer(content):
                raw_mention = cm.group(1) or cm.group(2) or ""
                parsed = normalize_archetype_ru(raw_mention)
                if parsed:
                    _record_entry(parsed[0], parsed[1], "vs_mention")
            for hm in _HEADING_RE.finditer(content):
                parsed = normalize_archetype_ru(hm.group(1))
                if parsed:
                    _record_entry(parsed[0], parsed[1], "vs_mention")

    return entries, stats


def build_corpus(
    *,
    mariadb_bin: str,
    hs_db: str,
    kld_db: str | None,
    output_path: Path,
    dry_run: bool = False,
) -> dict[str, Any]:
    hs_entries, hs_stats = _extract_from_wp_db(
        mariadb_bin, hs_db, "wp_ksoo_", "https://hs-manacost.ru", is_secondary=False
    )
    all_entries = list(hs_entries)
    vs_reports = hs_stats["vs_reports"]
    articles = hs_stats["articles"]
    decks = hs_stats["decks"]

    if kld_db:
        try:
            kld_entries, kld_stats = _extract_from_wp_db(
                mariadb_bin,
                kld_db,
                "wp_",
                "https://kolodahearthstone.com",
                is_secondary=True,
            )
            # Only add kldhs entries whose (vs_number, class_key, label_key) aren't already on hs-manacost.ru.
            existing_vs_keys = {
                (e["vs_number"], e["class_key"], e["label_key"])
                for e in hs_entries
                if e["vs_number"] is not None
            }
            existing_deck_codes = {
                (e["deck_code"], e["label_key"])
                for e in hs_entries
                if e["deck_code"]
            }
            for e in kld_entries:
                if (
                    e["vs_number"] is not None
                    and (e["vs_number"], e["class_key"], e["label_key"])
                    in existing_vs_keys
                ):
                    continue
                if e["deck_code"] and (e["deck_code"], e["label_key"]) in existing_deck_codes:
                    continue
                all_entries.append(e)
            vs_reports = max(vs_reports, kld_stats["vs_reports"])
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            print(f"warning: skipping secondary db {kld_db}: {exc}", file=sys.stderr)

    unique_labels = len({(e["class_key"], e["label_key"]) for e in all_entries})
    summary = {
        "built_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "vs_reports_count": vs_reports,
        "articles_count": articles,
        "decks_count": decks,
        "entries_count": len(all_entries),
        "unique_labels_count": unique_labels,
        "entries_with_cards": sum(1 for e in all_entries if e["dbfs"]),
    }
    if dry_run:
        return summary

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".manacost-corpus-", suffix=".sqlite3", dir=str(output_path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        conn = sqlite3.connect(str(tmp_path))
        try:
            conn.executescript(
                """
                PRAGMA journal_mode=DELETE;
                PRAGMA synchronous=OFF;
                CREATE TABLE corpus_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE corpus_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    label_ru TEXT NOT NULL,
                    label_key TEXT NOT NULL,
                    class_key TEXT NOT NULL,
                    source_kind TEXT NOT NULL,
                    post_id INTEGER,
                    post_title TEXT NOT NULL,
                    post_url TEXT NOT NULL,
                    post_date TEXT NOT NULL,
                    is_vs INTEGER NOT NULL DEFAULT 0,
                    vs_number INTEGER,
                    deck_code TEXT,
                    card_dbf_ids TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX idx_corpus_class_label ON corpus_entries(class_key, label_key);
                CREATE INDEX idx_corpus_vs ON corpus_entries(is_vs, post_date DESC);
                """
            )
            conn.executemany(
                "INSERT INTO corpus_meta(key, value) VALUES (?, ?)",
                [(k, str(v)) for k, v in summary.items()],
            )
            conn.executemany(
                """
                INSERT INTO corpus_entries (
                    label_ru, label_key, class_key, source_kind,
                    post_id, post_title, post_url, post_date,
                    is_vs, vs_number, deck_code, card_dbf_ids
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        e["label_ru"],
                        e["label_key"],
                        e["class_key"],
                        e["source_kind"],
                        e["post_id"],
                        e["post_title"],
                        e["post_url"],
                        e["post_date"],
                        e["is_vs"],
                        e["vs_number"],
                        e["deck_code"],
                        ",".join(str(d) for d in e["dbfs"]) if e["dbfs"] else "",
                    )
                    for e in all_entries
                ],
            )
            conn.commit()
            conn.execute("VACUUM")
        finally:
            conn.close()
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, output_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("/srv/hs-data-api/data/manacost-archetype-corpus.sqlite3"),
    )
    parser.add_argument("--mariadb-bin", default="mariadb")
    parser.add_argument("--hs-db", default="hsmanaco_sep1616")
    parser.add_argument("--kld-db", default="kldhs")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    summary = build_corpus(
        mariadb_bin=args.mariadb_bin,
        hs_db=args.hs_db,
        kld_db=args.kld_db or None,
        output_path=args.output,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
