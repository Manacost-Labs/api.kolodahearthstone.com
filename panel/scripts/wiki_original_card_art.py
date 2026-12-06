"""Resolve the Wiki's documented exact card ID → full-art file association."""

from __future__ import annotations

import hashlib
import io
import json
import re
import tempfile
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from backfill_card_art import (
    CARD_ID,
    MAX_BYTES,
    MIN_SHORT_SIDE,
    PNG_END,
    NoRedirect,
    has_white_padding,
)
from PIL import Image

WIKI = "https://hearthstone.wiki.gg"
BATCH_SIZE = 20
MAX_WIKI_PIXELS = 36_000_000  # Preserve press originals larger than the game assets.
FORMATS = {"image/jpeg": ("JPEG", ".jpg"), "image/png": ("PNG", ".png")}
USER_AGENT = "KolodaArtMirror/1.0 (+https://api.kolodahearthstone.com)"


def open_url(url, accept):
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Accept-Encoding": "identity",
    }
    return build_opener(ProxyHandler({}), NoRedirect()).open(
        Request(url, headers=headers), timeout=12
    )


def query_wiki(params):
    url = (
        WIKI + "/api.php?" + urlencode({"format": "json", "formatversion": 2, **params})
    )
    with open_url(url, "application/json") as response:
        body = response.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError("Oversized Wiki response")
    payload = json.loads(body)
    if not isinstance(payload, dict) or "error" in payload:
        raise ValueError("Invalid Wiki response")
    return payload


def title_key(title):
    # MediaWiki filenames can differ by case after the first character.
    # Use its explicit normalized aliases in preference to guessing a match.
    return title.replace("_", " ").strip()


def is_wiki_url(url, path_prefix):
    if not isinstance(url, str) or not url.isprintable():
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    decoded_path = unquote(parts.path)
    return (
        parts.scheme == "https"
        and parts.netloc == "hearthstone.wiki.gg"
        and parts.path.startswith(path_prefix)
        and not decoded_path.startswith("/images/thumb/")
        and not any(part in {".", ".."} for part in decoded_path.split("/"))
        and "\\" not in decoded_path
        and decoded_path.isprintable()
        and not parts.fragment
    )


def lookup_originals(card_ids, query=query_wiki):
    ids = list(dict.fromkeys(card_ids))
    if not ids:
        return {}
    if len(ids) > BATCH_SIZE or any(not CARD_ID.fullmatch(card) for card in ids):
        raise ValueError("Invalid Wiki lookup batch")
    matches = query(
        {
            "action": "cargoquery",
            "tables": "Card=C,DerivedCard=D",
            "join_on": "C.dbfId=D.dbfId",
            "fields": "C.id=card_id,D.imgFullArt=art",
            "where": "C.id IN (" + ",".join(f"'{card}'" for card in ids) + ")",
            "limit": 500,
        }
    ).get("cargoquery", [])
    if not isinstance(matches, list) or len(matches) >= 500:
        return {}  # Incomplete result cannot establish an unambiguous mapping.
    by_id = defaultdict(dict)
    for row in matches:
        entry = row.get("title") if isinstance(row, dict) else None
        if not isinstance(entry, dict):
            continue
        card, art = entry.get("card_id"), entry.get("art")
        if card not in ids or not isinstance(art, str):
            continue
        art = art.strip()
        if art and len(art) <= 255 and not re.search(r"[|<>\x00-\x1f]", art):
            title = art if art.startswith("File:") else "File:" + art
            by_id[card][title_key(title)] = title
    unique = {
        card: next(iter(names.values()))
        for card, names in by_id.items()
        if len(names) == 1
    }
    if not unique:
        return {}
    payload = query(
        {
            "action": "query",
            "prop": "imageinfo",
            "iiprop": "url|size|mime|sha1",
            "titles": "|".join(sorted(set(unique.values()))),
        }
    )
    result = payload.get("query")
    pages = result.get("pages") if isinstance(result, dict) else None
    if not isinstance(pages, list):
        return {}
    aliases = {}
    conflicting = set()
    normalized = result.get("normalized")
    for pair in normalized if isinstance(normalized, list) else ():
        if not isinstance(pair, dict):
            continue
        before, after = pair.get("from"), pair.get("to")
        if isinstance(before, str) and isinstance(after, str):
            old, new = title_key(before), title_key(after)
            if old in aliases and aliases[old] != new:
                conflicting.add(old)
            aliases[old] = new
    info_by_title = {}
    duplicate_titles = set()
    for page in pages:
        if not isinstance(page, dict):
            continue
        title, images = page.get("title"), page.get("imageinfo", [])
        if (
            isinstance(title, str)
            and isinstance(images, list)
            and len(images) == 1
            and isinstance(images[0], dict)
            and not page.get("missing")
        ):
            info = images[0] | {"title": title}
            if verified_info(info):
                key = title_key(title)
                if key in info_by_title and info_by_title[key] != info:
                    duplicate_titles.add(key)
                info_by_title[key] = info
    return {
        card: info_by_title[canonical]
        for card, title in unique.items()
        if (key := title_key(title)) not in conflicting
        and (canonical := aliases.get(key, key)) in info_by_title
        and canonical not in duplicate_titles
    }


