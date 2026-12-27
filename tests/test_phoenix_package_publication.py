"""Incomplete or conflicting Arena copies cannot be served or trusted on a 403."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app import fetcher, main, storage
from app.hsreplay_package_access import SOURCE
from app.sources import SOURCE_BY_ID
from tests.phoenix_arena_fixture import publication

WHEN = "2026-04-04T10:00:00+00:00"
ROUTE = "/datasets/" + SOURCE


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    monkeypatch.setattr(fetcher, "save_status", Mock())
    monkeypatch.setattr(fetcher, "log_action", Mock())
    return TestClient(main.app, raise_server_exceptions=False)


def store(data):
    storage.write_json(storage.dataset_path(SOURCE), data)


def after_denial():
    return fetcher._preserve_cached_ok_status(SOURCE_BY_ID[SOURCE], {
        "state": "fetch_error", "backend": "phoenix",
        "http_status": 403, "fetched_at": "2026-04-05T05:30:22+00:00",
        "stop_reason": "phoenix_access_denied",
    })


@pytest.mark.parametrize("kind", ["previous", "confirmed", "public", "undated_upstream"])
def test_full_packages_survive_a_refusal_with_original_time(local, kind):
    report = publication(WHEN, selected=kind == "confirmed", public=kind == "public",
                         dated=kind != "undated_upstream")
    store(report)
    response = local.get(ROUTE)
    assert response.status_code == 200
    assert response.json()["data"] == report["data"]
    assert response.json()["publication"]["published_at"] == WHEN
    status = after_denial()
    assert status["fetched_at"] == WHEN
    assert status["serving_cached_dataset"] is True
    assert status["last_refresh_http_status"] == 403
    assert storage.load_dataset(SOURCE) == report
    for method in ("GET", "HEAD"):
        conditional = local.request(method, ROUTE, headers={"If-None-Match": response.headers["etag"]})
        assert conditional.status_code == 304 and not conditional.content


def _damage(d, problem):
    data = d["data"]
    block = data["structured"]
    top = block["groups"][0]
    if problem == "missing_class":
        for g in block["groups"]:
            g["by_class"].pop("mage", None)
    if problem == "extra_class":
        top["by_class"]["extra"] = top["by_class"]["mage"]
    if problem == "alias":
        data["hsreplay_extracted"] = deepcopy(block)
        data["hsreplay_extracted"]["groups"].pop()
    if problem == "wrong_origin":
        block["source"]["api_url"] = "https://example.test/"
    if problem == "key_card":
        top["legendary_card"] = {"card_id": "different"}
    if problem == "missing_total":
        top["by_class"].pop("all")
    if problem == "different_total":
        top["score"] = 20.0
    if problem == "invalid_metric":
        top["by_class"]["mage"]["pick_rate"] = "103.0%"
    if problem == "wrong_count":
        block["source"]["class_buckets"] = 7
    if problem == "duplicate":
        block["groups"][1] = deepcopy(top)
    if problem == "missing_counts":
        block["row_retrieval"].pop("bucket_coverage")
    if problem == "unknown_date":
        d["fetched_at"] = "2026-04-04T10:00:00"
    if problem == "future":
        d["fetched_at"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    if problem == "partial":
        d["state"] = "partial"
    if problem == "source":
        d["source_id"] = "other"
    if problem == "nested_source":
        data["source_id"] = "other"
    if problem == "raw_corrupt":
        d["data"] = ["broken"]
    if problem == "boolean":
        top["by_class"]["mage"]["score"] = True


@pytest.mark.parametrize("problem", [
    "missing_class", "extra_class", "alias", "wrong_origin", "key_card", "missing_total",
    "different_total", "invalid_metric", "wrong_count", "duplicate", "missing_counts",
    "unknown_date", "future", "partial", "source", "nested_source", "raw_corrupt",
    "truncated", "boolean",
])
def test_bad_publication_cannot_hide_behind_metadata_or_a_previous_etag(local, problem):
    d = publication(WHEN)
    store(d)
    prior = local.get(ROUTE)
    assert prior.status_code == 200
    header = {"If-None-Match": prior.headers["ETag"]}
    if problem == "truncated":
        storage.dataset_path(SOURCE).write_text("{")
    else:
        _damage(d, problem)
        store(d)
    for method in ("GET", "HEAD"):
        response = local.request(method, ROUTE, headers=header)
        assert response.status_code == 503
        assert "no-store" in response.headers["cache-control"]
        assert "etag" not in response.headers
    assert after_denial() is None
    fetcher.save_status.assert_not_called()
    with pytest.raises((ValueError, KeyError)):
        main._diagnostic_document(SOURCE)
    store(publication(WHEN))
    assert local.get(ROUTE).status_code == 200


def test_replacement_at_the_same_fetch_time_must_not_return_304(local):
    d = publication(WHEN)
    store(d)
    old = local.get(ROUTE)
    g = d["data"]["structured"]["groups"][1]
    g["by_class"]["all"]["score"] = g["score"] = 3.75
    store(d)
    r = local.get(ROUTE, headers={"If-None-Match": old.headers["etag"]})
    assert r.status_code == 200 and r.headers["etag"] != old.headers["etag"]
    assert r.json()["data"] == d["data"]


def test_absent_report_has_no_publication(local):
    assert local.get(ROUTE).status_code == 404
    assert after_denial() is None


def test_sparse_class_coverage_is_complete_even_without_one_universal_package(local):
    doc = publication(WHEN)
    g = doc["data"]["structured"]["groups"][0]
    g["by_class"] = {"all": g["by_class"]["all"]}
    store(doc)
    assert local.get(ROUTE).status_code == 200
    assert after_denial()["serving_cached_dataset"]


def test_a_truncated_file_cannot_prevent_the_next_valid_publication(local):
    storage.dataset_path(SOURCE).write_text("{")
    fixed = publication(WHEN, public=True)
    regression, _, _ = fetcher._save_dataset_with_checks(
        SOURCE_BY_ID[SOURCE], fixed, fetched_at=WHEN
    )
    assert not regression
    assert local.get(ROUTE).json()["data"] == fixed["data"]


@pytest.mark.parametrize("damage", ["missing_class", "different_total", "alias", "future"])
def test_a_bad_candidate_does_not_replace_the_saved_copy(local, damage):
    previous = publication(WHEN)
    store(previous)
    path = storage.dataset_path(SOURCE)
    original = path.read_bytes()
    newer = publication("2026-04-04T22:00:00+00:00", public=True)
    _damage(newer, damage)
    rejected, _, _ = fetcher._save_dataset_with_checks(
        SOURCE_BY_ID[SOURCE], newer, fetched_at=newer["fetched_at"]
    )
    assert rejected and path.read_bytes() == original
    assert after_denial()["fetched_at"] == WHEN


def _snapshot_at(start, actual, *, offset=0, period=87, selected=False, params=None):
    """The last change can predate our request and its server timestamp."""
    from email.utils import format_datetime

    from app.completeness import (
        HSREPLAY_ARENA_EXPECTED_PARAMS,
        build_hsreplay_arena_upstream_freshness,
    )

    report = publication(start.isoformat(), public=not selected, selected=selected)
    doc = report["data"]["structured"]
    doc["upstream_freshness"] = build_hsreplay_arena_upstream_freshness(
        {
            "metadata": {"meta_period_id": period},
            "selected_params": list(params or HSREPLAY_ARENA_EXPECTED_PARAMS),
        },
        response_headers={"last-modified": format_datetime(actual, usegmt=True)}
        if actual else {},
        now=start + timedelta(seconds=offset),
    )
    return report


@pytest.mark.parametrize("account", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        "started_earlier", "observed_earlier", "older_modified", "older_after_filter",
        "earlier_period", "replayed_header", "prior_period_without_date",
    ],
)
def test_a_late_result_cannot_roll_back_a_newer_publication(local, change, account):
    at = datetime.fromisoformat(WHEN)
    modified = at - timedelta(minutes=10)
    stored = _snapshot_at(
        at, modified if change != "prior_period_without_date" else None,
        offset=35, selected=not account and change != "prior_period_without_date",
    )
    store(stored)
    assert local.get(ROUTE).status_code == 200
    path = storage.dataset_path(SOURCE)
    original = path.read_bytes()
    start = at + timedelta(minutes=1)
    latest = modified + timedelta(seconds=1)
    params = None
    period = 87
    if change == "started_earlier":
        start = at - timedelta(seconds=1)
    elif change == "observed_earlier":
        start = at + timedelta(seconds=25)
    elif change in ("older_modified", "older_after_filter"):
        latest = modified - timedelta(seconds=1)
        if change == "older_after_filter":
            params = ("ArenaGameTypeFilter.BGT_UNDERGROUND_ARENA", "ArenaTimestampRangeFilter.LAST_4_DAYS")
    elif change in ("earlier_period", "prior_period_without_date"):
        period -= 1
    candidate = _snapshot_at(
        start, latest, period=period, selected=account, params=params,
        offset=39 if change == "started_earlier" else 1,
    )
    if change == "replayed_header":
        candidate["data"]["structured"]["upstream_freshness"]["response_headers"][
            "last-modified"
        ] = "Sat, 04 Apr 2026 10:00:00 GMT"
    rejected, _, _ = fetcher._save_dataset_with_checks(
        SOURCE_BY_ID[SOURCE], candidate, fetched_at=candidate["fetched_at"]
    )
    assert rejected and path.read_bytes() == original
    assert after_denial()["fetched_at"] == WHEN


@pytest.mark.parametrize("change", [
    "evidence", "missing_header", "age_header", "tampered_age", "wrong_type", "future",
    "early_observation", "wrong_filters", "missing_metadata", "unknown_with_header",
])
def test_saved_freshness_requires_the_actual_capture(local, change):
    at = datetime.fromisoformat(WHEN)
    doc = _snapshot_at(at, at - timedelta(seconds=30), offset=1, selected=True)
    evidence = doc["data"]["structured"]["upstream_freshness"]
    if change == "evidence":
        evidence["evidence"] = []
    elif change == "missing_header":
        evidence["response_headers"] = {}
    elif change == "age_header":
        evidence["response_headers"]["age"] = "90000"
    elif change == "tampered_age":
        evidence["age_seconds"] = 0
    elif change == "wrong_type":
        evidence["age_seconds"] = 31.0
    elif change == "early_observation":
        evidence["observed_at"] = (at - timedelta(seconds=60)).isoformat()
    elif change == "future":
        future = datetime.now(UTC) + timedelta(days=1)
        doc["data"]["structured"]["upstream_freshness"] = _snapshot_at(
            future, future, selected=True
        )["data"]["structured"]["upstream_freshness"]
    else:
        doc = _snapshot_at(at, None)
        evidence = doc["data"]["structured"]["upstream_freshness"]
        if change == "wrong_filters":
            evidence["selected_params"] = ["fake", "filters"]
        elif change == "unknown_with_header":
            evidence["response_headers"]["last-modified"] = "Sat, 04 Apr 2026 10:00:00 GMT"
        else:
            evidence.pop("meta_period_id")
    store(doc)
    for method in ("GET", "HEAD"):
        response = local.request(method, ROUTE)
        assert response.status_code == 503
        assert "no-store" in response.headers["cache-control"]
    assert after_denial() is None


@pytest.mark.parametrize("kind", [
    "original", "newer", "same_modified", "next_period", "valid_unknown", "missing_dates",
    "different_mode", "offset", "prior_damage",
])
def test_compatible_revalidation_and_period_changes_remain_publishable(local, kind):
    at = datetime.fromisoformat(WHEN)
    earlier = at - timedelta(minutes=1)
    prior = _snapshot_at(at, None if kind == "missing_dates" else earlier, offset=1)
    if kind == "prior_damage":
        prior["data"]["structured"]["upstream_freshness"]["response_headers"] = {}
    if kind != "original":
        store(prior)
    start = at + timedelta(minutes=5)
    stamp = earlier if kind == "same_modified" else start - timedelta(minutes=2)
    if kind in ("missing_dates", "valid_unknown"):
        stamp = None
    params = None
    period = 88 if kind == "next_period" else 87
    if kind == "different_mode":
        params = ("ArenaGameTypeFilter.BGT_NORMAL_ARENA", "ArenaTimestampRangeFilter.CURRENT_META_PERIOD")
        period = 11
    next_doc = _snapshot_at(start, stamp, offset=4, params=params, period=period)
    if kind == "offset":
        next_doc["fetched_at"] = "2026-04-04T12:05:00+02:00"
    rejected, _, _ = fetcher._save_dataset_with_checks(
        SOURCE_BY_ID[SOURCE], next_doc, fetched_at=next_doc["fetched_at"]
    )
    assert not rejected
    assert local.get(ROUTE).status_code == 200
    assert storage.load_dataset(SOURCE)["fetched_at"] == next_doc["fetched_at"]
