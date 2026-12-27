"""Independent observations of HSReplay's public Bronze–Gold, all-initiative total.

A complete snapshot may contain private opponent breakdowns. Its pointer and
time always belong to that complete observation. Only an explicit ALL read
may select a newer, separately validated public sample. The latest finished
run carries the small set of active references in the existing mirrored JSON.
The cards stay in immutable snapshot rows. No network access lives here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from . import hsreplay_mulligan_store as store


def eligible(target: Mapping[str, Any]) -> bool:
    return bool(
        target.get("active")
        and target.get("id")
        and target.get("premium") == 0
        and target.get("rank") == "bronze_gold"
        and target.get("initiative") == "all"
        and target.get("latest_snapshot_id")
        and target.get("last_success_at")
    )


def reference(
    run: Mapping[str, Any] | None, target: Mapping[str, Any]
) -> dict[str, Any]:
    """Only carry an observation while its original full snapshot still matches."""
    if not eligible(target):
        return {}
    detail = (run or {}).get("detail")
    entries = detail.get("public_observations") if isinstance(detail, Mapping) else None
    item = entries.get(str(target["id"])) if isinstance(entries, Mapping) else None
    if not isinstance(item, dict):
        return {}
    if (
        item.get("basis_id") != target["latest_snapshot_id"]
        or item.get("basis_at") != target["last_success_at"]
    ):
        return {}
    return dict(item)


def read_reference(
    run: Mapping[str, Any] | None, target: Mapping[str, Any], opponent_class: str
) -> dict[str, Any]:
    if opponent_class != "any":
        return {}
    item = reference(run, target)
    if type(item.get("snapshot_id")) is not int or item["snapshot_id"] <= 0:
        return {}
    from .hsreplay_mulligan import _parse_time

    checked = _parse_time(item.get("checked_at"))
    prior = _parse_time(target.get("last_success_at"))
    finished = _parse_time((run or {}).get("finished_at"))
    if not checked or not prior or not finished or not prior < checked <= finished:
        return {}
    return item


def public_view(
    target: Mapping[str, Any],
    item: Mapping[str, Any],
    sample: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Check identity in both stores, including during an in-progress mirror update."""
    if not sample or not eligible(target) or not item:
        return None
    from .hsreplay_mulligan import _parse_time

    acquired = _parse_time(sample.get("fetched_at"))
    checked = _parse_time(item.get("checked_at"))
    at = _parse_time(item.get("as_of"))
    original = _parse_time(sample.get("as_of"))
    if (
        sample.get("id") != item.get("snapshot_id")
        or sample.get("target_id") != target.get("id")
        or sample.get("backend") != store.PUBLIC_AGGREGATE_BACKEND
        or sample.get("groups_total") != 1
        or not sample.get("rows_total")
        or not acquired
        or not checked
        or acquired > checked
        or not at
        or not original
        or not original <= at <= checked
        or any(
            sample.get(k) != target.get(k)
            for k in ("deck_id", "format", "rank", "period", "initiative")
        )
    ):
        return None
    return dict(
        target,
        state="ok",
        last_success_at=item["checked_at"],
        latest_snapshot_id=sample["id"],
        breakdown_checked_at=target["last_success_at"],
        aggregate_as_of=item["as_of"],
        scope_of_refresh="public_aggregate",
    )


def _valid_response(payload: Any, target: Mapping[str, Any]) -> bool:
    """Accept the observed ALL envelope. Refuse a different set of filters or damaged cards."""
    from .hsreplay_mulligan import FORMATS, INITIATIVES, PERIODS, RANKS

    if not isinstance(payload, dict) or set(payload) - {"ALL", "metadata"}:
        return False
    if "metadata" in payload:
        meta = payload["metadata"]
        if not isinstance(meta, dict):
            return False
        if "selected_params" in meta:
            selected = meta["selected_params"]
            expected = {
                "LeagueRankRange": RANKS.get(target.get("rank")),
                "PlayerInitiative": INITIATIVES.get(target.get("initiative")),
                "GameType": FORMATS.get(target.get("format")),
                "TimeRange": PERIODS.get(target.get("period")),
            }
            if not isinstance(selected, dict) or any(
                not value or selected.get(k) != value for k, value in expected.items()
            ):
                return False
            if selected.get("Region", "ALL") != "ALL":
                return False
            # Requests address a shortid. HSReplay may instead echo its separate
            # internal numeric deck_id, which the deck-list endpoint does not expose.
            shortid = target.get("deck_id")
            if selected.get("shortid", shortid) != shortid:
                return False
            echoed = selected.get("deck_id", shortid)
            if echoed != shortid and not (
                isinstance(echoed, (str, int))
                and str(echoed).isascii()
                and str(echoed).isdecimal()
                and not str(shortid).isdecimal()
            ):
                return False
    group = payload.get("ALL")
    rows = group.get("cards_by_dbf_id") if isinstance(group, dict) else None
    if not isinstance(rows, list) or not rows:
        return False
    seen = set()
    for row in rows:
        dbf = row.get("dbf_id") if isinstance(row, dict) else None
        if type(dbf) is not int or not 0 < dbf <= 2**31 - 1 or dbf in seen:
            return False
        seen.add(dbf)
    return True


