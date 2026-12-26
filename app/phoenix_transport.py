"""Client for the private Phoenix browser. No provider keys or account state cross the socket."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import socket
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from . import provider_usage

MAX_BODY = 32 * 1024 * 1024
SITES = frozenset({"www.hsguru.com", "hsguru.com", "hsreplay.net", "www.hsreplay.net"})


def enabled() -> bool:
    return bool(os.environ.get("HS_PHOENIX_SOCKET", "").strip())


def backend() -> str:
    return "phoenix" if enabled() else "scrape_do"


def request_budget(run_limit: int, paid_remaining: int, requested: int | None) -> int:
    # The transport enforces its own daily limit. Old provider bills must
    # never disable an independent local run, even on the cutover day.
    caps = [run_limit] if enabled() else [run_limit, paid_remaining]
    if requested is not None:
        caps.append(requested)
    return max(0, min(caps))


def supports(url: str) -> bool:
    if not enabled():
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc.lower() in SITES


class PhoenixError(RuntimeError):
    def __init__(self, reason: str, status: int = 0):
        self.status_code = status
        super().__init__(f"Phoenix {reason} (HTTP {status})")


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
            raise PhoenixError("upstream" if status else "unavailable", status)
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
            reason="transport_error",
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
    return (
        parts.path.rstrip("/") == "/api/v1/account"
        or any(
            rank not in ("BRONZE_THROUGH_GOLD", "BRONZE", "SILVER", "GOLD")
            for rank in ranks
        )
        or any(value != "ALL" for value in initiative)
    )


async def replay(url: str, source_id: str) -> Page:
    from .hsreplay_client import (
        _assert_exact_hsreplay_https_url,
        _download_text_direct_unproxied,
    )

    _assert_exact_hsreplay_https_url(url)
    if requires_account(url):
        # The account stays in hs-data-api. Never silently substitute an anonymous
        # response for a request whose dimensions depend on a subscription.
        content = await _download_text_direct_unproxied(url, source_id=source_id)
        return Page(content, 200, url)
    with provider_usage.usage_source(source_id):
        return await asyncio.to_thread(read, url, kind="json", timeout_ms=60000)
