"""Smart auto-translation engine for Hearthstone archetypes.

Enriches the curated ``ARCHETYPE_TERMS`` engine with three live local signals:
1. Learned modifier/stem rules derived dynamically from the verified SQLite dictionary
   (manual translations override imported rows).
2. Official HearthstoneJSON ``enUS -> ruRU`` collectible card name mapping
   (exact card names and unambiguous legendary/character tokens).
3. Deck-aware card resolution: when a deck code is available, unknown English tokens
   are matched first against the exact ``enUS`` names of cards inside that deck.
"""

from __future__ import annotations

import base64
import logging
import re
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from hearthstone.deckstrings import Deck as _HsDeck
except ImportError:
    _HsDeck = None

from .archetype_labels import (
    ARCHETYPE_TERMS,
    CLASS_LABELS,
    AutoArchetypeLabel,
    _split_class,
    _words,
    auto_archetype_label,
    clean_name,
    latin_words,
)
from .config import data_dir

logger = logging.getLogger(__name__)

_RU_CLASS_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "demonhunter": (
        re.compile(r"\bохотник\s+на\s+демонов\b", re.IGNORECASE),
        re.compile(r"\bдх\b", re.IGNORECASE),
    ),
    "deathknight": (
        re.compile(r"\bрыцарь\s+смерти\b", re.IGNORECASE),
        re.compile(r"\bдк\b", re.IGNORECASE),
    ),
    "warlock": (
        re.compile(r"\bчернокнижник\b", re.IGNORECASE),
        re.compile(r"\bлок\b", re.IGNORECASE),
    ),
    "warrior": (re.compile(r"\bвоин\b", re.IGNORECASE),),
    "druid": (re.compile(r"\bдруид\b", re.IGNORECASE),),
    "hunter": (re.compile(r"\bохотник\b", re.IGNORECASE),),
    "mage": (re.compile(r"\bмаг\b", re.IGNORECASE),),
    "paladin": (re.compile(r"\bпаладин\b", re.IGNORECASE),),
    "priest": (re.compile(r"\bжрец\b", re.IGNORECASE),),
    "rogue": (re.compile(r"\bразбойник\b", re.IGNORECASE),),
    "shaman": (re.compile(r"\bшаман\b", re.IGNORECASE),),
}

