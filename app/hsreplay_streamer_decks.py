"""HSReplay Streamer Decks: decks Twitch streamers play on stream.

HSReplay's ``/decks/streamers/`` page reads one JSON list per format from
``/api/v1/streamer-decks/?format_type=<FT_STANDARD|FT_WILD|TAVERN_BRAWL>`` and
filters it in the browser. Each row is one streamer, deck and game type with
the deckstring, archetype, wins/games, peak/latest/floor rank, first and last
game time and a VOD link.

This pipeline keeps the rows the hs-manacost.ru deck feed can use:

* Standard and Wild — ranked games whose peak rank is Legend top 1000 (the
  page's ``peakRank=1000`` filter);
* Tavern Brawl — every row (HSReplay applies no rank filter to Brawl);
* only decks played in the last ``WINDOW_HOURS``.

A format whose read fails keeps its rows from the last good snapshot, so one
upstream hiccup does not empty that format for consumers. The JSON is read
through the local FlareSolverr only (no proxy for hsreplay.net, no paid
Scrape.do fallback): a run every 15 minutes retries soon enough.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from .source_state import SourceState
from .storage import load_dataset, save_dataset, save_status

SOURCE_ID = "hsreplay_streamer_decks"
API_URL = "https://hsreplay.net/api/v1/streamer-decks/"
PAGE_URL = "https://hsreplay.net/decks/streamers/"
DECK_URL = "https://hsreplay.net/decks/{shortid}/"
TWITCH_URL = "https://www.twitch.tv/{login}"
STRUCTURED_TYPE = "hsreplay_streamer_decks"

# HSReplay format_type -> public format name in the dataset.
FORMATS: dict[str, str] = {
    "FT_STANDARD": "standard",
    "FT_WILD": "wild",
    "TAVERN_BRAWL": "brawl",
}
BRAWL_GAME_TYPE = "BGT_TAVERNBRAWL"
RANKED_GAME_TYPES = {"standard": "BGT_RANKED_STANDARD", "wild": "BGT_RANKED_WILD"}
MAX_LEGEND_RANK = 1000
WINDOW_HOURS = 72
# Standard always has streamer games; an empty Standard list is an upstream
# fault, not a quiet day. Wild and Brawl may legitimately be empty.
REQUIRED_FORMATS = frozenset({"standard"})
# More malformed rows than this share means the upstream schema changed; the
# format keeps its last good rows instead of publishing a silently thin list.
MAX_INVALID_SHARE = 0.5
FORMAT_TIMEOUT_SECONDS = 150
CLOCK_SKEW = timedelta(minutes=10)
MAX_DECKSTRING_LENGTH = 400

_DECKSTRING_RE = re.compile(r"^[A-Za-z0-9+/]{20,}={0,2}$")
_SHORTID_RE = re.compile(r"^[A-Za-z0-9]{8,40}$")
_LOGIN_RE = re.compile(r"^[A-Za-z0-9_]{1,40}$")

JsonFetcher = Callable[[str, str], Awaitable[Mapping[str, Any]]]


async def _default_fetch(url: str, cache_key: str) -> Mapping[str, Any]:
    """Read one format through FlareSolverr; the browser may wrap the JSON in <pre>."""
    from .hsreplay_client import extract_json_payload, fetch_text_via_flaresolverr

    body = await fetch_text_via_flaresolverr(url, source_id=SOURCE_ID)
    payload = extract_json_payload(body)
    if isinstance(payload, list):
        return {"data": payload}
    if isinstance(payload, dict):
        return payload
    raise ValueError(f"streamer-decks response is not JSON ({len(body)} bytes)")


def format_url(format_type: str) -> str:
    return f"{API_URL}?format_type={format_type}"


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _legend_rank(rank: Any) -> int | None:
    if not isinstance(rank, Mapping):
        return None
    value = _int(rank.get("legend_rank"))
    return value if value is not None and value > 0 else None


def _text(value: Any, limit: int = 120) -> str:
    return str(value).strip()[:limit] if isinstance(value, str) else ""


def normalize_row(
    row: Any,
    format_name: str,
    *,
    now: datetime,
    window_hours: float = WINDOW_HOURS,
) -> tuple[dict[str, Any] | None, str]:
    """Return ``(row, "")`` for a kept deck or ``(None, reason)`` for a skipped one."""
    if not isinstance(row, Mapping):
        return None, "invalid_row"
    deck = row.get("deck")
    streamer = row.get("streamer")
    if not isinstance(deck, Mapping) or not isinstance(streamer, Mapping):
        return None, "invalid_row"
    raw_code = deck.get("deckstring")
    deck_code = raw_code.strip() if isinstance(raw_code, str) else ""
    if len(deck_code) > MAX_DECKSTRING_LENGTH or not _DECKSTRING_RE.match(deck_code):
        return None, "invalid_deck_code"

    game_type = _text(row.get("game_type"), 40)
    if format_name == "brawl":
        if game_type != BRAWL_GAME_TYPE:
            return None, "wrong_game_type"
    elif game_type != RANKED_GAME_TYPES.get(format_name):
        return None, "not_ranked"

    peak = _legend_rank(row.get("peak_rank"))
    if format_name != "brawl" and (peak is None or peak > MAX_LEGEND_RANK):
        return None, "below_rank_filter"

    last_played = _parse_time(row.get("last_played_at"))
    if last_played is None or last_played > now + CLOCK_SKEW:
        return None, "invalid_time"
    if last_played < now - timedelta(hours=window_hours):
        return None, "outside_window"

    games = max(0, _int(row.get("games")) or 0)
    wins = min(games, max(0, _int(row.get("wins")) or 0))
    shortid = _text(deck.get("shortid"), 40)
    login = _text(streamer.get("twitch_login"), 40).lower()
    winrate = round(wins / games * 100, 1) if games else None
    vod_url = _text(row.get("vod_url"), 300)
    if not vod_url.startswith("https://www.twitch.tv/"):
        vod_url = ""

    return (
        {
            "id": _text(row.get("id"), 200),
            "format": format_name,
            "deck_format": _text(row.get("format"), 20),
            "game_type": game_type,
            "deck_code": deck_code,
            "deck_shortid": shortid,
            "deck_url": DECK_URL.format(shortid=shortid)
            if _SHORTID_RE.match(shortid)
            else PAGE_URL,
            "archetype": _text(deck.get("archetype_name")),
            "archetype_id": _int(deck.get("archetype_id")),
            "player_class": _text(deck.get("player_class"), 20),
            "streamer": _text(streamer.get("display_name")) or login,
            "streamer_login": login,
            "streamer_language": _text(streamer.get("language"), 10),
            "twitch_url": TWITCH_URL.format(login=login)
            if _LOGIN_RE.match(login)
            else "",
            "games": games,
            "wins": wins,
            "losses": games - wins,
            "winrate": winrate,
            "peak_legend_rank": peak,
            "latest_legend_rank": _legend_rank(row.get("latest_rank")),
            "worst_legend_rank": _legend_rank(row.get("floor_rank")),
            "first_played_at": _text(row.get("first_played_at"), 40),
            "last_played_at": last_played.astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            "vod_url": vod_url,
        },
        "",
    )


def normalize_format(
    raw_rows: list[Any],
    format_name: str,
    *,
    now: datetime,
    window_hours: float = WINDOW_HOURS,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    kept: dict[str, dict[str, Any]] = {}
    skipped: dict[str, int] = {}
    for raw in raw_rows:
        row, reason = normalize_row(
            raw, format_name, now=now, window_hours=window_hours
        )
        if row is None:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        key = (
            row["id"]
            or f"{row['streamer_login']}:{row['deck_code']}:{row['game_type']}"
        )
        current = kept.get(key)
        if current is None or row["last_played_at"] > current["last_played_at"]:
            kept[key] = row
    rows = sorted(kept.values(), key=lambda item: item["last_played_at"], reverse=True)
    return rows, skipped


def _previous_rows(
    previous: Mapping[str, Any] | None, format_name: str, *, now: datetime
) -> list[dict[str, Any]]:
    structured = ((previous or {}).get("data") or {}).get("structured") or {}
    if structured.get("type") != STRUCTURED_TYPE:
        return []
    cutoff = now - timedelta(hours=WINDOW_HOURS)
    out = []
    for row in structured.get("rows") or []:
        if not isinstance(row, dict) or row.get("format") != format_name:
            continue
        played = _parse_time(row.get("last_played_at"))
        if played is not None and played >= cutoff:
            out.append(row)
    return out


async def collect(
    *,
    fetch: JsonFetcher | None = None,
    now: datetime | None = None,
    previous: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read every format and build the structured snapshot (no storage writes)."""
    fetch = fetch or _default_fetch
    now = now or datetime.now(UTC)
    rows: list[dict[str, Any]] = []
    formats: dict[str, dict[str, Any]] = {}
    for format_type, format_name in FORMATS.items():
        info: dict[str, Any] = {
            "format_type": format_type,
            "url": format_url(format_type),
        }
        try:
            payload = await asyncio.wait_for(
                fetch(
                    format_url(format_type), f"hsreplay:streamer-decks:{format_type}"
                ),
                timeout=FORMAT_TIMEOUT_SECONDS,
            )
            raw_rows = payload.get("data") if isinstance(payload, Mapping) else None
            if not isinstance(raw_rows, list):
                raise TypeError("streamer-decks payload is not a list")
            if not raw_rows and format_name in REQUIRED_FORMATS:
                raise ValueError("streamer-decks returned an empty list")
            kept, skipped = normalize_format(raw_rows, format_name, now=now)
            invalid = sum(
                count
                for reason, count in skipped.items()
                if reason.startswith("invalid_")
            )
            if invalid > len(raw_rows) * MAX_INVALID_SHARE:
                raise ValueError(
                    f"{invalid} of {len(raw_rows)} rows do not match the expected schema"
                )
            if not kept and format_name in REQUIRED_FORMATS:
                raise ValueError(f"no usable rows among {len(raw_rows)}")
            info.update(
                state=str(SourceState.OK),
                raw_rows=len(raw_rows),
                rows=len(kept),
                skipped=skipped,
                fetched_at=now.isoformat(),
            )
        except Exception as exc:  # noqa: BLE001 - one format must not stop the others
            kept = _previous_rows(previous, format_name, now=now)
            info.update(
                state=str(SourceState.FETCH_ERROR),
                error=f"{type(exc).__name__}: {exc}"[:300],
                rows=len(kept),
                kept_previous=True,
            )
        formats[format_name] = info
        rows.extend(kept)
    return {
        "type": STRUCTURED_TYPE,
        "fetched_at": now.isoformat(),
        "filters": {
            "ranked_max_legend_rank": MAX_LEGEND_RANK,
            "window_hours": WINDOW_HOURS,
            "brawl": "all rows",
        },
        "formats": formats,
        "rows": rows,
    }


