"""Shared hold for the HSReplay account client, separate from public pages.

Only a positive challenge signal, a 429, or an upstream service pause
affects later jobs. A missing entitlement on one filter is scoped to the job.
A confirmed challenge can carry a private, validated 16-hex event reference.
No account identifier, request URL or raw response headers are persisted.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import math
import os
import re
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

from .config import data_dir

_MINIMUM = {
    "account_challenge_pause": 1800,
    "account_rate_pause": 30,
    "account_service_pause": 30,
}
HOLD_REASONS = frozenset(_MINIMUM)
LOCAL_REASONS = HOLD_REASONS | {"account_busy", "account_gate_unavailable"}
_MAX_WAIT = 12.0
_POLL_INTERVAL = 0.2
_MAXIMUM = 86400
_CHALLENGE_DELAYS = (_MINIMUM["account_challenge_pause"], 3600, 7200)
_HISTORY_TTL = 6 * 3600
logger = logging.getLogger(__name__)


def path() -> Path:
    return data_dir() / ".phoenix" / "hsreplay-account-hold.json"


def seconds(value: str | None) -> int:
    now = time()
    raw = (value or "").strip()
    if not raw or len(raw) > 128:
        return 0
    if raw.isascii() and raw.isdecimal():
        return min(int(raw), _MAXIMUM)
    try:
        until = parsedate_to_datetime(raw)
        if until.tzinfo is not None:
            return min(_MAXIMUM, max(0, math.ceil(until.timestamp() - now)))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return 0


def _read(now: float) -> tuple[str, float, int] | None:
    """An expired hold may inform the next delay but can never stop a new request."""
    try:
        with path().open("rb") as f:
            raw = f.read(1025)
            if len(raw) > 1024:
                return None
            data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    reason, since, until = (data.get(key) for key in ("reason", "since", "until"))
    if (
        not isinstance(reason, str)
        or reason not in _MINIMUM
        or type(since) not in (int, float)
        or type(until) not in (int, float)
        or not 0 <= since <= now
        or not since < until <= now + _MAXIMUM
        or until - since > _MAXIMUM
        or until <= now - _HISTORY_TTL
    ):
        return None
    count = data.get("count")
    if type(count) is not int or count not in range(1, len(_CHALLENGE_DELAYS) + 1):
        count = 1  # Includes holds from the previous release.
    return reason, until, count


def recovered() -> None:
    """Drop expired evidence only after a real account response while owning its slot."""
    target = path()
    try:
        if not target.is_file():
            return
        with target.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            now = time()
            old = _read(now)
            if old and old[0] == "account_challenge_pause" and old[1] <= now:
                target.unlink(missing_ok=True)
    except OSError as exc:
        # Cleanup failure must never trigger another account request.
        logger.warning("Cannot reset account delay (%s)", type(exc).__name__)


def current() -> dict[str, str | int] | None:
    now = time()
    entry = _read(now)
    if entry is None or entry[1] <= now:
        return None
    return {"reason": entry[0], "retry_after": math.ceil(entry[1] - now)}


async def _admit(fd: int) -> str | None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _MAX_WAIT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            left = deadline - loop.time()
            if left <= 0:
                return "account_busy"
            await asyncio.sleep(min(left, _POLL_INTERVAL))
        else:
            # The previous worker may have persisted a refusal while we waited.
            hold = current()
            return str(hold["reason"]) if hold else None


@asynccontextmanager
async def request_slot() -> AsyncIterator[str | None]:
    """Admit one first-party read across all jobs sharing this data directory."""
    if hold := current():
        yield str(hold["reason"])
        return

    # A separate, empty file is locked until the response and any hold are
    # recorded. The atomic hold writer has its own independent lock.
    fd = None
    try:
        try:
            marker = path().with_suffix(".request.lock")
            marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            flags = os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
            fd = os.open(marker, flags, 0o600)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size:
                refusal = "account_gate_unavailable"
            else:
                refusal = await _admit(fd)
        except OSError:
            refusal = "account_gate_unavailable"
        yield refusal
    finally:
        if fd is not None:
            os.close(fd)


async def persist_before_release(reason: str, delay: str, *, event_id: str | None) -> None:
    """Cancellation of a finished request cannot reopen the slot before its hold."""
    write = asyncio.create_task(asyncio.to_thread(remember, reason, delay, event_id=event_id))
    cancelled = None
    while not write.done():
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError as exc:
            # Shutdown can cancel a worker more than once. Always shield the
            # writer and restore cancellation once the result is durable.
            cancelled = exc
    write.result()
    if cancelled:
        raise cancelled


def event_reference(header: str | None) -> str | None:
    """Extract only the event number used in a site owner's support log."""
    if header and re.fullmatch(r"[a-fA-F0-9]{16}(?:-[a-zA-Z]{3})?", header):
        return header[:16].lower()
    return None


def remember(reason: str, retry_after: str | None, *, event_id: str | None = None) -> None:
    """Atomically extend a bounded pause. Never replace a longer concurrent hold."""
    minimum = _MINIMUM[reason]
    target = path()
    temporary = None
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with target.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            now = time()
            old = _read(now)
            count = 1
            if reason == "account_challenge_pause" and old and old[0] == reason:
                # The account slot admits at most one network operation at once.
                # Concurrent or redundant writes within a hold are not retries.
                count = min(old[2] + int(old[1] <= now), len(_CHALLENGE_DELAYS))
                minimum = _CHALLENGE_DELAYS[count - 1]
            until = now + max(minimum, seconds(retry_after))
            if old and old[1] >= until:
                return
            with NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as out:
                temporary = Path(out.name)
                state = {"since": now, "until": until, "reason": reason}
                if count > 1:
                    state["count"] = count
                if reason == "account_challenge_pause" and (number := event_reference(event_id)):
                    state["event_id"] = number
                json.dump(state, out)
            os.replace(temporary, target)
            temporary = None
    except OSError as exc:
        # Keep the original refusal and the in-process batch stop if the disk is unavailable.
        logger.warning("Cannot persist account hold (%s)", type(exc).__name__)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
