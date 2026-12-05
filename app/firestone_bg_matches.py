"""Archive Firestone's catalogue, public share links and player history."""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import gzip
import hashlib
import io
import json
import math
import re
import time
import zlib
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

import httpx

from .config import source_operationally_enabled
from .firestone_bg_match_store import (
    accept_shared_review,
    defer_shared_review,
    existing_matches,
    group_matches,
    history_file_seen,
    library_path,
    pending_matches,
    pending_shared_reviews,
    queue_catalogue_matches,
    queue_shared_reviews,
    save_match,
    store_history,
)
from .firestone_bg_sources import FIRESTONE_BG_SLICES

CATALOGUE_ID = "firestone_bg_perfect_games"
CATALOGUE_URL = FIRESTONE_BG_SLICES[CATALOGUE_ID].url
DETAIL_ORIGIN = "https://bgs-post-match-stats.firestoneapp.com"
REPLAY_ORIGIN = "https://xml.firestoneapp.com"
VIEWER_HOST = "replays.firestoneapp.com"
# Public metadata endpoint used by the official Firestone replay viewer.
VIEWER_METADATA = "https://itkmxena7k2kkmkgpevc6skcie0tlwmk.lambda-url.us-west-2.on.aws/"
MAX_DOWNLOAD = 16 * 1024 * 1024
MAX_XML = 128 * 1024 * 1024
MAX_HISTORY = 128 * 1024 * 1024
MAX_SHARE_FILE = 1024 * 1024
_BG_MODES = {"battlegrounds", "battlegrounds-friendly", "battlegrounds-duo"}
_REPLAY_KEY = re.compile(r"[A-Za-z0-9._/-]{1,300}\.zip")
_CARD_ID = re.compile(r"[A-Za-z0-9_]{1,80}")
_HEADERS = {"User-Agent": "KolodaHS BattlegroundsCrawler/1.0 (+https://kolodahs.ru)"}


def _positive_int(value: Any) -> int | None:
    if type(value) is int:
        return value if value >= 0 else None
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
        return int(value)
    return None


def _catalogue_record(entry: Any, *, history: bool = False) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    try:
        review_id = str(UUID(entry["reviewId"]))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    key = entry.get("replayKey")
    if not isinstance(key, str) or not _REPLAY_KEY.fullmatch(key):
        key = ""
    if key and any(part in {"", ".", ".."} for part in key.split("/")):
        key = ""
    hero = entry.get("playerCardId")
    if not isinstance(hero, str) or not _CARD_ID.fullmatch(hero):
        hero = ""
    build = _positive_int(entry.get("buildNumber"))
    played_at_ms = _positive_int(entry.get("creationTimestamp"))
    if isinstance(entry.get("creationTimestamp"), str) and re.fullmatch(r"[0-9]{13}", entry["creationTimestamp"]):
        played_at_ms = int(entry["creationTimestamp"])
    if played_at_ms is None or not 0 < played_at_ms < 4102444800000:
        return None
    if not history and (not key or not hero or build is None):
        return None
    public_metadata = {
        key: entry[key] for key in (
            "bgsAvailableTribes", "bgsBannedTribes", "bgsAnomalies",
            "bgsCompArchetype", "archetype", "finalComp",
        )
        if key in entry and (not history or entry[key] is not None)
    }
    return {
        "review_id": review_id, "replay_key": key, "hero_card_id": hero,
        "build": build or 0, "played_at_ms": played_at_ms,
        "turns": _positive_int(entry.get("gameDurationTurns")),
        "duration_seconds": _positive_int(entry.get("gameDurationSeconds")),
        "rating": _positive_int(entry.get("playerRank")),
        "catalogue": public_metadata,
    }


