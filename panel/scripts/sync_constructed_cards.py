#!/opt/wiki-hs-parser/.venv/bin/python
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pymysql
from pymysql.cursors import DictCursor
from catalog_card_text import repair_texts
from blizzard_card_metadata import reference_cards

APP_ROOT = Path(__file__).resolve().parents[1]
HSJ_RU_URL = "https://api.hearthstonejson.com/v1/latest/ruRU/cards.json"
HSJ_EN_URL = "https://api.hearthstonejson.com/v1/latest/enUS/cards.json"

# Blizzard can lag behind a freshly released balance patch. Keep both text and
# rendered-image corrections narrowly scoped and self-expiring: they apply only
# while the provider still exposes the exact known pre-patch value.
PATCH_TEXT_OVERRIDES: dict[str, dict[str, dict[str, str]]] = {
    "JAIL_733": {
        "en": {
            "old_marker": "Battlecry and Deathrattle:",
            "text": "<b>Taunt</b> <b>Deathrattle:</b> Get a Void Soul.",
        },
        "ru": {
            "old_marker": "Боевой клич и предсмертный хрип:",
            "text": "<b>Провокация</b>. <b>Предсмертный хрип:</b> вы получаете «Душу Бездны».",
        },
    },
}
PATCH_IMAGE_OVERRIDES: dict[str, dict[str, str]] = {
    "JAIL_733": {
        "stale_url": "https://d15f34w2p8l1cc.cloudfront.net/hearthstone/c1d2c0af640c1c3cb4a580021cbc662ecf8510e469a04c265eeca2831a5c70b0.png",
        "image_url": "https://art.hearthstonejson.com/v1/render/latest/ruRU/512x/JAIL_733.png",
    },
    # Patch 37.2.2 (2026-12-10): Blizzard still serves the pre-patch renders
    # (9 mana; 2/2 Elementals) while HearthstoneJSON ruRU already shows the
    # new values. TIME_713 is not listed: no post-patch ruRU render exists yet.
    "BE_009": {
        "stale_url": "https://d15f34w2p8l1cc.cloudfront.net/hearthstone/4ea5961fe327c5431b256a3d746c390f73a97b79f4959c39c51b915616dadbe0.png",
        "image_url": "https://art.hearthstonejson.com/v1/render/latest/ruRU/512x/BE_009.png",
    },
    "BE_349": {
        "stale_url": "https://d15f34w2p8l1cc.cloudfront.net/hearthstone/420dacbde961920a72f19a4e37080fdd2ae4a326cda67b1bca2118d058c754c1.png",
        "image_url": "https://art.hearthstonejson.com/v1/render/latest/ruRU/512x/BE_349.png",
    },
}
# Event rewards are playable before Hearthstone's Game Data API delivers them,
# while HearthstoneJSON already has them. The list is explicit so that unrelated
# or retired HearthstoneJSON records can never leak into a live format. It needs
# no end date: see hsj_format_fallback_cards(). An ID may be deleted from here
# once Blizzard delivers the card.
HSJ_FORMAT_FALLBACK_IDS = {
    "BE_EVENT_104",
    "BE_EVENT_105",
    "BE_EVENT_106",
    "BE_EVENT_107",
    "BE_EVENT_108",
}
# Cards of these HearthstoneJSON sets do not show that an expansion is in a
# format: Core reprints may keep the ID of a rotated expansion (TTN_851).
NON_EXPANSION_SETS = {"CORE", "EVENT"}
SOURCE = "blizzard"
REVEAL_SOURCE = "blizzard_card_library"
REVEAL_SET_SLUG = "reign-of-the-black-empire"
REVEAL_SET_ID = 1994
REVEAL_SET_CODE = "BE"
REVEAL_IMAGE_HOSTS = {"d15f34w2p8l1cc.cloudfront.net", "hearthstone.blizzard.com"}
# A normal sync removes a handful of cards; only a reviewed rotation removes more.
MASS_REMOVAL_MIN_CARDS = 25
MASS_REMOVAL_MAX_SHARE = 0.05


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def stable_hash(value: Any) -> str:
    return hashlib.sha256(json_dump(value).encode("utf-8")).hexdigest()


def load_php_config() -> dict[str, Any]:
    code = f"echo json_encode(require {json.dumps(str(APP_ROOT / 'config.php'))}, JSON_UNESCAPED_SLASHES);"
    output = subprocess.check_output(["php", "-r", code], text=True)
    config = json.loads(output)
    if not isinstance(config, dict) or "db" not in config:
        raise RuntimeError("config.php does not contain db settings")
    return config


def parse_mysql_dsn(dsn: str) -> dict[str, str]:
    if not dsn.startswith("mysql:"):
        raise RuntimeError(f"Unsupported DSN: {dsn}")
    parts: dict[str, str] = {}
    for part in dsn[len("mysql:") :].split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            parts[key] = value
    return parts


def connect_db(config: dict[str, Any]):
    db = config["db"]
    dsn = parse_mysql_dsn(str(db["dsn"]))
    kwargs: dict[str, Any] = {
        "host": dsn.get("host", "localhost"),
        "user": db["user"],
        "password": db["password"],
        "database": dsn.get("dbname"),
        "charset": dsn.get("charset", "utf8mb4"),
        "cursorclass": DictCursor,
        "autocommit": False,
    }
    if dsn.get("unix_socket"):
        kwargs.pop("host", None)
        kwargs["unix_socket"] = dsn["unix_socket"]
    if dsn.get("port"):
        kwargs["port"] = int(dsn["port"])
    return pymysql.connect(**kwargs)


