"""Persisted HSGuru analysis must be usable by both the HTTP reader and the refresh service."""

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from app import hsguru_archetype_analysis as a
from app import phoenix_transport as phoenix
from app import storage
from app.routers import hsguru_meta as api
from tests.test_hsguru_archetype_contract import CHECKED_AT, _structured


@pytest.fixture
def publication(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    return make_document()


def make_document(when=CHECKED_AT):
    obj = {
        "source_id": a.SOURCE_ID,
        "state": "ok",
        "fetched_at": CHECKED_AT,
        "data": {"structured": _structured()},
    }
    return json.loads(json.dumps(obj).replace(CHECKED_AT, when))


def save(doc):
    storage.write_json(storage.dataset_path(a.SOURCE_ID), doc)


def status(doc, **updates):
    info = {
        "state": "ok",
        "source_id": a.SOURCE_ID,
        "published": True,
        "serving_cached_dataset": False,
        "fetched_at": doc["fetched_at"],
    }
    storage.write_json(storage.status_path(a.SOURCE_ID), {**info, **updates})


def lookup(name="Tempo Mage", fmt="standard"):
    return api.hsguru_archetype_analysis(archetype=name, format_name=fmt)


def unavailable(code=503, name="Tempo Mage"):
    with pytest.raises(HTTPException) as exc:
        lookup(name)
    assert exc.value.status_code == code


def test_analysis_index_is_immutable_and_retired_even_at_equal_mtime(
    publication, monkeypatch
):
    save(publication)
    status(publication)
    path = storage.dataset_path(a.SOURCE_ID)
    stamp = path.stat()
    original = storage.read_json
    seen = []

    def count(f):
        if f == path:
            seen.append(f)
        return original(f)

    monkeypatch.setattr(storage, "read_json", count)
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(lookup, ["Tempo Mage"] * 10))
    assert seen == [path]
    results[0]["data"]["card_stats"][0]["mulligan_count"] = 1
    assert results[1]["data"]["card_stats"][0]["mulligan_count"] == 120
    assert lookup("  tEMPo mage   ")["data"]["card_stats"][0]["mulligan_count"] == 120
    unavailable(404, "Unknown")
    unavailable(422, "  ")
    assert len(seen) == 1
    with pytest.raises(HTTPException) as raised:
        lookup(fmt="wild")
    assert raised.value.status_code == 404
    different = deepcopy(publication)
    different["data"]["structured"]["archetypes"][0]["card_stats"][0][
        "mulligan_count"
    ] = 777
    save(different)
    assert path.stat().st_size == stamp.st_size
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert lookup()["data"]["card_stats"][0]["mulligan_count"] == 777
    assert len(seen) == 2
    path.write_text("{")
    unavailable()
    path.unlink()
    unavailable()
    save(publication)
    assert lookup()["data"]["card_stats"][0]["mulligan_count"] == 120


def test_recheck_file_when_replaced_during_validation(publication, monkeypatch):
    save(publication)
    old = storage.read_json
    seen = []

    def rotating(path):
        value = old(path)
        if path == storage.dataset_path(a.SOURCE_ID) and not seen:
            seen.append(True)
            replacement = deepcopy(publication)
            replacement["data"]["structured"]["archetypes"][0]["class_matchups"][0][
                "games"
            ] = 789
            save(replacement)
        return value

    monkeypatch.setattr(storage, "read_json", rotating)
    assert lookup()["data"]["class_matchups"][0]["games"] == 789


@pytest.mark.parametrize(
    "change",
    [
        {"source_id": "other"},
        {"published": False},
        {"published": 1},
        {"state": "error"},
        {"fetched_at": "2020-03-04T00:00:00Z"},
        {"last_refresh_state": "fetch_error"},
        {"fresh_candidate_published": False},
        {"failure_reason_code": "access_blocked"},
    ],
)
def test_foreign_or_failed_status_does_not_make_an_analysis_fresh(publication, change):
    current = make_document(datetime.now(UTC).isoformat())
    save(current)
    status(current)
    first = lookup()["meta"]
    assert first["fresh_candidate_published"] and not first["stale"]
    status(current, **change)
    invalid = lookup()["meta"]
    assert not invalid["fresh_candidate_published"] and invalid["stale"]
    status(current, serving_cached_dataset=True, published=False, state="partial")
    later = lookup()["meta"]
    assert later["stale"] and later["serving_cached_dataset"]
    assert later["fetched_at"] == first["fetched_at"]
    storage.status_path(a.SOURCE_ID).write_text("{")
    unknown = lookup()["meta"]
    assert unknown["stale"] and not unknown["fresh_candidate_published"]