def _shared_review_id(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != VIEWER_HOST or parsed.path not in {"", "/"}:
        raise ValueError("Expected a public Firestone replay link")
    query = parse_qs(parsed.query, max_num_fields=8)
    values = query.get("reviewId", [])
    if len(values) != 1:
        raise ValueError("A Firestone replay link must identify one review")
    return str(UUID(values[0]))


def _shared_record(review_id: str, entry: Any, *, verified_bg_stats: bool = False) -> dict[str, Any] | None:
    if not isinstance(entry, dict) or entry.get("reviewId") != review_id:
        return None
    mode = entry.get("gameMode")
    if mode and not str(mode).startswith("battlegrounds"):
        return None
    known_mode = isinstance(mode, str) and mode in _BG_MODES
    if not (verified_bg_stats or known_mode or entry.get("bgsAvailableTribes") or entry.get("finalComp")):
        return None
    entry = dict(entry)
    if _positive_int(entry.get("creationTimestamp")) is None:
        try:
            played_at = datetime.fromisoformat(entry["creationDate"])
        except (KeyError, ValueError, TypeError):
            return None
        if played_at.tzinfo is None:
            return None
        entry["creationTimestamp"] = round(played_at.timestamp() * 1000)
    row = _catalogue_record(entry)
    if row is not None:
        if any(
            row[key] is not None and row[key] > 2**31 - 1
            for key in ("build", "turns", "duration_seconds", "rating")
        ):
            return None
        row["catalogue"]["discovery"] = "shared_replay"
        if known_mode:
            row["catalogue"]["gameMode"] = mode
        placement = _positive_int(entry.get("additionalResult"))
        if placement is not None and 1 <= placement <= (4 if mode == "battlegrounds-duo" else 8):
            row["catalogue"]["placement"] = placement
    return row


def _history_record(entry: dict[str, Any]) -> dict[str, Any] | None:
    row = _catalogue_record(entry, history=True)
    if row is None:
        return None
    metadata = row["catalogue"]
    for field in ("build", "turns", "duration_seconds", "rating"):
        value = row[field]
        if value is not None and value > 2**31 - 1:
            return None
    metadata["historyOnly"] = True
    metadata["gameMode"] = entry["gameMode"]
    placement = _positive_int(entry.get("additionalResult"))
    if placement is not None and 1 <= placement <= (4 if entry["gameMode"] == "battlegrounds-duo" else 8):
        metadata["placement"] = placement
    if entry.get("result") in ("won", "lost", "tied"):
        metadata["result"] = entry["result"]
    if type(entry.get("bgsPerfectGame")) is bool:
        metadata["bgsPerfectGame"] = entry["bgsPerfectGame"]
    new_rating = _positive_int(entry.get("newPlayerRank"))
    if new_rating is not None:
        metadata["newPlayerRank"] = new_rating
    stats = entry.get("postMatchStats")
    if isinstance(stats, dict) and isinstance(stats.get("boardHistory"), list):
        metadata["exportedBoardHistory"] = stats["boardHistory"]
    return row


def import_history(paths: list[Path], *, now: int) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for path in paths:
        try:
            if not path.is_file() or path.is_symlink():
                raise ValueError("History export must be a regular file")
            with path.open("rb") as source:
                body = source.read(MAX_HISTORY + 1)
            if len(body) > MAX_HISTORY:
                raise ValueError("History export exceeds the file limit")
            digest = hashlib.sha256(body).hexdigest()
            if history_file_seen(digest):
                totals["unchanged_files"] += 1
                continue
            data = json.loads(body, parse_constant=_invalid_constant, parse_float=_finite_float)
            entries = data.get("results") if isinstance(data, dict) else data
            if not isinstance(entries, list):
                raise ValueError("Expected a Firestone game history list")
        except (OSError, ValueError, UnicodeError, RecursionError):
            totals["invalid_files"] += 1
            continue

        records = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("gameMode"), str):
                totals["invalid_rows"] += 1
            elif entry["gameMode"] not in _BG_MODES:
                totals["other_modes"] += 1
            elif (row := _history_record(entry)) is not None:
                records.append(row)
            else:
                totals["invalid_rows"] += 1
        changed = store_history(records, now=now, digest=digest)
        if changed is None:
            totals["unchanged_files"] += 1
        else:
            totals["files_imported"] += 1
            totals["history_rows"] += len(records)
            totals["matches_written"] += changed
    return dict(totals)


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON number: {value}")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _invalid_constant(value)
    return number


def _json_body(body: bytes) -> Any:
    if body.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
            body = stream.read(MAX_DOWNLOAD + 1)
    if len(body) > MAX_DOWNLOAD:
        raise ValueError("JSON exceeds the download limit")
    return json.loads(body, parse_constant=_invalid_constant)


