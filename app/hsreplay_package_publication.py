"""Validate the full Arena package publication, including the actual per-class rows."""

from __future__ import annotations

from datetime import datetime
from email.utils import parsedate_to_datetime

from . import hsreplay_package_access as access
from .completeness import (
    COMPLETENESS_SCHEMA_VERSION,
    build_hsreplay_arena_upstream_freshness,
)
from .sources import SOURCE_BY_ID
from .structured_schema import validate_structured_schema

_TOTAL_FIELDS = ("winrate", "score", "offer_rate", "pick_rate", "field_availability")


def _consistent_groups(block: dict) -> bool:
    from .hsreplay_legendaries_api import HS_BUCKET_TO_CLASS_KEY

    seen: set[str] = set()
    identities: set[str] = set()
    for group in block["groups"]:
        key = group["key_card"]["card_id"].strip()
        metrics = group["by_class"]
        total = metrics["all"]
        if (
            not key
            or key in identities
            or group["legendary_card"] != group["key_card"]
            or any(group[field] != total[field] for field in _TOTAL_FIELDS)
        ):
            return False
        identities.add(key)
        seen.update(metrics)
    # A specific package need not occur in every class. The union of the
    # actual rows must cover the expected classes, even when metadata claims it.
    declared = block["source"]["class_buckets"]
    return (
        type(declared) is int
        and len(seen) == declared
        and seen == set(HS_BUCKET_TO_CLASS_KEY.values())
    )


def _consistent_capture(block: dict, started: datetime, now: datetime) -> bool:
    """Rebuild the verdict at capture time. Old data stays readable as a cache."""
    record = block["upstream_freshness"]
    observed = datetime.fromisoformat(record["observed_at"])
    if observed.tzinfo is None or not started <= observed <= now:
        return False
    if record.get("age_seconds") is not None and type(record["age_seconds"]) is not int:
        return False
    rebuilt = build_hsreplay_arena_upstream_freshness(
        {
            "metadata": {"meta_period_id": record.get("meta_period_id")},
            "selected_params": record.get("selected_params"),
        },
        response_headers=record["response_headers"],
        now=observed,
    )
    # A missing Last-Modified can describe a complete, undated public report.
    # It cannot establish a current observation for an account publication.
    if rebuilt["status"] != "fresh" and rebuilt["reason"] != "missing_last_modified":
        return False
    return all(
        record.get(key) == value
        for key, value in rebuilt.items()
        if key != "observed_at"
    )


def publication_regression(previous: dict, candidate: dict) -> str | None:
    """Compare two already validated publications, including the source clocks."""
    old = previous["data"]["structured"]["upstream_freshness"]
    new = candidate["data"]["structured"]["upstream_freshness"]
    if (
        datetime.fromisoformat(candidate["fetched_at"])
        < datetime.fromisoformat(previous["fetched_at"])
        or datetime.fromisoformat(new["observed_at"])
        < datetime.fromisoformat(old["observed_at"])
    ):
        return "Arena capture predates the saved report"
    old_modified = old["response_headers"].get("last-modified")
    new_modified = new["response_headers"].get("last-modified")
    if (
        old_modified and new_modified
        and parsedate_to_datetime(new_modified) < parsedate_to_datetime(old_modified)
    ):
        return "Arena source timestamp moved backwards"
    # Treat a lower period in the same game mode as a conflict. Do not compare
    # period counters across the normal and underground Arena reports.
    old_mode = next(p for p in old["selected_params"] if p.startswith("ArenaGameTypeFilter."))
    if old_mode in new["selected_params"] and new["meta_period_id"] < old["meta_period_id"]:
        return "Arena period moved backwards for the same mode"
    return None


def valid_snapshot(doc: object, *, now: datetime) -> bool:
    """Old complete reports remain usable as cache. They are never re-dated."""
    from .scrapers.quality import validate_parsed_data

    try:
        if (
            not isinstance(doc, dict)
            or doc.get("source_id") != access.SOURCE
            or doc.get("backend") != "hsreplay_api"
            or doc.get("state", "ok") != "ok"
        ):
            return False
        stamp = datetime.fromisoformat(doc["fetched_at"])
        if stamp.tzinfo is None or stamp > now:
            return False
        data = doc["data"]
        block = data["structured"]
        origin = block["source"]
        source = SOURCE_BY_ID[access.SOURCE]
        if (
            data["source_id"] != source.id
            or data["site"] != source.site
            or data["category"] != source.category
            or block["type"] != "arena_legendary_groups"
            or block.get("provisional")
            or block["completeness_schema_version"] != COMPLETENESS_SCHEMA_VERSION
            or data["hsreplay_extracted"] != block
            or origin["key"] != "hsreplay"
            or origin["url"] != source.url
            or origin["backend"] != doc["backend"]
            or origin["api_url"] not in (access.PUBLIC_URL, access.FULL_URL)
            or (
                "selection" in origin
                and (
                    origin["selection"] != "confirmed_account"
                    or origin["api_url"] != access.FULL_URL
                    or block["upstream_freshness"]["status"] != "fresh"
                )
            )
        ):
            return False
        validate_structured_schema(block)
        if not _consistent_capture(block, stamp, now):
            return False
        return _consistent_groups(block) and validate_parsed_data(
            source, data, emit_telemetry=False
        )[0]
    except (AttributeError, KeyError, ValueError, TypeError, RecursionError, OverflowError):
        return False
