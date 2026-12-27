"""Validate Phoenix mulligan responses before consuming a successful observation."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from . import hsreplay_mulligan_store as store
from .hsreplay_mulligan import (
    FORMATS,
    INITIATIVES,
    OPPONENT_CLASSES,
    PERIODS,
    RANKS,
    PayloadRejected,
    parse_mulligan_payload,
    source_date_regressed,
)


def _internal_id(value: Any) -> bool:
    if type(value) is int:
        return 0 < value <= 2**63 - 1
    return (
        isinstance(value, str)
        and 0 < len(value) <= 19
        and value.isascii()
        and value.isdecimal()
        and 0 < int(value) <= 2**63 - 1
    )


def _filters(params: Any, target: Mapping[str, Any]) -> None:
    if not isinstance(params, dict):
        raise PayloadRejected("invalid selected filters")
    expected = {
        "leaguerankrange": RANKS.get(target.get("rank")),
        "playerinitiative": INITIATIVES.get(target.get("initiative")),
        "gametype": FORMATS.get(target.get("format")),
        "timerange": PERIODS.get(target.get("period")),
    }
    required = set(expected)
    shortid = target.get("deck_id")
    expected.update(region="ALL", shortid=shortid)
    for name, value in params.items():
        key = str(name).lower().replace("_", "")
        if key == "gametypefilter":
            key = "gametype"
        if key in expected:
            if not expected[key] or value != expected[key]:
                raise PayloadRejected("mulligan filter mismatch")
            required.discard(key)
        elif key == "deckid" and value != shortid:
            # HSReplay can echo a separate numeric internal ID for a shortid.
            # It cannot override a mismatched shortid or another numeric key.
            if str(shortid).isdecimal() or not _internal_id(value):
                raise PayloadRejected("mulligan deck mismatch")
    if required:
        raise PayloadRejected("incomplete selected filters")


def _number(value: Any, *, turns: bool = False) -> bool:
    limit = 2**31 - 1 if turns else 100
    return type(value) in (float, int) and 0 <= value <= limit and math.isfinite(value)


def _count(value: Any) -> bool:
    return type(value) is int and 0 <= value <= 2**63 - 1


def _cards(rows: Any) -> set[int]:
    if not isinstance(rows, list) or not rows:
        raise PayloadRejected("empty mulligan group")
    ids: set[int] = set()
    for row in rows:
        dbf = row.get("dbf_id") if isinstance(row, dict) else None
        if type(dbf) is not int or not 0 < dbf <= 2**31 - 1 or dbf in ids:
            raise PayloadRejected("invalid or duplicate card")
        ids.add(dbf)
        for field in store.CARD_FIELDS:
            # A present null is a legitimate unavailable statistic.
            if field not in row or (
                row[field] is not None
                and not _number(row[field], turns=field.startswith("avg_turn"))
            ):
                raise PayloadRejected("invalid card measurement")
    return ids


def _validate_group(group: Any, now: datetime) -> set[int]:
    if not isinstance(group, dict):
        raise PayloadRejected("invalid opponent group")
    try:
        stamp = datetime.fromisoformat(group["as_of"])
        valid_time = stamp.tzinfo is not None and stamp <= now
    except (KeyError, TypeError, ValueError, OverflowError):
        valid_time = False
    if not valid_time:
        raise PayloadRejected("invalid source time")
    if (
        group.get("query_score_scope") not in ("deck", "archetype", "class")
        or not _count(group.get("num_games"))
        or not _number(group.get("base_winrate"))
    ):
        raise PayloadRejected("invalid mulligan group metrics")
    meta = group.get("metadata", {})
    if not isinstance(meta, dict):
        raise PayloadRejected("invalid mulligan group metadata")
    for scope in ("deck", "archetype", "class"):
        games, winrate = meta.get(scope + "_games"), meta.get(scope + "_winrate")
        if (games is not None and not _count(games)) or (
            winrate is not None and not _number(winrate)
        ):
            raise PayloadRejected("invalid scope metrics")
    return _cards(group.get("cards_by_dbf_id"))


def checked_groups(
    conn: sqlite3.Connection,
    target: Mapping[str, Any],
    payload: Any,
    *,
    now: datetime,
    public_only: bool,
    cards_by_dbf: Mapping[int, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One contract for primary, recovered and supplemental observations."""
    if not isinstance(payload, dict) or "ALL" not in payload:
        raise PayloadRejected("missing ALL group")
    meta = payload.get("metadata", {})
    if not isinstance(meta, dict):
        raise PayloadRejected("invalid mulligan metadata")
    if "selected_params" in meta:
        _filters(meta["selected_params"], target)
    if "selected_params" in payload:
        _filters(payload["selected_params"], target)
    expected = _validate_group(payload["ALL"], now)
    prior_id = target.get("latest_snapshot_id")
    previous: dict[str, Any] = {}
    if prior_id:
        # Classes can vary with available games, but a shortid still
        # identifies the same set of cards across observations.
        previous = {
            g["opponent_class"]: g.get("as_of")
            for g in store.snapshot_groups(conn, prior_id)
        }
        baseline = {
            row["dbf_id"]
            for row in store.snapshot_cards(conn, prior_id, opponent_class="ALL")
        }
        if baseline and expected != baseline:
            raise PayloadRejected("card coverage changed for the same deck")
    for key, group in payload.items():
        if key in ("metadata", "selected_params"):
            continue
        if key != "ALL":
            if public_only or key not in OPPONENT_CLASSES:
                raise PayloadRejected("unexpected opponent breakdown")
            if expected != _validate_group(group, now):
                raise PayloadRejected("different card sets across opponent groups")
        if source_date_regressed(previous.get(key), group.get("as_of")):
            raise PayloadRejected("opponent group predates the published sample")
    return parse_mulligan_payload(payload, cards_by_dbf=cards_by_dbf)