def _post_match(body: bytes) -> dict[str, Any]:
    payload = _json_body(body)
    if not isinstance(payload, dict) or not isinstance(payload.get("boardHistory"), list):
        raise ValueError("Missing Firestone board history")
    if not payload["boardHistory"] or not isinstance(payload.get("battleResultHistory"), (list, dict)):
        raise ValueError("Missing Firestone combat detail")
    return payload


def _replay_archive(body: bytes) -> tuple[bytes, str, int]:
    with ZipFile(io.BytesIO(body)) as archive:
        members = archive.infolist()
        if len(members) != 1 or members[0].filename != "replay.xml":
            raise ValueError("Expected one replay.xml in the Firestone archive")
        xml = members[0]
        if xml.compress_type not in {ZIP_DEFLATED, ZIP_STORED}:
            raise ValueError("Unsupported replay compression")
        if xml.flag_bits & 1:
            raise ValueError("Encrypted replay archives are unsupported")
        if not 0 < xml.file_size <= MAX_XML:
            raise ValueError("Replay XML exceeds the archive limit")
        with archive.open(xml) as stream:
            prefix = stream.read(4096)
            if not re.match(rb"\s*(?:<\?xml[^?]*\?>\s*)?<HSReplay(?:\s|>)", prefix):
                raise ValueError("Invalid HSReplay XML root")
            tail = prefix[-128:]
            while chunk := stream.read(256 * 1024):
                tail = (tail + chunk)[-128:]
            if not tail.rstrip().endswith(b"</HSReplay>"):
                raise ValueError("Incomplete HSReplay XML")
    return body, hashlib.sha256(body).hexdigest(), xml.file_size


def _replay_build(body: bytes) -> int:
    with ZipFile(io.BytesIO(body)) as archive, archive.open("replay.xml") as replay:
        head = replay.read(4096)
    game = re.search(rb"<Game\s[^>]*\bbuildNumber=\"([0-9]{1,9})\"", head)
    return int(game[1]) if game else 0


class _Downloader:
    def __init__(self, client: httpx.AsyncClient, interval: float) -> None:
        self.client = client
        self.interval = interval
        self.lock = asyncio.Lock()
        self.next_request = 0.0

    async def get(self, url: str) -> bytes:
        async with self.lock:
            await asyncio.sleep(max(0.0, self.next_request - time.monotonic()))
            self.next_request = time.monotonic() + self.interval
        async with self.client.stream("GET", url, headers=_HEADERS, follow_redirects=False) as response:
            if response.status_code == 429:
                async with self.lock:
                    self.next_request = max(self.next_request, time.monotonic() + 30)
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                body.extend(chunk)
                if len(body) > MAX_DOWNLOAD:
                    raise ValueError("Firestone response exceeds the download limit")
            return bytes(body)


async def collect_matches(
    client: httpx.AsyncClient, *, limit: int, interval: float = 0.125,
    share_urls: tuple[str, ...] = (),
) -> dict[str, Any]:
    if not source_operationally_enabled(CATALOGUE_ID):
        raise PermissionError("Firestone Battlegrounds sources are disabled")

    downloader = _Downloader(client, interval)
    records = {}
    if share_urls:
        ids = tuple(dict.fromkeys(_shared_review_id(url) for url in share_urls))
        discovery_count = len(ids)
        for review_id in ids:
            try:
                payload = _json_body(await downloader.get(f"{VIEWER_METADATA}/{review_id}"))
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in {403, 404, 410}:
                    continue
                raise
            record = _shared_record(review_id, payload)
            if record is not None:
                records[review_id] = record
    else:
        listing = _json_body(await downloader.get(f"{CATALOGUE_URL}?ts={int(time.time())}"))
        if not isinstance(listing, list):
            raise ValueError("Firestone perfect-games catalogue must be a list")
        discovery_count = len(listing)
        for entry in listing:
            row = _catalogue_record(entry)
            if row is not None:
                records.setdefault(row["review_id"], row)
    now = int(time.time())
    newly_queued = 0
    if not share_urls:
        newly_queued = await asyncio.to_thread(queue_catalogue_matches, list(records.values()), now=now)
    existing = existing_matches()
    if share_urls:
        pending = [
            row for key, row in records.items()
            if key not in existing or (not all(existing[key][:2]) and existing[key][2] <= now)
        ][:limit]
    else:
        pending = await asyncio.to_thread(pending_matches, now=now, limit=limit, history_only=False)

    components = await _collect_parts(downloader, pending, existing)
    after = existing_matches()
    complete = sum(stats and replay for stats, replay, _ in after.values())
    catalogue_complete = sum(all(after.get(key, (False, False, 0))[:2]) for key in records)
    return {
        "catalogue_rows": discovery_count,
        "catalogue_matches": len(records),
        "catalogue_complete": catalogue_complete,
        "catalogue_newly_queued": newly_queued,
        "catalogue_invalid_or_duplicate": discovery_count - len(records),
        "attempted": len(pending),
        "outside_catalogue_attempted": sum(row["review_id"] not in records for row in pending),
        "library_matches": len(after),
        "library_complete": complete,
        "library_partial": len(after) - complete,
        "components": dict(components),
    }


