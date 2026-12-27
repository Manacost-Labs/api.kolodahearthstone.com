"""Read existing Arena authorisation evidence. Never contact an upstream here."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta

from . import phoenix_account_pause as account_pause
from . import provider_usage
from .completeness import ARENA_LEGENDARY_EXPECTED_BUCKETS
from .storage import load_dataset, load_status

SOURCE = "hsreplay_arena_legendaries"
FULL_URL = "https://hsreplay.net/api/v1/arena/card_packages/"
PUBLIC_URL = FULL_URL + "free/"
PUBLIC_GAP = "phoenix_arena_public_partial"
# A deployment confirmation covers this report alone. It cannot grant an
# account a subscription or replace a successful first-party account check.
CONFIRMATION = "HS_HSREPLAY_ARENA_PACKAGES_CONFIRMED"


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 48:
        return None
    stamp = datetime.fromisoformat(value)
    return stamp.astimezone(UTC) if stamp.tzinfo else None


_receipt: ContextVar[dict[str, int] | None] = ContextVar(
    "arena_public_receipt", default=None
)


@contextmanager
def collect_public_receipt() -> Iterator[dict[str, int]]:
    """One attempt owns its receipt, even with concurrent or cached reads."""
    receipt: dict[str, int] = {}
    handle = _receipt.set(receipt)
    try:
        yield receipt
    finally:
        _receipt.reset(handle)


def observe_public(source: str, url: str, status: int, call_id: int | None) -> None:
    receipt = _receipt.get()
    if receipt is not None and source == SOURCE and url == PUBLIC_URL:
        receipt.clear()
        if status == 200 and type(call_id) is int and call_id > 0:
            receipt["id"] = call_id


def open_observed(
    started_at: str, call_id: object, *, now: datetime | None = None
) -> bool:
    """Distinguish a real public HTTP 200 from a JSON cache hit."""
    if type(call_id) is not int or not 0 < call_id <= 2**63 - 1:
        return False
    when = now or datetime.now(UTC)
    try:
        started = _time(started_at)
        if not started or started > when:
            return False
        host, label = provider_usage._url_identity(PUBLIC_URL)
        uri = provider_usage.db_path().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            row = db.execute(
                """SELECT ts,http_status,outcome FROM calls
                   WHERE id=? AND source_id=? AND provider='phoenix' AND host=?
                     AND profile='json' AND url_hash=?""",
                (call_id, SOURCE, host, label),
            ).fetchone()
        if not row or row[1:] != (200, "success"):
            return False
        observed = _time(row[0])
        return bool(observed and started.replace(microsecond=0) <= observed <= when)
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        return False


def _needs_classes(now: datetime) -> bool:
    status = load_status(SOURCE)
    if not isinstance(status, dict) or status.get("source_id") != SOURCE:
        return False
    prefix = "last_refresh_" if "last_refresh_state" in status else ""
    at = _time(status.get("last_refresh_at" if prefix else "fetched_at"))
    if not at or not timedelta(0) <= now - at < timedelta(days=1):
        return False
    last = status.get(prefix + "state")
    if last == "quality_error":
        return (
            status.get(prefix + "backend") == "phoenix"
            and status.get(prefix + "stop_reason") == PUBLIC_GAP
            and status.get(prefix + "failure_reason_code") == "contract"
            and status.get(prefix + "http_status") == 200
        )
    # Carry the decision forward only after an admitted full publication.
    # An old paid-provider copy or a subsequent failed refresh is not proof.
    if (
        last != "ok"
        or status.get("state") != "ok"
        or status.get("serving_cached_dataset")
    ):
        return False
    report = load_dataset(SOURCE)
    if (
        not isinstance(report, dict)
        or report.get("source_id") != SOURCE
        or report.get("state", "ok") != "ok"
        or report.get("fetched_at") != status.get("fetched_at")
    ):
        return False
    body = report.get("data")
    item = body.get("structured") if isinstance(body, dict) else None
    if not isinstance(item, dict) or item.get("type") != "arena_legendary_groups":
        return False
    origin = item.get("source")
    groups, rows = item.get("groups"), item.get("row_retrieval")
    scope = rows.get("bucket_coverage") if isinstance(rows, dict) else None
    return (
        isinstance(origin, dict)
        and origin.get("api_url") == FULL_URL
        and origin.get("selection") == "confirmed_account"
        and isinstance(groups, list)
        and len(groups) >= 10
        and isinstance(scope, dict)
        and rows.get("unexplained_drops") == 0
        and rows.get("normalized_rows") == len(groups)
        and scope.get("observed_buckets") == list(ARENA_LEGENDARY_EXPECTED_BUCKETS)
        and scope.get("missing_buckets") == []
        and scope.get("unknown_buckets") == []
        and scope.get("duplicate_bucket_package_keys") == []
    )


def _current_subscription(now: datetime) -> bool:
    from .hsreplay_mulligan import ACCOUNT_API, SOURCE_ID

    status = load_status(SOURCE_ID)
    if (
        not isinstance(status, dict)
        or status.get("source_id") != SOURCE_ID
        or status.get("backend") != "phoenix"
    ):
        return False
    probe = status.get("premium_session")
    if (
        not isinstance(probe, dict)
        or probe.get("state") != "ok"
        or probe.get("local_hold")
        or probe.get("failure_reason_code")
        or probe.get("http_status", 200) != 200
    ):
        return False
    checked = _time(probe.get("checked_at"))
    # The existing account check runs every three hours. Do not refresh it here.
    if not checked or not timedelta(0) <= now - checked < timedelta(hours=3):
        return False

    host, label = provider_usage._url_identity(ACCOUNT_API)
    floor = checked.replace(microsecond=0)
    uri = provider_usage.db_path().resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        # Match the real check, including the second-rounded ledger timestamp.
        # Later account denials invalidate even an otherwise current success.
        receipt = db.execute(
            """SELECT id,ts,http_status,outcome FROM calls
               WHERE provider='phoenix' AND host=? AND profile='account' AND url_hash=?
                 AND source_id=? AND day>=? ORDER BY julianday(ts) DESC,id DESC LIMIT 1""",
            (host, label, SOURCE_ID, floor.date().isoformat()),
        ).fetchone()
        if not receipt or receipt[2:] != (200, "success"):
            return False
        observed = _time(receipt[1])
        if not observed or not floor <= observed <= min(
            now, checked + timedelta(minutes=2)
        ):
            return False
        return (
            db.execute(
                """SELECT 1 FROM calls
               WHERE provider='phoenix' AND host=? AND profile='account' AND day>=?
                 AND http_status IN (401,403)
                 AND (julianday(ts), id) > (julianday(?), ?) LIMIT 1""",
                (host, floor.date().isoformat(), receipt[1], receipt[0]),
            ).fetchone()
            is None
        )


def confirmed(source: str, *, now: datetime | None = None) -> bool:
    """Choose one contract per scheduled job, closed on absent or invalid proof."""
    if source != SOURCE or os.environ.get(CONFIRMATION) != "1":
        return False
    when = now or datetime.now(UTC)
    try:
        return bool(
            not account_pause.current()
            and _needs_classes(when)
            and _current_subscription(when)
        )
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        OverflowError,
        RecursionError,
    ):
        return False
