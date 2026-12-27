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

When configured, Phoenix is the sole public reader. A host-wide refusal ends
the run and leaves the previous file intact. An isolated optional format
failure may reuse in-window rows with their original per-format timestamp.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from . import phoenix_transport as phoenix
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
    """Read exactly one public format. Never switch clients after an error."""
    if phoenix.enabled():
        if url not in {format_url(k) for k in FORMATS} or phoenix.requires_account(url):
            raise ValueError("Unexpected streamer-decks request")
        page = await phoenix.replay(url, SOURCE_ID)
        if page.status_code != 200 or page.final_url != url:
            raise ValueError("Unexpected streamer-decks response")
        payload = json.loads(page.html)
    else:
        from .hsreplay_client import extract_json_payload, fetch_text_via_flaresolverr

        body = await fetch_text_via_flaresolverr(url, source_id=SOURCE_ID)
        payload = extract_json_payload(body)
    if isinstance(payload, list):
        return {"data": payload}
    if isinstance(payload, dict):
        return payload
    raise ValueError("Missing streamer-decks list")


def format_url(format_type: str) -> str:
    return f"{API_URL}?format_type={format_type}"


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if not parsed.tzinfo and phoenix.enabled():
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


def _first_play(value: Any, last: datetime) -> tuple[str, str | None]:
    """An unreliable optional start cannot invalidate the games or the last play."""
    raw = _text(value, 40)
    if not phoenix.enabled() or value in (None, ""):
        return raw, None
    if not isinstance(value, str) or not raw or len(value.strip()) > 40:
        return "", "invalid_time"
    first = _parse_time(raw)
    if first is None:
        return "", "invalid_time"
    if first > last:
        return "", "after_last_play"
    return raw, None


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

    if (
        phoenix.enabled()
        and format_name != "brawl"
        and row.get("format") not in (None, "")
        and FORMATS.get(_text(row.get("format"), 20)) != format_name
    ):
        return None, "invalid_format"
    first, issue = _first_play(row.get("first_played_at"), last_played)
    size = _int(row.get("games"))
    won = _int(row.get("wins"))
    if phoenix.enabled() and (
        size is None or won is None or not 0 <= won <= size <= 2**63 - 1
    ):
        return None, "invalid_totals"
    games = max(0, size or 0)
    wins = min(games, max(0, won or 0))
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
            "first_played_at": first,
            **({"first_played_at_issue": issue} if issue else {}),
            "last_played_at": last_played.astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            "vod_url": vod_url,
        },
        "",
    )


def _last_play_key(item: dict[str, Any]) -> str:
    # All normalized times are UTC. A trailing Z sorts after a decimal point,
    # incorrectly preferring an exact second over a later fractional second.
    return item["last_played_at"].removesuffix("Z")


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
        key = _identity(row)
        current = kept.get(key)
        if current is None or _last_play_key(row) > _last_play_key(current):
            kept[key] = row
    rows = sorted(kept.values(), key=_last_play_key, reverse=True)
    return rows, skipped


def _observed(value: Any, *, now: datetime) -> datetime:
    if not isinstance(value, str) or len(value) > 48:
        raise ValueError("Missing streamer observation")
    stamp = datetime.fromisoformat(value)
    if not stamp.tzinfo or stamp > now or stamp < now - timedelta(hours=WINDOW_HOURS):
        raise ValueError("Invalid streamer observation")
    return stamp


def _valid_first(row: dict, last: datetime) -> bool:
    value = row.get("first_played_at")
    if not isinstance(value, str):
        return False
    if "first_played_at_issue" in row:
        return not value and row["first_played_at_issue"] in ("after_last_play", "invalid_time")
    if not value:
        return True
    first = _parse_time(value)
    return first is not None and first <= last


def _check_invalid_share(total: int, skipped: dict) -> None:
    invalid = sum(count for key, count in skipped.items() if key.startswith("invalid_"))
    if invalid > total * MAX_INVALID_SHARE:
        raise ValueError(f"{invalid} of {total} rows do not match the expected schema")