async def _collect_parts(
    downloader: _Downloader, pending: list[dict[str, Any]],
    existing: dict[str, tuple[bool, bool, int]],
) -> Counter[str]:
    components: Counter[str] = Counter()
    semaphore = asyncio.Semaphore(4)
    write_lock = asyncio.Lock()

    async def collect_one(row: dict[str, Any]) -> None:
        review_id = row["review_id"]
        has_stats, has_replay, _ = existing.get(review_id, (False, False, 0))
        stats = None
        replay = None
        retry = 3600
        async with semaphore:
            if not has_replay and not row["replay_key"]:
                try:
                    payload = _json_body(await downloader.get(f"{VIEWER_METADATA}/{review_id}"))
                    if not isinstance(payload, dict) or payload.get("reviewId") != review_id:
                        raise ValueError("Unexpected replay metadata")
                    resolved = _catalogue_record({**payload, "creationTimestamp": row["played_at_ms"]}, history=True)
                    if not resolved or not resolved["replay_key"]:
                        raise ValueError("Missing replay archive key")
                    row.update({field: row[field] or resolved[field] for field in ("replay_key", "hero_card_id", "build")})
                    row["catalogue"] = {**resolved["catalogue"], **row["catalogue"]}
                    async with write_lock:
                        await asyncio.to_thread(store_history, [row], now=int(time.time()))
                    components["viewer_metadata_found"] += 1
                except httpx.HTTPStatusError as exc:
                    components[f"viewer_metadata_http_{exc.response.status_code}"] += 1
                    if exc.response.status_code in {403, 404, 410}:
                        retry = 24 * 3600
                except (httpx.RequestError, ValueError, UnicodeError, OSError):
                    components["viewer_metadata_unavailable"] += 1

            for part, url, parser, already_stored in (
                ("post_match", f"{DETAIL_ORIGIN}/{review_id}.gz.json", _post_match, has_stats),
                ("replay", f"{REPLAY_ORIGIN}/{row['replay_key']}", _replay_archive, has_replay),
            ):
                if already_stored or (part == "replay" and not row["replay_key"]):
                    continue
                try:
                    body = await downloader.get(url)
                    value = await asyncio.to_thread(parser, body)
                except httpx.HTTPStatusError as exc:
                    code = exc.response.status_code
                    components[f"{part}_http_{code}"] += 1
                    if code in {403, 404, 410}:
                        retry = max(retry, 24 * 3600)
                except (httpx.RequestError, ValueError, UnicodeError, OSError, EOFError, BadZipFile, zlib.error):
                    components[f"{part}_unavailable"] += 1
                else:
                    components[f"{part}_downloaded"] += 1
                    if part == "post_match":
                        stats = value
                    else:
                        replay = value
            collected_at = int(time.time())
            async with write_lock:
                if replay and row["build"] == 0 and row["catalogue"].get("historyOnly"):
                    build = await asyncio.to_thread(_replay_build, replay[0])
                    if build:
                        row["build"] = build
                        await asyncio.to_thread(store_history, [row], now=collected_at)
                await asyncio.to_thread(
                    save_match, row, stats, replay, now=collected_at, retry_at=collected_at + retry
                )

    await asyncio.gather(*(collect_one(row) for row in pending))
    return components


