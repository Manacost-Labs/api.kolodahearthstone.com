"""Cross-process credit circuit breaker for the Scrape.do account used by HSData.

All paid network attempts reserve their worst-case price before sending. The
provider opening balance seeds each UTC accounting month, so enabling this
mid-month does not grant another full allowance. Unknown costs stay reserved.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from typing import Any

from . import provider_usage
from .meta_intelligence.budget import BudgetExceeded
from .storage import root_dir

logger = logging.getLogger(__name__)
INFO_URL = "https://api.scrape.do/info"
DB_NAME = "scrape-do-budget.sqlite3"
# These are the observed HSData domains with standard Scrape.do profiles.
_STANDARD_HOSTS = frozenset(
    {
        "hsguru.com",
        "www.hsguru.com",
        "hsreplay.net",
        "www.hsreplay.net",
        "metastats.net",
        "www.metastats.net",
        "www.heartharena.com",
        "hearthstone-decks.net",
        "www.vicioussyndicate.com",
    }
)
_UNKNOWN_MAX = 200
_COST = "scrape.do-request-cost"
_REMAINING = "scrape.do-remaining-credits"
# Keep a cross-month margin for unfinished calls at rollover, independent of
# when the new month is first initialized or how the provider settles a call.
_ROLLOVER_MARGIN = timedelta(hours=1)


class ScrapeDoBudgetExceeded(BudgetExceeded):
    pass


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


def _limit() -> int:
    raw = os.getenv("HS_SCRAPE_DO_MONTHLY_CREDIT_LIMIT")
    value = _integer(raw) if raw is not None else 0
    if value is None:
        raise ScrapeDoBudgetExceeded("Invalid Scrape.do monthly limit configuration")
    return value


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _cost_bound(url: str, *, render: bool, super_proxy: bool) -> int:
    if urllib.parse.urlsplit(url).hostname not in _STANDARD_HOSTS:
        return _UNKNOWN_MAX
    return 25 if render and super_proxy else 10 if super_proxy else 5 if render else 1


def _opening(token: str) -> tuple[int, int]:
    try:
        request = urllib.request.Request(
            INFO_URL + "?" + urllib.parse.urlencode({"token": token}),
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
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
                "CREATE INDEX IF NOT EXISTS budget_attempts_start ON attempts(started)"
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
        if row is None:
            allowance, opening = _opening(token)
            # If the provider renews on a different day, include prior local
            # charges in this UTC month as well. The maximum is conservative
            # without double-counting the opening snapshot on a normal cutover.
            prior = _prior_usage(start, now)
            opening = max(opening, prior)
            db.execute(
                "INSERT INTO cycles(period, allowance, local_used, observed_used) VALUES(?,?,?,?)",
                (period, allowance, opening, opening),
            )
            row = (opening, opening, 0, 0)
        local, observed, pending, stopped = row
        carry = db.execute(
            """SELECT COALESCE(SUM(bound),0) FROM attempts
               WHERE started>=? AND started<? AND (settled IS NULL OR settled>=?)""",
            (
                (start - _ROLLOVER_MARGIN).isoformat(),
                start.isoformat(),
                start.isoformat(),
            ),
        ).fetchone()[0]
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


def _prior_usage(start: datetime, now: datetime) -> int:
    path = provider_usage.db_path()
    if not path.exists():
        return 0
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        return int(
            db.execute(
                """SELECT COALESCE(SUM(cost),0) FROM calls
               WHERE provider='scrape_do' AND day>=? AND ts<?""",
                (start.date().isoformat(), now.isoformat()),
            ).fetchone()[0]
        )


def _settle(attempt: int, headers: Mapping[str, str], status: int) -> None:
    values = {k.lower(): v for k, v in headers.items()}
    cost = _integer(values.get(_COST))
    remaining = _integer(values.get(_REMAINING))
    # These are provider-side unbilled response statuses. A receipt, when
    # present, always overrides the status; timeout or a missing 2xx receipt
    # is not evidence that the charge was zero.
    if cost is None and _COST not in values and status in (401, 429, 502):
        cost = 0
    if cost is None and remaining is None:
        return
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
    target_url: str,
    render: bool,
    super_proxy: bool,
) -> Any:
    limit = _limit()
    if limit == 0:
        return urllib.request.urlopen(request, timeout=timeout)
    source = provider_usage.current_source_id() or ""
    priority = (
        source.startswith("hsguru_meta_matrix:") or source == "hsguru_meta_matrix"
    )
    bound = _cost_bound(target_url, render=render, super_proxy=super_proxy)
    attempt = _reserve(token, limit, bound, priority=priority)
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        _settle(attempt, error.headers or {}, error.code)
        raise
    try:
        _settle(attempt, response.headers or {}, int(response.status))
    except BaseException:
        response.close()
        raise
    return response
