from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import hsreplay_bg_minion_stats as stats
from app import hsreplay_bg_minions_db as catalog
from app import storage
from tests import test_hsreplay_bg_minion_stats as samples


@pytest.fixture(scope="module")
def published_db(tmp_path_factory):
    # Parse real fixtures once. Each test mutates only a private SQLite backup.
    folder = tmp_path_factory.mktemp("minion_input")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HS_API_DATA_DIR", str(folder))
        patch.setattr(stats, "_card_index", lambda: lambda dbf: {})
        result = samples._refresh(samples._payloads(as_of="2026-10-21T13:41:22Z"))
        assert result["ok"]
    return folder / "hs_parses.db"


@pytest.fixture
def isolated(tmp_path, published_db, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(stats, "cards_by_dbfid", dict)
    monkeypatch.setattr(stats, "_ru_names", dict)
    with (
        closing(sqlite3.connect(published_db)) as source,
        closing(sqlite3.connect(tmp_path / "hs_parses.db")) as target,
    ):
        source.backup(target)
    return tmp_path


@pytest.fixture
def client(isolated, monkeypatch):
    from app.main import app

    async def lookup(ids):
        return {key: {"name_en": f"minion {key}"} for key in ids}

    monkeypatch.setattr(stats, "catalog_cards", lookup)
    return TestClient(app)


ROOT = "/v1/battlegrounds/minions"
LIST = ROOT + "/stats"
DETAIL = ROOT + "/104551/stats"
HISTORY = DETAIL + "/history"
SLICES = LIST + "/slices"
ROUTES = [LIST, DETAIL, HISTORY, SLICES]


def _snapshot():
    return stats.available_slices()[0]


def _mark_failed(row, **overrides):
    note = {
        "mmr_percentile": row["mmr_percentile"],
        "time_range": row["time_range"],
        "serving_snapshot_id": row["snapshot_id"],
        "state": "phoenix_account_challenge_pause",
    }
    storage.save_status(
        stats.SOURCE_ID,
        {
            "source_id": stats.SOURCE_ID,
            "state": "ok",
            "fetched_at": row["fetched_at"],
            "last_refresh_state": "fetch_error",
            "last_refresh_at": datetime.now(UTC).isoformat(),
            "serving_cached_dataset": True,
            "slices": [{**note, **overrides}],
        },
    )


def _clock(isolated, **values):
    assert values.keys() <= {
        "list_as_of",
        "positions_as_of",
        "medians_as_of",
        "purchases_as_of",
        "fetched_at",
    }
    with closing(sqlite3.connect(isolated / "hs_parses.db")) as db, db:
        for column, value in values.items():
            db.execute(f"UPDATE bg_minion_stat_snapshots SET {column} = ?", (value,))


def _recent(isolated):
    now = datetime.now(UTC)
    fresh = (now - timedelta(hours=5)).isoformat()
    _clock(
        isolated,
        fetched_at=fresh,
        list_as_of=fresh,
        positions_as_of=fresh,
        medians_as_of=fresh,
        purchases_as_of=fresh,
    )


@pytest.mark.parametrize("route", ROUTES)
def test_age_and_last_failed_attempt_are_independent(client, isolated, route):
    _recent(isolated)
    first = client.get(route)
    assert first.status_code == 200 and not first.json()["meta"]["stale"]
    assert first.headers.get("etag")
    before = first.json()
    _mark_failed(_snapshot())
    cached = client.get(route, headers={"If-None-Match": first.headers["etag"]})
    assert cached.status_code == 200
    assert cached.headers["cache-control"] == "no-cache"
    after = cached.json()
    assert after["data"] == before["data"]
    meta = after["meta"]
    assert meta["fetched_at"] == before["meta"]["fetched_at"]
    assert (
        meta["serving_cached_dataset"] is True and meta["cached_after_failure"] is True
    )
    assert meta["fresh_candidate_published"] is False
    assert not meta["stale"]
    assert cached.headers["etag"] != first.headers["etag"]
    assert client.head(route).headers["etag"] == cached.headers["etag"]
    for method in ["GET", "HEAD"]:
        same = client.request(
            method, route, headers={"If-None-Match": cached.headers["etag"]}
        )
        assert same.status_code == 304 and not same.content
    _mark_failed(_snapshot(), serving_snapshot_id=999)
    recovered = client.get(route, headers={"If-None-Match": cached.headers["etag"]})
    assert recovered.status_code == 200
    assert not recovered.json()["meta"].get("serving_cached_dataset")


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("field", ["list_as_of", "fetched_at"])
def test_a_clock_changing_without_a_new_snapshot_invalidates_the_old_etag(
    client, isolated, route, field
):
    _recent(isolated)
    first = client.get(route)
    assert not first.json()["meta"]["stale"]
    _clock(isolated, **{field: (datetime.now(UTC) - timedelta(hours=49)).isoformat()})
    current = client.get(route, headers={"If-None-Match": first.headers["etag"]})
    assert current.status_code == 200 and current.json()["meta"]["stale"]
    assert current.headers["etag"] != first.headers["etag"]


@pytest.mark.parametrize(
    "field", ["positions_as_of", "purchases_as_of", "medians_as_of"]
)
def test_detail_checks_each_returned_component_clock(client, isolated, field):
    _recent(isolated)
    _clock(isolated, **{field: (datetime.now(UTC) - timedelta(hours=50)).isoformat()})
    assert client.get(DETAIL).json()["meta"]["stale"] is True
    assert not client.get(HISTORY).json()["meta"]["stale"]
    assert not client.get(LIST).json()["meta"]["stale"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"mmr_percentile": "ALL"},
        {"time_range": "CURRENT_BATTLEGROUNDS_PATCH"},
        {"serving_snapshot_id": True},
        {"state": "unchanged"},
        {"state": "stored"},
        {"state": None},
        {"serving_snapshot_id": None},
    ],
)
def test_unrelated_failed_slice_is_not_evidence_for_this_one(
    client, isolated, overrides
):
    _recent(isolated)
    _mark_failed(_snapshot(), **overrides)
    assert not client.get(DETAIL).json()["meta"].get("serving_cached_dataset")