def verified_info(info):
    w, h, size = (info.get(key) for key in ("width", "height", "size"))
    return (
        all(type(value) is int for value in (w, h, size))
        and min(w, h) >= MIN_SHORT_SIDE
        and w * h <= MAX_WIKI_PIXELS
        and 0 < size <= MAX_BYTES
        and isinstance(info.get("mime"), str)
        and info["mime"] in FORMATS
        and is_wiki_url(info.get("url"), "/images/")
        and is_wiki_url(info.get("descriptionurl"), "/wiki/File:")
        and isinstance(info.get("sha1"), str)
        and re.fullmatch(r"[a-f0-9]{40}", info["sha1"]) is not None
    )


def fetch_wiki_image(url, mime):
    if not is_wiki_url(url, "/images/") or mime not in FORMATS:
        raise ValueError("Invalid Wiki artwork URL")
    # wiki.gg may recompress JPEGs even at the original dimensions.
    # Select the source bytes so the authoritative imageinfo hash can match.
    separator = "&" if "?" in url else "?"
    with open_url(url + separator + "format=original", mime) as response:
        if response.headers.get_content_type() != mime:
            return b""
        return response.read(MAX_BYTES + 1)


def stage_wiki_art(group, card_id, directory, info, fetch=fetch_wiki_image):
    record = {"group": group, "card_id": card_id, "status": "invalid_image"}
    if not CARD_ID.fullmatch(card_id) or not verified_info(info):
        return record
    content = fetch(info["url"], info["mime"])
    sha1 = hashlib.sha1(content).hexdigest()
    if len(content) != info["size"] or sha1 != info["sha1"]:
        return record
    expected_format, extension = FORMATS[info["mime"]]
    if not content.endswith(PNG_END if expected_format == "PNG" else b"\xff\xd9"):
        return record
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.format != expected_format or image.size != (
                info["width"],
                info["height"],
            ):
                return record
            image.verify()
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            if (
                ("A" in image.getbands() or "transparency" in image.info)
                and image.convert("RGBA").getchannel("A").getbbox() is None
            ):
                return record
            if has_white_padding(image):
                return record | {"status": "white_padding"}
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return record
    digest = hashlib.sha256(content).hexdigest()
    name = f"{card_id}-wiki-{digest[:16]}{extension}"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            temp.replace(directory / name)
        finally:
            temp.unlink(missing_ok=True)
    return record | {
        "status": "ready",
        "width": info["width"],
        "height": info["height"],
        "bytes": len(content),
        "sha1": sha1,
        "sha256": digest,
        "filename": name,
        "source": "hearthstone.wiki.gg",
        "source_url": info["url"],
        "mime": info["mime"],
        "title": info["title"],
        "file_page_url": info["descriptionurl"],
    }
