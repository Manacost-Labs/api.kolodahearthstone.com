from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from app import phoenix_deck_pages as pages
from app.main import app
from app.routers import hsguru_meta

client = TestClient(app)


@pytest.fixture
def repository(monkeypatch):
    stamp = datetime.now(UTC)
    row = {
        "format": "standard",
        "code": "abc",
        "received_at": stamp.isoformat(),
        "added_at": (stamp - timedelta(days=2)).isoformat(),
        "position": 8,
        "url": "listing",
        "data": {
            "id": "175",
            "hero_class": "Mage",
            "archetype": "Tempo",
            "games": 56,
            "winrate": 53.2,
            "cards": {"12": 2},
            "sideboard": [],
        },
    }
    db = AsyncMock()
    db._fetch_one.return_value = {
        "stamp": stamp,
        "formats": 1,
        "valid": True,
        "items": [row],
        "empty_positions": 1,
        "unresolved": 0,
        "total": 13,
    }
    monkeypatch.setattr(pages, "get_graphql_repository", lambda: db)
    monkeypatch.setattr(pages, "enabled", lambda: True)
    return db


def test_default_and_exact_filters(repository):
    url = "/v1/constructed/decks?format_name=Standard&min_games=40&class_name=Mage&q=tempo&offset=2"
    response = client.get(url)
    assert response.status_code == 200
    data = response.json()
    assert data["meta"]["count"] == 13 and data["meta"]["period"] == "past_week"
    row = data["data"][0]
    assert (
        row["deck_code"] == "abc"
        and row["class"] == "Mage"
        and row["format"] == "Standard"
    )
    assert row["added_at"] < row["updated_at"] and row["win_rate"] == 53.2
    assert row["sample_rank"] == "all" and row["sample_period"] == "past_week"
    sql, params = repository._fetch_one.await_args.args
    assert (
        params["q"] == "tempo" and params["min_games"] == 40 and params["offset"] == 2
    )
    assert "tempo" not in sql and "verified" in sql
    assert (
        client.get(url, headers={"If-None-Match": response.headers["etag"]}).status_code
        == 304
    )


@pytest.mark.parametrize(
    "query",
    [
        "rank=legend",
        "coin=on_coin",
        "player_has_coin=yes",
        "region=EU",
        "min_games=9",
        "period=brawl",
        "format_name=Standard&format=wild",
        "opponent_class=MAGE",
    ],
)
def test_does_not_substitute_all_rank_results(repository, query):
    assert client.get("/v1/constructed/decks?" + query).status_code == 422
    repository._fetch_one.assert_not_called()


def test_missing_or_incomplete_cannot_return_partial(repository):
    assert client.get("/v1/constructed/decks").status_code == 503
    repository._fetch_one.return_value["valid"] = False
    assert client.get("/v1/constructed/decks?format=wild").status_code == 503


