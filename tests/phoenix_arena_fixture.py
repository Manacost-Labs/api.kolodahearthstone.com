"""An offline, complete package report using the production normalizer."""
from datetime import datetime
from email.utils import format_datetime
from unittest.mock import patch

from app import hsreplay_legendaries_api as legend
from app import hsreplay_package_access as access
from app.completeness import (
    COMPLETENESS_SCHEMA_VERSION,
    HSREPLAY_ARENA_EXPECTED_PARAMS,
    build_hsreplay_arena_upstream_freshness,
)


def publication(when: str, *, selected=False, public=False, dated=True):
    stamp = datetime.fromisoformat(when)
    raw = {}
    for idx, bucket in enumerate(legend.HS_BUCKET_TO_CLASS_KEY):
        # The report covers every class, but most packages are not offered to all.
        raw[bucket] = [
            {
                "package_key_card_id": f"CARD_{i}",
                "package_card_ids": [f"CARD_{i}", "CARD_A", "CARD_A"],
                "win_rate": 53.0,
                "offer_rate": 20.0,
                "pick_rate": 10.0,
                "score": 1.25,
            }
            for i in range(12)
            if not idx or i in (0, idx)
        ]
    with (
        patch.object(legend, "card_from_id", return_value={}),
        patch.object(legend, "_class_name_from_card", return_value="Mage"),
        patch.object(legend, "resolve_card_name", return_value="fixture"),
    ):
        groups, evidence = legend._complete_packages(
            {"data": raw}, "enUS", public=public, fresh=True, call_id=None,
        )
    origin = {
        "backend": "hsreplay_api", "key": "hsreplay", "url": legend.LEGENDARIES_URL,
        "api_url": access.PUBLIC_URL if public else access.FULL_URL,
        "class_buckets": 12,
    }
    if selected:
        origin["selection"] = "confirmed_account"
    item = {
        "type": "arena_legendary_groups",
        "completeness_schema_version": COMPLETENESS_SCHEMA_VERSION,
        "population_completeness": "unverifiable",
        "upstream_freshness": build_hsreplay_arena_upstream_freshness(
            {"metadata": {"meta_period_id": 87},
             "selected_params": list(HSREPLAY_ARENA_EXPECTED_PARAMS)},
            response_headers={"last-modified": format_datetime(stamp, usegmt=True)} if dated else {},
            now=stamp,
        ),
        "source": origin, "groups": groups, "row_retrieval": evidence,
    }
    return {
        "source_id": access.SOURCE, "backend": "hsreplay_api", "fetched_at": when,
        "data": {"source_id": access.SOURCE, "site": "hsreplay", "category": "arena",
                 "structured": item, "hsreplay_extracted": item},
    }
