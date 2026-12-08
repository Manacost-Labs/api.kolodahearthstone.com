"""Poll known Hearthstone streamers through Twitch's official Helix API."""

from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import closing
from datetime import UTC, datetime
from itertools import batched
from typing import Any

import httpx

from . import hsguru_streamers_store as store
from .db import get_db_connection, init_db
from .hsguru_streamers import LIVE_LOCK_ID, LOGIN_RE, SOURCE_ID, TWITCH, economy_enabled
from .resource_locks import ResourceLocked, ResourceLockSet

TOKEN_URL = "https://id.twitch.tv/oauth2/token"
STREAMS_URL = "https://api.twitch.tv/helix/streams"
HEARTHSTONE_GAME_ID = "138585"
BATCH_SIZE = 100


class HelixUnavailable(RuntimeError):
    """Contains only a controlled reason, never an upstream body or request."""


def _json_object(response: httpx.Response, *, stage: str) -> dict[str, Any]:
    if response.status_code != 200:
        raise HelixUnavailable(f"{stage}_http_{response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        raise HelixUnavailable(f"{stage}_invalid_json") from None
    if not isinstance(payload, dict):
        raise HelixUnavailable(f"{stage}_invalid_json")
    return payload


def _normalize(item: dict[str, Any], user_id: str) -> dict[str, Any]:
    login = item.get("user_login")
    started_at = item.get("started_at")
    viewers = item.get("viewer_count")
    name = item.get("user_name")
    title = item.get("title")
    language = item.get("language")
    thumbnail = item.get("thumbnail_url")
    if (
        item.get("type") != "live"
        or not isinstance(login, str)
        or not LOGIN_RE.fullmatch(login)
        or not isinstance(viewers, int)
        or isinstance(viewers, bool)
        or viewers < 0
        or not isinstance(name, str)
        or not name
        or not isinstance(title, str)
        or not isinstance(language, str)
        or not language
        or not isinstance(thumbnail, str)
        or not thumbnail.startswith("https://")
        or not isinstance(started_at, str)
    ):
        raise HelixUnavailable("streams_invalid_row")
    try:
        started = datetime.fromisoformat(started_at)
        if started.tzinfo is None:
            raise ValueError
    except ValueError:
        raise HelixUnavailable("streams_invalid_start") from None
    return {
        "streamer_id": int(user_id),
        "login": login.lower(),
        "display_name": name,
        "title": title,
        "viewers": viewers,
        "language": language.lower(),
        "started_at": started.astimezone(UTC).isoformat(),
        "thumbnail_url": thumbnail.replace("{width}", "440").replace("{height}", "248"),
        "stream_url": f"{TWITCH}/{login.lower()}",
        # Helix knows the game category, not Battlegrounds, Standard, etc.
        # The public read may infer a format from a deck played in this broadcast.
    }


async def _fetch_live(
    client: httpx.AsyncClient, *, client_id: str, client_secret: str, ids: list[str]
) -> list[dict[str, Any]]:
    response = await client.post(
        TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        },
    )
    token = _json_object(response, stage="oauth").get("access_token")
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token):
        raise HelixUnavailable("oauth_token_missing")
    headers = {"Client-Id": client_id, "Authorization": f"Bearer {token}"}

    streams = []
    for batch in batched(ids, BATCH_SIZE):
        # One possible stream per requested ID, and first == batch capacity.
        # A nonempty cursor means we cannot interpret omitted IDs as offline.
        response = await client.get(
            STREAMS_URL,
            params={"user_id": list(batch), "first": BATCH_SIZE},
            headers=headers,
        )
        payload = _json_object(response, stage="streams")
        data, pagination = payload.get("data"), payload.get("pagination")
        if not isinstance(data, list) or not isinstance(pagination, dict) or pagination:
            raise HelixUnavailable("streams_incomplete")
        pending = set(batch)
        for item in data:
            user_id = item.get("user_id") if isinstance(item, dict) else None
            if not isinstance(user_id, str) or user_id not in pending:
                raise HelixUnavailable("streams_unexpected_user")
            pending.remove(user_id)
            game_id = item.get("game_id")
            if not isinstance(game_id, str):
                raise HelixUnavailable("streams_missing_category")
            if game_id == HEARTHSTONE_GAME_ID:
                streams.append(_normalize(item, user_id))
    return streams


async def refresh_live(
    *,
    client_id: str,
    client_secret: str,
    client: httpx.AsyncClient,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Publish only a complete known-channel observation, never paid fallback."""
    outcome = {"source_id": SOURCE_ID, "backend": "twitch_helix", "published": False}
    if not client_id or not client_secret:
        return {**outcome, "ok": False, "reason": "helix_credentials_missing"}
    lock = ResourceLockSet(
        [LIVE_LOCK_ID], metadata={"operation": "refresh_twitch_helix"}
    )
    try:
        lock.acquire()
    except ResourceLocked as exc:
        return {**outcome, "ok": True, **exc.as_outcome()}
    try:
        init_db()
        with closing(get_db_connection()) as conn:
            ids = [
                str(row[0])
                for row in conn.execute(
                    f"SELECT id FROM {store.STREAMERS} WHERE id > 0 ORDER BY id"
                )
            ]
            if not ids:
                return {
                    **outcome,
                    "ok": True,
                    "skipped": True,
                    "reason": "no_known_channels",
                }
            observed_at = (now or datetime.now(UTC)).isoformat()
            try:
                # The entire poll must finish comfortably before the next timer.
                async with asyncio.timeout(90):
                    streams = await _fetch_live(
                        client,
                        client_id=client_id,
                        client_secret=client_secret,
                        ids=ids,
                    )
            except HelixUnavailable as exc:
                return {**outcome, "ok": False, "reason": str(exc)}
            except (httpx.RequestError, httpx.InvalidURL, TimeoutError, ValueError):
                return {**outcome, "ok": False, "reason": "helix_request_failed"}

            run_id = store.start_run(conn, started_at=observed_at)
            count = store.replace_live(
                conn, run_id, streams, observed_at=observed_at, match_by_id=True
            )
            store.finish_run(
                conn,
                run_id,
                {
                    "finished_at": (now or datetime.now(UTC)).isoformat(),
                    "state": "ok",
                    "live_streams": count,
                    "deck_pages": 0,
                    "deck_rows": 0,
                    "decks_new": 0,
                    "decks_updated": 0,
                    "decks_complete": 0,
                    "profiles_attempted": 0,
                    "profiles_ok": 0,
                    "scrape_do_credits": 0,
                    "detail": {
                        "live_source": "twitch_helix",
                        "known_channels": len(ids),
                    },
                },
            )
        return {
            **outcome,
            "ok": True,
            "published": True,
            "live_streams": count,
            "known_channels": len(ids),
            "observed_at": observed_at,
        }
    finally:
        lock.release()


async def _scheduled_main() -> int:
    if not economy_enabled():
        print(json.dumps({"skipped": True, "reason": "economy_disabled"}))
        return 0
    from .parser_control import is_source_scheduled_enabled

    if not is_source_scheduled_enabled(SOURCE_ID):
        print(json.dumps({"skipped": True, "reason": "section_disabled"}))
        return 0
    async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
        result = await refresh_live(
            client_id=os.environ.get("HS_TWITCH_CLIENT_ID", "").strip(),
            client_secret=os.environ.get("HS_TWITCH_CLIENT_SECRET", "").strip(),
            client=client,
        )
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_scheduled_main()))