@pytest.mark.parametrize(
    "change", ["bad_status", "older", "future", "wrong_source", "invalid_slices"]
)
def test_an_unusable_status_cannot_tag_or_hide_a_published_observation(
    client, isolated, change
):
    _recent(isolated)
    _mark_failed(_snapshot())
    doc = storage.load_status(stats.SOURCE_ID)
    if change == "bad_status":
        storage.status_path(stats.SOURCE_ID).write_text("[")
    else:
        if change == "older":
            doc["last_refresh_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        elif change == "future":
            doc["last_refresh_at"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        elif change == "wrong_source":
            doc["source_id"] = "other"
        else:
            doc["slices"] = [True, [], {"mmr_percentile": []}]
        storage.save_status(stats.SOURCE_ID, doc)
    response = client.get(LIST)
    assert response.status_code == 200 and not response.json()["meta"].get(
        "cached_after_failure"
    )


@pytest.mark.parametrize("path", [ROOT, "/v1/bg/minions"])
def test_daily_catalog_age_and_both_aliases_track_the_actual_rows(
    path, client, monkeypatch
):
    stamp = (datetime.now(UTC) - timedelta(hours=15)).isoformat()
    row = {"dbf_id": 104551, "name": "Harmless Bonehead", "fetched_at": stamp}
    monkeypatch.setattr(
        catalog,
        "list_minion_snapshots",
        lambda **kwargs: {"minions": [row], "total": 1},
    )
    monkeypatch.setattr(catalog, "latest_run", lambda: {"completed_at": stamp})
    first = client.get(path)
    assert first.status_code == 200 and not first.json()["meta"]["stale"]
    row["fetched_at"] = (datetime.now(UTC) - timedelta(hours=31)).isoformat()
    second = client.get(path, headers={"If-None-Match": first.headers["etag"]})
    assert second.status_code == 200 and second.json()["meta"]["stale"]
    assert client.head(path).headers["etag"] == second.headers["etag"]
    assert (
        client.head(path, headers={"If-None-Match": second.headers["etag"]}).status_code
        == 304
    )


@pytest.mark.parametrize("route", ROUTES)
def test_age_boundary_requires_no_database_or_status_write(
    client, isolated, monkeypatch, route
):
    from app import bg_minion_freshness

    _recent(isolated)
    first = client.get(route)
    assert first.status_code == 200 and not first.json()["meta"]["stale"]

    class NextWeek(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=7)

    monkeypatch.setattr(bg_minion_freshness, "datetime", NextWeek)
    new = client.get(route, headers={"If-None-Match": first.headers["etag"]})
    assert new.status_code == 200
    assert new.json()["meta"]["stale"]
    assert new.json()["meta"]["fetched_at"] == first.json()["meta"]["fetched_at"]
    assert new.headers["etag"] != first.headers["etag"]


@pytest.mark.parametrize(
    "bad",
    [
        "0001-01-01T00:00:00+12:00",
        "9999-12-31T23:59:59-11:00",
        "2031-02-01T14:00:00Z",
        "2025-11-02T10:00:00",
        "not-a-date",
        True,
    ],
)
def test_bad_dates_cannot_be_fresh(bad):
    from app import bg_minion_freshness as evaluation

    assert evaluation.stale(bad)
    assert evaluation.stale(datetime.now(UTC).isoformat(), bad)
    assert evaluation.newest([{"fetched_at": bad}]) is None


def test_newest_catalog_clock_is_relative_to_utc():
    from app import bg_minion_freshness as evaluation

    dates = ["2025-01-01T10:05:00+10:00", "2025-01-01T01:00:00-03:00"]
    assert evaluation.newest([{"fetched_at": value} for value in dates]) == dates[1]


def test_catalog_failure_and_recovery_cannot_be_hidden_by_snapshot_etag(
    client, isolated, monkeypatch
):
    _recent(isolated)
    original = client.get(DETAIL)
    assert original.status_code == 200
    tag = original.headers["etag"]

    async def down(ids):
        return {}

    async def renamed(ids):
        return {key: {"name_en": "Restored"} for key in ids}

    monkeypatch.setattr(stats, "catalog_cards", down)
    outage = client.get(DETAIL, headers={"If-None-Match": tag})
    assert outage.status_code == 200 and outage.headers["cache-control"] == "no-store"
    assert "etag" not in outage.headers
    monkeypatch.setattr(stats, "catalog_cards", renamed)
    after = client.get(DETAIL, headers={"If-None-Match": tag})
    assert after.status_code == 200 and after.headers["etag"] != tag
    assert after.json()["data"]["minion"]["name"] == "Restored"


def test_overlapping_partial_result_only_marks_the_exact_failed_slice(client, isolated):
    _recent(isolated)
    _mark_failed(_snapshot())
    doc = storage.load_status(stats.SOURCE_ID)
    doc.update(last_refresh_state="partial", serving_cached_dataset=False)
    doc["slices"].append(
        {**doc["slices"][0], "mmr_percentile": "ALL", "state": "stored"}
    )
    storage.save_status(stats.SOURCE_ID, doc)
    assert client.get(LIST).json()["meta"]["cached_after_failure"] is True
    doc["slices"].append(dict(doc["slices"][0]))
    storage.save_status(stats.SOURCE_ID, doc)
    assert not client.get(LIST).json()["meta"].get("cached_after_failure")
