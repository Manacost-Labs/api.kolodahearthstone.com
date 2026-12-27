from __future__ import annotations

import hashlib
import threading
from typing import Any
from urllib.parse import parse_qs

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import bg_slice_cache
from .config import data_dir
from .sources import SOURCES
from .storage import load_dataset

PUBLIC_CACHE_CONTROL = "public, max-age=300, stale-while-revalidate=600"
NO_STORE_CACHE_CONTROL = "no-store"
_TIME_SENSITIVE_HSGURU_PATHS = frozenset({
    "/v1/hsguru/meta",
    "/v1/hsguru/archetypes",
    "/v1/hsguru/brawl/meta",
    "/v1/hsguru/brawl/decks",
    "/v1/hsguru/class-matchups",
    "/v1/hsguru/matchups",
    "/v1/hsguru/matchups/slices",
    "/v1/hsguru/mulligan",
    "/v1/hsguru/mulligan/slices",
    "/v1/hsguru/mulligan/history",
})
# A handler sets this on a degraded body (e.g. optional enrichment failed) so
# the revision ETag never pins it; the header itself is not sent to clients.
DEGRADED_RESPONSE_HEADER = "x-hs-degraded-response"


def _dynamic_hero_path(path: str) -> bool:
    if path.rstrip("/") in {
        "/v1/bg/heroes", "/v1/battlegrounds/heroes", "/v1/battlegrounds/heroes/compositions",
        "/api/bg/heroes",
    } or path.startswith("/api/bg/heroes/"):
        from .phoenix_transport import enabled

        # List age, fallback and detail coverage can change independently of the visible dates.
        return enabled()
    return False


def _no_store_path(path: str) -> bool:
    if path.rstrip("/") in _TIME_SENSITIVE_HSGURU_PATHS or _dynamic_hero_path(path):
        return True
    return path.startswith(
        (
            "/v1/constructed/hsguru-deck",
            "/v1/hsguru/archetypes/analysis",
            "/v1/hsguru/mulligan/coverage",
            "/v1/hsreplay/mulligan/coverage",
            "/v1/hsreplay/card-choices/coverage",
            "/v1/hsreplay/assemble",
            "/v1/hsguru/streaming-now",
            "/v1/hsguru/streamers/coverage",
            "/v1/leaderboards/coverage",
            "/v1/system/parsing-reliability",
            "/v1/search",
            "/v1/materials/",
            "/v1/mcp",
        )
    )


def _cacheable_path(path: str) -> bool:
    from .trinket_publication import SOURCE_IDS as trinket_ids

    if path.rstrip("/") == "/api/bg/trinkets" or (
        path.startswith("/datasets/") and path.removeprefix("/datasets/").rstrip("/") in trinket_ids
    ):
        # The public baseline can change while the provisional file stays put.
        return False
    if path.rstrip("/") in {
        "/api/bg/compositions/screenshot/latest",
        "/api/bg/compositions/screenshot/latest/image",
    }:
        # A binary asset can change without any dataset timestamp changing.
        return False
    if path.rstrip("/") in {"/v1/bg/minions", "/v1/battlegrounds/minions"} or (
        path.startswith("/v1/battlegrounds/minions/")
        and path.rstrip("/").endswith(("/stats", "/stats/history", "/stats/slices"))
    ):
        # Snapshot ids cannot represent changes in source age, refresh state or catalog data.
        return False
    if path.rstrip("/") in {
        "/v1/hsreplay/card-choices", "/v1/hsreplay/mulligan", "/v1/arena/legendary-winrates",
    }:
        # Age crosses a TTL without a write. These handlers use slice_response.
        return False
    if path.startswith("/datasets/") and (
        path.rstrip("/") in {
            "/datasets/hsguru_meta_matrix",
            "/datasets/hsguru_archetype_analysis",
            "/datasets/hsreplay_arena_legendaries",
            "/datasets/hsreplay_streamer_decks",
        }
        or path.removeprefix("/datasets/").rstrip("/") in bg_slice_cache.SOURCE_IDS
    ):
        from .phoenix_transport import enabled

        if enabled():
            # These handlers bind conditional responses to the validated document.
            return False
    if path.rstrip("/") in _TIME_SENSITIVE_HSGURU_PATHS or _dynamic_hero_path(path):
        # Slice or catalog freshness can change without another publication.
        return False
    if path.startswith(("/v1/search", "/v1/materials/", "/v1/mcp")):
        return False
    if path.startswith("/v1/constructed/hsguru-deck"):
        # This endpoint can refresh an exact archetype in process without
        # changing the disk catalogs. A disk-derived strong ETag could return
        # a false 304 for a newer live result.
        return False
    if path.startswith("/v1/hsguru/archetypes/analysis"):
        # The response combines a dataset row with the latest refresh status.
        # Those files are published independently, so a precomputed strong
        # ETag can race their reads and return a false 304 for changed freshness
        # metadata. Keep this endpoint coherent by evaluating every request.
        return False
    if path.startswith(
        (
            "/v1/hsguru/mulligan/coverage",
            "/v1/hsreplay/mulligan/coverage",
            "/v1/hsreplay/card-choices/coverage",
            "/v1/hsreplay/assemble",
            "/v1/leaderboards/coverage",
        )
    ):
        # Run rows change without a new snapshot (failed or unchanged pages);
        # Assemble answers carry ``state`` and ``stale`` of the status file and
        # of the request time, which no dataset revision covers.
        return False
    if path.startswith(("/v1/hsguru/streaming-now", "/v1/hsguru/streamers/coverage")):
        # "stale" is measured against the request time; a run-revision ETag
        # would keep a fresh-looking body after the timer stopped.
        return False
    if path.startswith("/v1/system/parsing-reliability"):
        # This report has moving time-window boundaries and generated_at even
        # without a database write. A strong shared ETag would be dishonest.
        return False
    if path.startswith(("/ops", "/admin", "/ui", "/health", "/v1/meta-intelligence")):
        return False
    if path.endswith("/health"):
        return False
    return path == "/datasets" or path.startswith(("/datasets/", "/api/", "/v1/"))


