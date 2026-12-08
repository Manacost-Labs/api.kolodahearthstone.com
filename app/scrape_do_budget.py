"""Cross-process credit circuit breaker for the Scrape.do account used by HSData.

All paid network attempts reserve their worst-case price before sending. The
provider opening balance seeds each UTC accounting month, so enabling this
mid-month does not grant another full allowance. Unknown costs stay reserved.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from http.client import HTTPException
from typing import Any

from . import provider_usage
from .config import parsesunix_state_dir
from .meta_intelligence.budget import BudgetExceeded
from .storage import root_dir

logger = logging.getLogger(__name__)
INFO_URL = "https://api.scrape.do/info"
DB_NAME = "scrape-do-budget.sqlite3"
# Use the highest public standard Scrape.do request price even for cheap
# profiles. A provider-side profile or redirect can change the billed price.
MAX_CREDITS_PER_ATTEMPT = 200
_COST = "scrape.do-request-cost"
_REMAINING = "scrape.do-remaining-credits"


class ScrapeDoBudgetExceeded(BudgetExceeded):
    def __init__(self, message: str, *, submitted: bool = False) -> None:
        super().__init__(message)
        self.submitted = submitted


def _is_hsreplay_target(target_url: str | None) -> bool:
    if not target_url:
        return False
    host = urllib.parse.urlsplit(target_url).hostname or ""
    return host == "hsreplay.net" or host.endswith(".hsreplay.net")


def check_paid_provider_send(target_url: str | None) -> None:
    """Prevent any new paid HSReplay send from bypassing the refresh's refusal."""
    if _is_hsreplay_target(target_url):
        from .hsreplay_client import check_shared_credit_refusal

        check_shared_credit_refusal()


def _remember_paid_refusal(target_url: str | None, error: ScrapeDoBudgetExceeded) -> None:
    if _is_hsreplay_target(target_url):
        from .hsreplay_client import remember_shared_credit_refusal

        remember_shared_credit_refusal(error)


def _integer(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdecimal()
        and len(value) <= 12
    ):
        return int(value)
    return None


