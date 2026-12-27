"""Card-pool joins must keep the original pick even with several printings."""

from __future__ import annotations

import pytest

from app import card_choice_pools as pools
from app import hsreplay_card_choices as choices


def _card(dbf, ref, *, card_type="SPELL", name="One title", copy_of=None):
    item = {
        "dbfId": dbf,
        "id": ref,
        "name": name,
        "type": card_type,
        "collectible": True,
        "cardClass": "MAGE",
        "set": "TEST",
    }
    if copy_of:
        item["countAsCopyOfDbfId"] = copy_of
    return item


def _assemble(monkeypatch, item, stats, *, resolved=True):
    parent = _card(119633, "TIME_857", name="Parent")
    parent["mechanics"] = ["DISCOVER"]
    cards = {c["dbfId"]: c for c in [parent, item, *(s[0] for s in stats)]}
    base = pools.CardBase(cards.values(), standard_sets=["TEST"])
    pool_cards = [pools.option_row(base, item)] if resolved else []
    monkeypatch.setattr(pools, "card_pool", lambda *_: {"resolved": resolved, "cards": pool_cards})
    rows = [
        {"dbf_id": c["dbfId"], "card_id": c["id"], "popularity": p, "win_rate": w}
        for c, p, w in stats
    ]
    stored = {"target": {"state": "ok"}, "snapshot": {"rows_total": len(rows)}, "rows": rows}
    return choices.assemble(base, parent, "standard", "bronze_gold", stored)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("win_rate", [42.85, 0.0, 100.0])
def test_exact_pick_wins_even_with_a_shared_title(monkeypatch, reverse, win_rate):
    real = _card(38418, "OG_090")
    other = _card(102562, "WON_037")
    stats = [(real, 32.51, win_rate), (other, 31.66, 57.89)]
    if reverse:
        stats.reverse()
    data = _assemble(monkeypatch, real, stats)
    [match] = data["pool"]["cards"]
    assert match["card_id"] == "OG_090"
    assert (match["popularity"], match["win_rate"]) == (32.51, win_rate)
    assert match["has_stats"] is (win_rate == 42.85)
    assert [(r["card_id"], r["win_rate"]) for r in data["options"]] == [
        (c["id"], w) for c, _, w in stats
    ]


@pytest.mark.parametrize(
    ("pool_card", "observed"),
    [
        (_card(1, "CORE_TEST_1"), _card(2, "TEST_1")),
        (_card(1, "TEST_1"), _card(2, "CORE_TEST_1")),
        (_card(1, "TEST_1"), _card(2, "WON_2", copy_of=1)),
        (_card(1, "WON_2", copy_of=2), _card(2, "TEST_1")),
    ],
)
def test_one_confirmed_reprint_can_supply_missing_stats(monkeypatch, pool_card, observed):
    data = _assemble(monkeypatch, pool_card, [(observed, 33, 54)])
    [match] = data["pool"]["cards"]
    assert match["win_rate"] == 54 and match["has_stats"]
    assert data["options"][0]["in_pool"] is True


@pytest.mark.parametrize("observed", [
    [_card(2, "OTHER_1")],
    [_card(2, "TEST_1t")],
    [_card(2, "CORE_TEST_1", card_type="MINION")],
    [_card(2, "TEST_1t", copy_of=1), _card(3, "CORE_TEST_1")],
    [_card(2, "OTHER_1"), _card(3, "OTHER_2")],
])
def test_ambiguous_names_and_unrelated_cards_do_not_supply_stats(monkeypatch, observed):
    data = _assemble(monkeypatch, _card(1, "TEST_1"), [(card, 40, 45) for card in observed])
    [match] = data["pool"]["cards"]
    assert not match["has_stats"]
    assert match["popularity"] is None and match["win_rate"] is None
    if len(observed) == 1:
        assert data["options"][0]["in_pool"] is False


def test_unresolved_pool_is_unknown_even_for_an_exact_id(monkeypatch):
    known = _card(1, "DECK")
    data = _assemble(monkeypatch, known, [(known, 45, 50)], resolved=False)
    assert data["options"][0]["in_pool"] is None
    assert data["pool"]["cards"] == []
