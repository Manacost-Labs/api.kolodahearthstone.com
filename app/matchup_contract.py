"""Public matrix contract for both the importer and the PostgreSQL writer.

The standalone legacy platform worker ships separately. Keep its public
projection and validation rules in sync until that worker is retired.
"""

import hashlib
import json

PUBLIC_COLUMNS = {
    "hsguru_matchup_slices": (
        "id",
        "slice_key",
        "format",
        "rank",
        "period",
        "coin",
        "active",
        "planned_at",
        "state",
        "last_attempt_at",
        "last_success_at",
        "last_changed_at",
        "total_games",
        "archetypes",
        "cells",
        "content_hash",
        "payload_json",
    ),
    "hsguru_matchup_runs": (
        "id",
        "started_at",
        "finished_at",
        "state",
        "slices_planned",
        "slices_due",
        "attempted",
        "changed",
        "unchanged",
        "unavailable",
        "failed",
        "pages_free",
        "pages_scrape_do",
        "scrape_do_credits",
    ),
}


def valid_percentage(value):
    return type(value) in (float, int) and 0 <= value <= 100


def validate_matrix(row):
    # The source records a canonical content digest independently of the
    # serialized field order. Check it once for each changed matrix.
    content_hash, encoded = row[-2:]
    if encoded is None and content_hash is None:
        return
    try:
        matrix = json.loads(encoded)
    except (ValueError, TypeError):
        raise RuntimeError("Malformed HSGuru matchup payload") from None
    if not isinstance(matrix, dict) or set(matrix) != {
        "archetypes",
        "cells",
        "total_games",
    }:
        raise RuntimeError("Unexpected HSGuru matchup payload")
    if not isinstance(matrix["archetypes"], list) or not isinstance(
        matrix["cells"], list
    ):
        raise TypeError("Malformed HSGuru matchup arrays")
    if type(matrix["total_games"]) is not int or matrix["total_games"] < 0:
        raise RuntimeError("Invalid HSGuru matchup totals")
    names = set()
    for item in matrix["archetypes"]:
        if (
            not isinstance(item, dict)
            or set(item) != {"archetype", "class", "games", "winrate"}
            or not isinstance(item["archetype"], str)
            or not item["archetype"].strip()
            or item["archetype"] in names
            or (item["class"] is not None and not isinstance(item["class"], str))
            or type(item["games"]) is not int
            or item["games"] < 0
            or (item["winrate"] is not None and not valid_percentage(item["winrate"]))
        ):
            raise RuntimeError("Unexpected HSGuru matchup archetype fields")
        names.add(item["archetype"])
    size = len(names)
    for cell in matrix["cells"]:
        if (
            not isinstance(cell, list)
            or len(cell) != 4
            or type(cell[0]) is not int
            or not 0 <= cell[0] < size
            or type(cell[1]) is not int
            or not 0 <= cell[1] < size
            or not valid_percentage(cell[2])
            or type(cell[3]) is not int
            or cell[3] <= 0
        ):
            raise RuntimeError("Invalid HSGuru matchup cell")
    canonical = json.dumps(
        matrix, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    if hashlib.sha256(canonical.encode()).hexdigest() != content_hash:
        raise RuntimeError("HSGuru matchup content hash mismatch")