def economy_enabled() -> bool:
    return os.getenv("HS_SCRAPE_DO_ECONOMY", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _limit() -> int:
    raw = os.getenv("HS_SCRAPE_DO_MONTHLY_CREDIT_LIMIT")
    value = _integer(raw) if raw is not None else 0
    if value is None:
        raise ScrapeDoBudgetExceeded("Invalid Scrape.do monthly limit configuration")
    return value


def monthly_budget_enabled() -> bool:
    return _limit() > 0


def _utcnow() -> datetime:
    return datetime.now(UTC)


class _NoProviderRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect is another outbound HTTP request, not part of this hold.
        # Let urllib report the original response as an HTTPError with headers.
        return None


def _open_single_request(request: urllib.request.Request, *, timeout: float) -> Any:
    return urllib.request.build_opener(_NoProviderRedirect()).open(request, timeout=timeout)


def _opening(token: str) -> tuple[int, int]:
    try:
        request = urllib.request.Request(
            INFO_URL + "?" + urllib.parse.urlencode({"token": token}),
            headers={"Accept": "application/json"},
        )
        with _open_single_request(request, timeout=5) as response:
            value = json.loads(response.read(4096))
        if isinstance(value, dict) and value.get("IsActive") is True:
            total = _integer(value.get("MaxMonthlyRequest"))
            remaining = _integer(value.get("RemainingMonthlyRequest"))
            if total and remaining is not None and remaining <= total:
                return total, total - remaining
    except (OSError, ValueError, HTTPException):
        raise ScrapeDoBudgetExceeded(
            "Cannot establish Scrape.do opening account usage"
        ) from None
    raise ScrapeDoBudgetExceeded("Cannot establish Scrape.do opening account usage")


@contextmanager
def _transaction():
    try:
        path = root_dir() / DB_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=8, isolation_level=None)
        try:
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS cycles (
                    period TEXT PRIMARY KEY, allowance INTEGER NOT NULL,
                    local_used INTEGER NOT NULL, observed_used INTEGER NOT NULL,
                    pending INTEGER NOT NULL DEFAULT 0,
                    stopped INTEGER NOT NULL DEFAULT 0
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY, period TEXT NOT NULL, started TEXT NOT NULL,
                    bound INTEGER NOT NULL, settled TEXT, billed INTEGER
                )"""
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS budget_attempts_pending "
                "ON attempts(period) WHERE settled IS NULL"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS budget_attempts_settled ON attempts(settled)"
            )
            yield conn
            conn.execute("COMMIT")
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        raise ScrapeDoBudgetExceeded("Scrape.do credit ledger unavailable") from None


def _reserve(token: str, limit: int, bound: int, *, priority: bool) -> int:
    reserve = _integer(os.getenv("HS_SCRAPE_DO_PRIORITY_CREDIT_RESERVE", "20000"))
    if reserve is None:
        raise ScrapeDoBudgetExceeded("Invalid Scrape.do priority reserve configuration")
    ceiling = limit if priority else max(0, limit - reserve)
    blocked = False
    attempt = None
    with _transaction() as db:
        now = _utcnow()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        period = start.strftime("%Y-%m")
        row = db.execute(
            "SELECT local_used, observed_used, pending, stopped FROM cycles WHERE period=?",
            (period,),
        ).fetchone()
        price_drift = db.execute(
            "SELECT 1 FROM cycles WHERE stopped=1 LIMIT 1"
        ).fetchone()
        if price_drift:
            raise ScrapeDoBudgetExceeded(
                "Scrape.do paid calls paused after an unexpected price"
            )
        if row is None:
            allowance, opening = _opening(token)
            # The local history bounds this month's charges before any
            # provider renewal, including old requests without priced receipts.
            prior, legacy_pending = _prior_usage(start, now)
            opening = max(opening, prior)
            db.execute(
                "INSERT INTO cycles(period, allowance, local_used, observed_used, pending) VALUES(?,?,?,?,?)",
                (period, allowance, opening, opening, legacy_pending),
            )
            row = (opening, opening, legacy_pending, 0)
        local, observed, pending, stopped = row
        unresolved = db.execute(
            """SELECT COALESCE(SUM(bound),0) FROM attempts
               WHERE period<? AND settled IS NULL""",
            (period,),
        ).fetchone()[0]
        late = db.execute(
            """SELECT COALESCE(SUM(MAX(bound,COALESCE(billed,0))),0)
               FROM attempts WHERE settled>=? AND period<?""",
            (start.isoformat(), period),
        ).fetchone()[0]
        carry = unresolved + late
        if stopped or max(local, observed) + pending + carry + bound > ceiling:
            blocked = True
        else:
            attempt = db.execute(
                "INSERT INTO attempts(period,started,bound) VALUES(?,?,?)",
                (period, now.isoformat(), bound),
            ).lastrowid
            db.execute(
                "UPDATE cycles SET pending=pending+? WHERE period=?", (bound, period)
            )
    if blocked or attempt is None:
        raise ScrapeDoBudgetExceeded("Scrape.do monthly credit limit reached")
    return attempt


def _prior_usage(start: datetime, now: datetime) -> tuple[int, int]:
    total = 0.0
    unresolved = 0.0
    day = start.date().isoformat()
    path = provider_usage.db_path()
    if path.exists():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            total += db.execute(
                """SELECT COALESCE(SUM(
                       CASE
                           WHEN cost_basis IS NOT 'reported' OR reason='content_error'
                             OR (cost=0 AND (http_status IS NULL
                                 OR http_status NOT IN (401,429,502,510)))
                           THEN MAX(cost, ?)
                           ELSE cost
                       END
                   ),0) FROM calls
                   WHERE provider='scrape_do' AND day>=? AND ts<?""",
                (MAX_CREDITS_PER_ATTEMPT, day, now.isoformat()),
            ).fetchone()[0]
    # Before the shared budget, ParsesUnix kept a disjoint ledger. Include
    # actual charges and unresolved submissions, not just successful results.
    legacy = parsesunix_state_dir() / "provider_budget.sqlite3"
    if legacy.exists():
        with closing(
            sqlite3.connect(legacy.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            total += db.execute(
                """SELECT COALESCE(SUM(CAST(credits AS REAL)),0) FROM usage_events
                   WHERE provider='scrape.do' AND day>=?""",
                (day,),
            ).fetchone()[0]
            unresolved = db.execute(
                """SELECT COALESCE(SUM(MAX(CAST(credits AS REAL),?)),0) FROM reservations
                   WHERE provider='scrape.do' AND state IN ('SUBMITTED','UNKNOWN')""",
                (MAX_CREDITS_PER_ATTEMPT,),
            ).fetchone()[0]
    return math.ceil(total), math.ceil(unresolved)


def _settle(attempt: int, headers: Mapping[str, str], status: int) -> None:
    values = {k.lower(): v for k, v in headers.items()}
    cost = _integer(values.get(_COST))
    remaining = _integer(values.get(_REMAINING))
    # These are provider-side unbilled response statuses. A receipt, when
    # present, always overrides the status; timeout or a missing 2xx receipt
    # is not evidence that the charge was zero.
    if cost is None and _COST not in values and status in (401, 429, 502):
        cost = 0
    with _transaction() as db:
        row = db.execute(
            "SELECT period, bound FROM attempts WHERE id=? AND settled IS NULL",
            (attempt,),
        ).fetchone()
        if row is None:
            return
        period, bound = row
        (allowance,) = db.execute(
            "SELECT allowance FROM cycles WHERE period=?", (period,)
        ).fetchone()
        if remaining is not None and remaining <= allowance:
            db.execute(
                "UPDATE cycles SET observed_used=MAX(observed_used,?) WHERE period=?",
                (allowance - remaining, period),
            )
        if cost is None:
            # The provider did answer. Keep the whole bound for this month
            # but don't carry it past a later boundary, unlike a lost call.
            db.execute(
                "UPDATE attempts SET settled=? WHERE id=?",
                (_utcnow().isoformat(), attempt),
            )
            return
        db.execute(
            """UPDATE cycles SET local_used=local_used+?, pending=pending-?,
               stopped=MAX(stopped,?) WHERE period=?""",
            (cost, bound, int(cost > bound), period),
        )
        db.execute(
            "UPDATE attempts SET settled=?,billed=? WHERE id=?",
            (_utcnow().isoformat(), cost, attempt),
        )
        if cost > bound:
            logger.error(
                "Scrape.do billed above its configured price bound; paid calls paused"
            )


def open_budgeted(
    request: urllib.request.Request,
    *,
    timeout: float,
    token: str,
    target_url: str | None = None,
) -> Any:
    if target_url is None:
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        target_url = params.get("url", [None])[0]
    check_paid_provider_send(target_url)
    try:
        limit = _limit()
        if limit == 0:
            return urllib.request.urlopen(request, timeout=timeout)
        source = provider_usage.current_source_id() or ""
        priority = (
            source.startswith("hsguru_meta_matrix:") or source == "hsguru_meta_matrix"
        )
        attempt = _reserve(token, limit, MAX_CREDITS_PER_ATTEMPT, priority=priority)
    except ScrapeDoBudgetExceeded as error:
        _remember_paid_refusal(target_url, error)
        raise

    def settle_response(headers: Mapping[str, str], status: int) -> None:
        try:
            _settle(attempt, headers, status)
        except ScrapeDoBudgetExceeded as error:
            # The request reached the provider even if the receipt journal
            # could not be updated. Callers must not refund their own holds.
            refusal = ScrapeDoBudgetExceeded(str(error), submitted=True)
            _remember_paid_refusal(target_url, refusal)
            raise refusal from None

    try:
        # A concurrent refusal can arrive while awaiting the ledger lock.
        check_paid_provider_send(target_url)
    except ScrapeDoBudgetExceeded:
        _settle(attempt, {_COST: "0"}, 0)
        raise

    try:
        response = _open_single_request(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        settle_response(error.headers or {}, error.code)
        raise
    try:
        settle_response(response.headers or {}, int(response.status))
    except BaseException:
        response.close()
        raise
    return response