def _counts_agree(info: dict) -> bool:
    raw, skipped = info.get("raw_rows"), info.get("skipped")
    return (
        type(raw) is int
        and isinstance(skipped, dict)
        and all(type(n) is int and n >= 0 for n in skipped.values())
        # Duplicate rows can collapse to one deck without being skipped.
        and raw >= info["rows"] + sum(skipped.values())
    )


def _usable_snapshot(doc: Any, *, now: datetime) -> bool:
    """Require a coherent, in-window publication before reusing data or its clock."""
    try:
        if (
            doc["source_id"] != SOURCE_ID
            or doc["state"] != SourceState.OK
            or doc["http_status"] != 200
            or doc["backend"] not in ("phoenix", "hsreplay_json")
            or doc["final_url"] != PAGE_URL
            or doc["data"].get("source_id", SOURCE_ID) != SOURCE_ID
        ):
            return False
        observed = _observed(doc["fetched_at"], now=now)
        data = doc["data"]["structured"]
        if (
            data["type"] != STRUCTURED_TYPE
            or data["fetched_at"] != doc["fetched_at"]
            or data["filters"] != _filters()
            or data.get("provisional")
            or not isinstance(data["rows"], list)
            or set(data["formats"]) != set(FORMATS.values())
        ):
            return False
        rows_by_format = {name: [] for name in FORMATS.values()}
        for row in data["rows"]:
            rows_by_format[row["format"]].append(row)
        for fmt, name in FORMATS.items():
            items = rows_by_format[name]
            info = data["formats"][name]
            if (
                info["format_type"] != fmt
                or info["url"] != format_url(fmt)
                or info.get("stop_reason")
                or type(info["rows"]) is not int
                or info["rows"] != len(items)
                or (
                    name in REQUIRED_FORMATS
                    and (not items or info["state"] != SourceState.OK)
                )
            ):
                return False
            if info["state"] == SourceState.OK:
                if (
                    info.get("kept_previous", False) is not False
                    or not _counts_agree(info)
                    or info["fetched_at"] != data["fetched_at"]
                ):
                    return False
                _check_invalid_share(info["raw_rows"], info["skipped"])
            elif (
                info["state"] != SourceState.FETCH_ERROR
                or info.get("kept_previous") is not True
                or "skipped" in info
                or "raw_rows" in info
            ):
                return False
            if not items and not info.get("fetched_at"):
                continue
            seen_at = _observed(info["fetched_at"], now=observed)
            seen = set()
            for row in items:
                stamp = _parse_time(row["last_played_at"])
                rank = row["peak_legend_rank"]
                games, wins, losses = row["games"], row["wins"], row["losses"]
                key = _identity(row)
                if (
                    stamp is None
                    or not _valid_first(row, stamp)
                    or stamp > seen_at + CLOCK_SKEW
                    or stamp < observed - timedelta(hours=WINDOW_HOURS)
                    or not _DECKSTRING_RE.fullmatch(row["deck_code"])
                    or len(row["deck_code"]) > MAX_DECKSTRING_LENGTH
                    or row["game_type"] != RANKED_GAME_TYPES.get(name, BRAWL_GAME_TYPE)
                    or (
                        name != "brawl"
                        and (
                            type(rank) is not int
                            or not 1 <= rank <= MAX_LEGEND_RANK
                            or row["deck_format"] not in ("", fmt)
                        )
                    )
                    or not all(type(v) is int and v >= 0 for v in (games, wins, losses))
                    or games > 2**63 - 1
                    or games != wins + losses
                    or isinstance(row["winrate"], bool)
                    or row["winrate"]
                    != (round(wins / games * 100, 1) if games else None)
                    or not isinstance(key, str)
                    or key in seen
                ):
                    return False
                seen.add(key)
        return True
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        return False


def valid_publication(document: Any, *, now: datetime) -> bool:
    """Check integrity as of capture, retaining older snapshots for historical reads."""
    if not isinstance(document, dict):
        return False
    observed = _parse_time(document.get("fetched_at"))
    return (
        observed is not None
        and observed <= now
        and _usable_snapshot(document, now=observed)
    )