@pytest.mark.parametrize(
    "kind",
    [
        "identity",
        "foreign",
        "clock",
        "schema",
        "empty",
        "wrong_coverage",
        "missing_expected",
        "class_alias",
        "future",
        "regressed",
        "naive",
        "mismatch",
        "malformed",
        "component_gap",
        "unchecked",
        "wrong_rank",
        "scope",
        "duplicate",
        "bad_class",
        "bad_cards",
        "bad_card_row",
        "bad_matchup_row",
        "missing_matchups",
        "truncated",
    ],
)
def test_malformed_snapshot_is_not_a_valid_cache_for_api_or_background_jobs(
    publication, monkeypatch, kind
):
    doc = publication
    q = doc["data"]["structured"]
    row = q["archetypes"][0]
    if kind == "identity":
        doc["source_id"] = "other"
    if kind == "foreign":
        doc["state"] = "error"
    if kind == "clock":
        doc["fetched_at"] = "not a time"
    if kind == "schema":
        q["schema_version"] = True
    if kind == "empty":
        q["archetypes"] = []
    if kind == "wrong_coverage":
        q["coverage"]["standard"]["archetypes"] = 0
    if kind == "missing_expected":
        q.pop("expected_targets")
        q.pop("expected_targets_total")
    if kind == "class_alias":
        q["criteria"]["formats"] = [{}, "wild"]
    if kind == "future":
        doc = make_document("2199-11-02T03:04:05Z")
    if kind == "regressed":
        row["matchups_checked_at"] = row["components"]["matchups"]["checked_at"] = row[
            "checked_at"
        ] = "2026-03-01T04:05:06Z"
    if kind == "naive":
        row["updated_at"] = "2026-12-01T12:15:56"
    if kind == "mismatch":
        row["updated_at"] = "2026-01-02T05:00:00Z"
    if kind == "malformed":
        row["updated_at"] = []
    if kind == "component_gap":
        row["card_stats_state"] = "sparse_valid"
    if kind == "unchecked":
        row.pop("components")
    if kind == "wrong_rank":
        row["rank"] = "diamond"
    if kind == "scope":
        row["period"] = "past_day"
    if kind == "duplicate":
        q["archetypes"].append(row)
    if kind == "bad_class":
        row["class_matchups"][0]["winrate"] = 100.05
    if kind == "bad_cards":
        row["card_stats"][0]["drawn_count"] = False
    if kind == "bad_card_row":
        row["card_stats"] = [1]
    if kind == "bad_matchup_row":
        row["class_matchups"] = [{}]
    if kind == "missing_matchups":
        row["class_matchups"] = []
    save(doc)
    if kind == "truncated":
        storage.dataset_path(a.SOURCE_ID).write_text("{")
    original = storage.dataset_path(a.SOURCE_ID).read_bytes()
    unavailable()
    fetch = AsyncMock(side_effect=phoenix.PhoenixError("access_denied", 403))
    monkeypatch.setattr(a, "scrape_source_with_options", fetch)
    monkeypatch.setattr(a, "save_dataset", Mock())
    monkeypatch.setattr(a, "save_status", Mock())
    result = asyncio.run(
        a.refresh_hsguru_archetype_analysis(
            archetypes=[{"archetype": "Tempo Mage", "format": "standard"}]
        )
    )
    fetch.assert_awaited_once()
    a.save_dataset.assert_not_called()
    for attempt in (result, a.save_status.call_args.args[1]):
        assert not attempt["published"] and not attempt["serving_cached_dataset"]
        assert (
            attempt["fetched_at"] is None
            and attempt["failure_reason_code"] == "access_blocked"
        )
    assert storage.dataset_path(a.SOURCE_ID).read_bytes() == original