_STOP_EN_TOKENS = frozenset(
    {
        "the",
        "of",
        "and",
        "in",
        "on",
        "to",
        "for",
        "with",
        "from",
        "at",
        "by",
        "a",
        "an",
        "lord",
        "king",
        "queen",
        "lady",
        "prince",
        "captain",
        "admiral",
        "archmage",
        "master",
        "high",
        "dark",
        "light",
        "shadow",
        "blood",
        "frost",
        "fire",
        "ice",
        "iron",
        "gold",
        "golden",
        "silver",
        "ancient",
        "grand",
        "great",
        "wild",
        "void",
        "soul",
        "fel",
        "holy",
        "arcane",
        "star",
        "sun",
        "moon",
        "storm",
        "flame",
        "blade",
        "guard",
        "keeper",
        "hunter",
        "knight",
        "warrior",
        "mage",
        "priest",
        "druid",
        "rogue",
        "shaman",
        "paladin",
        "warlock",
        "demon",
        "dragon",
        "beast",
        "pirate",
        "mech",
        "murloc",
        "elemental",
        "naga",
        "undead",
        "totem",
        "giant",
        "golem",
        "spirit",
        "warden",
        "herald",
        "champion",
        "weaver",
        "caller",
        "speaker",
        "seeker",
        "breaker",
        "slayer",
        "dancer",
        "singer",
        "shaper",
        "smith",
        "dealer",
        "maker",
        "rider",
        "walker",
        "watcher",
        "stalker",
        "reaver",
        "rager",
        "drake",
        "whelp",
        "hound",
        "wolf",
        "bear",
        "cat",
        "fox",
        "owl",
        "crab",
        "imp",
        "eye",
        "hand",
        "heart",
        "fang",
        "claw",
        "wing",
        "horn",
        "scale",
        "stone",
        "crystal",
        "curse",
        "secret",
        "quest",
        "spell",
        "strike",
        "blast",
        "bolt",
        "nova",
        "wave",
        "surge",
        "fury",
        "wrath",
        "pact",
        "oath",
        "mark",
        "seal",
        "rune",
        "gift",
        "blessing",
        "call",
        "touch",
        "whisper",
        "echo",
        "dream",
        "nightmare",
        "abyss",
        "rift",
        "portal",
        "well",
        "forge",
        "tower",
        "sanctum",
        "temple",
        "shrine",
        "crypt",
        "tomb",
        "pit",
        "ring",
        "crown",
        "staff",
        "wand",
        "sword",
        "axe",
        "bow",
        "shield",
        "helm",
        "cloak",
        "book",
        "tome",
        "scroll",
        "potion",
        "brew",
        "flask",
        "egg",
        "seed",
        "core",
        "spark",
        "shard",
        "orb",
        "mirror",
        "bell",
        "drum",
        "coin",
        "key",
        "map",
        "card",
        "deck",
        "game",
        "turn",
        "time",
        "fate",
        "doom",
        "death",
        "life",
        "mana",
        "power",
        "magic",
        "chaos",
        "order",
        "truth",
        "hope",
        "fear",
        "pain",
        "rage",
        "glory",
        "honor",
        "valor",
        "grace",
        "mercy",
        "might",
        "speed",
        "force",
        "ember",
        "ash",
        "mist",
        "dust",
        "sand",
        "rock",
        "mud",
        "snow",
        "rain",
        "wind",
        "sky",
        "sea",
        "deep",
        "black",
        "white",
        "red",
        "blue",
        "green",
        "purple",
        "crimson",
        "emerald",
        "amber",
        "obsidian",
        "astral",
        "cosmic",
        "eternal",
        "endless",
        "infinite",
        "final",
        "first",
        "last",
        "new",
        "old",
        "young",
        "big",
        "small",
        "tiny",
        "mini",
        "mega",
        "super",
        "ultra",
        "hyper",
        "over",
        "under",
        "pure",
        "true",
        "false",
        "mad",
        "crazy",
        "lucky",
        "happy",
        "angry",
        "hungry",
        "greedy",
        "sneaky",
        "swift",
        "quick",
        "fast",
        "slow",
        "heavy",
        "sharp",
        "cold",
        "hot",
        "warm",
        "burning",
        "blazing",
        "frozen",
        "wicked",
        "cursed",
        "blessed",
        "fallen",
        "risen",
        "lost",
        "hidden",
        "forgotten",
        "corrupted",
        "twisted",
        "shattered",
        "broken",
        "sunken",
        "living",
        "dead",
        "undying",
        "immortal",
        "mortal",
        "royal",
        "noble",
        "humble",
        "feral",
        "savage",
        "primal",
        "sacred",
        "unholy",
        "divine",
        "mighty",
        "deadly",
        "toxic",
        "venomous",
        "noxious",
        "vicious",
        "brutal",
        "cruel",
        "fierce",
        "bold",
        "brave",
        "clever",
        "wise",
        "silent",
        "inner",
        "outer",
        "double",
        "triple",
        "twin",
        "dual",
        "solo",
        "duo",
        "party",
        "crew",
        "gang",
        "pack",
        "swarm",
        "horde",
        "legion",
        "army",
        "fleet",
        "guild",
        "cult",
        "clan",
        "tribe",
        "house",
        "court",
        "council",
        "circle",
        "band",
        "troop",
        "squad",
        "team",
    }
)

_RU_GENERIC_CARD_WORDS = frozenset(
    {
        "капитан",
        "адмирал",
        "король",
        "королева",
        "принц",
        "лорд",
        "леди",
        "архимаг",
        "верховный",
        "верховная",
        "великий",
        "великая",
        "повелитель",
        "повелительница",
        "хранитель",
        "хранительница",
        "страж",
        "мастер",
        "пророк",
        "жрец",
        "жрица",
        "вождь",
        "генерал",
        "командир",
        "маршал",
        "шеф",
        "доктор",
        "профессор",
        "сэр",
        "пиратов",
        "бесов",
        "тьмы",
        "света",
        "огня",
        "льда",
        "бури",
        "войны",
        "смерти",
        "жизни",
        "сна",
        "кошмара",
        "бездны",
        "скверны",
        "крови",
        "звезд",
        "звёзд",
        "времени",
        "судьбы",
        "хаоса",
        "пылающий",
        "пылающая",
        "ледяной",
        "ледяная",
        "темный",
        "тёмный",
        "темная",
        "тёмная",
        "падший",
        "падшая",
        "древний",
        "древняя",
        "вечный",
        "вечная",
        "безумный",
        "безумная",
        "последний",
        "последняя",
        "из",
        "на",
        "в",
        "во",
        "с",
        "со",
        "и",
        "от",
        "для",
        "без",
        "под",
        "над",
    }
)

