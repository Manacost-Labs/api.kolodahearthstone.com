"""Verify the identity of a single HSGuru listing before using its statistics."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from bs4 import Tag
from hearthstone.deckstrings import Deck

_MARKER = re.compile(r"deck_stats-([0-9]{1,16})")
_LINK = re.compile(
    r"(?:(?i:https://(?:www\.)?hsguru\.com(?::443)?))?/deck/([0-9]{1,16})/?"
)
_CODE = re.compile(r"AAE[A-Za-z0-9+/]{7,4091}={0,2}")
_CLAIM = re.compile(r"/deck/(?:[0-9]|%3[0-9]|[+-]\d)", re.IGNORECASE)
_GAME_COUNT = re.compile(r"[0-9]{1,9}|[0-9]{1,3}(?:[,\s][0-9]{3}){1,2}")


@dataclass(frozen=True, slots=True)
class Listing:
    text: str
    code: str
    url: str
    excluded: str | None = None


def _text(button: Tag) -> str:
    return html.unescape(str(button.get("data-clipboard-text") or "")).strip()


def _claims_match(card: Tag, text: str, marker: str) -> bool:
    for block in (text, *(t.get_text().strip() for t in card.select("textarea"))):
        if len(block) > 16384:
            return False
        claims = [token for token in block.split() if _CLAIM.search(token)]
        if len(claims) > 1:
            return False
        for claim in claims:
            match = _LINK.fullmatch(claim)
            if not match or match[1] != marker:
                return False
    for anchor in card.find_all("a", href=True):
        url = str(anchor["href"]).strip()
        if _CLAIM.search(url):
            match = _LINK.fullmatch(url)
            if not match or match[1] != marker:
                return False
    return True


def verified_listing(card: Tag, *, brawl: bool) -> Listing | None:
    marker = _MARKER.fullmatch(str(card.get("id") or ""))
    buttons = card.select("button[data-clipboard-text]")
    copies = card.select("textarea[readonly]")
    if not marker or len(buttons) > 1 or len(copies) > 1:
        return None
    text = _text(buttons[0]) if buttons else ""
    copy = copies[0].get_text().strip() if copies else ""
    if not text:
        text = copy
    if not text or len(text) > 16384 or not text.startswith("### "):
        return None
    if not _claims_match(card, text, marker[1]):
        return None
    links = [token for token in text.split() if _LINK.fullmatch(token)]
    codes = [v.strip() for v in text.splitlines() if v.strip().startswith("AAE")]
    if len(codes) != 1 or not _CODE.fullmatch(codes[0]):
        return None
    if (
        copy
        and [v.strip() for v in copy.splitlines() if v.strip().startswith("AAE")]
        != codes
    ):
        return None
    code = codes[0] + "=" * (-len(codes[0]) % 4)
    if not links and (len(code) < 27 or not buttons):
        return None
    try:
        deck = Deck.from_deckstring(code)
        cards = deck.get_dbf_id_list()
        if len(deck.heroes) != 1 or any(i <= 0 or n <= 0 for i, n in cards):
            return None
        if len(code) < 27 and deck.as_deckstring != code:
            return None
    except (ValueError, EOFError, IndexError, TypeError, OverflowError):
        return None
    size = sum(n for _, n in cards)
    reason = None
    if not size:
        if (
            len(code) >= 27
            or not buttons
            or text != copy
            or deck.sideboards
            or card.select_one(
                '[class*="decklist-card"],[class*="decklist_card"],'
                '[phx-value-card_id],a[href*="/card/" i],a[href^="card/" i]'
            )
        ):
            return None
        reason = "no_cards"
    elif len(code) < 27 and not brawl:
        # Keep the existing ranked catalogue rule. A Brawl may be a single card.
        reason = "short_ranked_build"
    return Listing(
        text, code, f"https://www.hsguru.com/deck/{marker[1]}" if links else "", reason
    )


def table_fields(card: Tag) -> tuple[str, int | None]:
    img = card.select_one("figure img[alt]")
    hero = "".join(str(img.get("alt", "")).lower().split()) if img else ""
    for label in card.find_all(
        "span", string=re.compile(r"^\s*games\s*$", re.IGNORECASE)
    ):
        value = label.find_previous_sibling("span")
        if value and _GAME_COUNT.fullmatch(games := value.get_text(strip=True)):
            return hero, int(re.sub(r"\D", "", games))
    return hero, None