@pytest.mark.parametrize(
    "group,change",
    [
        ("class_matchups", {"class_key": ""}),
        ("class_matchups", {"games": -5}),
        ("class_matchups", {"games": False}),
        ("class_matchups", {"winrate": -1}),
        ("class_matchups", {"winrate": "90"}),
        ("class_matchups", {"share_pct": 109}),
        ("class_matchups", {"winrate": float("inf")}),
        ("card_stats", {"drawn_count": 24}),
        ("card_stats", {"mulligan_count": 2**64}),
        ("card_stats", {"drawn_impact": True}),
        ("card_stats", {"kept_impact": -100.5}),
        ("card_stats", {"kept_count": -1}),
        ("card_stats", {"mulligan_count": 35.5}),
        ("card_stats", {"dbf_id": 0}),
        ("card_stats", {"card_id": None, "dbf_id": None}),
        ("card_stats", {"card_name": "  "}),
        ("card_stats", {"drawn_impact": float("nan")}),
    ],
)
def test_invalid_matchup_or_card_cannot_be_served(publication, group, change):
    publication["data"]["structured"]["archetypes"][0][group][0].update(change)
    storage.dataset_path(a.SOURCE_ID).write_text(json.dumps(publication))
    unavailable()


def test_preserve_sparse_cards_nullable_impacts_and_distinct_class_samples(publication):
    q = publication["data"]["structured"]
    standard, wild = q["archetypes"]
    standard["card_stats"][0].update(kept_count=0, kept_impact=None)
    standard["class_matchups"].append(
        {**standard["class_matchups"][0], "games": 1, "winrate": 0.0, "share_pct": 0.0}
    )
    wild["card_stats"] = []
    wild["card_stats_state"] = wild["components"]["card_stats"]["state"] = (
        "sparse_valid"
    )
    q["coverage"]["wild"]["with_card_stats"] = 0
    save(publication)
    assert lookup()["data"] == standard
    assert lookup("Even Shaman", "wild")["data"] == wild


def test_distinct_start_and_end_of_collection_are_valid(publication):
    start = datetime.now(UTC) - timedelta(days=1)
    doc = make_document((start + timedelta(minutes=3)).isoformat())
    doc["fetched_at"] = start.isoformat()
    save(doc)
    status(doc)
    assert lookup()["meta"]["fresh_candidate_published"]
    assert lookup()["meta"]["fetched_at"] != doc["fetched_at"]


@pytest.mark.parametrize(
    "kind", ["complete", "sparse", "no_data", "invalid_metric", "bad_payload"]
)
def test_refresh_validates_the_candidate_before_commit(publication, monkeypatch, kind):
    from app.hsguru_analysis_publication import valid_snapshot
    from tests.test_hsguru_archetype_analysis import (
        CARD_STATS_HTML,
        CARD_STATS_SPARSE_HTML,
        MATCHUPS_HTML,
    )

    initial = make_document()
    descriptors = initial["data"]["structured"]["expected_targets"]
    save(initial)
    writer = Mock()
    monkeypatch.setattr(a, "save_dataset", writer)
    monkeypatch.setattr(a, "save_status", Mock())
    monkeypatch.setattr(a, "_active_archetypes", lambda: descriptors)
    monkeypatch.setattr(a, "save_baseline", Mock())
    monkeypatch.setattr(a, "load_baseline", Mock(return_value=None))
    monkeypatch.setattr("app.cards_index.cards_by_dbfid", dict)
    pages = {
        "complete": CARD_STATS_HTML,
        "sparse": CARD_STATS_SPARSE_HTML,
        "no_data": "<div>Games: 0</div>",
        "invalid_metric": CARD_STATS_HTML.replace("+4.8%", "101.2%"),
        "bad_payload": CARD_STATS_HTML.replace("+4.8%", "invalid"),
    }

    async def offline(url):
        html = MATCHUPS_HTML if "/archetype/" in url else pages[kind]
        return html, {"backend": "phoenix", "request_credits": 0}

    result = asyncio.run(a.refresh_hsguru_archetype_analysis(fetch_html=offline))
    if kind in ("invalid_metric", "bad_payload"):
        writer.assert_not_called()
        assert result["failure_reason_code"] == "contract"
        assert not result["published"] and result["serving_cached_dataset"]
        assert result["fetched_at"] == CHECKED_AT
        assert storage.load_dataset(a.SOURCE_ID) == initial
    else:
        writer.assert_called_once()
        data = writer.call_args.args[1]
        assert valid_snapshot(data, now=datetime.now(UTC))
        assert result["published"]
        save(data)
        status(data, state=data["state"])
        check = lookup()
        assert check["data"] == data["data"]["structured"]["archetypes"][0]
        if kind == "no_data":
            assert (
                check["meta"]["stale"]
                and not check["meta"]["fresh_candidate_published"]
            )
        else:
            assert (
                check["meta"]["fresh_candidate_published"]
                and not check["meta"]["stale"]
            )


