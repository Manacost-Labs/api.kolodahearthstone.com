from __future__ import annotations

import asyncio
import json
import time
from contextvars import ContextVar
from dataclasses import replace
from functools import wraps
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field

from . import provider_usage
from .config import scrape_do_timeout_seconds, scrape_do_token
from .scrape_do_budget import ScrapeDoBudgetExceeded, open_budgeted

_lab_receipt: ContextVar[dict | None] = ContextVar("scrape_do_lab_receipt", default=None)


def _capture_lab_receipt(headers: Mapping[str, str], status: int) -> None:
    receipt = _lab_receipt.get()
    if receipt is not None:
        receipt.update(credits=_header_int({k.lower(): v for k, v in headers.items()}, "scrape.do-request-cost"), status=status)

SCRAPE_DO_URL = "https://api.scrape.do/"
SCRAPE_DO_MIN_TIMEOUT_MS = 5_000
SCRAPE_DO_MAX_TIMEOUT_MS = 120_000
SCRAPE_DO_MIN_RETRY_TIMEOUT_MS = 5_000
SCRAPE_DO_MAX_RETRY_TIMEOUT_MS = 55_000
SCRAPE_DO_MAX_SESSION_ID = 1_000_000
SCRAPE_DO_MAX_WAIT_SELECTOR_LENGTH = 200

_TRANSIENT_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
_ACCOUNT_HTTP_STATUSES = frozenset({401})
SAFE_TARGET_RESPONSE_HEADERS = frozenset(
    {
        "date",
        "age",
        "etag",
        "last-modified",
        "cache-control",
        "cf-cache-status",
    }
)
MAX_SAFE_TARGET_HEADER_VALUE_LENGTH = 512


class ScrapeDoRequestError(RuntimeError):
    """A Scrape.do failure with an explicit retry classification."""

    retryable = False

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        request_cost: int = 0,
        super_proxy: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.request_cost = max(0, int(request_cost))
        self.super_proxy = super_proxy


class ScrapeDoTransientError(ScrapeDoRequestError):
    """A temporary provider, concurrency, or transport failure."""

    retryable = True


class ScrapeDoAccountError(ScrapeDoRequestError):
    """The Scrape.do subscription or token cannot currently serve requests."""


@dataclass(frozen=True)
class ScrapeDoScrape:
    html: str
    status_code: int
    final_url: str
    request_cost: int
    credits_remaining: int | None
    super_proxy: bool
    screenshot: str | None = None
    target_headers: dict[str, str] = field(default_factory=dict)
    acquisition_id: str | None = None
    cost_basis: str = "estimated"
    usage_call_id: int | None = None

    @property
    def content_length(self) -> int:
        return len(self.html.encode("utf-8", errors="replace"))


class ScrapeDoContentError(RuntimeError):
    """A billed Scrape.do response that failed response-body decoding."""

    def __init__(self, message: str, *, scrape: ScrapeDoScrape) -> None:
        super().__init__(message)
        self.scrape = scrape


def _header_int(headers: Mapping[str, str], name: str) -> int | None:
    value = headers.get(name)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    value = headers.get("Retry-After") or headers.get("retry-after")
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, parsed)


