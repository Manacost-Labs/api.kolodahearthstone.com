"""Read-only search over historical hs-manacost.ru articles & VS meta-reports.

Queries ``<HS_API_DATA_DIR>/manacost-archetype-corpus.sqlite3`` built by
``scripts/sync-manacost-corpus.py`` from published WordPress posts (especially the
300+ Vicious Syndicate meta-reports, canonical archetype pages, and hs_deck lists).
Supports two complementary signals:
1. Deck card-overlap matching (Dice similarity on decoded ``dbfId`` card sets in the same class).
2. Russian content-stem & transliteration matching against published editorial labels.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .archetype_auto import decode_deck_dbf_ids
from .archetype_labels import CLASS_LABELS, archetype_class, clean_name
from .config import data_dir

logger = logging.getLogger(__name__)

CORPUS_FILENAME = "manacost-archetype-corpus.sqlite3"
_ALLOWED_CORPUS_HOSTS = frozenset(
    {
        "hs-manacost.ru",
        "www.hs-manacost.ru",
        "kolodahearthstone.com",
        "www.kolodahearthstone.com",
    }
)
_CTRL_OR_WS_RE = re.compile(r"[\x00-\x20\x7f]")

_RU_WORD_RE = re.compile(r"[а-яёa-z0-9'’-]+", re.IGNORECASE)
_RU_STOP_WORDS = frozenset(
    {
        "на",
        "с",
        "со",
        "без",
        "от",
        "из",
        "по",
        "в",
        "во",
        "и",
        "для",
        "под",
        "колода",
        "колоды",
        "сборка",
        "сборки",
        "версия",
        "список",
        "стандарт",
        "вольный",
        "мета",
        "метовый",
        "новый",
        "новая",
        "лучший",
        "лучшая",
        "рыцарь",
        "смерти",
        "охотник",
        "демонов",
        "воин",
        "друид",
        "маг",
        "паладин",
        "жрец",
        "разбойник",
        "шаман",
        "чернокнижник",
        "лок",
        "дх",
        "дк",
        "хант",
        "прист",
        "рога",
        "вар",
    }
)

_EN_TRANSLIT: tuple[tuple[str, str], ...] = (
    ("shch", "щ"),
    ("sch", "щ"),
    ("zh", "ж"),
    ("ch", "ч"),
    ("sh", "ш"),
    ("th", "т"),
    ("ph", "ф"),
    ("kh", "х"),
    ("ck", "к"),
    ("qu", "кв"),
    ("oo", "у"),
    ("ee", "и"),
    ("ea", "и"),
    ("ai", "ай"),
    ("ay", "ай"),
    ("ey", "ей"),
    ("ya", "я"),
    ("yo", "йо"),
    ("yu", "ю"),
    ("ye", "е"),
    ("a", "а"),
    ("b", "б"),
    ("c", "к"),
    ("d", "д"),
    ("e", "е"),
    ("f", "ф"),
    ("g", "г"),
    ("h", "х"),
    ("i", "и"),
    ("j", "дж"),
    ("k", "к"),
    ("l", "л"),
    ("m", "м"),
    ("n", "н"),
    ("o", "о"),
    ("p", "п"),
    ("q", "к"),
    ("r", "р"),
    ("s", "с"),
    ("t", "т"),
    ("u", "у"),
    ("v", "в"),
    ("w", "в"),
    ("x", "кс"),
    ("y", "й"),
    ("z", "з"),
)

_SOURCE_WEIGHT: dict[str, float] = {
    "vs_tab": 1.30,
    "archetype_page": 1.25,
    "vs_mention": 1.15,
    "article_deck": 1.05,
    "hs_deck": 0.92,
}


def get_corpus_db_path() -> Path:
    return data_dir() / CORPUS_FILENAME


def _ru_stem(word: str) -> str:
    w = word.lower().replace("ё", "е").replace("’", "'").strip("'-")
    if len(w) <= 3:
        return w
    # Trim common Russian case/plural inflection endings gently so
    # "драконах" / "драконов" / "дракон" share stem "дракон".
    for suffix in (
        "ами",
        "ями",
        "ого",
        "его",
        "ому",
        "ему",
        "ыми",
        "ими",
        "ах",
        "ях",
        "ов",
        "ев",
        "ей",
        "ом",
        "ем",
        "ой",
        "ий",
        "ый",
        "ая",
        "яя",
        "ое",
        "ее",
        "ые",
        "ие",
        "ам",
        "ям",
        "а",
        "я",
        "у",
        "ю",
        "ы",
        "и",
        "е",
        "о",
    ):
        if len(w) - len(suffix) >= 3 and w.endswith(suffix):
            return w[: -len(suffix)]
    return w


def _extract_ru_stems(text: str) -> set[str]:
    stems: set[str] = set()
    for match in _RU_WORD_RE.finditer(text or ""):
        word = match.group(0).lower().replace("ё", "е").replace("’", "'").strip("'-")
        if len(word) < 2 or word in _RU_STOP_WORDS:
            continue
        stems.add(_ru_stem(word))
    return stems


def _transliterate_en_word(word: str) -> str:
    low = word.lower().replace("’", "'").strip("'-")
    out: list[str] = []
    idx = 0
    while idx < len(low):
        matched = False
        for src, dst in _EN_TRANSLIT:
            if low.startswith(src, idx):
                out.append(dst)
                idx += len(src)
                matched = True
                break
        if not matched:
            out.append(low[idx])
            idx += 1
    return "".join(out)


@dataclass(frozen=True)
class _CorpusLabelGroup:
    label_key: str
    label_ru: str
    class_key: str
    stems: frozenset[str]
    vs_count: int
    mentions_count: int
    latest_vs_number: int | None
    latest_date: str
    best_source_kind: str
    examples: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class _CorpusDeckEntry:
    entry_id: int
    label_key: str
    label_ru: str
    class_key: str
    source_kind: str
    is_vs: bool
    vs_number: int | None
    post_date: str
    post_title: str
    post_url: str
    card_count: int


@dataclass(frozen=True)
class _LoadedCorpus:
    identity: tuple[int, int, int]
    stats: dict[str, Any]
    labels_by_class: dict[str, tuple[_CorpusLabelGroup, ...]]
    all_labels: tuple[_CorpusLabelGroup, ...]
    label_by_key: dict[tuple[str, str], _CorpusLabelGroup]
    decks_by_id: dict[int, _CorpusDeckEntry]
    card_index: dict[tuple[str, int], tuple[int, ...]]


_CORPUS_LOCK = threading.Lock()
_LOADED_CORPUS: dict[str, _LoadedCorpus] = {}


def _file_identity(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _sanitize_corpus_url(raw_url: str | None) -> str:
    """Allow only clean HTTPS URLs pointing to owned Manacost/Koloda editorial hosts."""
    if not raw_url:
        return ""
    candidate = str(raw_url).strip()
    if not candidate or len(candidate) > 512 or _CTRL_OR_WS_RE.search(candidate):
        return ""
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return ""
    if parsed.scheme.lower() != "https":
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_CORPUS_HOSTS:
        return ""
    return candidate


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_opt_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _load_corpus(corpus_path: Path | None = None) -> _LoadedCorpus | None:
    target = (corpus_path or get_corpus_db_path()).resolve()
    ident = _file_identity(target)
    if ident is None:
        return None
    cache_key = str(target)
    with _CORPUS_LOCK:
        cached = _LOADED_CORPUS.get(cache_key)
        if cached is not None and cached.identity == ident:
            return cached

    try:
        conn = sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON")
            meta_rows = conn.execute("SELECT key, value FROM corpus_meta").fetchall()
            meta = {str(r["key"]): r["value"] for r in meta_rows}
            entries = conn.execute(
                """
                SELECT id, label_ru, label_key, class_key, source_kind,
                       post_id, post_title, post_url, post_date,
                       is_vs, vs_number, card_dbf_ids
                FROM corpus_entries
                ORDER BY is_vs DESC, post_date DESC, id DESC
                """
            ).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        logger.warning("Failed to read Manacost corpus %s: %s", target, exc)
        return None

    # Aggregate entries by (class_key, label_key) for fast text/stem matching,
    # and build inverted card index for deck overlap matching.
    grouped_raw: dict[tuple[str, str], dict[str, Any]] = {}
    decks_by_id: dict[int, _CorpusDeckEntry] = {}
    card_buckets: dict[tuple[str, int], list[int]] = defaultdict(list)

    for row in entries:
        entry_id = _safe_opt_int(row["id"])
        if entry_id is None:
            continue
        label_ru = clean_name(str(row["label_ru"] or ""))
        label_key = str(row["label_key"] or "").strip()
        class_key = str(row["class_key"] or "").strip()
        if not label_ru or not label_key or not class_key:
            continue
        source_kind = str(row["source_kind"] or "hs_deck")
        is_vs = bool(row["is_vs"])
        vs_num = _safe_opt_int(row["vs_number"])
        post_date = str(row["post_date"] or "")[:10]
        post_title = clean_name(str(row["post_title"] or ""))
        post_url = _sanitize_corpus_url(row["post_url"])

        bucket_key = (class_key, label_key)
        g = grouped_raw.get(bucket_key)
        if g is None:
            g = {
                "label_key": label_key,
                "label_ru": label_ru,
                "class_key": class_key,
                "vs_count": 0,
                "mentions_count": 0,
                "latest_vs_number": vs_num,
                "latest_date": post_date,
                "best_source_kind": source_kind,
                "best_weight": _SOURCE_WEIGHT.get(source_kind, 0.9),
                "seen_urls": set(),
                "examples": [],
            }
            grouped_raw[bucket_key] = g

        g["mentions_count"] += 1
        if is_vs:
            g["vs_count"] += 1
            if vs_num is not None and (
                g["latest_vs_number"] is None or vs_num > g["latest_vs_number"]
            ):
                g["latest_vs_number"] = vs_num
        g["latest_date"] = max(g["latest_date"], post_date)
        w = _SOURCE_WEIGHT.get(source_kind, 0.9)
        if w > g["best_weight"]:
            g["best_weight"] = w
            g["best_source_kind"] = source_kind
            g["label_ru"] = label_ru
        if post_url and post_url not in g["seen_urls"] and len(g["examples"]) < 3:
            g["seen_urls"].add(post_url)
            g["examples"].append(
                {
                    "title": post_title or label_ru,
                    "url": post_url,
                    "date": post_date,
                    "isVs": is_vs,
                    "vsNumber": vs_num,
                    "sourceKind": source_kind,
                }
            )

        raw_dbfs = str(row["card_dbf_ids"] or "").strip()
        if raw_dbfs:
            dbfs = sorted({int(tok) for tok in raw_dbfs.split(",") if tok.isdigit()})
            if len(dbfs) >= 10:
                decks_by_id[entry_id] = _CorpusDeckEntry(
                    entry_id=entry_id,
                    label_key=label_key,
                    label_ru=label_ru,
                    class_key=class_key,
                    source_kind=source_kind,
                    is_vs=is_vs,
                    vs_number=vs_num,
                    post_date=post_date,
                    post_title=post_title,
                    post_url=post_url,
                    card_count=len(dbfs),
                )
                for dbf in dbfs:
                    card_buckets[(class_key, dbf)].append(entry_id)

    labels_by_class_list: dict[str, list[_CorpusLabelGroup]] = defaultdict(list)
    label_by_key: dict[tuple[str, str], _CorpusLabelGroup] = {}
    all_labels: list[_CorpusLabelGroup] = []
    for bucket_key, g in grouped_raw.items():
        group = _CorpusLabelGroup(
            label_key=g["label_key"],
            label_ru=g["label_ru"],
            class_key=g["class_key"],
            stems=frozenset(_extract_ru_stems(g["label_ru"])),
            vs_count=g["vs_count"],
            mentions_count=g["mentions_count"],
            latest_vs_number=g["latest_vs_number"],
            latest_date=g["latest_date"],
            best_source_kind=g["best_source_kind"],
            examples=tuple(g["examples"]),
        )
        labels_by_class_list[group.class_key].append(group)
        label_by_key[bucket_key] = group
        all_labels.append(group)

    stats = {
        "available": True,
        "builtAt": meta.get("built_at"),
        "vsReports": _safe_int(meta.get("vs_reports_count")),
        "articles": _safe_int(meta.get("articles_count")),
        "decks": _safe_int(meta.get("decks_count")),
        "uniqueLabels": len(all_labels),
    }

    loaded = _LoadedCorpus(
        identity=ident,
        stats=stats,
        labels_by_class={k: tuple(v) for k, v in labels_by_class_list.items()},
        all_labels=tuple(all_labels),
        label_by_key=label_by_key,
        decks_by_id=decks_by_id,
        card_index={k: tuple(v) for k, v in card_buckets.items()},
    )
    with _CORPUS_LOCK:
        _LOADED_CORPUS[cache_key] = loaded
    return loaded


def get_corpus_stats(corpus_path: Path | None = None) -> dict[str, Any]:
    corpus = _load_corpus(corpus_path)
    if corpus is None:
        return {
            "available": False,
            "builtAt": None,
            "vsReports": 0,
            "articles": 0,
            "decks": 0,
            "uniqueLabels": 0,
        }
    return dict(corpus.stats)


def _recency_bonus(date_str: str) -> float:
    if not date_str or len(date_str) < 4:
        return 0.0
    try:
        year = int(date_str[:4])
    except ValueError:
        return 0.0
    cur_year = datetime.now(UTC).year
    if year >= cur_year:
        return 10.0
    if year == cur_year - 1:
        return 6.0
    if year == cur_year - 2:
        return 3.0
    return 0.0


def suggest_manacost_translations(
    name_en: str,
    *,
    deck_code: str | None = None,
    deck_dbf_ids: Sequence[int] | None = None,
    auto_label: str | None = None,
    extra_ru_terms: Sequence[str] | None = None,
    limit: int = 6,
    corpus_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Suggest Russian editorial translations previously used on hs-manacost.ru / VS reports."""
    corpus = _load_corpus(corpus_path)
    if corpus is None:
        return []

    cleaned_en = clean_name(name_en)
    class_key = archetype_class(cleaned_en)
    if not class_key:
        return []

    dbfs = (
        tuple(sorted({int(dbf) for dbf in deck_dbf_ids if int(dbf) > 0}))
        if deck_dbf_ids is not None
        else decode_deck_dbf_ids(deck_code)
    )

    # Candidate scores indexed by label_key.
    scores: dict[str, dict[str, Any]] = {}

    # Signal 1: Deck card-overlap against decoded Manacost / VS decks in the same class.
    if len(dbfs) >= 10:
        overlap_counts: dict[int, int] = defaultdict(int)
        for dbf in dbfs:
            for entry_id in corpus.card_index.get((class_key, int(dbf)), ()):
                overlap_counts[entry_id] += 1

        q_len = len(dbfs)
        for entry_id, shared in overlap_counts.items():
            if shared < 5:
                continue
            deck_entry = corpus.decks_by_id.get(entry_id)
            if not deck_entry:
                continue
            dice = (2.0 * shared) / (q_len + deck_entry.card_count)
            if dice < 0.38:
                continue
            src_weight = _SOURCE_WEIGHT.get(deck_entry.source_kind, 0.9)
            deck_score = (
                dice * 75.0 * src_weight
                + (12.0 if deck_entry.is_vs else 0.0)
                + _recency_bonus(deck_entry.post_date)
            )
            group = corpus.label_by_key.get((class_key, deck_entry.label_key))
            prev = scores.get(deck_entry.label_key)
            if prev is None or deck_score > prev["deck_score"]:
                scores[deck_entry.label_key] = {
                    "group": group,
                    "label_ru": group.label_ru if group else deck_entry.label_ru,
                    "deck_score": deck_score,
                    "text_score": prev["text_score"] if prev else 0.0,
                    "card_overlap": round(dice, 2),
                    "matched_deck_example": {
                        "title": deck_entry.post_title or deck_entry.label_ru,
                        "url": deck_entry.post_url,
                        "date": deck_entry.post_date,
                        "isVs": deck_entry.is_vs,
                        "vsNumber": deck_entry.vs_number,
                        "sourceKind": deck_entry.source_kind,
                    }
                    if deck_entry.post_url
                    else None,
                }

    # Signal 2: Russian stem & transliteration similarity against same-class corpus labels.
    query_stems: set[str] = set()
    if auto_label:
        query_stems.update(_extract_ru_stems(auto_label))
    for term in extra_ru_terms or ():
        query_stems.update(_extract_ru_stems(term))
    # Also add Cyrillic transliteration stems of non-class English words.
    class_words_en = {
        "demon",
        "hunter",
        "death",
        "knight",
        "dh",
        "dk",
        "priest",
        "warlock",
        "shaman",
        "rogue",
        "warrior",
        "druid",
        "mage",
        "paladin",
        "xl",
        "hl",
        "std",
        "lc",
        "jtu",
        "sou",
    }
    for raw_tok in cleaned_en.split(" "):
        low = raw_tok.lower().replace("’", "'").strip("'-")
        if len(low) >= 3 and low not in class_words_en:
            tr = _transliterate_en_word(low)
            if len(tr) >= 3:
                query_stems.add(_ru_stem(tr))

    auto_clean_key = clean_name(auto_label or "").lower().replace("ё", "е")

    if query_stems:
        for group in corpus.labels_by_class.get(class_key, ()):
            if not group.stems:
                continue
            # Exact label match with our auto_label is huge.
            exact_auto = bool(
                auto_clean_key
                and group.label_ru.lower().replace("ё", "е") == auto_clean_key
            )
            matched_stems = 0.0
            for q_stem in query_stems:
                if q_stem in group.stems:
                    matched_stems += 1.0
                elif len(q_stem) >= 4 and any(
                    (g_stem.startswith(q_stem) or q_stem.startswith(g_stem))
                    and min(len(q_stem), len(g_stem)) >= 4
                    for g_stem in group.stems
                ):
                    matched_stems += 0.75
            if matched_stems == 0.0 and not exact_auto:
                continue
            precision = matched_stems / max(1, len(group.stems))
            recall = matched_stems / max(1, len(query_stems))
            f1 = (
                (2.0 * precision * recall) / (precision + recall)
                if (precision + recall) > 0
                else 0.0
            )
            src_weight = _SOURCE_WEIGHT.get(group.best_source_kind, 0.9)
            vs_bonus = min(14.0, group.vs_count * 3.5)
            freq_bonus = min(8.0, group.mentions_count * 1.0)
            text_score = (
                (82.0 if exact_auto else f1 * 68.0) * src_weight
                + vs_bonus
                + freq_bonus
                + _recency_bonus(group.latest_date)
            )
            if text_score < 26.0:
                continue
            prev = scores.get(group.label_key)
            if prev is None:
                scores[group.label_key] = {
                    "group": group,
                    "label_ru": group.label_ru,
                    "deck_score": 0.0,
                    "text_score": text_score,
                    "card_overlap": None,
                    "matched_deck_example": None,
                }
            else:
                prev["text_score"] = max(prev["text_score"], text_score)
                if prev["group"] is None:
                    prev["group"] = group

    if not scores:
        return []

    # Rank combined results (deck overlap + text agreement gets a strong synergy boost).
    ranked: list[tuple[float, dict[str, Any]]] = []
    for item in scores.values():
        group: _CorpusLabelGroup | None = item["group"]
        d_score = float(item["deck_score"])
        t_score = float(item["text_score"])
        combined = max(d_score, t_score) + (min(d_score, t_score) * 0.35)
        confidence = min(99, max(1, round(combined)))

        if d_score >= t_score and item["card_overlap"] is not None:
            match_type = "deck_overlap"
        elif group and group.vs_count > 0:
            match_type = "vs_report"
        elif group and group.best_source_kind == "archetype_page":
            match_type = "archetype_page"
        elif group and group.best_source_kind == "article_deck":
            match_type = "article"
        else:
            match_type = "deck"

        examples: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        if item["matched_deck_example"] and item["matched_deck_example"]["url"]:
            examples.append(item["matched_deck_example"])
            seen_urls.add(item["matched_deck_example"]["url"])
        if group:
            for ex in group.examples:
                if ex["url"] not in seen_urls and len(examples) < 3:
                    seen_urls.add(ex["url"])
                    examples.append(dict(ex))

        ranked.append(
            (
                combined,
                {
                    "labelRu": item["label_ru"],
                    "score": confidence,
                    "matchType": match_type,
                    "cardOverlap": item["card_overlap"],
                    "mentionsCount": group.mentions_count if group else 1,
                    "vsCount": group.vs_count if group else 0,
                    "latestVsNumber": group.latest_vs_number if group else None,
                    "latestDate": group.latest_date if group else "",
                    "sourceKind": group.best_source_kind if group else "hs_deck",
                    "examples": examples,
                },
            )
        )

    ranked.sort(
        key=lambda pair: (
            -pair[0],
            -pair[1]["vsCount"],
            -pair[1]["mentionsCount"],
            pair[1]["labelRu"].lower(),
        )
    )
    return [entry for _score, entry in ranked[: max(1, min(limit, 12))]]


def top_manacost_hint(
    name_en: str,
    *,
    deck_code: str | None = None,
    deck_dbf_ids: Sequence[int] | None = None,
    auto_label: str | None = None,
    corpus_path: Path | None = None,
) -> dict[str, Any] | None:
    """Return a compact high-confidence hs-manacost.ru / VS hint for queue cards."""
    hits = suggest_manacost_translations(
        name_en,
        deck_code=deck_code,
        deck_dbf_ids=deck_dbf_ids,
        auto_label=auto_label,
        limit=1,
        corpus_path=corpus_path,
    )
    if not hits:
        return None
    top = hits[0]
    if top["score"] < 55:
        return None
    return {
        "labelRu": top["labelRu"],
        "score": top["score"],
        "matchType": top["matchType"],
        "vsCount": top["vsCount"],
        "latestVsNumber": top["latestVsNumber"],
        "cardOverlap": top["cardOverlap"],
        "url": top["examples"][0]["url"] if top["examples"] else None,
    }


def class_label_ru(class_key: str | None) -> str | None:
    return CLASS_LABELS.get(class_key) if class_key else None