def test_repeated_numeric_identity_or_duplicate_card_cannot_publish(publication):
    rows = publication["data"]["structured"]["archetypes"][0]["card_stats"]
    rows.append(deepcopy(rows[0]))
    save(publication)
    unavailable()
    rows[0]["dbf_id"] = rows[1]["dbf_id"] = 15
    rows[1]["card_id"] = "OTHER_01"
    save(publication)
    unavailable()


def test_expired_rollup_is_never_advertised_as_fresh(publication):
    doc = make_document((datetime.now(UTC) - timedelta(days=2)).isoformat())
    save(doc)
    status(doc)
    data = lookup()
    assert data["meta"]["stale"] and not data["meta"]["fresh_candidate_published"]
    assert data["meta"]["fetched_at"] == doc["fetched_at"]


def test_raw_document_never_returns_a_conditional_hit_after_corruption(publication):
    from starlette.testclient import TestClient

    from app.main import _diagnostic_document, app

    client = TestClient(app, raise_server_exceptions=False)
    save(publication)
    status(publication)
    url = "/datasets/" + a.SOURCE_ID
    path = storage.dataset_path(a.SOURCE_ID)
    initial = client.get(url)
    assert initial.status_code == 200 and initial.headers["ETag"]
    assert _diagnostic_document(a.SOURCE_ID)["fetched_at"] == CHECKED_AT
    assert initial.json()["data"] == publication["data"]
    headers = {"If-None-Match": initial.headers["ETag"]}
    before = path.stat()
    for method in (client.get, client.head):
        hit = method(url, headers=headers)
        assert hit.status_code == 304 and not hit.content
    changed = deepcopy(publication)
    changed["data"]["structured"]["archetypes"][0]["class_matchups"][0]["games"] = 999
    save(changed)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    updated = client.get(url, headers=headers)
    assert updated.status_code == 200 and updated.json()["data"] == changed["data"]
    assert updated.headers["etag"] != initial.headers["etag"]
    assert updated.json()["fetched_at"] == initial.json()["fetched_at"]
    headers = {"If-None-Match": updated.headers["ETag"]}
    bad = deepcopy(changed)
    bad["data"]["structured"]["archetypes"][0]["card_stats"][0]["mulligan_count"] = -7
    for invalid in [json.dumps(bad), "{", "[]", json.dumps({"source_id": a.SOURCE_ID})]:
        path.write_text(invalid)
        with pytest.raises(ValueError):
            _diagnostic_document(a.SOURCE_ID)
        for method in (client.get, client.head):
            response = method(url, headers=headers)
            assert response.status_code == 503
            assert "no-store" in response.headers["cache-control"]
            assert "etag" not in response.headers
    save(publication)
    assert client.get(url, headers=headers).status_code == 200


def test_provisional_document_is_not_a_stable_copy(publication):
    publication["data"]["structured"]["provisional"] = True
    save(publication)
    unavailable()
    assert a._previous_analysis() == {}


def test_missing_published_document_remains_distinct_from_an_unknown_pair(publication):
    from starlette.testclient import TestClient

    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    url = "/v1/hsguru/archetypes/analysis"
    args = {"archetype": "Tempo Mage", "format": "standard"}
    assert client.get(url, params=args).status_code == 503
    save(publication)
    status(publication)
    for name, expected in [
        ("Tempo Mage", 200),
        (" TEmpo mAge ", 200),
        (" ", 422),
        ("Another", 404),
    ]:
        res = client.get(
            url, params={**args, "archetype": name}, headers={"If-None-Match": "*"}
        )
        assert res.status_code == expected and "etag" not in res.headers
        if expected == 200:
            assert "no-store" in res.headers["cache-control"]