def http_json(url: str, headers: dict[str, str] | None = None, data: bytes | None = None) -> Any:
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "User-Agent": "db.kolodahs.ru-constructed-sync/1.0",
            "Accept": "application/json",
            **(headers or {}),
        },
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.load(resp)


def blizzard_token() -> tuple[str, str]:
    client_id = os.getenv("BLIZZARD_CLIENT_ID", "")
    client_secret = os.getenv("BLIZZARD_CLIENT_SECRET", "")
    region = os.getenv("BLIZZARD_REGION", "us")
    if not client_id or not client_secret:
        raise RuntimeError("BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET are required")
    token = http_json(
        "https://oauth.battle.net/token",
        headers={"Authorization": "Basic " + base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()},
        data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
    )
    access_token = token.get("access_token") if isinstance(token, dict) else None
    if not access_token:
        raise RuntimeError("Blizzard token response does not contain access_token")
    return region, str(access_token)


def fetch_blizzard_cards(format_slug: str, locale: str, region: str, token: str) -> dict[int, dict[str, Any]]:
    # The result decides which cards stay in a format, so a malformed or short
    # response must fail the run instead of looking like a smaller card pool.
    page = 1
    result: dict[int, dict[str, Any]] = {}
    expected_count: int | None = None
    expected_pages: int | None = None
    while True:
        url = "https://" + region + ".api.blizzard.com/hearthstone/cards?" + urllib.parse.urlencode(
            {
                "locale": locale,
                "gameMode": "constructed",
                "set": format_slug,
                "pageSize": 500,
                "page": page,
            }
        )
        data = http_json(url, headers={"Authorization": "Bearer " + token})
        if not isinstance(data, dict) or not isinstance(data.get("cards"), list):
            raise RuntimeError(f"Blizzard {format_slug}/{locale} page {page} has no card list")
        count, pages = data.get("cardCount"), data.get("pageCount")
        if (type(pages) is not int or pages < 1
                or count is not None and (type(count) is not int or count < 0)
                or expected_pages is not None and pages != expected_pages
                or expected_count is not None and count != expected_count):
            raise RuntimeError(f"Blizzard {format_slug}/{locale} pagination is invalid on page {page}")
        expected_count, expected_pages = count, pages
        for card in data["cards"]:
            if isinstance(card, dict) and card.get("id") is not None:
                result[int(card["id"])] = card
        if page >= pages:
            break
        page += 1
    if expected_count is not None:
        # Tolerate a few duplicates or hidden rows, but never a missing page.
        tolerance = max(5, expected_count // 50)
        if len(result) < expected_count - tolerance:
            raise RuntimeError(
                f"Blizzard {format_slug}/{locale} returned {len(result)} of {expected_count} cards"
            )
    return result


def fetch_official_reveals(locale: str) -> dict[int, dict[str, Any]]:
    paths = {"en_US": "en-us", "ru_RU": "ru-ru"}
    if locale not in paths:
        raise ValueError(f"Unsupported reveal locale: {locale}")
    result: dict[int, dict[str, Any]] = {}
    expected_count: int | None = None
    expected_pages: int | None = None
    page = 1
    while True:
        query = urllib.parse.urlencode({
            "class": "all",
            "pageSize": 450,
            "set": REVEAL_SET_SLUG,
            "sort": "dateadded:desc,name:asc,classes:asc",
            "locale": locale,
            "page": page,
        })
        url = f"https://hearthstone.blizzard.com/{paths[locale]}/api/cards?{query}"
        payload = http_json(url)
        if not isinstance(payload, dict):
            raise TypeError("Official reveal response is not an object")
        count, pages, actual_page = (payload.get(key) for key in ("cardCount", "pageCount", "page"))
        if (type(count) is not int or not 1 <= count <= 1000
                or type(pages) is not int or not 1 <= pages <= 5
                or type(actual_page) is not int or actual_page != page
                or not isinstance(payload.get("cards"), list)
                or expected_count is not None and count != expected_count
                or expected_pages is not None and pages != expected_pages):
            raise RuntimeError("Official reveal pagination is invalid")
        expected_count, expected_pages = count, pages
        for card in payload["cards"]:
            if not isinstance(card, dict) or type(card.get("id")) is not int or card["id"] <= 0:
                raise RuntimeError("Official reveal card identity is invalid")
            if card.get("cardSetId") != REVEAL_SET_ID or card.get("collectible") != 1:
                raise RuntimeError("Official reveal response contains a card outside the collectible expansion")
            for field, limit in (("name", 255), ("text", 20_000), ("flavorText", 20_000)):
                value = card.get(field)
                if value is not None and (not isinstance(value, str) or len(value) > limit):
                    raise RuntimeError(f"Official reveal {field} is invalid")
            if card["id"] in result:
                raise RuntimeError("Official reveal response contains duplicate cards")
            result[card["id"]] = card
        if page >= pages:
            break
        page += 1
    if len(result) != expected_count:
        raise RuntimeError("Official reveal response is incomplete")
    return result


def fetch_metadata_reference_cards(region: str, token: str) -> list[dict[str, Any]]:
    url = f"https://{region}.api.blizzard.com/hearthstone/metadata?locale=en_US"
    metadata = http_json(url, headers={"Authorization": "Bearer " + token})
    if not isinstance(metadata, dict):
        raise ValueError("Invalid Blizzard metadata response")
    return reference_cards(metadata)


def safe_reveal_image(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 512:
        return None
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme != "https" or parsed.hostname not in REVEAL_IMAGE_HOSTS or parsed.username or parsed.password:
        return None
    return value


def make_reveal_card(
    dbf: int,
    ru: dict[str, Any] | None,
    en: dict[str, Any] | None,
    standard_cards: list[dict[str, Any]],
    hsj_ru: dict[int, dict[str, Any]],
    hsj_en: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    if not ru and not en:
        raise ValueError("Reveal card needs at least one locale")
    fallback = ru or en or {}
    ru_card = dict(ru or {**fallback, "name": None, "text": None, "flavorText": None})
    en_card = dict(en) if en else None
    ru_card["cardSet"] = {"id": REVEAL_SET_ID, "slug": REVEAL_SET_CODE}
    for card in (ru_card, en_card):
        if card:
            for field in ("image", "imageGold", "cropImage"):
                card[field] = safe_reveal_image(card.get(field))
    for key in ("class", "cardType", "rarity", "minionType", "spellSchool"):
        id_key = f"{key}Id"
        if ru_card.get(key) or ru_card.get(id_key) is None:
            continue
        ru_card[key] = next((
            value for row in standard_cards
            if isinstance(value := row.get(key), dict) and value.get("id") == ru_card[id_key]
        ), None)
    for card in (ru_card, en_card):
        if card and isinstance(card.get("text"), str):
            card["text"] = re.sub(r"\s*~GAMEPLAY ASPROXY [A-Z]{1,5} \d+\s*$", "", card["text"])
    # HearthstoneJSON may know unrevealed rules and art; use its ID only.
    ids = {
        row.get("id") for row in (hsj_ru.get(dbf), hsj_en.get(dbf))
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    canonical_id = next(iter(ids)) if len(ids) == 1 else None
    if not canonical_id or not re.fullmatch(r"[A-Za-z0-9_]{2,64}", canonical_id):
        canonical_id = None
    id_only = {"id": canonical_id} if canonical_id else None
    normalized = normalize_card(dbf, ru_card, en_card, id_only, id_only)
    normalized["image_url"] = localized_text(ru_card.get("image") or (en_card or {}).get("image"))
    normalized["source"] = REVEAL_SOURCE
    return normalized


def preserve_preview_fields(card: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    merged = dict(card)
    for key, value in card.items():
        if key in {"card_id", "dbf", "source", "source_payload", "source_hash"}:
            continue
        if value is None or value == "" or value == []:
            prior = previous.get(key)
            if key in {"multi_class_json", "mechanics_json", "referenced_tags_json", "keyword_ids_json"} and isinstance(prior, str):
                try:
                    prior = json.loads(prior)
                except json.JSONDecodeError:
                    continue
            if prior is not None and prior != "" and prior != []:
                merged[key] = prior
    return merged


def fetch_hsj(url: str) -> dict[int, dict[str, Any]]:
    cards = http_json(url)
    result: dict[int, dict[str, Any]] = {}
    for card in cards if isinstance(cards, list) else []:
        if isinstance(card, dict) and card.get("dbfId") is not None:
            result[int(card["dbfId"])] = card
    return result


def id_prefix(card_id: Any) -> str:
    return str(card_id or "").split("_", 1)[0]


def hsj_format_fallback_cards(
    hsj_ru: dict[int, dict[str, Any]],
    hsj_en: dict[int, dict[str, Any]],
    blizzard_dbfs: set[int],
) -> list[dict[str, Any]]:
    """Return the listed event cards that Blizzard does not deliver in a format yet.

    ``blizzard_dbfs`` is Blizzard's own answer for that format. An event card is
    legal as long as its expansion, so the fallback holds only while that answer
    has expansion cards with the same ID prefix (BE_EVENT_106 needs a BE_ card).
    It ends by itself when the expansion leaves Standard.
    """
    expansion_prefixes = {
        id_prefix(card.get("id")) for dbf in blizzard_dbfs
        if (card := hsj_ru.get(dbf)) and card.get("set") not in NON_EXPANSION_SETS
    }
    rows: list[dict[str, Any]] = []
    for dbf, ru in hsj_ru.items():
        card_id = str(ru.get("id") or "")
        if dbf in blizzard_dbfs or card_id not in HSJ_FORMAT_FALLBACK_IDS or ru.get("collectible") is not True:
            continue
        if id_prefix(card_id) not in expansion_prefixes:
            continue
        en = hsj_en.get(dbf)
        if not en or str(en.get("id") or "") != card_id:
            continue
        rows.append({"id": card_id, "dbf": dbf, "ru": ru, "en": en})
    return sorted(rows, key=lambda row: str(row["id"]))


def nested_slug(value: Any) -> str | None:
    if isinstance(value, dict):
        return str(value.get("slug") or value.get("name") or "") or None
    if value is None:
        return None
    return str(value)


def nested_id(value: Any) -> int | None:
    if isinstance(value, dict) and value.get("id") is not None:
        return int(value["id"])
    return None


def localized_text(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def patch_text(card_id: str, locale: str, value: Any) -> tuple[str | None, dict[str, str] | None]:
    """Correct known just-released text only while the provider is still stale."""
    normalized = localized_text(value)
    override = PATCH_TEXT_OVERRIDES.get(card_id, {}).get(locale)
    if not override or not normalized:
        return normalized, None
    if override["old_marker"].casefold() not in normalized.casefold():
        return normalized, None
    return override["text"], override


def patch_image(card_id: str, value: Any) -> tuple[str | None, dict[str, str] | None]:
    """Replace an exact stale localized render until Blizzard changes its URL."""
    normalized = localized_text(value)
    override = PATCH_IMAGE_OVERRIDES.get(card_id)
    if not override or normalized != override["stale_url"]:
        return normalized, None
    return override["image_url"], override


def normalize_card(dbf: int, ru: dict[str, Any], en: dict[str, Any] | None, hsj_ru: dict[str, Any] | None, hsj_en: dict[str, Any] | None) -> dict[str, Any]:
    def game_stat(field: str, blizzard_field: str | None = None):
        # The collection API may retain pre-patch numbers while the current
        # game-data snapshot has already advanced. Keep zero-valued statistics.
        for card in (hsj_ru or {}, hsj_en or {}):
            value = card.get(field)
            if type(value) is int:
                return value
        return ru.get(blizzard_field or field)

    card_id = str((hsj_ru or hsj_en or {}).get("id") or f"blizzard:{dbf}")
    text_ru, patch_ru = patch_text(card_id, "ru", ru.get("text") or (hsj_ru or {}).get("text"))
    text_en, patch_en = patch_text(card_id, "en", (en or {}).get("text") or (hsj_en or {}).get("text"))
    text_ru, text_en, text_repair = repair_texts(
        card_id, text_ru, text_en, (hsj_ru or {}).get("text"), (hsj_en or {}).get("text"),
    )
    fallback_render = (
        f"https://art.hearthstonejson.com/v1/render/latest/ruRU/512x/{urllib.parse.quote(card_id, safe='')}.png"
        if hsj_ru or hsj_en
        else None
    )
    image_url, patch_image_override = patch_image(card_id, ru.get("image") or fallback_render)
    card_set = ru.get("cardSet") if isinstance(ru.get("cardSet"), dict) else {}
    card_type = ru.get("cardType") if isinstance(ru.get("cardType"), dict) else {}
    rarity = ru.get("rarity") if isinstance(ru.get("rarity"), dict) else {}
    card_class = ru.get("class") if isinstance(ru.get("class"), dict) else {}
    minion_type = ru.get("minionType") if isinstance(ru.get("minionType"), dict) else {}
    spell_school = ru.get("spellSchool") if isinstance(ru.get("spellSchool"), dict) else {}
    payload = {
        "blizzard_ru": ru,
        "blizzard_en": en,
        "hsj_ru": hsj_ru,
        "hsj_en": hsj_en,
        "patch_text_override": {key: value for key, value in (("ru", patch_ru), ("en", patch_en)) if value},
        **({"text_repair": text_repair} if text_repair else {}),
        "patch_image_override": patch_image_override,
    }
    return {
        "card_id": card_id,
        "dbf": dbf,
        "slug": ru.get("slug") or (en or {}).get("slug"),
        "collectible": 1 if (ru.get("collectible") not in (False, 0) and (hsj_ru or {}).get("collectible") not in (False, 0)) else 0,
        "name_ru": localized_text(ru.get("name") or (hsj_ru or {}).get("name")),
        "name_en": localized_text((en or {}).get("name") or (hsj_en or {}).get("name")),
        "text_ru": text_ru,
        "text_en": text_en,
        "flavor_ru": localized_text(ru.get("flavorText") or (hsj_ru or {}).get("flavor")),
        "flavor_en": localized_text((en or {}).get("flavorText") or (hsj_en or {}).get("flavor")),
        "card_set": REVEAL_SET_CODE if nested_id(card_set) == REVEAL_SET_ID or ru.get("cardSetId") == REVEAL_SET_ID else nested_slug(card_set) or (hsj_ru or hsj_en or {}).get("set"),
        "card_set_id": nested_id(card_set) or ru.get("cardSetId"),
        "card_type": nested_slug(card_type) or (hsj_ru or hsj_en or {}).get("type"),
        "card_type_id": nested_id(card_type) or ru.get("cardTypeId"),
        "rarity": nested_slug(rarity) or (hsj_ru or hsj_en or {}).get("rarity"),
        "rarity_id": nested_id(rarity) or ru.get("rarityId"),
        "class_slug": nested_slug(card_class) or (hsj_ru or hsj_en or {}).get("cardClass"),
        "class_id": nested_id(card_class) or ru.get("classId"),
        "multi_class_json": ru.get("multiClassIds") or (hsj_ru or hsj_en or {}).get("classes") or [],
        "minion_type": nested_slug(minion_type) or (hsj_ru or hsj_en or {}).get("race"),
        "minion_type_id": nested_id(minion_type) or ru.get("minionTypeId"),
        "spell_school": nested_slug(spell_school) or (hsj_ru or hsj_en or {}).get("spellSchool"),
        "spell_school_id": nested_id(spell_school) or ru.get("spellSchoolId"),
        "mana_cost": game_stat("cost", "manaCost"),
        "attack": game_stat("attack"),
        "health": game_stat("health"),
        "durability": game_stat("durability"),
        "armor": game_stat("armor"),
        "artist": ru.get("artistName") or (hsj_ru or hsj_en or {}).get("artist"),
        "image_url": image_url,
        "image_gold_url": ru.get("imageGold"),
        "crop_image_url": ru.get("cropImage"),
        "mechanics_json": (hsj_ru or hsj_en or {}).get("mechanics") or [],
        "referenced_tags_json": (hsj_ru or hsj_en or {}).get("referencedTags") or [],
        "keyword_ids_json": ru.get("keywordIds") or [],
        "wiki_page_title": (hsj_en or hsj_ru or {}).get("name"),
        "wiki_page_url": "https://hearthstone.wiki.gg/wiki/" + urllib.parse.quote(str((hsj_en or hsj_ru or {}).get("name") or "").replace(" ", "_"), safe="/()_',.!:") if (hsj_en or hsj_ru or {}).get("name") else None,
        "source_payload": payload,
        "source_hash": stable_hash(payload),
    }


def ensure_schema() -> None:
    subprocess.check_call(["php", str(APP_ROOT / "scripts" / "ensure_constructed_schema.php")])


def current_hash(conn, card_id: str) -> str | None:
    with conn.cursor() as cur:
        cur.execute("SELECT source_hash FROM constructed_cards WHERE card_id = %s", (card_id,))
        row = cur.fetchone()
    return row["source_hash"] if row else None


def existing_card_id_by_dbf(conn, dbf: int) -> str | None:
    with conn.cursor() as cur:
        cur.execute("SELECT card_id FROM constructed_cards WHERE dbf = %s", (dbf,))
        row = cur.fetchone()
    return str(row["card_id"]) if row else None


def load_existing_preview_row(conn, dbf: int) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM constructed_cards WHERE dbf = %s AND source = %s LIMIT 1",
            (dbf, REVEAL_SOURCE),
        )
        return cur.fetchone()


def migrate_fallback_card_id(conn, dbf: int, old_card_id: str, new_card_id: str, dry_run: bool) -> bool:
    if old_card_id == new_card_id:
        return False
    if not old_card_id.startswith("blizzard:") or new_card_id.startswith("blizzard:"):
        raise RuntimeError(
            f"Refusing conflicting card_id change for dbf {dbf}: {old_card_id!r} -> {new_card_id!r}"
        )
    if dry_run:
        return True

    with conn.cursor() as cur:
        cur.execute("SELECT dbf FROM constructed_cards WHERE card_id = %s", (new_card_id,))
        target = cur.fetchone()
        if target:
            raise RuntimeError(
                f"Cannot migrate dbf {dbf} to {new_card_id!r}: target card_id already belongs to dbf {target['dbf']}"
            )

        cur.execute(
            "SELECT base_card_id FROM constructed_diamond_cards WHERE base_card_id IN (%s, %s)",
            (old_card_id, new_card_id),
        )
        diamond_card_ids = {str(row["base_card_id"]) for row in cur.fetchall()}

        cur.execute(
            "UPDATE constructed_cards SET card_id = %s WHERE card_id = %s AND dbf = %s",
            (new_card_id, old_card_id, dbf),
        )
        if cur.rowcount != 1:
            raise RuntimeError(
                f"Failed to migrate fallback card_id for dbf {dbf}: {old_card_id!r} -> {new_card_id!r}"
            )

        # Format and wiki rows follow through ON UPDATE CASCADE. Diamond rows
        # have no foreign key. Their sync may already have created the canonical
        # target, so retain it and remove only a stale fallback duplicate.
        if old_card_id in diamond_card_ids:
            if new_card_id in diamond_card_ids:
                cur.execute("DELETE FROM constructed_diamond_cards WHERE base_card_id = %s", (old_card_id,))
            else:
                cur.execute(
                    "UPDATE constructed_diamond_cards SET base_card_id = %s WHERE base_card_id = %s",
                    (new_card_id, old_card_id),
                )
    return True


def reconcile_fallback_card_ids(
    conn,
    hsj_ru: dict[int, dict[str, Any]],
    hsj_en: dict[int, dict[str, Any]],
    dry_run: bool,
) -> dict[str, Any]:
    """Rename leftover ``blizzard:<dbf>`` rows once HearthstoneJSON has the real ID.

    The format and reveal passes only migrate cards they meet again. Tokens and
    hero powers stored before release never return through them, and the
    related-card sync then updates the fallback row through the unique dbf, so
    the API can never resolve the real card_id or its localized relations.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT card_id, dbf FROM constructed_cards WHERE card_id LIKE %s", ("blizzard:%",))
        rows = cur.fetchall()
    result: dict[str, Any] = {"renamed": 0, "conflicts": []}
    for row in rows:
        dbf = int(row["dbf"])
        ids = {
            card.get("id") for card in (hsj_ru.get(dbf), hsj_en.get(dbf))
            if isinstance(card, dict)
        }
        new_card_id = next(iter(ids)) if len(ids) == 1 else None
        if not isinstance(new_card_id, str) or not re.fullmatch(r"[A-Za-z0-9_]{2,64}", new_card_id):
            continue
        try:
            if migrate_fallback_card_id(conn, dbf, str(row["card_id"]), new_card_id, dry_run):
                result["renamed"] += 1
        except RuntimeError as exc:
            # A real card already owns the ID; keep both rows for a reviewed merge.
            result["conflicts"].append(str(exc))
    return result


def save_card(conn, card: dict[str, Any], dry_run: bool) -> str:
    changed = current_hash(conn, card["card_id"]) != card["source_hash"]
    if dry_run:
        return "changed" if changed else "unchanged"
    now = utc_now()
    params = {
        **{k: v for k, v in card.items() if k != "source_payload"},
        "source": card.get("source") or SOURCE,
        "source_payload_json": json_dump(card["source_payload"]),
        "first_seen_at": now,
        "last_seen_at": now,
        "changed_at": now,
        "multi_class_json": json_dump(card["multi_class_json"]),
        "mechanics_json": json_dump(card["mechanics_json"]),
        "referenced_tags_json": json_dump(card["referenced_tags_json"]),
        "keyword_ids_json": json_dump(card["keyword_ids_json"]),
    }
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO constructed_cards (
                card_id, dbf, slug, collectible, name_ru, name_en, text_ru, text_en, flavor_ru, flavor_en,
                card_set, card_set_id, card_type, card_type_id, rarity, rarity_id, class_slug, class_id,
                multi_class_json, minion_type, minion_type_id, spell_school, spell_school_id,
                mana_cost, attack, health, durability, armor, artist, image_url, image_gold_url,
                crop_image_url, mechanics_json, referenced_tags_json, keyword_ids_json, wiki_page_title,
                wiki_page_url, source, source_payload_json, source_hash, first_seen_at, last_seen_at, changed_at
            ) VALUES (
                %(card_id)s, %(dbf)s, %(slug)s, %(collectible)s, %(name_ru)s, %(name_en)s, %(text_ru)s, %(text_en)s, %(flavor_ru)s, %(flavor_en)s,
                %(card_set)s, %(card_set_id)s, %(card_type)s, %(card_type_id)s, %(rarity)s, %(rarity_id)s, %(class_slug)s, %(class_id)s,
                %(multi_class_json)s, %(minion_type)s, %(minion_type_id)s, %(spell_school)s, %(spell_school_id)s,
                %(mana_cost)s, %(attack)s, %(health)s, %(durability)s, %(armor)s, %(artist)s, %(image_url)s, %(image_gold_url)s,
                %(crop_image_url)s, %(mechanics_json)s, %(referenced_tags_json)s, %(keyword_ids_json)s, %(wiki_page_title)s,
                %(wiki_page_url)s, %(source)s, %(source_payload_json)s, %(source_hash)s, %(first_seen_at)s, %(last_seen_at)s, %(changed_at)s
            )
            ON DUPLICATE KEY UPDATE
                dbf = VALUES(dbf), slug = VALUES(slug), collectible = VALUES(collectible),
                name_ru = VALUES(name_ru), name_en = VALUES(name_en), text_ru = VALUES(text_ru), text_en = VALUES(text_en),
                flavor_ru = VALUES(flavor_ru), flavor_en = VALUES(flavor_en), card_set = VALUES(card_set),
                card_set_id = VALUES(card_set_id), card_type = VALUES(card_type), card_type_id = VALUES(card_type_id),
                rarity = VALUES(rarity), rarity_id = VALUES(rarity_id), class_slug = VALUES(class_slug),
                class_id = VALUES(class_id), multi_class_json = VALUES(multi_class_json), minion_type = VALUES(minion_type),
                minion_type_id = VALUES(minion_type_id), spell_school = VALUES(spell_school), spell_school_id = VALUES(spell_school_id),
                mana_cost = VALUES(mana_cost), attack = VALUES(attack), health = VALUES(health), durability = VALUES(durability),
                armor = VALUES(armor), artist = VALUES(artist), image_url = VALUES(image_url),
                image_gold_url = COALESCE(NULLIF(VALUES(image_gold_url), ''), image_gold_url),
                crop_image_url = COALESCE(NULLIF(VALUES(crop_image_url), ''), crop_image_url),
                mechanics_json = VALUES(mechanics_json), referenced_tags_json = VALUES(referenced_tags_json),
                keyword_ids_json = VALUES(keyword_ids_json), wiki_page_title = VALUES(wiki_page_title),
                wiki_page_url = VALUES(wiki_page_url), source = VALUES(source),
                source_payload_json = VALUES(source_payload_json), last_seen_at = VALUES(last_seen_at),
                changed_at = IF(constructed_cards.source_hash <> VALUES(source_hash) OR constructed_cards.source_hash IS NULL, VALUES(changed_at), changed_at),
                source_hash = VALUES(source_hash)
            """,
            params,
        )
    return "changed" if changed else "unchanged"


def save_format(
    conn, format_slug: str, card: dict[str, Any], dry_run: bool,
    *, availability_status: str = "available",
) -> None:
    if dry_run:
        return
    source = card.get("source") or SOURCE
    payload = {"format": format_slug, "card_id": card["card_id"], "dbf": card["dbf"], "source": source}
    now = utc_now()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO constructed_format_cards (
                format_slug, card_id, dbf, in_format, availability_status, source,
                source_payload_json, source_hash, first_seen_at, last_seen_at, changed_at
            ) VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                dbf = VALUES(dbf), in_format = 1, availability_status = VALUES(availability_status),
                source = VALUES(source), source_payload_json = VALUES(source_payload_json),
                last_seen_at = VALUES(last_seen_at),
                changed_at = IF(constructed_format_cards.in_format <> 1 OR constructed_format_cards.availability_status <> VALUES(availability_status), VALUES(changed_at), changed_at),
                source_hash = VALUES(source_hash)
            """,
            (format_slug, card["card_id"], card["dbf"], availability_status, source, json_dump(payload), stable_hash(payload), now, now, now),
        )


class MassRemovalRefused(RuntimeError):
    pass


def mass_removal_limit(available: int) -> int:
    return max(MASS_REMOVAL_MIN_CARDS, int(available * MASS_REMOVAL_MAX_SHARE))


def mark_removed(conn, format_slug: str, active_card_ids: set[str], dry_run: bool, allow_mass_removal: bool = False) -> int:
    if dry_run:
        return 0
    if not active_card_ids:
        return 0
    placeholders = ",".join(["%s"] * len(active_card_ids))
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT
                COUNT(*) AS available,
                COALESCE(SUM(card_id NOT IN ({placeholders})), 0) AS leaving
            FROM constructed_format_cards
            WHERE format_slug = %s AND in_format = 1 AND availability_status = 'available'
            """,
            (*sorted(active_card_ids), format_slug),
        )
        preview = cur.fetchone()  # DictCursor row
        available, leaving = int(preview["available"] or 0), int(preview["leaving"] or 0)
        if leaving > mass_removal_limit(available) and not allow_mass_removal:
            raise MassRemovalRefused(
                f"Refusing to remove {leaving} of {available} {format_slug} cards; "
                "review the source and rerun with --allow-mass-removal for a real rotation"
            )
        cur.execute(
            f"""
            UPDATE constructed_format_cards
            SET in_format = 0, availability_status = 'removed', changed_at = CURRENT_TIMESTAMP
            WHERE format_slug = %s AND in_format = 1 AND availability_status = 'available' AND card_id NOT IN ({placeholders})
            """,
            (format_slug, *sorted(active_card_ids)),
        )
        return int(cur.rowcount)


def start_run(conn, format_slug: str) -> int:
    with conn.cursor() as cur:
        cur.execute("INSERT INTO constructed_import_runs (job, format_slug, source) VALUES ('cards', %s, %s)", (format_slug, SOURCE))
        return int(cur.lastrowid)


def finish_run(conn, run_id: int, stats: dict[str, int], status: str = "ok", error: str | None = None) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE constructed_import_runs
            SET finished_at = CURRENT_TIMESTAMP, status = %s, scanned = %s, inserted = %s, updated = %s, changed = %s, error = %s
            WHERE id = %s
            """,
            (status, stats.get("scanned", 0), stats.get("inserted", 0), stats.get("updated", 0), stats.get("changed", 0), error, run_id),
        )


def record_failed_run(conn, format_slug: str, exc: Exception) -> None:
    # The failed batch is rolled back as a whole, so the run row written inside
    # it is gone too. Persist a separate error row so operators can see the failure.
    try:
        run_id = start_run(conn, format_slug)
        finish_run(conn, run_id, {"scanned": 0, "inserted": 0, "updated": 0, "changed": 0}, "error", f"{type(exc).__name__}: {exc}"[:2000])
        conn.commit()
    except Exception as log_exc:  # noqa: BLE001 - never hide the original import failure
        conn.rollback()
        print(json_dump({"run_log_error": str(log_exc), "format": format_slug}), file=sys.stderr)


def sync_format(conn, format_slug: str, region: str, token: str, hsj_ru: dict[int, dict[str, Any]], hsj_en: dict[int, dict[str, Any]], dry_run: bool, allow_mass_removal: bool = False) -> dict[str, int]:
    ru_cards = fetch_blizzard_cards(format_slug, "ru_RU", region, token)
    en_cards = fetch_blizzard_cards(format_slug, "en_US", region, token)
    reveals: dict[str, dict[int, dict[str, Any]]] = {}
    reveal_errors: list[Exception] = []
    if format_slug in {"standard", "wild"}:
        for locale in ("ru_RU", "en_US"):
            try:
                reveals[locale] = fetch_official_reveals(locale)
            except Exception as exc:  # noqa: BLE001 - a failed locale must not hide a healthy one
                reveal_errors.append(exc)
        if not reveals:
            raise RuntimeError("Both official expansion reveal locales are unavailable") from reveal_errors[0]
    revealed_ru = reveals.get("ru_RU", {})
    revealed_en = reveals.get("en_US", {})
    preview_dbfs = {
        dbf for dbf in set(revealed_ru) | set(revealed_en)
        if dbf not in ru_cards or not (
            ru_cards[dbf].get("cardSetId") == REVEAL_SET_ID
            or nested_id(ru_cards[dbf].get("cardSet")) == REVEAL_SET_ID
        )
    }
    standard_cards = list(ru_cards.values())
    if revealed_ru or revealed_en:
        standard_cards.extend(fetch_metadata_reference_cards(region, token))
    stats = {"scanned": 0, "inserted": 0, "updated": 0, "changed": 0, "removed": 0, "renamed": 0, "preview": 0, "preview_locale_errors": len(reveal_errors)}
    active_card_ids: set[str] = set()
    for dbf, ru in sorted(ru_cards.items()):
        if dbf in preview_dbfs:
            continue
        card = normalize_card(dbf, ru, en_cards.get(dbf), hsj_ru.get(dbf), hsj_en.get(dbf))
        if dbf in revealed_ru or dbf in revealed_en:
            gallery_card = make_reveal_card(dbf, revealed_ru.get(dbf), revealed_en.get(dbf), standard_cards, hsj_ru, hsj_en)
            card = preserve_preview_fields(card, gallery_card)
            if not ru.get("image") and gallery_card["image_url"]:
                card["image_url"] = gallery_card["image_url"]
            card["source_payload"]["official_reveal_ru"] = gallery_card["source_payload"]["blizzard_ru"]
            card["source_payload"]["official_reveal_en"] = gallery_card["source_payload"]["blizzard_en"]
            card["source_hash"] = stable_hash(card["source_payload"])
        existing_card_id = existing_card_id_by_dbf(conn, dbf)
        if existing_card_id and migrate_fallback_card_id(
            conn, dbf, existing_card_id, card["card_id"], dry_run
        ):
            stats["renamed"] += 1
        exists = existing_card_id is not None or current_hash(conn, card["card_id"]) is not None
        outcome = save_card(conn, card, dry_run)
        save_format(conn, format_slug, card, dry_run)
        active_card_ids.add(card["card_id"])
        stats["scanned"] += 1
        stats["inserted" if not exists else "updated"] += 1
        if outcome == "changed":
            stats["changed"] += 1
    for fallback in hsj_format_fallback_cards(hsj_ru, hsj_en, set(ru_cards)):
        dbf = int(fallback["dbf"])
        card = normalize_card(dbf, fallback["ru"], fallback["en"], fallback["ru"], fallback["en"])
        existing_card_id = existing_card_id_by_dbf(conn, dbf)
        exists = existing_card_id is not None or current_hash(conn, card["card_id"]) is not None
        outcome = save_card(conn, card, dry_run)
        save_format(conn, format_slug, card, dry_run)
        active_card_ids.add(card["card_id"])
        stats["scanned"] += 1
        stats["inserted" if not exists else "updated"] += 1
        if outcome == "changed":
            stats["changed"] += 1
    for dbf in sorted(set(revealed_ru) | set(revealed_en)):
        if dbf not in preview_dbfs or (format_slug == "wild" and dbf not in ru_cards):
            continue
        ru, en = revealed_ru.get(dbf), revealed_en.get(dbf)
        if not any(str(row.get("name") or "").strip() for row in (ru, en) if row):
            continue
        card = make_reveal_card(dbf, ru, en, standard_cards, hsj_ru, hsj_en)
        if dbf in ru_cards:
            public_game_card = normalize_card(dbf, ru_cards[dbf], en_cards.get(dbf), None, None)
            card = preserve_preview_fields(card, public_game_card)
            card["source_payload"]["game_data_ru"] = ru_cards[dbf]
            card["source_payload"]["game_data_en"] = en_cards.get(dbf)
            card["source_hash"] = stable_hash(card["source_payload"])
        existing_card_id = existing_card_id_by_dbf(conn, dbf)
        if existing_card_id and existing_card_id != card["card_id"]:
            if existing_card_id.startswith("blizzard:"):
                if migrate_fallback_card_id(conn, dbf, existing_card_id, card["card_id"], dry_run):
                    stats["renamed"] += 1
            else:
                card["card_id"] = existing_card_id
        prior = load_existing_preview_row(conn, dbf) if existing_card_id else None
        if prior:
            card = preserve_preview_fields(card, prior)
        if prior or not existing_card_id or dbf in ru_cards:
            outcome = save_card(conn, card, dry_run)
            if outcome == "changed":
                stats["changed"] += 1
        save_format(conn, format_slug, card, dry_run, availability_status="preview")
        active_card_ids.add(card["card_id"])
        stats["scanned"] += 1
        stats["inserted" if not existing_card_id else "updated"] += 1
        stats["preview"] += 1
    stats["removed"] = mark_removed(conn, format_slug, active_card_ids, dry_run, allow_mass_removal)
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync constructed Standard/Wild cards.")
    parser.add_argument("--format", choices=["all", "standard", "wild"], default="all")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--allow-mass-removal",
        action="store_true",
        help="apply a reviewed rotation that removes more cards than the safety limit",
    )
    args = parser.parse_args()

    ensure_schema()
    region, token = blizzard_token()
    hsj_ru = fetch_hsj(HSJ_RU_URL)
    hsj_en = fetch_hsj(HSJ_EN_URL)
    formats = ["standard", "wild"] if args.format == "all" else [args.format]
    conn = connect_db(load_php_config())
    try:
        all_stats = {}
        for format_slug in formats:
            run_id = start_run(conn, format_slug)
            try:
                stats = sync_format(conn, format_slug, region, token, hsj_ru, hsj_en, args.dry_run, args.allow_mass_removal)
                finish_run(conn, run_id, stats, "ok")
                all_stats[format_slug] = stats
                print(json_dump({format_slug: stats}))
            except Exception as exc:
                conn.rollback()
                if not args.dry_run:
                    record_failed_run(conn, format_slug, exc)
                raise
        all_stats["fallback_ids"] = reconcile_fallback_card_ids(conn, hsj_ru, hsj_en, args.dry_run)
        if args.dry_run:
            conn.rollback()
        else:
            conn.commit()
        print(json_dump({"done": all_stats, "dry_run": args.dry_run}))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