def test_rolling_meta_uses_matching_period(repository, monkeypatch):
    monkeypatch.setattr(
        hsguru_meta,
        "_published_matrix",
        lambda: {
            "data": {
                "structured": {
                    "current_catalog": {"criteria": {"period": "patch_37.2"}}
                }
            }
        },
    )
    meta = AsyncMock()
    from app.hsguru_meta_slices import SliceRows

    meta.return_value = SliceRows(
        datetime.now(UTC), [{"archetype": "Tempo", "games": 130, "winrate": 51.2}]
    )
    monkeypatch.setattr(pages.meta_slice_repository, "rows", meta)
    response = client.get(
        "/v1/hsguru/archetypes?format=standard&period=past_day&has_decks=true"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["criteria"]["period"] == "past_day"
    assert "period=past_day&" in meta.await_args.args[0]
    assert (
        body["data"][0]["games"] == 130 and body["data"][0]["decks"][0]["games"] == 56
    )
    assert body["data"][0]["decks_period"] == "past_day"
    assert body["meta"]["current_period"] == "patch_37.2"
    monkeypatch.setattr(hsguru_meta, "_published_matrix", lambda: None)
    url = "/v1/hsguru/archetypes?format=standard&period=past_day"
    assert client.get(url + "&region=EU").status_code == 422
    assert client.get(url).status_code == 200


def test_archive_has_its_own_scope(repository):
    url = "/v1/constructed/decks?source_id=phoenix_collection&format=wild&q=abc"
    repository._fetch_one.return_value["items"] = [
        {"deck_code": "HSR:abc", "quality": "verified"},
        {"deck_code": "AAEabc", "class": "Mage", "quality": "verified"},
        {"deck_code": "AAEabc2", "class": None, "quality": "verified"},
    ]
    response = client.get(url)
    assert response.status_code == 200
    assert response.json()["meta"]["source_id"] == "phoenix_collection"
    ref, native, incomplete = response.json()["data"]
    assert ref == {"collection_id": "HSR:abc", "quality": "reference_only"}
    assert native["deck_code"] == native["collection_id"] == "AAEabc"
    assert incomplete["quality"] == "missing_class"
    sql, params = repository._fetch_one.await_args.args
    assert "phoenix_import.decks" in sql and params["formats"] == ["wild"]
    assert client.get(url + "&period=past_week").status_code == 422
    assert client.get(url + "&min_games=10").status_code == 422


def test_monthly_rune_examples(repository, monkeypatch):
    from app.hsguru_meta_slices import SliceRows

    monkeypatch.setattr(hsguru_meta, "_published_matrix", lambda: None)
    stats = [{"archetype": "Aggro DK", "games": 152, "winrate": 62.5}]
    monkeypatch.setattr(
        pages.meta_slice_repository,
        "rows",
        AsyncMock(return_value=SliceRows(datetime.now(UTC), stats)),
    )
    listing = repository._fetch_one.return_value
    listing["unresolved"] = 2
    row = listing["items"][0]
    row["data"].update(archetype="BUU Aggro DK", hero_class="Death Knight", games=35)
    listing["items"] += [
        dict(row, code="other", data={**row["data"], "id": "176", "games": 27})
    ]
    url = "/v1/hsguru/archetypes?format=standard&period=past_30_days&has_decks=true&q=Aggro%20DK"
    response = client.get(url)
    assert response.status_code == 200
    assert response.json()["criteria"]["unresolved_boundaries"] == 2
    assert (
        client.get(
            "/v1/constructed/decks?format=standard&period=past_30_days"
        ).status_code
        == 503
    )
    listing["valid"] = False
    assert client.get(url).status_code == 503
    listing.update(valid=True, unresolved=0)
    entry = response.json()["data"][0]
    assert entry["games"] == 152 and entry["winrate"] == 62.5
    assert [d["games"] for d in entry["decks"]] == [35, 27]
    assert entry["decks"][0]["archetype"] == "Aggro DK"
    assert entry["decks"][0]["title"] == "BUU Aggro DK"
    assert entry["decks_period"] == "past_30_days"
    assert (
        client.get(
            "/v1/constructed/decks?format=standard&period=past_30_days&archetype=Aggro%20DK"
        ).status_code
        == 200
    )


def test_rune_group_scope_and_ranking(repository):
    base = repository._fetch_one.return_value["items"][0]

    def variant(n, name, hero="Death Knight", fmt="standard"):
        return dict(
            base,
            code=str(n),
            format=fmt,
            data={
                **base["data"],
                "id": str(n),
                "games": n,
                "archetype": name,
                "hero_class": hero,
            },
        )

    entries = [
        variant(n, "BUU Aggro DK" if n % 2 else "BBU Aggro DK") for n in range(10, 17)
    ]
    entries.extend(
        [
            entries[-1],
            variant(80, "XL BUU Aggro DK"),
            variant(77, "FFF Aggro DK"),
            variant(98, "BBB Aggro DK", "Mage"),
            variant(99, "Aggro DK", fmt="wild"),
        ]
    )
    result = pages._examples(
        entries, "standard", {"Aggro DK", "XL Aggro DK", "FFF Aggro DK"}, "past_30_days"
    )
    assert [d["games"] for d in result["Aggro DK"]] == [16, 15, 14, 13, 12]
    assert [d["games"] for d in result["XL Aggro DK"]] == [80]
    assert [d["games"] for d in result["FFF Aggro DK"]] == [77]