_TOKEN_CLEAN_RE = re.compile(r"[^a-z0-9'’-]+", re.IGNORECASE)
_RU_TOKEN_CLEAN_RE = re.compile(r"[^а-яё0-9'’-]+", re.IGNORECASE)
_QUALIFIER_RE = re.compile(r"\s*\([^)]*\)\s*$")


def _class_id_from_ru_class(class_name_ru: str) -> str | None:
    for cid, label in CLASS_LABELS.items():
        if label == class_name_ru:
            return cid
    return None


def _split_ru_around_class(name_ru: str, class_id: str) -> tuple[str, str] | None:
    """Split a Russian archetype name into ``(prefix, suffix)`` around its class word."""
    cleaned = _QUALIFIER_RE.sub("", clean_name(name_ru)).strip()
    if not cleaned:
        return None
    patterns = _RU_CLASS_PATTERNS.get(class_id)
    if not patterns:
        return None
    for pat in patterns:
        match = pat.search(cleaned)
        if match:
            prefix = clean_name(cleaned[: match.start()].strip(" -–—·,:"))
            suffix = clean_name(cleaned[match.end() :].strip(" -–—·,:"))
            return prefix, suffix
    return None


def learn_terms_from_rows(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, str]]:
    """Derive reusable EN-modifier -> RU prefix/suffix terms from verified dictionary rows.

    Only learns terms that are NOT already defined in ``ARCHETYPE_TERMS`` so curated
    editorial rules remain canonical, while every new manual translation immediately
    teaches the auto-translator new archetypes.
    """
    votes: dict[str, Counter[tuple[str, str]]] = defaultdict(Counter)

    for row in rows:
        name_en = clean_name(str(row.get("name_en") or row.get("nameEn") or ""))
        name_ru = clean_name(str(row.get("name_ru") or row.get("nameRu") or ""))
        if not name_en or not name_ru or latin_words(name_ru):
            continue
        tokens = _words(name_en)
        if not tokens:
            continue
        rest, class_ru, _fused = _split_class(tokens)
        if not class_ru or not rest or len(rest) > 2:
            continue
        class_id = _class_id_from_ru_class(class_ru)
        if not class_id:
            continue
        phrase = " ".join(rest)
        if phrase in ARCHETYPE_TERMS:
            continue
        # Only learn when ALL English tokens in `rest` are unknown to ARCHETYPE_TERMS
        # (prevents polluting single-word terms with composite labels like "XL Foo").
        if len(rest) == 2 and (rest[0] in ARCHETYPE_TERMS or rest[1] in ARCHETYPE_TERMS):
            continue
        split = _split_ru_around_class(name_ru, class_id)
        if not split:
            continue
        prefix, suffix = split
        if not prefix and not suffix:
            continue
        if prefix and suffix:
            # Skip ambiguous split that spans both sides of the class name.
            continue
        weight = 3 if str(row.get("source") or "") == "manual" else 1
        if prefix and len(prefix) <= 40:
            votes[phrase][("p", prefix)] += weight
        elif suffix and len(suffix) <= 50:
            votes[phrase][("s", suffix)] += weight

    learned: dict[str, dict[str, str]] = {}
    for phrase, counter in votes.items():
        if not counter:
            continue
        (slot, value), top_weight = counter.most_common(1)[0]
        total_weight = sum(counter.values())
        # Require clear majority when multiple translations exist.
        if top_weight / total_weight >= 0.6:
            learned[phrase] = {slot: value}
    return learned


