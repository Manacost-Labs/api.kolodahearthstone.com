"""Offline: exact identities, short codes, table statistics and clipping in the fallback catalog."""

from __future__ import annotations

import asyncio
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app import hsguru_brawl as brawl
from app import hsguru_decks as catalog

FULL = "AAEBAf0GBs30Av76A4f7A564BtvXB63ZBwycENfOA4j0A8b5A8f5A63pBdCeBu6hBom1BoSZB+C+B43cBwAA"
ONE = "AAEBAf0GAa2KAwAAAA=="
EMPTY = "AAECAQcAAAAA"
STAMP = "2026-12-27T18:25:39+00:00"


def fragment(code=FULL, i=42, *, table=False, links=True, primary=True):
    label = f"### Example Warlock\n{code}\n"
    if links:
        label += f"### You can view this deck at https://www.hsguru.com/deck/{i}"
    copies = (f'<button data-clipboard-text="{label}"></button>' if primary else "") + (
        f"<textarea readonly>{label}</textarea>"
    )
    if table:
        return (
            f"<table><tbody><tr id='deck_stats-{i}'><td><figure><img alt='warlock'></figure>"
            f"{copies}<span class='tag'><span>34.8%</span></span>"
            "<span>1,234</span><span>games</span></td></tr></tbody></table>"
        )
    return (
        f"<div id='deck_stats-{i}'><div class='decklist-info warlock'>{copies}</div>"
        "<span class='tag column'><span>34.8</span></span><div>Games: 1,234</div></div>"
    )


def parse(source, fmt="wild"):
    excluded = Counter()
    rows = catalog.parse_hsguru_decks_html(
        source, archetype="", format_name=fmt, fetched_at=STAMP, exclusions=excluded
    )
    catalog.validate_deck_listing(source, rows, excluded)
    return rows, excluded


@pytest.mark.parametrize("table", [True, False])
@pytest.mark.parametrize("primary", [True, False])
def test_one_card_can_be_a_complete_brawl_build(table, primary):
    source = fragment(ONE, 6920478, table=table, primary=primary)
    [row] = brawl.parse_deck_page(source, rank="all", fetched_at=STAMP)
    assert row["deck_code"] == ONE and row["url"].endswith("/6920478")
    assert row["class"] == "Warlock" and row["games"] == 1234
    assert row["win_rate"] == 34.8 and row["format"] == "Brawl"
    assert row["sample_rank"] == "all" and row["sample_period"] == "brawl"
    assert parse(source) == ([], Counter(short_ranked_build=1))


@pytest.mark.parametrize("table", [True, False])
def test_verified_zero_keeps_source_count_without_inventing_a_deck(table):
    source = fragment(FULL, table=table) + fragment(EMPTY, 30804183, table=table)
    rows, skipped = parse(source)
    assert [r["deck_code"] for r in rows] == [FULL]
    assert skipped == Counter(no_cards=1)
    attempt = catalog._listing_attempts(
        [{"backend": "phoenix"}],
        count=1,
        limit=2,
        excluded=skipped,
        archetypes=["Example"],
    )[0]
    assert attempt["listing"] == {
        "source_rows": 2,
        "parsed_rows": 1,
        "excluded": {"no_cards": 1},
        "limit": 2,
        "capped": True,
        "split": False,
        "archetype": "Example",
    }


@pytest.mark.parametrize(
    "bad",
    [
        fragment(ONE, links=False),
        fragment(ONE + "AAA"),
        fragment(EMPTY, primary=False),
        fragment(ONE).replace("www.hsguru.com", "elsewhere.example"),
        fragment(ONE).replace("/deck/42", "/deck/32", 1),
        fragment(EMPTY).replace("readonly>", "readonly>Override"),
        fragment(EMPTY).replace("</textarea>", '</textarea><a href="/card/1">card</a>'),
        fragment(EMPTY).replace("</button>", '</button><a href="/deck/1">source</a>'),
        fragment(FULL).replace(FULL, ONE, 1),
        fragment(FULL).replace("1,234", "unknown"),
        fragment(FULL).replace("34.8", "101"),
        fragment(FULL, table=True).replace("1,234", "xx"),
        fragment(FULL).replace(FULL, "n/a"),
        fragment(FULL).replace(
            "</button>", '</button><button data-clipboard-text="other"></button>'
        ),
    ],
)
def test_one_bad_record_cannot_disappear_in_a_mixed_list(bad):
    with pytest.raises(RuntimeError, match="could not be parsed"):
        parse(fragment(FULL, 2) + bad, "brawl")


