"""Client for the private Phoenix browser. No provider keys or account state cross the socket."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import socket
import time
from collections.abc import Awaitable, Iterable
from dataclasses import dataclass
from typing import TypeVar
from urllib.parse import parse_qs, urlsplit

import httpx

from . import provider_usage

MAX_BODY = 32 * 1024 * 1024
SITES = frozenset({"www.hsguru.com", "hsguru.com", "hsreplay.net", "www.hsreplay.net"})


def enabled() -> bool:
    return bool(os.environ.get("HS_PHOENIX_SOCKET", "").strip())


def backend() -> str:
    return "phoenix" if enabled() else "scrape_do"


def job_concurrency(configured: int) -> int:
    # Each worker shares the same serial browser. Never queue a whole batch
    # behind a single page before its result can stop this job.
    return 1 if enabled() else max(1, configured)


def page_limit(default: int, requested: int | None) -> int:
    return max(0, default if requested is None else requested)


def request_budget(run_limit: int, paid_remaining: int, requested: int | None) -> int:
    # The transport enforces its own daily limit. Old provider bills must
    # never disable an independent local run, even on the cutover day.
    caps = [run_limit] if enabled() else [run_limit, paid_remaining]
    if requested is not None:
        caps.append(requested)
    return max(0, min(caps))


def usage_note(requests: int, credits: int, limit: int) -> str:
    if enabled():
        return f"Phoenix requests {requests}/{limit}"
    return f"scrape_do credits {credits}/{limit}"


def supports(url: str) -> bool:
    if not enabled():
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc.lower() in SITES


# Only protocol values belong in metrics. Never store an arbitrary remote
# error message or include URLs in a stop reason.
ERROR_CODES = frozenset(
    {
        "access_denied",
        "browser_error",
        "daily_limit",
        "empty_response",
        "invalid_json",
        "invalid_request",
        "overloaded",
        "paused",
        "response_too_large",
        "timeout",
        "unexpected_origin",
        "upstream",
    }
)
STOP_REASONS = frozenset(
    {
        "access_denied",
        "paused",
        "daily_limit",
        "browser_error",
        "FileNotFoundError",
        "ConnectionRefusedError",
        "PermissionError",
    }
)


class PhoenixError(RuntimeError):
    def __init__(self, reason: str, status: int = 0):
        self.status_code = status
        self.reason = reason
        self.stop_reason = f"phoenix_{reason}" if reason in STOP_REASONS else None
        super().__init__(f"Phoenix {reason} (HTTP {status})")


@dataclass(frozen=True)
class BatchStop:
    reason: str
    failure: str
    retryable: bool


def batch_stop(exc: BaseException) -> BatchStop | None:
    """Distinguish a host-wide refusal from an individual page or schema error."""
    if not isinstance(exc, PhoenixError):
        return None
    if exc.reason == "access_denied" or exc.status_code in {401, 403}:
        return BatchStop("phoenix_access_denied", "access_blocked", False)
    if exc.status_code == 429 or exc.reason in {"paused", "daily_limit"}:
        return BatchStop(
            exc.stop_reason or "phoenix_rate_limited", "rate_limited", False
        )
    if exc.reason == "overloaded":
        return BatchStop("phoenix_overloaded", "unavailable", True)
    if exc.stop_reason:
        return BatchStop(exc.stop_reason, "transport", True)
    return None


_T = TypeVar("_T")


async def gather_pages(calls: Iterable[Awaitable[_T]]) -> list[_T]:
    """Accept a lazy iterator: the next tab request cannot outlive a refusal."""
    if enabled():
        return [await call for call in calls]
    return list(await asyncio.gather(*calls))


@dataclass(frozen=True)
class Page:
    html: str
    status_code: int
    final_url: str
    screenshot: str | None = None
    usage_call_id: int | None = None
    request_cost: int = 0
    super_proxy: bool = False


def _exchange(options: dict) -> dict:
    wire = json.dumps(options, ensure_ascii=False).encode() + b"\n"
    if len(wire) > 16384:
        raise PhoenixError("request_too_large")
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(options["timeout_ms"] / 1000 + 2)
        sock.connect(os.environ["HS_PHOENIX_SOCKET"])
        sock.sendall(wire)
        with sock.makefile("rb") as stream, gzip.GzipFile(fileobj=stream) as gz:
            raw = gz.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise PhoenixError("response_too_large")
    data = json.loads(raw)
    if not isinstance(data, dict) or type(data.get("status")) is not int:
        raise PhoenixError("invalid_response")
    return data


def read(
    url: str, *, kind: str, timeout_ms: int | None = None, full_page: bool = False
) -> Page:
    if not supports(url):
        raise PhoenixError("unsupported_origin")
    started = time.monotonic()
    options = dict(
        url=url,
        kind=kind,
        full_page=full_page,
        timeout_ms=max(1000, min(90000, timeout_ms or 45000)),
    )
    usage = dict(
        url=url, started=started, profile=kind, render=kind in {"screenshot", "html"}
    )
    try:
        try:
            result = _exchange(options)
        except (ValueError, EOFError, OSError) as exc:
            raise PhoenixError(type(exc).__name__) from None
        status = result["status"]
        if result.get("error") or not 200 <= status < 300:
            error = result.get("error")
            if status in {401, 403}:
                reason = "access_denied"
            elif isinstance(error, str) and error in ERROR_CODES:
                reason = error
            else:
                reason = "upstream" if status else "unavailable"
            raise PhoenixError(reason, status)
        body, final = result.get("body"), result.get("url")
        if not isinstance(body, str) or not body.strip() or not isinstance(final, str):
            raise PhoenixError("empty_response", status)
        if not supports(final) or urlsplit(url).hostname.removeprefix(
            "www."
        ) != urlsplit(final).hostname.removeprefix("www."):
            raise PhoenixError("unexpected_origin", status)
        if kind == "screenshot" and not isinstance(result.get("image"), str):
            raise PhoenixError("missing_screenshot", status)
    except PhoenixError as exc:
        provider_usage.record_call(
            "phoenix",
            status=exc.status_code,
            **usage,
            outcome="failed",
            reason=exc.reason,
        )
        raise
    call_id = provider_usage.record_call(
        "phoenix", status=status, content=body, **usage
    )
    return Page(body, status, final, result.get("image"), call_id)


def requires_account(url: str) -> bool:
    """Only the existing, first-party API client can handle account-scoped reads."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    ranks = [
        v
        for k, values in query.items()
        if k.lower().replace("_", "") == "leaguerankrange"
        for v in values
    ]
    initiative = [
        v
        for k, values in query.items()
        if k.lower().replace("_", "") == "playerinitiative"
        for v in values
    ]
    wild_pool = parts.path.rstrip(
        "/"
    ) == "/analytics/query/list_decks_by_win_rate_v2" and any(
        "RANKED_WILD" in values
        for key, values in query.items()
        if key.lower().replace("_", "") == "gametype"
    )
    return (
        wild_pool
        # These hero lists carry subscriber-specific MMR and time filters.
        # An anonymous response can silently contain the default slice.
        or parts.path.rstrip("/") in {
            "/api/v1/account",
            "/api/v1/battlegrounds/heroes",
            "/api/v1/battlegrounds/duos/heroes",
        }
        or any(
            rank not in ("BRONZE_THROUGH_GOLD", "BRONZE", "SILVER", "GOLD")
            for rank in ranks
        )
        or any(value != "ALL" for value in initiative)
    )


async def replay(
    url: str, source_id: str, *, include_opponent_groups: bool = False
) -> Page:
    from .hsreplay_client import (
        _assert_exact_hsreplay_https_url,
        _download_response_direct_unproxied,
    )

    _assert_exact_hsreplay_https_url(url)
    if requires_account(url) or (
        include_opponent_groups and urlsplit(url).path.rstrip("/") == "/api/v1/mulligan"
    ):
        # The account stays in hs-data-api. Never silently substitute an anonymous
        # response for a request whose dimensions depend on a subscription.
        try:
            response = await _download_response_direct_unproxied(
                url, source_id=source_id
            )
        except httpx.HTTPStatusError as exc:
            raise PhoenixError("account_http", exc.response.status_code) from None
        return Page(response.text, response.status_code, url)
    with provider_usage.usage_source(source_id):
        return await asyncio.to_thread(read, url, kind="json", timeout_ms=60000)