# path -> (file identity, fetched_at). Revisions run inside the async
# middleware, and the global fallback covers every source: parsing all
# published datasets (~260 MB) on each request held the event loop for about
# a second. Datasets are replaced atomically (tmp file + os.replace), so every
# write gets a new inode; mtime and size alone repeat for same-size rewrites
# within the filesystem's timestamp granularity.
_FETCHED_AT: dict[str, tuple[tuple[int, int, int, int], Any]] = {}
_FETCHED_AT_LOCK = threading.Lock()


def _read_fetched_at(source_id: str) -> str | None:
    dataset = load_dataset(source_id)
    value = dataset.get("fetched_at") if isinstance(dataset, dict) else None
    return value if isinstance(value, str) else None


def _dataset_fetched_at(source_id: str) -> Any:
    # The path of storage.dataset_path, without its directory creation: this
    # only reads metadata. Without a file, read through storage as before.
    path = data_dir() / "datasets" / f"{source_id}.json"
    try:
        stat = path.stat()
    except OSError:
        return _read_fetched_at(source_id)
    identity = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    key = str(path)
    with _FETCHED_AT_LOCK:
        cached = _FETCHED_AT.get(key)
    if cached and cached[0] == identity:
        return cached[1]
    value = _read_fetched_at(source_id)
    with _FETCHED_AT_LOCK:
        _FETCHED_AT[key] = (identity, value)
    return value


class _StateReadOnce:
    """One parser-control state read shared by every source of one revision.

    Each early source otherwise locks and parses the control state again.
    A storage error is raised again to each caller, which falls back as usual.
    """

    def __init__(self) -> None:
        self._result: Any = None
        self._error: Exception | None = None

    def read_state(self) -> Any:
        if self._result is None and self._error is None:
            from .parser_control import parser_control_store

            try:
                self._result = parser_control_store().read_state()
            except Exception as exc:  # noqa: BLE001 - re-raised to every caller
                self._error = exc
        if self._error is not None:
            raise self._error
        return self._result


def _dataset_timestamp(source_id: str, *, store: Any = None) -> str | None:
    try:
        value = _dataset_fetched_at(source_id)
    except (OSError, ValueError):
        return None
    if not value:
        return None
    try:
        from .parser_control import publication_cache_token

        control_token = publication_cache_token(source_id, store=store)
    except Exception:
        control_token = ""
    return f"{value}:{control_token}" if control_token else str(value)


def _latest_dataset_timestamp() -> str | None:
    store = _StateReadOnce()
    values = [
        value
        for source in SOURCES
        if (value := _dataset_timestamp(source.id, store=store))
    ]
    return max(values) if values else None


