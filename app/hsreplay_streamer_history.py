"""Keep a bounded overlap between publication and the independent PostgreSQL timer."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import UTC, datetime

from . import storage

_SOURCE = "hsreplay_streamer_decks"
_MAX_BYTES = 8 * 1024 * 1024
_KEEP = 8
_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z\.[a-f0-9]{64}\.json")
logger = logging.getLogger(__name__)


def retain(document: dict) -> None:
    """Called under the source lock after a full, validated Phoenix publication.

    Storage replaces the current file atomically. A hard link keeps those exact
    bytes across the next replacement, without copying a second payload or
    holding the PostgreSQL sync lock. PostgreSQL rechecks the digest on read.
    """
    try:
        path = storage.dataset_path(_SOURCE)
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing publication")
        with path.open("rb") as handle:
            raw = handle.read(_MAX_BYTES + 1)
            current = os.fstat(handle.fileno())
        if len(raw) > _MAX_BYTES or json.loads(raw) != document:
            raise ValueError("Publication changed")
        stamp = datetime.fromisoformat(document["fetched_at"]).astimezone(UTC)
        tag = stamp.strftime("%Y%m%dT%H%M%S%fZ")
        version = hashlib.sha256(raw).hexdigest()
        parent = path.parent.parent / ".phoenix"
        folder = parent / "streamer-history"
        if parent.is_symlink() or folder.is_symlink():
            raise ValueError("Unexpected history directory")
        parent.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        entry = folder / f"{tag}.{version}.json"
        try:
            os.link(path, entry, follow_symlinks=False)
        except FileExistsError:
            if (
                entry.is_symlink()
                or not entry.is_file()
                or entry.stat().st_size != len(raw)
                or entry.read_bytes() != raw
            ):
                raise ValueError("Conflicting history entry") from None
        else:
            if not os.path.samestat(current, entry.lstat()):
                entry.unlink(missing_ok=True)
                raise ValueError("Publication replaced")
        versions = sorted(
            item for item in folder.iterdir()
            if _NAME.fullmatch(item.name) and not item.is_symlink() and item.is_file()
        )
        for old in versions[:-_KEEP]:
            old.unlink(missing_ok=True)
    except (OSError, KeyError, TypeError, ValueError, RecursionError, OverflowError) as exc:
        # The current dataset and status are already committed. A storage fault
        # must not turn a successful fetch into another upstream request.
        logger.warning("Cannot retain streamer publication (%s)", type(exc).__name__)
