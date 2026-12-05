"""Resolve a recorded Battlegrounds match's day, patch and final minion types."""
from __future__ import annotations

import base64
import binascii
import json
import logging
import zlib
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from hearthstone.enums import Race

logger = logging.getLogger(__name__)
WARSAW = ZoneInfo("Europe/Warsaw")
PATCHES_URL = "https://static.zerotoheroes.com/hearthstone/data/patches.json"
CARD_URL = "https://api.hearthstonejson.com/v1/{build}/ruRU/cards.json"
MAX_BOARD_BYTES = 128 * 1024
NON_TRIBES = {"INVALID", "NONE", "NEUTRAL"}
RACE_ALIASES = {"MECHANICAL": "MECH", "PET": "BEAST"}


def _played_at(milliseconds: int) -> datetime:
    return datetime.fromtimestamp(milliseconds / 1000, tz=WARSAW)


def _parsed_patches(raw: Any) -> list[tuple[datetime, int, str, bool]]:
    if not isinstance(raw, dict) or not isinstance(raw.get("patches"), list):
        raise ValueError("Invalid Firestone patch calendar")
    rows = []
    for row in raw["patches"]:
        if not isinstance(row, dict):
            continue
        try:
            date = datetime.fromisoformat(row["date"])
            version = row["version"]
            number = row["number"]
        except (KeyError, TypeError, ValueError):
            continue
        if date.tzinfo is None or type(number) is not int or not isinstance(version, str) or not version:
            continue
        rows.append((date, number, version, row.get("hasNewBuildNumber") is True))
    if not rows:
        raise ValueError("Empty Firestone patch calendar")
    return sorted(rows)


def resolve_patch(
    build: int, played_at: datetime, patches: list[tuple[datetime, int, str, bool]]
) -> tuple[str | None, str | None]:
    if build == 0:
        dated = next((row for row in reversed(patches) if row[0] <= played_at), None)
        return (dated[2], "firestone_date") if dated else (None, None)
    exact = next((row for row in reversed(patches) if row[1] == build), None)
    if not patches or (exact is None and build > max(row[1] for row in patches)):
        return None, None

    # Hotfixes can leave the client build unchanged. Bound their dates by
    # the client-build era so an older recording never crosses a full release.
    era = max((row for row in patches if row[3] and row[1] <= build), key=lambda row: row[1], default=None)
    if era is None:
        return (exact[2], "firestone_build") if exact else (None, None)
    next_era = min((row for row in patches if row[3] and row[1] > build), key=lambda row: row[0], default=None)
    cutoff = next_era[0] if next_era else datetime.max.replace(tzinfo=WARSAW)
    dated = next((row for row in reversed(patches) if era[0] <= row[0] < cutoff and row[0] <= played_at), None)
    if exact and (dated is None or exact[0] >= dated[0]):
        return exact[2], "firestone_build"
    if dated is not None:
        return dated[2], "firestone_calendar"
    return None, None


def _card_tribes(card: dict[str, Any]) -> list[str]:
    races = card.get("races")
    if not isinstance(races, list):
        races = [card.get("race")]
    return sorted({
        RACE_ALIASES.get(race, race)
        for value in races if isinstance(value, str) and (race := value.strip().upper()) and race not in NON_TRIBES
    })


def _tag_tribe(tags: dict[str, Any]) -> str | None:
    raw = tags.get("CARDRACE")
    if raw == 126:
        return "ABERRATION"
    if type(raw) is not int:
        return None
    try:
        race = Race(raw).name
    except ValueError:
        return None
    return RACE_ALIASES.get(race, race) if race not in NON_TRIBES else None


