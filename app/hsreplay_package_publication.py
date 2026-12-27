"""Validate the full Arena package publication, including the actual per-class rows."""

from __future__ import annotations

from datetime import datetime

from . import hsreplay_package_access as access
from .completeness import COMPLETENESS_SCHEMA_VERSION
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
        return _consistent_groups(block) and validate_parsed_data(
            source, data, emit_telemetry=False
        )[0]
    except (AttributeError, KeyError, ValueError, TypeError, RecursionError, OverflowError):
        return False
