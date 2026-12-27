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