def _final_board_payload(catalogue: dict[str, Any], post_match: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    packed = catalogue.get("finalComp")
    if isinstance(packed, str) and 0 < len(packed) <= 2 * MAX_BOARD_BYTES:
        try:
            inflater = zlib.decompressobj()
            raw = inflater.decompress(base64.b64decode(packed, validate=True), MAX_BOARD_BYTES + 1)
            if inflater.eof and len(raw) <= MAX_BOARD_BYTES:
                board = json.loads(raw)
                if isinstance(board, dict) and isinstance(board.get("board"), list):
                    return board, "firestone_final_comp"
        except (ValueError, UnicodeError, binascii.Error, zlib.error):
            pass
    for history, source in (
        (post_match.get("boardHistory"), "firestone_board_history"),
        (catalogue.get("exportedBoardHistory"), "firestone_player_board_history"),
    ):
        if not isinstance(history, list):
            continue
        boards = [
            row for row in history
            if isinstance(row, dict) and type(row.get("turn")) is int and isinstance(row.get("board"), list)
        ]
        if boards:
            return max(boards, key=lambda row: row["turn"]), source
    return None, None


def classify_final_board(
    catalogue: dict[str, Any], post_match: dict[str, Any], cards: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    board, source = _final_board_payload(catalogue, post_match)
    if board is None:
        return None

    counts: Counter[str] = Counter()
    minions = []
    unknown = []
    for entity in board["board"]:
        if not isinstance(entity, dict):
            continue
        card_id = entity.get("cardID")
        tags = entity.get("tags") or {}
        if not isinstance(card_id, str) or not card_id or not isinstance(tags, dict):
            continue
        card = cards.get(card_id)
        if tags.get("CARDTYPE") not in (None, 4) or tags.get("ZONE") not in (None, 1):
            continue
        if tags.get("CARDTYPE") != 4 and card is None:
            continue
        if card is not None:
            tribes = _card_tribes(card)
        else:
            tribe = _tag_tribe(tags)
            tribes = [tribe] if tribe else []
            if not tribes:
                unknown.append(card_id)

        counts.update(tribes)
        minions.append({
            "card_id": card_id,
            "name": card.get("name") if card and card.get("name") else card_id,
            "tribes": tribes,
            "attack": tags.get("ATK"),
            "health": tags.get("HEALTH"),
        })

    ranked = sorted(((race, count) for race, count in counts.items() if race != "ALL"), key=lambda item: (-item[1], item[0]))
    dominant = None
    if ranked and ranked[0][1] > len(minions) / 2 and (len(ranked) == 1 or ranked[0][1] > ranked[1][1]):
        dominant = ranked[0][0]
    return {
        "source": source, "turn": board.get("turn"), "minions": minions,
        "tribe_counts": dict(sorted(counts.items())), "dominant_tribe": dominant,
        "unknown_card_ids": sorted(set(unknown)),
        "reference": "build" if cards else "recorded_tags",
    }


def _fetch_json(url: str) -> Any:
    response = httpx.get(url, timeout=30)
    response.raise_for_status()
    return response.json()


def _write_reference(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def load_patch_calendar(root: Path, *, now: float) -> list[tuple[datetime, int, str, bool]]:
    path = root / "firestone-patches.json"
    try:
        if path.is_file() and now - path.stat().st_mtime < 3600:
            return _parsed_patches(json.loads(path.read_bytes()))
        raw = _fetch_json(f"{PATCHES_URL}?ts={int(now)}")
        parsed = _parsed_patches(raw)
        _write_reference(path, raw)
        return parsed
    except (httpx.HTTPError, ValueError, OSError):
        logger.warning("Firestone patch calendar refresh failed; using cached metadata")
        try:
            return _parsed_patches(json.loads(path.read_bytes()))
        except (ValueError, OSError):
            return []


def load_build_cards(root: Path, build: int) -> dict[str, dict[str, Any]]:
    path = root / f"cards-{build}-ruRU.json"
    try:
        if path.is_file():
            index = json.loads(path.read_bytes())
            if isinstance(index, dict) and index:
                return index
        raw = _fetch_json(CARD_URL.format(build=build))
        if not isinstance(raw, list):
            raise ValueError("Invalid HearthstoneJSON historical card set")
        index = {
            card["id"]: {key: card[key] for key in ("name", "race", "races") if key in card}
            for card in raw
            if isinstance(card, dict) and card.get("type") == "MINION" and isinstance(card.get("id"), str)
        }
        if not index:
            raise ValueError("Empty HearthstoneJSON historical minion set")
        _write_reference(path, index)
        return index
    except (httpx.HTTPError, ValueError, OSError):
        logger.warning("No historical minion card set available for build %d; using replay tags", build)
        return {}


def enrich_library() -> dict[str, int]:
    import hashlib
    import time

    from .firestone_bg_match_store import connect, library_path

    if not library_path().is_file():
        return {"indexed_matches": 0, "matches_updated": 0}

    root = library_path().parent / "references"
    root.mkdir(exist_ok=True)
    patches = load_patch_calendar(root, now=time.time())
    serial = [(row[0].isoformat(), *row[1:]) for row in patches]
    calendar_revision = hashlib.sha256(json.dumps(serial).encode("utf-8")).hexdigest()

    with connect(write=True) as conn:
        pending = conn.execute("""
            SELECT m.review_id, m.build, m.played_at_ms, m.revision,
                   m.catalogue, m.post_match,
                   f.played_day, f.patch, f.patch_source, f.final_board, f.dominant_tribe
            FROM bg_matches m LEFT JOIN bg_match_facts f USING(review_id)
            WHERE f.review_id IS NULL OR f.archive_revision != m.revision
               OR f.calendar_revision != ? OR f.used_build_reference = 0
            ORDER BY m.build, m.review_id
        """, (calendar_revision,)).fetchall()

    cards_by_build = {
        build: load_build_cards(root, build) for build in sorted({row["build"] for row in pending} - {0})
    }
    updated = 0
    with connect(write=True) as conn:
        for row in pending:
            build = row["build"]
            played_at = _played_at(row["played_at_ms"])
            patch, patch_source = resolve_patch(build, played_at, patches)
            if patch is None:
                patch, patch_source = row["patch"], row["patch_source"]
            cards = cards_by_build.get(build, {})
            board = classify_final_board(
                json.loads(row["catalogue"]), json.loads(row["post_match"]) if row["post_match"] else {}, cards
            )
            if not cards and row["final_board"]:
                previous = json.loads(row["final_board"])
                if previous.get("reference") == "build":
                    board = previous
            facts = (
                played_at.date().isoformat(),
                patch, patch_source,
                json.dumps(board, ensure_ascii=False, separators=(",", ":")) if board else None,
                board.get("dominant_tribe") if board else None,
            )
            fields = ("played_day", "patch", "patch_source", "final_board", "dominant_tribe")
            changed = facts != tuple(row[field] for field in fields)
            cursor = conn.execute(
                "UPDATE bg_matches SET revision=revision+? WHERE review_id=? AND revision=?",
                (int(changed), row["review_id"], row["revision"]),
            )
            if cursor.rowcount == 0:
                continue
            conn.execute("""
                INSERT INTO bg_match_facts (review_id, played_day, patch, patch_source,
                    final_board, dominant_tribe, used_build_reference, calendar_revision, archive_revision)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(review_id) DO UPDATE SET
                    played_day=excluded.played_day, patch=excluded.patch, patch_source=excluded.patch_source,
                    final_board=excluded.final_board, dominant_tribe=excluded.dominant_tribe,
                    used_build_reference=excluded.used_build_reference,
                    calendar_revision=excluded.calendar_revision, archive_revision=excluded.archive_revision
            """, (
                row["review_id"], *facts, int(bool(cards) or build == 0), calendar_revision,
                row["revision"] + int(changed),
            ))
            updated += int(changed)
        indexed = conn.execute("SELECT count(*) FROM bg_match_facts").fetchone()[0]
    return {"indexed_matches": indexed, "matches_updated": updated}