def publication_details(document: dict, *, now: datetime) -> dict[str, Any]:
    """Describe age and fallback separately for the exact document being served."""
    from .sources import SOURCE_BY_ID
    from .storage import load_status

    formats = document["data"]["structured"]["formats"].values()
    observed = _parse_time(document["fetched_at"])
    times = [observed, *(_parse_time(f.get("fetched_at")) for f in formats if f["rows"])]
    stale_hours = SOURCE_BY_ID[SOURCE_ID].stale_hours
    stale = now - min(times) > timedelta(hours=stale_hours)
    cached = None
    try:
        # A concurrent status update cannot re-date an older publication.
        note = load_status(SOURCE_ID)
        if (
            isinstance(note, dict)
            and note.get("source_id") == SOURCE_ID
            and note.get("fetched_at") == document["fetched_at"]
            and type(note.get("serving_cached_dataset")) is bool
        ):
            finished = _parse_time(note.get("last_refresh_at"))
            if finished is not None and observed <= finished <= now:
                cached = note["serving_cached_dataset"]
    except (ValueError, RecursionError, OSError):
        pass
    return {"stale": stale, "serving_cached_dataset": cached}


def _identity(row: Mapping[str, Any]) -> str:
    return row["id"] or f"{row['streamer_login']}:{row['deck_code']}:{row['game_type']}"


def _filters() -> dict[str, Any]:
    return {
        "ranked_max_legend_rank": MAX_LEGEND_RANK,
        "window_hours": WINDOW_HOURS,
        "brawl": "all rows",
    }


def _check_format(payload: Mapping[str, Any], raw: list, fmt: str, name: str) -> None:
    if "format_type" in payload and payload["format_type"] != fmt:
        raise ValueError("Mismatched streamer format")
    # Brawl games may use Wild decks. The game type determines the Brawl bucket.
    expected = RANKED_GAME_TYPES.get(name, BRAWL_GAME_TYPE)
    games = [r.get("game_type") for r in raw if isinstance(r, Mapping)]
    if expected not in games and any(
        game in (*RANKED_GAME_TYPES.values(), BRAWL_GAME_TYPE) for game in games
    ):
        raise ValueError("Mismatched streamer game type")
    if name != "brawl" and any(
        isinstance(row, Mapping)
        and row.get("game_type") == expected
        and row.get("format") in FORMATS
        and row.get("format") != fmt
        for row in raw
    ):
        raise ValueError("Mismatched streamer deck format")


class _PublicationAhead(ValueError):
    """The job clock is behind a complete publication."""