def _extract_ru_character_name(en_name: str, ru_name: str, token: str) -> str | None:
    """Pick the Russian proper-noun counterpart for an English character/card token."""
    en_clean = clean_name(en_name)
    ru_clean = clean_name(ru_name)
    if not en_clean or not ru_clean or latin_words(ru_clean):
        return None
    # Single-word Russian name (e.g., "Kologarn" -> "Кологарн", "Fyrakk" -> "Фиракк").
    ru_parts = [p for p in ru_clean.split(" ") if p]
    if len(ru_parts) == 1:
        return ru_clean.strip(",.:;!?")
    # Two-word legendary like "Captain Hooktusk" -> "Капитан Кривоклык"
    # or "Fyrakk the Blazing" -> "Фиракк Пылающий": pick the non-generic capitalized word.
    candidates = [
        p.strip(",.:;!?«»\"'")
        for p in ru_parts
        if p.strip(",.:;!?«»\"'").lower() not in _RU_GENERIC_CARD_WORDS
    ]
    if len(candidates) == 1 and len(candidates[0]) >= 3:
        return candidates[0]
    # If the English token is the first word (e.g. "Fyrakk the Blazing") and Russian first word
    # is capitalized and non-generic ("Фиракк"), take the first word.
    en_first = _TOKEN_CLEAN_RE.sub("", en_clean.split(" ")[0]).lower().replace("’", "'")
    if en_first == token and candidates:
        first_ru = ru_parts[0].strip(",.:;!?«»\"'")
        if first_ru.lower() not in _RU_GENERIC_CARD_WORDS and len(first_ru) >= 3:
            return first_ru
    # If the English token is the last word (e.g. "Captain Hooktusk"), take last non-generic word.
    en_last = _TOKEN_CLEAN_RE.sub("", en_clean.split(" ")[-1]).lower().replace("’", "'")
    if en_last == token and candidates:
        last_ru = ru_parts[-1].strip(",.:;!?«»\"'")
        if last_ru.lower() not in _RU_GENERIC_CARD_WORDS and len(last_ru) >= 3:
            return last_ru
    return None