def _db_revision(path: str) -> str | None:
    try:
        if path.startswith(("/v1/constructed/decks", "/api/db/decks")):
            from .db import get_db_connection

            conn = get_db_connection()
            try:
                row = conn.execute("SELECT MAX(updated_at) FROM decks").fetchone()
                return str(row[0]) if row and row[0] else None
            finally:
                conn.close()
        if path.startswith(("/v1/constructed/archetypes", "/api/db/archetypes")):
            from .hsreplay_archetypes_db import latest_run

            run = latest_run() or {}
            return str(run.get("completed_at") or run.get("started_at") or "") or None
        if path.startswith("/v1/hsguru/matchups"):
            from .hsguru_matchups import latest_revision as hsguru_matchups_revision

            return hsguru_matchups_revision()
        if path.startswith(("/v1/hsguru/streamers", "/v1/hsguru/streamer-decks")):
            from .hsguru_streamers import cache_revision as hsguru_streamers_revision

            return hsguru_streamers_revision()
        if path.startswith(("/v1/hsguru/mulligan", "/v1/hsguru/class-matchups")):
            from .hsguru_mulligan import latest_revision as hsguru_stats_revision

            return hsguru_stats_revision()
        if path.startswith("/v1/hsreplay/card-choices"):
            from .hsreplay_card_choices import latest_revision as card_choices_revision

            return card_choices_revision()
        if path.startswith("/v1/hsreplay/mulligan"):
            from .hsreplay_mulligan import latest_revision as hsreplay_mulligan_revision

            return hsreplay_mulligan_revision()
        if path.startswith("/v1/leaderboards"):
            from .blizzard_leaderboards import latest_revision as leaderboards_revision

            return leaderboards_revision()
        if path.startswith("/v1/battlegrounds/minions") and (
            path.endswith(("/stats", "/stats/history", "/stats/slices"))
        ):
            from .hsreplay_bg_minion_stats import latest_revision

            return latest_revision()
        if path.startswith(
            (
                "/v1/bg/minions",
                "/v1/battlegrounds/minions",
                "/api/db/bg/minions",
            )
        ):
            from .hsreplay_bg_minions_db import latest_run

            run = latest_run() or {}
            return str(run.get("completed_at") or run.get("started_at") or "") or None
    except Exception:
        return None
    return None


def cache_revision(path: str, query_string: bytes) -> str:
    if path.startswith("/datasets/"):
        source_id = path.removeprefix("/datasets/").split("/", 1)[0]
        return _dataset_timestamp(source_id) or "not-cached"
    if path.startswith("/v1/arena/classes"):
        query = parse_qs(query_string.decode("utf-8", errors="ignore"))
        source_id = (
            query.get("source_id") or ["hsreplay_arena_class_pages_firecrawl"]
        )[0]
        return _dataset_timestamp(source_id) or "not-cached"
    if path.startswith("/v1/arena/cards"):
        return _dataset_timestamp("hsreplay_arena_cards_advanced") or "not-cached"
    if path.startswith("/v1/battlegrounds/timewarped"):
        # ``stale`` depends on the request time: the revision changes with it.
        from .hsreplay_bg_timewarped import cache_revision as timewarped_revision

        return timewarped_revision()
    if path.startswith("/v1/battlegrounds/heroes/stats"):
        # ``stale`` depends on the request time; composition names come from
        # the hero detail bundle and the composition statistics set.
        from .hsreplay_bg_hero_stats import cache_revision as hero_stats_revision

        return ":".join(
            [
                hero_stats_revision(),
                *(
                    _dataset_timestamp(source_id) or "not-cached"
                    for source_id in (
                        "hsreplay_battlegrounds_hero_details",
                        "hsreplay_battlegrounds_compositions",
                    )
                ),
            ]
        )
    if path.startswith("/v1/battlegrounds/heroes/compositions"):
        # Tribes come from the composition statistics set.
        return ":".join(
            _dataset_timestamp(source_id) or "not-cached"
            for source_id in (
                "hsreplay_battlegrounds_hero_details",
                "hsreplay_battlegrounds_compositions",
            )
        )
    if path.startswith(
        (
            "/v1/bg/heroes",
            "/v1/battlegrounds/heroes",
            "/api/bg/heroes",
        )
    ):
        # The list numbers come from the daily hero list when it is fresher.
        return ":".join(
            _dataset_timestamp(source_id) or "not-cached"
            for source_id in (
                "hsreplay_battlegrounds_hero_details",
                "hsreplay_battlegrounds_heroes",
            )
        )
    if path.startswith("/v1/constructed/hsguru-deck"):
        from .hsguru_decks import hsguru_matrix_cache_revision

        query = parse_qs(query_string.decode("utf-8", errors="ignore"))
        format_name = (query.get("format_name") or ["standard"])[0]
        rank = (query.get("rank") or ["legend"])[0]
        if format_name in {"standard", "wild"}:
            catalog_rank = rank if rank in {"legend", "all"} else "all"
            source_id = f"hsguru_deck_catalog_{format_name}_{catalog_rank}"
            catalog_revision = _dataset_timestamp(source_id) or "not-cached"
            return f"{catalog_revision}:{hsguru_matrix_cache_revision()}"
    if path.startswith("/v1/hsguru/archetypes"):
        from .hsguru_decks import hsguru_matrix_cache_revision

        return hsguru_matrix_cache_revision()
    if path.startswith(("/v1/hsguru/brawl/", "/v1/hsguru/esports/")):
        source_id = (
            "hsguru_brawl"
            if path.startswith("/v1/hsguru/brawl/")
            else "hsguru_esports_points"
            if path.startswith("/v1/hsguru/esports/points")
            else "hsguru_esports_legacy"
            if path.startswith("/v1/hsguru/esports/legacy/")
            else "hsguru_esports_tournaments"
        )
        return _dataset_timestamp(source_id) or "not-cached"
    db_revision = _db_revision(path)
    if db_revision:
        return db_revision
    return _latest_dataset_timestamp() or "not-cached"


