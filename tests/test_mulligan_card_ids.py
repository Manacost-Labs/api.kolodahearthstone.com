"""Card history lookups keep names distinct from representable numeric IDs."""

import sqlite3
from contextlib import closing

import pytest

from app import hsguru_mulligan_store as guru
from app import hsreplay_mulligan_store as replay


@pytest.mark.parametrize("lookup", [guru, replay])
@pytest.mark.parametrize(
    "card", ["²", "９", "00001", str(2**63 - 1), str(2**63), "1" * 120]
)
def test_unmatched_filter_returns_no_card_history(lookup, card):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            f"CREATE TABLE {lookup.SNAPSHOTS} (id INTEGER, target_id INTEGER, backend TEXT)"
        )
        db.execute(
            f"CREATE TABLE {lookup.CARDS} (snapshot_id INTEGER, dbf_id INTEGER, "
            "card_id TEXT, card_name TEXT, opponent_class TEXT)"
        )
        kwargs = {"opponent_class": "ALL"} if lookup is replay else {}
        assert lookup.card_history(db, 3, card=card, limit=1, **kwargs) == {}
