"""A separate publication for the open Arena report. No account data or network reads."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import config, storage
from .completeness import (
    ARENA_LEGENDARY_EXPECTED_BUCKETS as BUCKETS,
)
from .completeness import (
    HSREPLAY_ARENA_MAX_UPSTREAM_AGE_SECONDS,
    build_hsreplay_arena_upstream_freshness,
)
from .hsreplay_package_access import SOURCE

_INVALID = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
    OverflowError,
    IndexError,
)
_MAX = 2 * 1024 * 1024
_CARD = re.compile(r"[a-zA-Z0-9_]{1,48}")
_FIELDS = {"package_key_card_id", "package_card_ids", "win_rate"}
# Independently dated report. Never write the rich dataset, last-success status or customer credentials.
_ORIGIN = "hsreplay_arena_packages_free"
_MODE = "ArenaGameTypeFilter.BGT_UNDERGROUND_ARENA"
_RANGE = "ArenaTimestampRangeFilter.LAST_4_DAYS"


def utcnow() -> datetime:
    return datetime.now(UTC)


def path() -> Path:
    return config.data_dir() / ".phoenix" / "arena-winrates" / "current.json"


def _encode(data: dict) -> bytes:
    return json.dumps(
        data, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def digest(data: dict) -> str:
    return hashlib.sha256(_encode(data)).hexdigest()


def _check_data(data: dict) -> dict:
    """Check all memberships. Duplicate cards within a package denote quantities."""
    if not isinstance(data, dict) or set(data) != set(BUCKETS):
        raise ValueError("Arena class coverage")
    overall = {}
    used = set()
    identities = {}
    for bucket in BUCKETS:
        rows = data[bucket]
        if (
            not isinstance(rows, list)
            or not 1 <= len(rows) <= 2_000
            or bucket == "ALL"
            and len(rows) < 10
        ):
            raise ValueError("Arena row count")
        available = 0
        for row in rows:
            if not isinstance(row, dict) or set(row) != _FIELDS:
                raise ValueError("Unrecognised Arena row")
            key = row["package_key_card_id"]
            ids = row["package_card_ids"]
            if (
                not _CARD.fullmatch(key)
                or not isinstance(ids, list)
                or not 1 <= len(ids) <= 16
                or not all(_CARD.fullmatch(cid) for cid in ids)
                or key in ids
                or (bucket, key) in identities
            ):
                raise ValueError("Invalid Arena package")
            members = tuple(sorted(ids))
            if bucket == "ALL":
                overall[key] = members
            else:
                if overall.get(key) != members:
                    raise ValueError("Arena package mismatch")
                used.add(key)
            identities[bucket, key] = members
            rate = row["win_rate"]
            if rate is None and bucket != "ALL":
                continue
            if type(rate) not in (int, float) or not 0 <= rate <= 100:
                raise ValueError("Invalid Arena win rate")
            available += 1
        if not available:
            raise ValueError("No win rates")
    if used != set(overall):
        raise ValueError("Unrepresented Arena groups")
    return identities


def _check(body: dict, now: datetime) -> tuple[dict, dict]:
    if (
        set(body)
        != {
            "origin",
            "row_counts",
            "source_age",
            "fetched_at",
            "observed_at",
            "headers",
            "selected_params",
            "metadata",
            "data",
        }
        or body["origin"] != _ORIGIN
        or set(body["metadata"]) != {"meta_period_id"}
        or body["selected_params"] != [_MODE, _RANGE]
    ):
        raise ValueError("Invalid open report")
    started = datetime.fromisoformat(body["fetched_at"])
    observed = datetime.fromisoformat(body["observed_at"])
    if not started <= observed <= now or (observed - started).total_seconds() > 600:
        raise ValueError("Invalid collection times")
    headers = body["headers"]
    if not isinstance(headers, dict) or not set(headers) <= {"last-modified", "age"}:
        raise ValueError("Invalid timing fields")
    if "age" in headers and not re.fullmatch(r"[0-9]{1,10}", headers["age"]):
        raise ValueError("Invalid cache age")
    if (
        not isinstance(headers["last-modified"], str)
        or len(headers["last-modified"]) > 64
    ):
        raise ValueError("Invalid observation")
    evidence = build_hsreplay_arena_upstream_freshness(
        body, response_headers=headers, now=observed
    )
    if (
        evidence["status"] != "fresh"
        or evidence["response_headers"] != headers
        or type(body["source_age"]) is not int
        or body["source_age"] != evidence["age_seconds"]
        or body["row_counts"] != {k: len(v) for k, v in body["data"].items()}
        or any(type(n) is not int for n in body["row_counts"].values())
    ):
        raise ValueError("Unverified Arena source time")
    modified = parsedate_to_datetime(headers["last-modified"])
    if modified.tzinfo is None or modified > observed:
        raise ValueError("Invalid modification time")
    return _check_data(body["data"]), evidence


def _load(where: Path, now: datetime) -> tuple[dict, dict, dict]:
    if (
        where.is_symlink()
        or where.parent.is_symlink()
        or where.parent.parent.is_symlink()
    ):
        raise ValueError("Unexpected report path")
    with where.open("rb") as f:
        raw = f.read(_MAX + 1)
    if len(raw) > _MAX:
        raise ValueError("Oversized report")
    doc = json.loads(raw)
    if set(doc) != {"report", "sha256"} or digest(doc["report"]) != doc["sha256"]:
        raise ValueError("Damaged report")
    members, evidence = _check(doc["report"], now)
    return doc, members, evidence


def _compare_full(body: dict, members: dict) -> bool:
    """Use only the package identities of a complete snapshot for the same scope."""
    from .hsreplay_legendaries_api import HS_BUCKET_TO_CLASS_KEY
    from .hsreplay_package_publication import valid_snapshot

    previous = storage.load_dataset(SOURCE)
    if previous is None:
        return False
    if not valid_snapshot(previous, now=utcnow()):
        raise ValueError("Invalid reference snapshot")
    old = previous["data"]["structured"]
    source = old["upstream_freshness"]
    if set(source["selected_params"]) != set(body["selected_params"]):
        return False
    known = source["response_headers"].get("last-modified")
    if known and parsedate_to_datetime(known) > parsedate_to_datetime(
        body["headers"]["last-modified"]
    ):
        raise ValueError("Arena observation predates reference")
    if source["meta_period_id"] > body["metadata"]["meta_period_id"]:
        raise ValueError("Older period")
    if source["meta_period_id"] != body["metadata"]["meta_period_id"]:
        return False
    names = {v: k for k, v in HS_BUCKET_TO_CLASS_KEY.items()}
    for group in old["groups"]:
        if any(
            type(c["count"]) is not int or not 1 <= c["count"] <= 16
            for c in group["cards"]
        ):
            raise ValueError("Invalid reference card count")
        expected = tuple(
            sorted(c["card_id"] for c in group["cards"] for _ in range(c["count"]))
        )
        for key in group["by_class"]:
            if members.get((names[key], group["key_card"]["card_id"])) != expected:
                raise ValueError("Incomplete package identities")
    return True


def _advance(old: dict, body: dict, prior: dict, members: dict) -> bool:
    if any(
        datetime.fromisoformat(old[k]) > datetime.fromisoformat(body[k])
        for k in ("fetched_at", "observed_at")
    ):
        return False
    old_date = parsedate_to_datetime(old["headers"]["last-modified"])
    new_date = parsedate_to_datetime(body["headers"]["last-modified"])
    old_id = old["metadata"]["meta_period_id"]
    new_id = body["metadata"]["meta_period_id"]
    if new_id < old_id or new_date < old_date:
        return False
    if new_date == old_date and (new_id != old_id or body["data"] != old["data"]):
        return False
    return new_id > old_id or all(members.get(k) == v for k, v in prior.items())


def _replace(target: Path, doc: dict) -> None:
    raw = _encode(doc)
    if len(raw) > _MAX:
        raise ValueError("Report too large")
    with NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)


def publish(
    payload: dict, *, headers: dict, started: datetime, observed: datetime
) -> bool:
    """Persist only an admitted public observation, preserving the prior good file."""
    try:
        if (
            set(payload["selected_params"]) != {_MODE, _RANGE}
            or len(payload["selected_params"]) != 2
        ):
            return False
        body = {
            "origin": _ORIGIN,
            "row_counts": {k: len(v) for k, v in payload["data"].items()},
            "source_age": build_hsreplay_arena_upstream_freshness(
                payload, response_headers=headers, now=observed
            )["age_seconds"],
            "fetched_at": started.isoformat(),
            "observed_at": observed.isoformat(),
            "headers": {
                name: headers[name]
                for name in ("last-modified", "age")
                if name in headers
            },
            "selected_params": [_MODE, _RANGE],
            "metadata": {"meta_period_id": payload["metadata"]["meta_period_id"]},
            "data": payload["data"],
        }
        members, _ = _check(body, utcnow())
        target = path()
        storage._assert_not_test_prod_write(target)
        for folder in (target.parent.parent, target.parent):
            if folder.is_symlink():
                return False
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        doc = {"report": body, "sha256": digest(body)}
        with (target.parent / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            anchored = _compare_full(body, members)
            if target.is_symlink():
                return False
            previous = target.with_name("previous.json")
            if target.exists():
                try:
                    old, prior, _ = _load(target, utcnow())
                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                    IndexError,
                    RecursionError,
                    OverflowError,
                ):
                    # Recover only from a new admitted reply with an independent reference.
                    # Never rotate the damaged document into the previous slot.
                    if previous.exists():
                        old, prior, _ = _load(previous, utcnow())
                        if (
                            not _advance(old["report"], body, prior, members)
                            or datetime.fromisoformat(old["report"]["observed_at"])
                            >= observed
                        ):
                            return False
                    elif not anchored:
                        return False
                else:
                    if old == doc:
                        return True
                    if not _advance(old["report"], body, prior, members):
                        return False
                    _replace(previous, old)
            elif previous.exists():
                old, prior, _ = _load(previous, utcnow())
                if not _advance(old["report"], body, prior, members):
                    return False
            _replace(target, doc)
        return True
    except _INVALID:
        return False


def view(*, bucket: str | None, limit: int, offset: int) -> dict | None:
    """Expose the whitelisted public data independently from the full report."""
    now = utcnow()
    try:
        doc, _, evidence = _load(path(), now)
        body = doc["report"]
        observed = datetime.fromisoformat(body["observed_at"])
        rows = [
            {"bucket": key, **item}
            for key in BUCKETS
            if not bucket or key == bucket
            for item in body["data"][key]
        ]
        meta = {
            "source_id": SOURCE,
            "scope": "public_winrates",
            "game_type": "underground",
            "time_range": "LAST_4_DAYS",
            "meta_period_id": evidence["meta_period_id"],
            "fetched_at": body["fetched_at"],
            "observed_at": body["observed_at"],
            "source_modified_at": parsedate_to_datetime(
                body["headers"]["last-modified"]
            )
            .astimezone(UTC)
            .isoformat(),
            "stale": evidence["age_seconds"] + (now - observed).total_seconds()
            > HSREPLAY_ARENA_MAX_UPSTREAM_AGE_SECONDS,
            "class_buckets": len(BUCKETS),
            "groups": len(body["data"]["ALL"]),
            "count": len(rows),
            "limit": limit,
            "offset": offset,
            "available_win_rates": sum(r["win_rate"] is not None for r in rows),
        }
        return {"data": rows[offset : offset + limit], "meta": meta}
    except _INVALID:
        return None