def build_etag(path: str, query_string: bytes, revision: str) -> str:
    seed = b"\0".join([path.encode(), query_string, revision.encode()])
    return f'"{hashlib.sha256(seed).hexdigest()}"'


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    normalized = etag.removeprefix("W/")
    return any(
        candidate.strip().removeprefix("W/") in {"*", normalized}
        for candidate in header.split(",")
    )


def slice_response(request: Request, payload: dict[str, Any]) -> Response:
    """Bind the ETag to the chosen slice, including stale and catalog-derived fields."""
    response = JSONResponse(payload)
    etag = build_etag(
        request.url.path, request.scope.get("query_string") or b"",
        hashlib.sha256(response.body).hexdigest(),
    )
    headers = {"Cache-Control": "no-cache", "ETag": etag}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    return response


class PublicCacheMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") != "GET":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if not _cacheable_path(path):
            if not _no_store_path(path):
                await self.app(scope, receive, send)
                return

            async def no_store_headers(message: dict[str, Any]) -> None:
                if message.get("type") == "http.response.start":
                    headers = MutableHeaders(scope=message)
                    headers["Cache-Control"] = NO_STORE_CACHE_CONTROL
                    if "etag" in headers:
                        del headers["etag"]
                    if DEGRADED_RESPONSE_HEADER in headers:
                        del headers[DEGRADED_RESPONSE_HEADER]
                await send(message)

            await self.app(scope, receive, no_store_headers)
            return

        request = Request(scope, receive=receive)
        revision = cache_revision(path, scope.get("query_string") or b"")
        etag = build_etag(path, scope.get("query_string") or b"", revision)
        requested_not_modified = _etag_matches(
            request.headers.get("if-none-match"), etag
        )
        not_modified = False

        async def cache_headers(message: dict[str, Any]) -> None:
            nonlocal not_modified
            if (
                message.get("type") == "http.response.start"
                and 200 <= int(message.get("status") or 0) < 300
            ):
                headers = MutableHeaders(scope=message)
                if DEGRADED_RESPONSE_HEADER in headers:
                    del headers[DEGRADED_RESPONSE_HEADER]
                    headers["Cache-Control"] = NO_STORE_CACHE_CONTROL
                    if "etag" in headers:
                        del headers["etag"]
                    await send(message)
                    return
                headers["Cache-Control"] = PUBLIC_CACHE_CONTROL
                headers["ETag"] = etag
                if requested_not_modified:
                    not_modified = True
                    message["status"] = 304
                    if "content-length" in headers:
                        del headers["content-length"]
                    if "content-type" in headers:
                        del headers["content-type"]
            elif message.get("type") == "http.response.body" and not_modified:
                message = dict(message)
                message["body"] = b""
            await send(message)

        await self.app(scope, receive, cache_headers)