async def refresh_hsreplay_streamer_decks(
    *,
    fetch: JsonFetcher | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Refresh the dataset unless another run owns the source."""
    from .resource_locks import ResourceLocked, ResourceLockSet

    locks = ResourceLockSet(
        [SOURCE_ID], metadata={"operation": "refresh_hsreplay_streamer_decks"}
    )
    try:
        locks.acquire()
    except ResourceLocked as exc:
        return {
            "ok": True,
            "published": False,
            "source_id": SOURCE_ID,
            **exc.as_outcome(),
        }
    try:
        if fetch is None:
            # Do not inherit proxy circuits or channel state of an earlier
            # source in the same process (manual section refresh).
            from .hsreplay_client import reset_hsreplay_refresh_state

            reset_hsreplay_refresh_state()
        return await _refresh_unlocked(fetch=fetch, now=now)
    finally:
        locks.release()


async def _refresh_unlocked(
    *,
    fetch: JsonFetcher | None,
    now: datetime | None,
) -> dict[str, Any]:
    previous = load_dataset(SOURCE_ID)
    structured = await collect(fetch=fetch, now=now, previous=previous)
    formats = structured["formats"]
    failed = sorted(
        name for name, info in formats.items() if info["state"] != str(SourceState.OK)
    )
    fresh = [name for name in formats if name not in failed]
    published = bool(fresh)
    state = (
        SourceState.OK
        if not failed
        else SourceState.PARTIAL
        if published
        else SourceState.FETCH_ERROR
    )
    finished_at = datetime.now(UTC).isoformat()
    observed = structured["fetched_at"] if published else (previous or {}).get("fetched_at")
    cached = not published and bool(observed)
    if published:
        save_dataset(
            SOURCE_ID,
            {
                "source_id": SOURCE_ID,
                "state": str(SourceState.OK),
                "fetched_at": structured["fetched_at"],
                "http_status": 200,
                "final_url": PAGE_URL,
                "backend": "hsreplay_json",
                "data": {"structured": structured},
            },
        )
    counts = {name: info.get("rows", 0) for name, info in formats.items()}
    detail = (
        "HSReplay streamer decks: "
        + ", ".join(f"{name} {count}" for name, count in counts.items())
        + (f"; failed: {', '.join(failed)}" if failed else "")
    )
    failure: dict[str, Any] = {}
    if failed:
        failure = {
            "failure_reason_code": "unavailable",
            "last_refresh_error": "; ".join(
                f"{name}: {formats[name].get('error', '')}" for name in failed
            )[:700],
        }
    save_status(
        SOURCE_ID,
        {
            "source_id": SOURCE_ID,
            "site": "hsreplay",
            "category": "streamer_decks",
            "url": PAGE_URL,
            "state": str(state),
            "fetched_at": observed,
            "http_status": 200 if published else None,
            "backend": "hsreplay_json",
            "rows_total": len(structured["rows"]),
            "detail": detail,
            "serving_cached_dataset": cached,
            "last_refresh_state": str(state),
            "last_refresh_at": finished_at,
            **failure,
        },
    )
    return {
        "ok": not failed,
        "state": str(state),
        "published": published,
        "source_id": SOURCE_ID,
        "fetched_at": observed,
        "last_refresh_at": finished_at,
        "serving_cached_dataset": cached,
        **({"failure_reason_code": failure["failure_reason_code"]} if failed else {}),
        "decks": len(structured["rows"]),
        "formats": counts,
        "failed_formats": failed,
        "detail": detail,
    }
