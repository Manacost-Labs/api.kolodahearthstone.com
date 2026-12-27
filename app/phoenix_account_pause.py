"""Shared hold for the HSReplay account client, separate from public pages.

Only a positive challenge signal, a 429, or an upstream service pause
affects later jobs. A missing entitlement on one filter is scoped to the job.
A confirmed challenge can carry a private, validated 16-hex event reference.
No account identifier, request URL or raw response headers are persisted.
"""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import re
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
_MAXIMUM = 86400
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


def _read(now: float) -> tuple[str, float] | None:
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
        or not 0 <= since <= now < until <= now + _MAXIMUM
        or until - since > _MAXIMUM
    ):
        return None
    return reason, until


def current() -> dict[str, str | int] | None:
    now = time()
    entry = _read(now)
    if entry is None:
        return None
    return {"reason": entry[0], "retry_after": math.ceil(entry[1] - now)}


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
            until = now + max(minimum, seconds(retry_after))
            old = _read(now)
            if old and old[1] >= until:
                return
            with NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as out:
                temporary = Path(out.name)
                state = {"since": now, "until": until, "reason": reason}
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