async def collect_history(
    client: httpx.AsyncClient, *, limit: int, paths: list[Path], interval: float = 0.125,
) -> dict[str, Any]:
    if not source_operationally_enabled(CATALOGUE_ID):
        raise PermissionError("Firestone Battlegrounds sources are disabled")
    now = int(time.time())
    result: dict[str, Any] = await asyncio.to_thread(import_history, paths, now=now)
    pending = await asyncio.to_thread(pending_matches, now=now, limit=limit, history_only=True)
    existing = await asyncio.to_thread(existing_matches) if pending else {}
    result["attempted"] = len(pending)
    try:
        async with asyncio.timeout(480):
            result["components"] = dict(await _collect_parts(_Downloader(client, interval), pending, existing))
    except TimeoutError:
        result["resumes_next_run"] = True
    return result


def _read_share_files(paths: list[Path], *, now: int) -> dict[str, int]:
    totals: Counter[str] = Counter(files_seen=0, invalid_files=0, links_seen=0, invalid_links=0)
    review_ids: set[str] = set()
    for path in paths:
        totals["files_seen"] += 1
        try:
            if not path.is_file() or path.is_symlink():
                raise ValueError("Expected a regular share file")
            with path.open("rb") as stream:
                body = stream.read(MAX_SHARE_FILE + 1)
            if len(body) > MAX_SHARE_FILE:
                raise ValueError("Share file is too large")
            lines = body.decode("utf-8-sig").splitlines()
        except (OSError, UnicodeError, ValueError):
            totals["invalid_files"] += 1
            continue
        for line in lines:
            url = line.strip()
            if not url or url.startswith("#"):
                continue
            totals["links_seen"] += 1
            try:
                review_ids.add(_shared_review_id(url))
            except ValueError:
                totals["invalid_links"] += 1
    totals["unique_links"] = len(review_ids)
    totals["newly_queued_links"] = queue_shared_reviews(review_ids, now=now)
    return dict(totals)


