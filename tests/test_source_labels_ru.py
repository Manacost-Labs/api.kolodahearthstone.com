from __future__ import annotations

import re
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from app.main import app
from app.parser_control_schedule import build_schedule_inventory
from app.source_labels_ru import CATEGORIES, SITES, source_labels
from app.sources import SOURCES, Source

client = TestClient(app)
CYRILLIC = re.compile(r"[А-Яа-яЁё]")
# snake_case ids, provider enums and ``RANKED_*`` style constants must not leak.
RAW_TOKENS = re.compile(r"[a-z0-9]+_[a-z0-9_]+|[A-Z]{2,}_[A-Z_]+|past_day|RANKED_")


def test_every_source_has_complete_russian_labels() -> None:
    assert len(SOURCES) >= 219
    for source in SOURCES:
        labels = source_labels(source)
        assert set(labels) == {
            "site_name",
            "site_url",
            "group_ru",
            "title_ru",
            "description_ru",
        }
        assert all(isinstance(value, str) and value.strip() for value in labels.values())
        assert labels["site_url"].startswith("https://")
        for key in ("title_ru", "description_ru", "group_ru"):
            assert CYRILLIC.search(labels[key]), (source.id, key)
            assert not RAW_TOKENS.search(labels[key]), (source.id, key, labels[key])


def test_sites_and_categories_cover_the_registry() -> None:
    assert {source.site for source in SOURCES} <= set(SITES)
    assert {source.category for source in SOURCES} <= set(CATEGORIES)


def test_titles_are_unique_across_sources() -> None:
    titles = [source_labels(source)["title_ru"] for source in SOURCES]
    duplicates = {title for title in titles if titles.count(title) > 1}
    assert not duplicates


def test_unlabelled_source_fails_completeness() -> None:
    fresh = Source(
        id="hsguru_brand_new_source",
        url="https://www.hsguru.com/new",
        site="hsguru",
        category="meta",
    )
    with pytest.raises(KeyError, match="hsguru_brand_new_source"):
        source_labels(fresh)


@pytest.mark.parametrize(
    ("source_id", "title"),
    [
        ("hsguru_meta_standard_top_5k", "Мета HSGuru: Standard, Топ-5000"),
        ("hsreplay_cards_wild_diamond_4_1_14d", "Карты HSReplay: Wild, Алмаз 4–1, 14 дней"),
        (
            "firestone_bg_heroes_duos_mmr_10_past_seven",
            "Поля сражений: герои, дуэты, лучшие 10% по MMR, последние 7 дней",
        ),
        (
            "firestone_bg_heroes_mmr_100",
            "Поля сражений: герои, соло, все игроки, последние 3 дня",
        ),
        (
            "hsreplay_battlegrounds_trinkets_top_5_percent_last_7_days",
            "Брелоки Полей сражений HSReplay: лучшие 5%, последние 7 дней",
        ),
    ],
)
def test_family_suffixes_are_parsed(source_id: str, title: str) -> None:
    source = next(item for item in SOURCES if item.id == source_id)
    assert source_labels(source)["title_ru"] == title


def _rows(path: str) -> list[dict[str, object]]:
    with patch("app.routers.system.public_catalog_metadata", return_value=None):
        response = client.get(path)
    assert response.status_code == 200
    return response.json()["data"]


@pytest.mark.parametrize("path", ["/v1/sources", "/v1/system/sources"])
def test_sources_endpoint_exposes_labels_for_every_row(path: str) -> None:
    rows = _rows(path)
    assert len(rows) == len(SOURCES)
    inventory = build_schedule_inventory(at=datetime.now(UTC), include_runtime=False)
    for row in rows:
        for key in (
            "site_name",
            "site_url",
            "group_ru",
            "title_ru",
            "description_ru",
            "schedule_label",
        ):
            assert row[key], (row["id"], key)
        assert row["site_url"].startswith("https://")
        if row["enabled"]:
            assert row["schedule_label"] == inventory["sources"][row["id"]]["schedule"]
        else:
            assert row["schedule_label"] == "Отключён"
            assert row.get("recovery_schedule_label") is None
    assert len({row["title_ru"] for row in rows}) == len(rows)


def test_streamer_decks_source_reports_recovery_schedule() -> None:
    rows = _rows("/v1/sources")
    row = next(item for item in rows if item["id"] == "hsguru_streamer_decks_legend_1000")
    assert row["recovery_schedule_label"] == (
        "Каждые 10 минут — восстановление после неудачного обновления"
    )
