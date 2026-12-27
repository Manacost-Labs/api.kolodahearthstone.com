"""Client for the private Phoenix browser. No provider keys or account state cross the socket."""

from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import socket
import threading
import time
from collections.abc import Awaitable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from time import monotonic
from typing import TypeVar
from urllib.parse import parse_qs, urlsplit

import httpx

from . import phoenix_account_pause as account_pause
from . import provider_usage
from .source_state import SourceState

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
CHALLENGES = frozenset({"challenge_confirmed", "challenge_timeout", "challenge_detected"})
ERROR_CODES = CHALLENGES | frozenset(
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
STOP_REASONS = CHALLENGES | account_pause.LOCAL_REASONS | frozenset(
    {
        "access_denied",
        "account_transport",
        "health_unavailable",
        "paused",
        "daily_limit",
        "browser_error",
        "FileNotFoundError",
        "ConnectionRefusedError",
        "PermissionError",
    }
)


_LOCAL_HOLDS = account_pause.LOCAL_REASONS | {
    "paused", "daily_limit", "overloaded", "batch_paused", "health_unavailable"
}
_ACCESS_PAUSES = CHALLENGES | {"access_denied"}


def _pause_reason(status: int, error: object, hint: object) -> str:
    """Distinguish a local deferral from a new response. Only persist fixed labels."""
    if status in {401, 403}:
        return "phoenix_browser_access_pause"
    if status == 503 and error == "upstream":
        return "phoenix_browser_service_pause"
    if status == 429 and error == "paused" and isinstance(hint, str):
        if hint in _ACCESS_PAUSES:
            return "phoenix_browser_access_pause"
        if hint == "unavailable":
            return "phoenix_browser_service_pause"
    return "phoenix_paused"


class PhoenixError(RuntimeError):
    def __init__(
        self,
        reason: str,
        status: int = 0,
        *,
        retry_after: str | None = None,
        pause_reason: str = "phoenix_paused",
        event_id: str | None = None,
    ):
        self.event_id = account_pause.event_reference(event_id) if reason == "challenge_confirmed" else None
        self.local_hold = reason in _LOCAL_HOLDS
        self.status_code = 0 if self.local_hold else status
        self.delay = account_pause.seconds(retry_after) if retry_after else 0
        self.reason = reason
        # Jobs that read stop_reason directly must honor the same host-wide
        # refusals as jobs that use batch_stop (including the first HTTP 429).
        self.stop_reason = f"phoenix_{reason}" if reason in STOP_REASONS else None
        if reason == "paused" and pause_reason in {
            "phoenix_paused",
            "phoenix_browser_access_pause",
            "phoenix_browser_service_pause",
        }:
            self.stop_reason = pause_reason
        elif reason in CHALLENGES:
            self.stop_reason = f"phoenix_{reason}"
        elif status in {401, 403} or reason == "access_denied":
            self.stop_reason = "phoenix_access_denied"
        elif status == 429 and reason not in {"paused", "daily_limit"}:
            self.stop_reason = "phoenix_rate_limited"
        elif reason == "overloaded":
            self.stop_reason = "phoenix_overloaded"
        elif (status == 503 and reason == "upstream") or (
            reason == "account_http" and status in {502, 503, 504}
        ):
            self.stop_reason = "phoenix_upstream_unavailable"
        observed = f" (HTTP {self.status_code})" if self.status_code else ""
        super().__init__(f"Phoenix {reason}{observed}")


@dataclass(frozen=True)
class BatchStop:
    reason: str
    failure: str
    retryable: bool

    def deferred(self) -> PhoenixError:
        """Same cause, no new upstream response or HTTP status for this item."""
        error = PhoenixError("batch_paused")
        error.stop_reason = self.reason
        return error


ACCOUNT_FAILURES = frozenset({
    "access_blocked", "authentication", "rate_limited", "upstream_5xx",
    "transport", "unavailable", "contract",
})

_BATCH_FAILURES = {
    **{f"phoenix_{value}": "transport" for value in STOP_REASONS},
    **{f"phoenix_{value}": "access_blocked" for value in CHALLENGES},
    "phoenix_access_denied": "access_blocked",
    "phoenix_account_challenge_pause": "access_blocked",
    "phoenix_account_busy": "unavailable",
    "phoenix_account_gate_unavailable": "unavailable",
    "phoenix_health_unavailable": "unavailable",
    "phoenix_account_rate_pause": "rate_limited",
    "phoenix_account_service_pause": "upstream_5xx",
    "phoenix_paused": "rate_limited",
    "phoenix_browser_access_pause": "access_blocked",
    "phoenix_browser_service_pause": "upstream_5xx",
    "phoenix_daily_limit": "rate_limited",
    "phoenix_rate_limited": "rate_limited",
    "phoenix_overloaded": "unavailable",
    "phoenix_upstream_unavailable": "upstream_5xx",
    "phoenix_request_limit": "rate_limited",
}


def batch_stop(exc: BaseException) -> BatchStop | None:
    """Distinguish a host-wide refusal from an individual page or schema error."""
    if not isinstance(exc, PhoenixError) or not exc.stop_reason:
        return None
    failure = _BATCH_FAILURES[exc.stop_reason]
    return BatchStop(
        exc.stop_reason, failure, failure in {"transport", "unavailable", "upstream_5xx"}
    )


TTL_CHECKS = frozenset({
    "hsreplay_assemble", "hsreplay_mulligan", "hsreplay_card_choices",
    "hsguru_matchups", "hsguru_mulligan",
})


def _zero(value: object) -> bool:
    return type(value) is int and value == 0


def _observation_time(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 48:
        return False
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.tzinfo is not None and stamp <= datetime.now(UTC)
    except (ValueError, OverflowError):
        return False


def nothing_due(source_id: str, result: Mapping[str, object]) -> bool:
    """A completed TTL check did not publish data and is not a failed refresh."""
    if (
        source_id not in TTL_CHECKS
        or result.get("state") != "ok"
        or result.get("ok") is not True
        or result.get("published") is not False
        or not _zero(result.get("attempted"))
        or not _observation_time(result.get("fetched_at"))
        or result.get("failed")
        or result.get("failures")
        or result.get("failure_reason_code")
        or result.get("stop_reason")
        or result.get("skipped_premium")
        or result.get("processing")
        or result.get("changed")
        or result.get("unchanged")
    ):
        return False
    if source_id == "hsreplay_assemble":
        formats = result.get("formats")
        return (
            isinstance(formats, Mapping)
            and bool(formats)
            and set(formats) <= {"standard", "wild"}
            and all(value == "fresh" for value in formats.values())
            and not result.get("published_formats")
            and _zero(result.get("requests", 0))
        )
    if source_id == "hsreplay_mulligan":
        aggregates = result.get("public_aggregates", {})
        if not isinstance(aggregates, Mapping) or not all(
            _zero(count) for count in aggregates.values()
        ):
            return False
    if "premium_session" in result:
        probe = result["premium_session"]
        if not isinstance(probe, Mapping) or probe.get("state") != "ok":
            return False
    entity = "slices" if source_id == "hsguru_matchups" else "targets"
    total, stored = result.get(entity), result.get(entity + "_with_data")
    return (
        type(total) is int and total > 0
        and type(stored) is int and stored == total
        and _zero(result.get(entity + "_due"))
        and result.get("serving_cached_dataset") is True
    )


def pipeline_fields(
    source_id: str, result: Mapping[str, object]
) -> dict[str, object]:
    """Normalize bounded labels for both the scheduled CLI and manual runs."""
    if nothing_due(source_id, result):
        return {"skipped": True, "reason": "nothing_due"}
    reason = result.get("stop_reason")
    fields = stop_fields(reason if isinstance(reason, str) else None)
    if reason == "card_index_unavailable":
        return {"stop_reason": reason, "failure_reason_code": "unavailable"}
    if reason == "premium_session":
        premium = result.get("premium_session")
        if isinstance(premium, Mapping):
            failure = premium.get("failure_reason_code")
            if premium.get("http_status") == 403 and not premium.get("local_hold"):
                fields["failure_reason_code"] = "access_blocked"
            elif isinstance(failure, str) and failure in ACCOUNT_FAILURES:
                fields["failure_reason_code"] = failure
            elif premium.get("state") in ("denied", "not_premium", "missing_session"):
                fields["failure_reason_code"] = "authentication"
    if (
        source_id in TTL_CHECKS
        and result.get("state") == "ok"
        and result.get("published") is False
        and result.get("serving_cached_dataset") is not True
    ):
        # The source claimed OK but neither published, served a copy, nor
        # proved that its results were still current. Preserve a specific stop.
        fields["state"] = SourceState.QUALITY_ERROR
        fields.setdefault("failure_reason_code", "contract")
    return dict(fields)


def stop_fields(reason: str | None) -> dict[str, str]:
    """Only bounded protocol codes belong in persisted source statuses."""
    if reason == "premium_session":
        # A missing or unverified account is not proof of an HTTP denial.
        return {"stop_reason": reason}
    if not reason or reason not in _BATCH_FAILURES:
        return {}
    return {
        "stop_reason": reason,
        "failure_reason_code": _BATCH_FAILURES[reason],
    }


def observed_stop_http(error: BaseException) -> dict[str, int]:
    """Only the physical request that stopped this batch can have an HTTP code."""
    if isinstance(error, PhoenixError) and error.stop_reason and not error.local_hold:
        status = error.status_code
        if type(status) is int and 100 <= status <= 599:
            return {"http_status": status}
    return {}


def slice_stop_fields(
    reason: str | None, rows: Iterable[Mapping[str, object]],
) -> dict[str, object]:
    fields = stop_fields(reason)
    if not fields:
        return {}
    observed = next((row["http_status"] for row in rows if "http_status" in row), None)
    return {
        **fields,
        "last_refresh_stop_reason": reason,
        "last_refresh_http_status": observed,
    }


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
    json_timing: tuple[tuple[str, str], ...] = ()


def _json_timing(result: dict) -> tuple[tuple[str, str], ...]:
    """Only numeric metadata from a public JSON result. Never forward raw headers."""
    fields = {}
    if result["status"] in (200, 202):
        wait = result.get("retry_after")
        if type(wait) is int and 0 < wait <= 86400:
            fields["retry-after"] = str(wait)
    clock = result.get("source_time")
    if result["status"] == 200 and isinstance(clock, dict):
        if "modified_unix" in clock:
            stamp = clock["modified_unix"]
            # The freshness check treats an invalid value differently from absence.
            fields["last-modified"] = (
                format_datetime(datetime.fromtimestamp(stamp, UTC), usegmt=True)
                if type(stamp) is int and 0 <= stamp <= 253402300799
                else "invalid"
            )
        if "age_seconds" in clock:
            age = clock["age_seconds"]
            fields["age"] = str(age) if type(age) is int and 0 <= age < 10**12 else "invalid"
    return tuple(fields.items())


def _exchange(options: dict) -> dict:
    wire = json.dumps(options, ensure_ascii=False).encode() + b"\n"
    if len(wire) > 16384:
        raise PhoenixError("request_too_large")
    with socket.socket(socket.AF_UNIX) as sock:
        # The health handler allows three seconds for a browser readiness check.
        sock.settimeout(
            4.0 if options == {"health": True} else options["timeout_ms"] / 1000 + 2
        )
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


# A socket refusal already pauses the shared browser. Avoid sending every
# subsequent page in a long batch across the socket and into the usage DB.
# One bounded entry per domain. First-party account reads do not use this.
_pauses: dict[str, tuple[str, float, str]] = {}
_pause_lock = threading.Lock()


def _paused(host: str) -> tuple[str, str] | None:
    with _pause_lock:
        entry = _pauses.get(host)
        if not entry:
            return None
        path, deadline, reason = entry
        left = deadline - monotonic()
        if left <= 0:
            _pauses.pop(host)
            return None
        if path != os.environ.get("HS_PHOENIX_SOCKET"):
            return None
        return reason, str(math.ceil(left))


def _remember_pause(host: str, delay: object, reason: str) -> str | None:
    if type(delay) is not int or not 1 <= delay <= 86400:
        return None
    path = os.environ.get("HS_PHOENIX_SOCKET")
    if not path:
        return None
    now = monotonic()
    until = now + delay
    with _pause_lock:
        old = _pauses.get(host)
        if old is None or old[0] != path or old[1] < until:
            _pauses[host] = path, until, reason
        else:
            delay = min(86400, math.ceil(old[1] - now))
    return str(delay)


def known_public_hold(url: str) -> PhoenixError | None:
    """Read the process-local copy of a public site's cooldown, without I/O."""
    if not supports(url):
        return None
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    if pending := _paused(host):
        cause, remaining = pending
        return PhoenixError("paused", pause_reason=cause, retry_after=remaining)
    return None


def shared_public_hold(url: str) -> PhoenixError | None:
    """Consult only the private health socket before a separate page collector."""
    if not supports(url):
        return None
    if pending := known_public_hold(url):
        return pending
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    try:
        snapshot = _exchange({"health": True})
    except (OSError, EOFError, ValueError, PhoenixError, KeyError):
        return PhoenixError("health_unavailable")
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("status") != 200
        or type(snapshot.get("version")) is not int
        or snapshot["version"] != 1
        or not isinstance(waits := snapshot.get("retry_after"), dict)
    ):
        return PhoenixError("health_unavailable")
    if host not in waits:
        if "limit" in snapshot:
            limit = snapshot["limit"]
            counts = snapshot.get("requests")
            if type(limit) is not int or not isinstance(counts, dict):
                return PhoenixError("health_unavailable")
            used = counts.get(host, 0)
            if type(used) is not int or used < 0:
                return PhoenixError("health_unavailable")
            if used >= limit:
                return PhoenixError("daily_limit")
        # A concurrent worker may have observed a stop while health was in flight.
        return known_public_hold(url)
    delay = waits[host]
    if type(delay) is not int or not 1 <= delay <= 86400:
        return PhoenixError("health_unavailable")
    causes = snapshot.get("pause_cause")
    hint = causes.get(host) if isinstance(causes, dict) else None
    reason = _pause_reason(429, "paused", hint)
    _remember_pause(host, delay, reason)
    return known_public_hold(url)


def read(
    url: str, *, kind: str, timeout_ms: int | None = None, full_page: bool = False
) -> Page:
    if not supports(url):
        raise PhoenixError("unsupported_origin")
    # The generic HTML/screenshot paths bypass replay(). Refuse locally
    # without consuming the browser quota or forwarding account data.
    host = urlsplit(url).hostname.removeprefix("www.")
    if host == "hsreplay.net" and requires_account(url):
        raise PhoenixError("account_required")
    if pending := known_public_hold(url):
        raise pending
    started = time.monotonic()
    options = {
        "url": url,
        "kind": kind,
        "full_page": full_page,
        "timeout_ms": max(1000, min(90000, timeout_ms or 45000)),
    }
    usage = {
        "url": url,
        "started": started,
        "profile": kind,
        "render": kind in {"screenshot", "html"},
    }
    try:
        try:
            result = _exchange(options)
        except (ValueError, EOFError, OSError) as exc:
            raise PhoenixError(type(exc).__name__) from None
        status = result["status"]
        if result.get("error") or not 200 <= status < 300:
            error = result.get("error")
            delay = None
            if status in {401, 403, 429, 503}:
                hold = _pause_reason(status, error, result.get("pause_cause"))
                delay = _remember_pause(host, result.get("retry_after"), hold)
                if status == 429 and error == "paused":
                    raise PhoenixError("paused", pause_reason=hold, retry_after=delay)
            if status == 403 and isinstance(error, str) and error in CHALLENGES:
                # The protocol v1 status is a stop signal, not HTTP evidence.
                seen = result.get("upstream_status")
                observed = seen if type(seen) is int and 100 <= seen <= 599 else 0
                raise PhoenixError(error, observed, retry_after=delay)
            if status in {401, 403}:
                reason = "access_denied"
            elif isinstance(error, str) and error in ERROR_CODES:
                reason = error
            else:
                reason = "upstream" if status else "unavailable"
            raise PhoenixError(reason, status, retry_after=delay)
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
            status=exc.status_code or None,
            **usage,
            outcome="failed",
            reason=exc.reason,
        )
        raise
    call_id = provider_usage.record_call(
        "phoenix", status=status, content=body, **usage
    )
    timing = _json_timing(result) if kind == "json" and host == "hsreplay.net" else ()
    return Page(body, status, final, result.get("image"), call_id, json_timing=timing)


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
    # Only the existing subscriber client may request filtered BG analytics.
    bg_analytics = parts.path.startswith(
        ("/analytics/query/battlegrounds_", "/api/v1/analytics/query/battlegrounds_")
    ) and "BattlegroundsMMRPercentile" in query
    return (
        wild_pool
        or bg_analytics
        # These lists carry subscriber-specific MMR, game mode or time filters.
        # An anonymous response can silently contain the default slice.
        or parts.path.rstrip("/") in {
            "/api/v1/account",
            "/api/v1/battlegrounds/heroes",
            "/api/v1/battlegrounds/duos/heroes",
            "/api/v1/battlegrounds/timewarped",
            "/api/v1/battlegrounds/trinkets",
            "/api/v1/arena/card_stats",
            "/api/v1/arena/card_packages",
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
    from .hsreplay_client import _assert_exact_hsreplay_https_url

    _assert_exact_hsreplay_https_url(url)
    if requires_account(url) or (
        include_opponent_groups and urlsplit(url).path.rstrip("/") == "/api/v1/mulligan"
    ):
        # The account stays in hs-data-api. Anonymous data cannot replace a
        # response whose dimensions depend on a subscription.
        if not enabled():
            return await _replay_account(url, source_id)
        async with account_pause.request_slot() as refusal:
            if refusal:
                # A deferred job spent no budget and observed no HTTP status.
                raise PhoenixError(refusal)
            if urlsplit(url).path.rstrip("/") == "/api/v1/arena/card_packages":
                from . import hsreplay_package_access as packages

                # The grant can change while waiting for the account slot.
                if url != packages.FULL_URL or not await asyncio.to_thread(packages.confirmed, source_id):
                    raise PhoenixError("arena_access_unconfirmed")
            return await _replay_account(url, source_id)
    with provider_usage.usage_source(source_id):
        page = await asyncio.to_thread(read, url, kind="json", timeout_ms=60000)
    if source_id == "hsreplay_arena_legendaries":
        from . import hsreplay_package_access as packages

        packages.observe_public(source_id, page.final_url, page.status_code, page.usage_call_id)
    return page


async def _replay_account(url: str, source_id: str) -> Page:
    from .hsreplay_client import _download_response_direct_unproxied

    usage = {"url": url, "source_id": source_id, "started": monotonic(), "profile": "account"}
    try:
        try:
            response = await _download_response_direct_unproxied(url, source_id=source_id)
        except httpx.HTTPStatusError as exc:
            raise PhoenixError(
                "account_http", exc.response.status_code,
                retry_after=exc.response.headers.get("retry-after"),
            ) from None
    except PhoenixError as exc:
        hold_reason = (
            "account_challenge_pause" if exc.reason == "challenge_confirmed"
            else "account_rate_pause" if exc.status_code == 429
            else "account_service_pause" if exc.status_code in {502, 503, 504}
            else None
        )
        try:
            if enabled() and hold_reason:
                await account_pause.persist_before_release(
                    hold_reason, str(exc.delay), event_id=exc.event_id,
                )
        finally:
            provider_usage.record_call(
                "phoenix", **usage, status=exc.status_code or None, outcome="failed", reason=exc.reason,
            )
        raise
    except httpx.TransportError:
        provider_usage.record_call(
            "phoenix", **usage, outcome="failed", reason="account_transport",
        )
        raise PhoenixError("account_transport") from None
    # Never pass an account body or response headers to the usage collector.
    provider_usage.record_call("phoenix", **usage, status=response.status_code)
    if enabled() and 200 <= response.status_code < 300:
        await asyncio.to_thread(account_pause.recovered)
    return Page(response.text, response.status_code, url)