class Aggregates:
    """Bookkeeping for the public dimension, with its own TTL and failure clock."""

    def __init__(
        self, prior: Mapping[str, Any] | None, targets: list[dict[str, Any]]
    ) -> None:
        self.entries = {
            str(t["id"]): item for t in targets if (item := reference(prior, t))
        }
        self.counts = {
            "attempted": 0,
            "changed": 0,
            "unchanged": 0,
            "failed": 0,
            "processing": 0,
            "no_data": 0,
        }

    def retained_ids(self) -> list[int]:
        return [
            item["snapshot_id"]
            for item in self.entries.values()
            if type(item.get("snapshot_id")) is int
        ]

    def due(self, target: Mapping[str, Any], now: datetime) -> bool:
        from .hsreplay_mulligan import due_score

        if not eligible(target):
            return False
        item = self.entries.get(str(target["id"]), {})
        clock = dict(
            target,
            last_success_at=item.get("checked_at"),
            next_attempt_after=item.get("retry_at"),
        )
        return due_score(clock, now) is not None

    def forget(self, target: Mapping[str, Any]) -> None:
        self.entries.pop(str(target["id"]), None)

    def prior_date(self, target: Mapping[str, Any]) -> str | None:
        return self.entries.get(str(target["id"]), {}).get("as_of")

    def record(
        self,
        conn: sqlite3.Connection,
        target: Mapping[str, Any],
        *,
        now: datetime,
        result: Any,
        cards: dict[int, dict[str, Any]] | None,
        url: str,
    ) -> bool:
        from .hsreplay_mulligan import (
            PayloadRejected,
            _parse_time,
            _retry_after,
            content_hash,
            parse_mulligan_payload,
            source_date_regressed,
        )

        self.counts["attempted"] += 1
        item = self.entries.setdefault(
            str(target["id"]),
            {
                "basis_id": target["latest_snapshot_id"],
                "basis_at": target["last_success_at"],
            },
        )
        if result.outcome == "ok" and not result.stop_reason:
            try:
                if not _valid_response(result.payload, target):
                    raise PayloadRejected("unexpected public scope or invalid cards")
                groups = parse_mulligan_payload(result.payload, cards_by_dbf=cards)
                prior = store.snapshot(conn, target["latest_snapshot_id"])
                as_of = groups[0].get("as_of")
                stamp = _parse_time(as_of)
                if (
                    len(groups) != 1
                    or not prior
                    or not stamp
                    or stamp > now
                    or source_date_regressed(prior.get("as_of"), as_of)
                    or source_date_regressed(item.get("as_of"), as_of)
                ):
                    raise PayloadRejected("invalid public scope or publication time")
            except PayloadRejected:
                pass
            else:
                key, changed = store.record_public_aggregate(
                    conn,
                    target,
                    fetched_at=now.isoformat(),
                    groups=groups,
                    content_hash=content_hash(groups),
                    source_url=url,
                    previous_id=item.get("snapshot_id"),
                )
                item.update(snapshot_id=key, checked_at=now.isoformat(), as_of=as_of)
                item.pop("failures", None)
                item.pop("retry_at", None)
                self.counts["changed" if changed else "unchanged"] += 1
                return True
        outcome = (
            result.outcome if result.outcome in ("processing", "no_data") else "failed"
        )
        self.counts[outcome] += 1
        failures = int(item.get("failures", 0))
        item.update(
            failures=min(failures + 1, 24),
            retry_at=_retry_after(failures, now).isoformat(),
        )
        return False