def _safe_target_response_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Keep only bounded, non-secret target representation metadata."""

    safe: dict[str, str] = {}
    for raw_name, raw_value in headers.items():
        name = str(raw_name).strip().lower()
        if name not in SAFE_TARGET_RESPONSE_HEADERS or not isinstance(raw_value, str):
            continue
        value = raw_value.strip()
        if (
            not value
            or len(value) > MAX_SAFE_TARGET_HEADER_VALUE_LENGTH
            or "\r" in value
            or "\n" in value
        ):
            continue
        safe[name] = value
    return safe


def _clamp_timeout_ms(timeout_ms: int) -> int:
    return min(
        SCRAPE_DO_MAX_TIMEOUT_MS,
        max(SCRAPE_DO_MIN_TIMEOUT_MS, int(timeout_ms)),
    )


def _clamp_retry_timeout_ms(retry_timeout_ms: int) -> int:
    return min(
        SCRAPE_DO_MAX_RETRY_TIMEOUT_MS,
        max(SCRAPE_DO_MIN_RETRY_TIMEOUT_MS, int(retry_timeout_ms)),
    )


def _scrape_url_sync(
    url: str,
    *,
    render: bool = True,
    super_proxy: bool = False,
    headers: Mapping[str, str] | None = None,
    forward_headers: bool = False,
    wait_ms: int | None = None,
    timeout_ms: int | None = None,
    retry_timeout_ms: int | None = None,
    screenshot: bool = False,
    full_screenshot: bool = False,
    disable_retries: bool = False,
    wait_selector: str | None = None,
    session_id: int | None = None,
    block_resources: bool | None = None,
) -> ScrapeDoScrape:
    token = scrape_do_token()
    if not token:
        raise RuntimeError("Scrape.do token is not configured")
    # Scrape.do implicitly enables rendering for a screenshot.
    render = render or screenshot
    params = {
        "token": token,
        "url": url,
        "render": str(bool(render)).lower(),
        **({"super": "true"} if super_proxy else {}),
    }
    if disable_retries:
        params["disableRetry"] = "true"
    if headers:
        params["forwardHeaders" if forward_headers else "extraHeaders"] = "true"
    if wait_ms is not None and render:
        params["customWait"] = str(max(0, int(wait_ms)))
    if timeout_ms is not None:
        params["timeout"] = str(_clamp_timeout_ms(timeout_ms))
    # Browser-only options: wait for the target's own markup instead of a
    # fixed delay, and keep the provider's resource blocking explicit.
    if wait_selector and render:
        selector = str(wait_selector).strip()
        if len(selector) > SCRAPE_DO_MAX_WAIT_SELECTOR_LENGTH:
            raise ValueError("Scrape.do waitSelector is too long")
        params["waitSelector"] = selector
    if block_resources is not None and render:
        params["blockResources"] = str(bool(block_resources)).lower()
    # A sticky session keeps one proxy IP; Scrape.do rotates it on failure.
    if session_id is not None:
        params["sessionId"] = str(int(session_id) % SCRAPE_DO_MAX_SESSION_ID)
    # retryTimeout is supported only by Scrape.do's non-rendered request path.
    if retry_timeout_ms is not None and not render:
        params["retryTimeout"] = str(_clamp_retry_timeout_ms(retry_timeout_ms))
    if screenshot:
        params["returnJSON"] = "true"
        params["fullScreenShot" if full_screenshot else "screenShot"] = "true"
    endpoint = f"{SCRAPE_DO_URL}?{urllib.parse.urlencode(params)}"
    request_headers = (
        dict(headers or {})
        if forward_headers
        else {f"Sd-{name}": value for name, value in (headers or {}).items()}
    )
    request_headers.setdefault("User-Agent", "HSDataAPI/0.1 Scrape.do fallback")
    request = urllib.request.Request(
        endpoint,
        headers=request_headers,
    )
    request_timeout = scrape_do_timeout_seconds()
    if timeout_ms is not None:
        request_timeout = min(
            request_timeout,
            (_clamp_timeout_ms(timeout_ms) / 1000) + 15,
        )
    try:
        with open_budgeted(
            request,
            timeout=request_timeout,
            token=token,
            target_url=url,
            render=render,
            super_proxy=super_proxy,
        ) as response:
            _capture_lab_receipt(response.headers, int(response.status))
            raw = response.read()
            response_headers = {
                key.lower(): value for key, value in response.headers.items()
            }
            status_code = int(response.status)
            final_url = str(
                response_headers.get("scrape.do-resolved-url")
                or response_headers.get("scrape.do-final-url")
                or url
            )
    except urllib.error.HTTPError as exc:
        _capture_lab_receipt(exc.headers or {}, exc.code)
        # Do not include exc.url: Scrape.do puts the secret token in it.
        detail = exc.read().decode("utf-8", errors="replace")
        detail = detail.replace(token, "<redacted>")
        error_type: type[ScrapeDoRequestError]
        if exc.code in _TRANSIENT_HTTP_STATUSES:
            error_type = ScrapeDoTransientError
        elif exc.code in _ACCOUNT_HTTP_STATUSES:
            error_type = ScrapeDoAccountError
        else:
            error_type = ScrapeDoRequestError
        error_headers = {
            key.lower(): value for key, value in (exc.headers or {}).items()
        }
        raise error_type(
            f"Scrape.do HTTP {exc.code}: {detail[:300]}",
            status_code=exc.code,
            retry_after_seconds=_retry_after_seconds(exc.headers or {}),
            request_cost=_header_int(
                error_headers,
                "scrape.do-request-cost",
            )
            or 0,
            super_proxy=super_proxy,
        ) from exc
    except urllib.error.URLError as exc:
        raise ScrapeDoTransientError(
            f"Scrape.do transport error: {exc.reason}",
            super_proxy=super_proxy,
        ) from exc
    except TimeoutError as exc:
        raise ScrapeDoTransientError(
            "Scrape.do request timed out",
            super_proxy=super_proxy,
        ) from exc
    body = raw.decode("utf-8", errors="replace")
    target_headers = _safe_target_response_headers(response_headers)
    request_cost = _header_int(response_headers, "scrape.do-request-cost")
    cost_basis = "reported" if request_cost is not None else "estimated"
    if request_cost is None:
        request_cost = (
            25 if render and super_proxy else 10 if super_proxy else 5 if render else 1
        )

    def content_error(message: str, *, parsed_html: str = "") -> ScrapeDoContentError:
        return ScrapeDoContentError(
            message,
            scrape=ScrapeDoScrape(
                html=parsed_html,
                status_code=status_code,
                final_url=final_url,
                request_cost=request_cost,
                credits_remaining=_header_int(
                    response_headers,
                    "scrape.do-remaining-credits",
                ),
                super_proxy=super_proxy,
                target_headers=target_headers,
            ),
        )

    image: str | None = None
    html = body
    if screenshot:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise content_error(
                "Scrape.do screenshot response is not valid JSON"
            ) from exc
        shots = payload.get("screenShots") if isinstance(payload, dict) else None
        if isinstance(shots, list) and shots and isinstance(shots[0], dict):
            value = shots[0].get("image")
            image = str(value) if value else None
        content = payload.get("content") if isinstance(payload, dict) else None
        html = str(content) if isinstance(content, str) else ""
        if not image:
            raise content_error(
                "Scrape.do screenshot response did not include an image",
                parsed_html=html,
            )
    if not html.strip() and not image:
        raise content_error("Scrape.do returned an empty body")
    return ScrapeDoScrape(
        html=html,
        status_code=status_code,
        final_url=final_url,
        request_cost=request_cost,
        credits_remaining=_header_int(
            response_headers,
            "scrape.do-remaining-credits",
        ),
        super_proxy=super_proxy,
        cost_basis=cost_basis,
        screenshot=image,
        target_headers=target_headers,
    )


def _recorded_scrape_url_sync(url: str, **kwargs) -> ScrapeDoScrape:
    """One Scrape.do HTTP call plus its provider-usage ledger row."""
    if not scrape_do_token():
        return _scrape_url_sync(url, **kwargs)
    render = bool(kwargs.get("render", True) or kwargs.get("screenshot", False))
    super_proxy = bool(kwargs.get("super_proxy", False))
    usage = {
        "url": url,
        "started": time.monotonic(),
        "profile": f"{'super' if super_proxy else 'standard'}"
        f"{'+render' if render else ''}",
        "render": render,
    }
    try:
        result = _scrape_url_sync(url, **kwargs)
    except ScrapeDoContentError as exc:
        scrape = getattr(exc, "scrape", None)
        provider_usage.record_call(
            "scrape_do",
            status=getattr(scrape, "status_code", None),
            outcome="failed",
            reason="content_error",
            content=getattr(scrape, "html", None),
            cost=getattr(scrape, "request_cost", 0),
            **usage,
        )
        raise
    except ScrapeDoRequestError as exc:
        reason = (
            f"http_{exc.status_code}"
            if exc.status_code
            else "timeout"
            if isinstance(exc.__cause__, TimeoutError)
            else "transport"
        )
        provider_usage.record_call(
            "scrape_do",
            status=exc.status_code,
            outcome="failed",
            reason=reason,
            cost=exc.request_cost,
            **usage,
        )
        raise
    except ScrapeDoBudgetExceeded:
        raise  # the shared ledger owns reservation and uncertain receipt accounting
    except Exception as exc:
        provider_usage.record_call(
            "scrape_do", outcome="failed", reason=type(exc).__name__, **usage
        )
        raise
    call_id = provider_usage.record_call(
        "scrape_do",
        status=getattr(result, "status_code", None),
        content=getattr(result, "html", None),
        cost=getattr(result, "request_cost", 0),
        cost_basis=str(getattr(result, "cost_basis", "estimated")),
        **usage,
    )
    if call_id is None:
        return result
    try:
        return replace(result, usage_call_id=call_id)
    except TypeError:
        return result


@wraps(_scrape_url_sync)
def scrape_url_sync(url: str, **kwargs) -> ScrapeDoScrape:
    from .meta_intelligence.budget import begin_attempt, finish_attempt

    if not scrape_do_token():
        return _scrape_url_sync(url, **kwargs)
    identity = begin_attempt(url)
    if identity is None:
        return _recorded_scrape_url_sync(url, **kwargs)
    receipt: dict = {}
    token = _lab_receipt.set(receipt)
    started = time.monotonic()
    outcome = "error"
    try:
        result = _recorded_scrape_url_sync(url, **kwargs)
        receipt.update(credits=result.request_cost, basis=result.cost_basis, status=result.status_code)
        outcome = "response"
        return replace(result, acquisition_id=identity)
    except ScrapeDoBudgetExceeded as error:
        if not error.submitted:
            receipt.update(credits=0, basis="not_sent")
            outcome = "budget_refused"
        raise
    finally:
        _lab_receipt.reset(token)
        finish_attempt(identity, credits=receipt.get("credits"),
                       basis=receipt.get("basis", "reported" if receipt.get("credits") is not None else "unknown"),
                       duration_ms=(time.monotonic()-started)*1000, outcome=outcome,
                       http_status=receipt.get("status"))


async def scrape_url(
    url: str,
    *,
    render: bool = True,
    super_proxy: bool = False,
    headers: Mapping[str, str] | None = None,
    forward_headers: bool = False,
    wait_ms: int | None = None,
    timeout_ms: int | None = None,
    retry_timeout_ms: int | None = None,
    screenshot: bool = False,
    full_screenshot: bool = False,
    disable_retries: bool = False,
    wait_selector: str | None = None,
    session_id: int | None = None,
    block_resources: bool | None = None,
) -> ScrapeDoScrape:
    return await asyncio.to_thread(
        scrape_url_sync,
        url,
        render=render,
        super_proxy=super_proxy,
        headers=headers,
        forward_headers=forward_headers,
        wait_ms=wait_ms,
        timeout_ms=timeout_ms,
        retry_timeout_ms=retry_timeout_ms,
        screenshot=screenshot,
        full_screenshot=full_screenshot,
        disable_retries=disable_retries,
        wait_selector=wait_selector,
        session_id=session_id,
        block_resources=block_resources,
    )