def _read_previous(now: datetime) -> dict | None:
    try:
        doc = load_dataset(SOURCE_ID)
    except (ValueError, OSError, RecursionError):
        if not phoenix.enabled():
            raise
        return None
    if phoenix.enabled() and not _usable_snapshot(doc, now=now):
        stamp = _parse_time(doc.get("fetched_at")) if isinstance(doc, dict) else None
        if stamp is not None and stamp > now and _usable_snapshot(doc, now=stamp):
            raise _PublicationAhead
        return None
    return doc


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
    stop: phoenix.BatchStop | None = None
    for format_type, format_name in FORMATS.items():
        info: dict[str, Any] = {
            "format_type": format_type,
            "url": format_url(format_type),
        }
        try:
            if stop is not None:
                info["deferred"] = True
                raise stop.deferred()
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
            if phoenix.enabled():
                _check_format(payload, raw_rows, format_type, format_name)
            kept, skipped = normalize_format(raw_rows, format_name, now=now)
            _check_invalid_share(len(raw_rows), skipped)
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
            error = type(exc).__name__
            if phoenix.enabled():
                if stop is None:
                    stop = phoenix.batch_stop(exc)
                    info.update(phoenix.observed_stop_http(exc))
                if stop is not None:
                    info["stop_reason"] = stop.reason
                if kept and previous:
                    prior = previous["data"]["structured"]["formats"][format_name]
                    info["fetched_at"] = prior.get("fetched_at")
            else:
                error = f"{error}: {exc}"[:300]
            info.update(
                state=str(SourceState.FETCH_ERROR),
                error=error,
                rows=len(kept),
                kept_previous=True,
            )
        formats[format_name] = info
        rows.extend(kept)
    return {
        "type": STRUCTURED_TYPE,
        "fetched_at": now.isoformat(),
        "filters": _filters(),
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
    now = now or datetime.now(UTC)
    try:
        previous = _read_previous(now)
    except _PublicationAhead:
        return {
            "source_id": SOURCE_ID,
            "state": str(SourceState.QUALITY_ERROR),
            "ok": False,
            "published": False,
            "failure_reason_code": "contract",
            "serving_cached_dataset": False,
            "detail": "Refresh clock precedes the stored publication",
        }
    structured = await collect(fetch=fetch, now=now, previous=previous)
    formats = structured["formats"]
    failed = sorted(
        name for name, info in formats.items() if info["state"] != str(SourceState.OK)
    )
    fresh = [name for name in formats if name not in failed]
    stop = next(
        (v["stop_reason"] for v in formats.values() if v.get("stop_reason")), None
    )
    backend = "phoenix" if phoenix.enabled() else "hsreplay_json"
    document = {
        "source_id": SOURCE_ID,
        "state": str(SourceState.OK),
        "fetched_at": structured["fetched_at"],
        "http_status": 200,
        "final_url": PAGE_URL,
        "backend": backend,
        "data": {"structured": structured},
    }
    published = bool(fresh)
    if phoenix.enabled():
        published = bool(not stop and _usable_snapshot(document, now=now))
    rejected = not published and not failed
    state = (
        SourceState.QUALITY_ERROR
        if rejected
        else SourceState.OK
        if not failed
        else SourceState.PARTIAL
        if published
        else SourceState.FETCH_ERROR
    )
    finished_at = datetime.now(UTC).isoformat()
    observed = (
        structured["fetched_at"] if published else (previous or {}).get("fetched_at")
    )
    cached = not published and bool(observed)
    if published:
        save_dataset(SOURCE_ID, document)
    served = structured
    if phoenix.enabled() and not published:
        served = (
            previous["data"]["structured"] if previous else {"formats": {}, "rows": []}
        )
    counts = {name: info.get("rows", 0) for name, info in served["formats"].items()}
    detail = (
        "HSReplay streamer decks: "
        + ", ".join(f"{name} {count}" for name, count in counts.items())
        + (f"; failed: {', '.join(failed)}" if failed else "")
    )
    failure: dict[str, Any] = {}
    if rejected:
        failure = {
            "failure_reason_code": "contract",
            "last_refresh_error": "Streamer publication failed validation",
        }
    elif failed:
        failure = {
            "failure_reason_code": "unavailable",
            "last_refresh_error": "; ".join(
                f"{name}: {formats[name].get('error', '')}" for name in failed
            )[:700],
        }
    evidence: dict[str, Any] = {}
    if phoenix.enabled():
        evidence = {
            "published": published,
            "deferred_formats": sum(
                v.get("deferred") is True for v in formats.values()
            ),
            "last_refresh_http_status": next(
                (v["http_status"] for v in formats.values() if "http_status" in v),
                200 if published else None,
            ),
            **phoenix.stop_fields(stop),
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
            "backend": backend,
            "rows_total": len(served["rows"]),
            "detail": detail,
            "serving_cached_dataset": cached,
            "last_refresh_state": str(state),
            "last_refresh_at": finished_at,
            **failure,
            **evidence,
        },
    )
    if published and not failed and backend == "phoenix":
        from .hsreplay_streamer_history import retain

        retain(document)
    return {
        "ok": published and not failed,
        "state": str(state),
        "published": published,
        "source_id": SOURCE_ID,
        "fetched_at": observed,
        "last_refresh_at": finished_at,
        "serving_cached_dataset": cached,
        **({"failure_reason_code": failure["failure_reason_code"]} if failure else {}),
        **evidence,
        "decks": len(served["rows"]),
        "formats": counts,
        "failed_formats": failed,
        "detail": detail,
    }