def test_a_failed_copy_does_not_replace_an_existing_catalog():
    page = catalog._CatalogPage(
        html=fragment(FULL) + fragment(FULL, 5).replace("/deck/5", "/deck/8"),
        backend="phoenix",
        request_credits=0,
    )
    with (
        patch.object(
            catalog, "_fetch_catalog_page_with_backoff", AsyncMock(return_value=page)
        ) as fetch,
        patch.object(catalog, "_write_catalog") as publish,
        patch.object(catalog, "_canonicalize_catalog_archetypes", AsyncMock()) as canon,
        pytest.raises(RuntimeError),
    ):
        asyncio.run(
            catalog.refresh_hsguru_deck_catalog(
                "wild", rank="legend", period="past_week"
            )
        )
    fetch.assert_awaited_once()
    publish.assert_not_called()
    canon.assert_not_awaited()


def test_no_crossed_rank_or_class_after_redirect():
    url = "https://www.hsguru.com/decks?format=2&player_class=MAGE&order_by=duration&rank=legend"
    result = SimpleNamespace(
        html='<div id="deck_stats_viewport"></div>', status_code=200
    )
    for old, new in (
        ("legend", "all"),
        ("MAGE", "ROGUE"),
        ("duration", "total"),
        ("format=2", "format=1"),
    ):
        result.final_url = url.replace(old, new)
        with pytest.raises(RuntimeError):
            catalog._catalog_page(result, expected_url=url)


def test_one_terminal_cap_is_not_hidden_by_a_successful_split():
    def page(names, n):
        return catalog._listing_attempts(
            [{"backend": "phoenix"}],
            count=n,
            limit=200,
            excluded=Counter(),
            archetypes=names,
        )

    attempts = page(["A", "B"], 200) + page(["A"], 200) + page(["B"], 45)
    expected = {
        "exhaustive": False,
        "checked_pages": 3,
        "split_pages": 1,
        "capped_pages": 1,
        "capped_archetypes": ["A"],
        "excluded_by_reason": {},
    }
    assert catalog._listing_coverage(attempts) == expected
    with patch.object(catalog, "write_json") as save:
        catalog._write_catalog(
            "wild",
            "all",
            [{"deck_code": FULL}],
            period="past_day",
            credits_used=0,
            backends=["phoenix"],
            attempts=attempts,
        )
    payload = save.call_args.args[1]
    assert payload["acquisition"]["deck_coverage"] == expected
    assert payload["sample_state"] == "capped"


@pytest.mark.parametrize(
    "extra",
    [
        "<script>No decks available for these filters.</script>",
        "<footer>No decks available for these filters.</footer>",
        "<p hidden>No decks available for these filters.</p>",
        "<div style='display:none'><p style='display:none'>No decks available for these filters.</p></div>",
        "<div>Results</div><p>No decks available for these filters.</p>",
        '<div id="deck_stats_viewport"></div><p>No decks available for these filters.</p>',
        '<div id = "deck_stats-700"></div><p>No decks available for these filters.</p>',
        "<p>No decks available for these filters. Forbidden</p>",
    ],
)
def test_empty_state_needs_visible_results_context(extra):
    with pytest.raises(RuntimeError):
        parse('<div id="deck_stats_viewport"></div>' + extra)


def test_empty_table_is_explicit():
    assert parse(
        '<table><tbody id="deck_stats_viewport_table"><tr><td>'
        "No decks available for these filters.</td></tr></tbody></table>"
    ) == ([], Counter())