def _path_identity(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


class HearthstoneCardResolver:
    """Lazy collectible-card ``enUS -> ruRU`` resolver backed by HearthstoneJSON cache."""

    _MISS_RETRY_SECONDS = 5.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded = False
        self._loaded_identity: (
            tuple[Path, tuple[int, int, int], Path, tuple[int, int, int]] | None
        ) = None
        self._last_miss_at = 0.0
        self._last_miss_ident: (
            tuple[Path, tuple[int, int, int], Path, tuple[int, int, int]] | None
        ) = None
        self._by_dbf: dict[int, tuple[str, str, str]] = {}
        self._exact_en: dict[str, str] = {}
        self._legendary_token: dict[str, str] = {}

    def reset(self) -> None:
        """Clear cached card indexes (primarily for tests)."""
        with self._lock:
            self._loaded = False
            self._loaded_identity = None
            self._last_miss_at = 0.0
            self._last_miss_ident = None
            self._by_dbf = {}
            self._exact_en = {}
            self._legendary_token = {}

    def _snapshot(
        self,
    ) -> tuple[dict[int, tuple[str, str, str]], dict[str, str], dict[str, str]]:
        # Respect direct in-memory test stubs that pre-populate dicts with _loaded=True.
        if self._loaded and self._loaded_identity is None:
            return self._by_dbf, self._exact_en, self._legendary_token

        base = data_dir()
        en_path = (base / "hearthstonejson.cards.enUS.json").resolve()
        ru_path = (base / "hearthstonejson.cards.ruRU.json").resolve()
        en_ident = _path_identity(en_path)
        ru_ident = _path_identity(ru_path)
        if en_ident is None or ru_ident is None:
            now = time.monotonic()
            with self._lock:
                self._last_miss_at = now
                return self._by_dbf, self._exact_en, self._legendary_token

        cur_ident = (en_path, en_ident, ru_path, ru_ident)
        if self._loaded and self._loaded_identity == cur_ident:
            return self._by_dbf, self._exact_en, self._legendary_token

        with self._lock:
            if self._loaded and self._loaded_identity is None:
                return self._by_dbf, self._exact_en, self._legendary_token
            if self._loaded and self._loaded_identity == cur_ident:
                return self._by_dbf, self._exact_en, self._legendary_token
            if (
                self._last_miss_at
                and self._last_miss_ident == cur_ident
                and (time.monotonic() - self._last_miss_at) < self._MISS_RETRY_SECONDS
            ):
                return self._by_dbf, self._exact_en, self._legendary_token

            try:
                from .cards_index import _read_cache_file

                en_payload = _read_cache_file(en_path)
                ru_payload = _read_cache_file(ru_path)
                if not en_payload or not ru_payload:
                    self._last_miss_at = time.monotonic()
                    self._last_miss_ident = cur_ident
                    return self._by_dbf, self._exact_en, self._legendary_token

                by_dbf: dict[int, tuple[str, str, str]] = {}
                exact_en: dict[str, str] = {}
                legendary_token: dict[str, str] = {}

                ru_by_dbf: dict[int, str] = {}
                for card in ru_payload["cards"]:
                    dbf = card.get("dbfId")
                    name = card.get("name")
                    if dbf is not None and isinstance(name, str) and name.strip():
                        ru_by_dbf[int(dbf)] = clean_name(name)

                token_votes: dict[str, Counter[str]] = defaultdict(Counter)
                for card in en_payload["cards"]:
                    if not card.get("collectible"):
                        continue
                    dbf = card.get("dbfId")
                    en_name = card.get("name")
                    if dbf is None or not isinstance(en_name, str) or not en_name.strip():
                        continue
                    dbf_int = int(dbf)
                    ru_name = ru_by_dbf.get(dbf_int)
                    if not ru_name or latin_words(ru_name):
                        continue
                    en_clean = clean_name(en_name)
                    rarity = str(card.get("rarity") or "").upper()
                    by_dbf[dbf_int] = (en_clean, ru_name, rarity)

                    en_key = en_clean.lower().replace("’", "'")
                    # Exact collectible card match (prefer single/short Russian names).
                    if len(ru_name) <= 36:
                        prev = exact_en.get(en_key)
                        if prev is None or rarity == "LEGENDARY":
                            exact_en[en_key] = ru_name

                    if rarity == "LEGENDARY":
                        for raw_tok in en_clean.split(" "):
                            tok = _TOKEN_CLEAN_RE.sub("", raw_tok).lower().replace("’", "'")
                            if (
                                len(tok) < 4
                                or tok in _STOP_EN_TOKENS
                                or tok in ARCHETYPE_TERMS
                            ):
                                continue
                            short_ru = _extract_ru_character_name(en_clean, ru_name, tok)
                            if short_ru:
                                token_votes[tok][short_ru] += 1

                for tok, counter in token_votes.items():
                    best_ru, top_cnt = counter.most_common(1)[0]
                    total = sum(counter.values())
                    if top_cnt / total >= 0.65:
                        legendary_token[tok] = best_ru

                # Publish fully populated dicts before flipping loaded identity/flag.
                self._by_dbf = by_dbf
                self._exact_en = exact_en
                self._legendary_token = legendary_token
                self._loaded_identity = cur_ident
                self._last_miss_at = 0.0
                self._last_miss_ident = None
                self._loaded = True
            except Exception as exc:  # noqa: BLE001 - optional enrichment must never crash
                self._last_miss_at = time.monotonic()
                self._last_miss_ident = cur_ident
                logger.debug("HearthstoneJSON card resolver unavailable: %s", exc)
            return self._by_dbf, self._exact_en, self._legendary_token

    def resolve_phrase(
        self,
        phrase: str,
        *,
        deck_dbf_ids: Sequence[int] | None = None,
    ) -> tuple[dict[str, str], str, str] | None:
        """Resolve an English phrase via deck cards first, then global HearthstoneJSON.

        Returns ``(term_dict, source_kind, card_label_ru)`` or ``None``.
        """
        by_dbf, exact_en, legendary_token = self._snapshot()
        norm = clean_name(phrase).lower().replace("’", "'")
        if not norm or norm in _STOP_EN_TOKENS:
            return None

        # 1. Deck-aware resolution: highest precision because we know the card is in the deck.
        if deck_dbf_ids and by_dbf:
            for dbf in deck_dbf_ids:
                meta = by_dbf.get(int(dbf))
                if not meta:
                    continue
                en_card, ru_card, rarity = meta
                en_low = en_card.lower().replace("’", "'")
                if en_low == norm:
                    short = (
                        _extract_ru_character_name(en_card, ru_card, norm)
                        if rarity == "LEGENDARY"
                        else None
                    ) or ru_card
                    return {"p": short}, "deck_card", ru_card
                if " " not in norm and len(norm) >= 3:
                    card_tokens = [
                        _TOKEN_CLEAN_RE.sub("", part).lower().replace("’", "'")
                        for part in en_card.split(" ")
                    ]
                    if norm in card_tokens:
                        short = _extract_ru_character_name(en_card, ru_card, norm)
                        if short:
                            return {"p": short}, "deck_card", ru_card

        # 2. Global exact collectible card name (prefer proper nouns / short titles).
        exact = exact_en.get(norm)
        if exact and len(exact.split(" ")) <= 2:
            return {"p": exact}, "hsjson_card", exact

        # 3. Unambiguous Legendary character token (e.g. "hooktusk" -> "Кривоклык").
        if " " not in norm:
            tok = legendary_token.get(norm)
            if tok:
                return {"p": tok}, "hsjson_legendary", tok

        return None

    def card_names_for_deck(self, deck_dbf_ids: Sequence[int]) -> list[dict[str, str]]:
        by_dbf, _exact_en, _legendary_token = self._snapshot()
        out: list[dict[str, str]] = []
        for dbf in deck_dbf_ids:
            meta = by_dbf.get(int(dbf))
            if meta:
                out.append({"en": meta[0], "ru": meta[1], "rarity": meta[2]})
        return out


_DEFAULT_CARD_RESOLVER = HearthstoneCardResolver()


def default_card_resolver() -> HearthstoneCardResolver:
    return _DEFAULT_CARD_RESOLVER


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


def decode_deck_dbf_ids(deck_code: str | None) -> tuple[int, ...]:
    if not deck_code or not deck_code.strip():
        return ()
    cleaned = deck_code.strip()
    if len(cleaned) > 320:
        return ()
    if _HsDeck is not None:
        try:
            deck = _HsDeck.from_deckstring(cleaned)
            return tuple(sorted({int(dbf_id) for dbf_id, _count in deck.get_dbf_id_list()}))
        except Exception:  # noqa: BLE001 - malformed deck codes simply skip deck enrichment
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
    except Exception:  # noqa: BLE001 - malformed deck codes simply skip deck enrichment
        return ()


@dataclass(frozen=True)
class SmartAutoResult:
    label: str
    complete: bool
    unknown: tuple[str, ...]
    sources: tuple[str, ...]
    resolved_terms: tuple[dict[str, str], ...]


def auto_translate_smart(
    name: str,
    *,
    learned_terms: Mapping[str, Mapping[str, str]] | None = None,
    deck_code: str | None = None,
    deck_dbf_ids: Sequence[int] | None = None,
    card_resolver: HearthstoneCardResolver | None = None,
) -> SmartAutoResult | None:
    """Run the upgraded multi-source auto-translator with provenance metadata."""
    resolver = card_resolver if card_resolver is not None else _DEFAULT_CARD_RESOLVER
    dbfs = tuple(deck_dbf_ids) if deck_dbf_ids is not None else decode_deck_dbf_ids(deck_code)
    sources_used: list[str] = []
    resolved_terms: list[dict[str, str]] = []

    def _resolve_term(phrase: str) -> Mapping[str, str] | None:
        if learned_terms:
            hit = learned_terms.get(phrase)
            if hit:
                if "dictionary" not in sources_used:
                    sources_used.append("dictionary")
                ru_val = hit.get("p") or hit.get("s") or hit.get("q") or ""
                resolved_terms.append({"en": phrase, "ru": ru_val, "source": "dictionary"})
                return hit
        card_hit = resolver.resolve_phrase(phrase, deck_dbf_ids=dbfs or None)
        if card_hit:
            term_dict, src_kind, card_ru = card_hit
            if src_kind not in sources_used:
                sources_used.append(src_kind)
            ru_val = term_dict.get("p") or term_dict.get("s") or card_ru
            resolved_terms.append(
                {"en": phrase, "ru": ru_val, "source": src_kind, "card": card_ru}
            )
            return term_dict
        return None

    auto: AutoArchetypeLabel | None = auto_archetype_label(
        name, term_resolver=_resolve_term
    )
    if auto is None:
        return None
    if not sources_used:
        sources_used.append("rules")
    return SmartAutoResult(
        label=auto.label,
        complete=len(auto.unknown) == 0,
        unknown=auto.unknown,
        sources=tuple(sources_used),
        resolved_terms=tuple(resolved_terms),
    )


def make_term_resolver(
    learned_terms: Mapping[str, Mapping[str, str]] | None = None,
    *,
    deck_dbf_ids: Sequence[int] | None = None,
    card_resolver: HearthstoneCardResolver | None = None,
) -> Callable[[str], Mapping[str, str] | None]:
    resolver = card_resolver if card_resolver is not None else _DEFAULT_CARD_RESOLVER

    def _resolve(phrase: str) -> Mapping[str, str] | None:
        if learned_terms:
            hit = learned_terms.get(phrase)
            if hit:
                return hit
        card_hit = resolver.resolve_phrase(phrase, deck_dbf_ids=deck_dbf_ids)
        return card_hit[0] if card_hit else None

    return _resolve