async def collect_shared_matches(
    client: httpx.AsyncClient, *, limit: int, paths: list[Path],
    interval: float = 0.125, timeout: float = 90,
) -> dict[str, Any]:
    if not source_operationally_enabled(CATALOGUE_ID):
        raise PermissionError("Firestone Battlegrounds sources are disabled")
    now = int(time.time())
    result: dict[str, Any] = await asyncio.to_thread(_read_share_files, paths, now=now)
    ids = await asyncio.to_thread(pending_shared_reviews, now=now, limit=limit)
    downloader = _Downloader(client, interval)
    semaphore = asyncio.Semaphore(4)
    write_lock = asyncio.Lock()
    outcomes: Counter[str] = Counter()
    accepted: list[dict[str, Any]] = []

    async def resolve(review_id: str) -> None:
        async with semaphore:
            row = None
            verified_stats = None
            stage = "metadata"
            retry_delay = 3600
            try:
                payload = _json_body(await downloader.get(f"{VIEWER_METADATA}/{review_id}"))
                row = _shared_record(review_id, payload)
                if row is None:
                    candidate = _shared_record(review_id, payload, verified_bg_stats=True)
                    if candidate is None:
                        outcomes["metadata_not_battlegrounds_or_incomplete"] += 1
                        retry_delay = 24 * 3600
                    else:
                        stage = "post_match_verification"
                        body = await downloader.get(f"{DETAIL_ORIGIN}/{review_id}.gz.json")
                        verified_stats = await asyncio.to_thread(_post_match, body)
                        row = candidate
                        outcomes["verified_by_combat_detail"] += 1
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                outcomes[f"{stage}_http_{status}"] += 1
                if status in {401, 403, 404, 410}:
                    retry_delay = 24 * 3600
            except (httpx.RequestError, ValueError, UnicodeError, OSError, EOFError, zlib.error):
                outcomes[f"{stage}_unavailable"] += 1
            async with write_lock:
                resolved_at = int(time.time())
                if row is None:
                    await asyncio.to_thread(defer_shared_review, review_id, retry_at=resolved_at + retry_delay)
                elif await asyncio.to_thread(accept_shared_review, row, now=resolved_at):
                    if verified_stats is not None:
                        await asyncio.to_thread(
                            save_match, row, verified_stats, None, now=resolved_at, retry_at=0
                        )
                    accepted.append(row)

    try:
        async with asyncio.timeout(timeout):
            await asyncio.gather(*(resolve(review_id) for review_id in ids))
            if accepted:
                existing = await asyncio.to_thread(existing_matches)
                result["components"] = dict(await _collect_parts(downloader, accepted, existing))
    except TimeoutError:
        result["resumes_next_run"] = True
    result["selected_links"] = len(ids)
    result["public_matches_queued"] = len(accepted)
    result["metadata_outcomes"] = dict(outcomes)
    return result


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0), limits=httpx.Limits(max_connections=4)) as client:
        result = {}
        if args.share_file or args.share_inbox:
            paths = list(args.share_file)
            if args.share_inbox:
                paths.extend(sorted((library_path().parent / "firestone-share-inbox").glob("*.txt")))
            result["shared"] = await collect_shared_matches(client, paths=paths, limit=args.share_limit)
        scheduled = args.history_inbox or args.share_inbox
        if scheduled or not (args.history_file or args.share_file):
            try:
                catalogue_timeout = 450 if args.share_inbox else 540 if scheduled else None
                async with asyncio.timeout(catalogue_timeout):
                    result.update(await collect_matches(client, limit=args.limit, share_urls=tuple(args.share)))
            except (httpx.HTTPError, ValueError, TimeoutError) as exc:
                if not scheduled:
                    raise
                result["catalogue_failed"] = type(exc).__name__
        if args.history_file or args.history_inbox:
            paths = list(args.history_file)
            if args.history_inbox:
                paths.extend(sorted((library_path().parent / "firestone-history-inbox").glob("*.json")))
            result["history"] = await collect_history(client, limit=args.history_limit, paths=paths)
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100, choices=range(1, 1001), metavar="1..1000")
    parser.add_argument("--share", action="append", default=[], metavar="URL", help="Import a public Firestone replay link instead of the catalogue.")
    parser.add_argument("--share-file", action="append", default=[], type=Path, metavar="TXT", help="Queue public Firestone replay links, one per line.")
    parser.add_argument("--share-inbox", action="store_true", help="Process firestone-share-inbox and resume queued links alongside the catalogue.")
    parser.add_argument("--share-limit", type=int, default=100, choices=range(1, 1001), metavar="1..1000", help="Maximum queued public links to resolve this run.")
    parser.add_argument("--history-file", action="append", default=[], type=Path, metavar="JSON", help="Import a player-provided Firestone game history.")
    parser.add_argument("--history-inbox", action="store_true", help="Scan firestone-history-inbox under the data directory and resume history imports.")
    parser.add_argument("--history-limit", type=int, default=250, choices=range(1, 1001), metavar="1..1000", help="Maximum queued player matches to fetch in this run.")
    parser.add_argument("--history-report", action="store_true", help="Report player-history match groups from local storage.")
    parser.add_argument("--classify-only", action="store_true", help="Enrich saved matches without fetching replays.")
    args = parser.parse_args()
    importing = bool(args.share or args.share_file or args.share_inbox or args.history_file or args.history_inbox)
    if (args.classify_only or args.history_report) and importing:
        parser.error("A local report or classification cannot be combined with imports")
    if args.share and (args.share_file or args.share_inbox or args.history_file or args.history_inbox):
        parser.error("Direct --share imports cannot be combined with batch or scheduled imports")
    if len(args.share) > args.limit:
        parser.error("The number of share links exceeds --limit")
    if args.history_report and not args.classify_only:
        print(json.dumps(group_matches(day=None, patch=None, tribe=None, history_only=True), sort_keys=True))
        return 0
    if not source_operationally_enabled(CATALOGUE_ID):
        print(json.dumps({"skipped": "firestone_battlegrounds_disabled"}))
        return 0
    from .storage import root_dir

    try:
        with (root_dir() / "firestone-bg-matches.refresh.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(json.dumps({"skipped": "firestone_bg_match_refresh_in_progress"}))
                return 0
            from .firestone_bg_match_facts import enrich_library

            result = {} if args.classify_only else asyncio.run(_run(args))
            result["classification"] = enrich_library()
            if args.history_report:
                result["history_groups"] = group_matches(day=None, patch=None, tribe=None, history_only=True)
    except (httpx.HTTPError, ValueError, PermissionError) as exc:
        print(json.dumps({"failed": type(exc).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return int(
        bool(args.share) and result["catalogue_complete"] != result["catalogue_rows"]
        or bool(result.get("catalogue_failed"))
        or bool(args.history_file and result.get("history", {}).get("invalid_files"))
        or bool(args.share_file and (result["shared"]["invalid_files"] or result["shared"]["invalid_links"]))
    )


if __name__ == "__main__":
    raise SystemExit(main())
