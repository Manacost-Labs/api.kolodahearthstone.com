"""A denied refresh may only advertise complete, independently checked BG slices."""

import asyncio
import gzip
import json
import socket
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_bg_hero_stats as heroes
from app import hsreplay_bg_timewarped as warp
from app import phoenix_transport as phoenix
from app.storage import dataset_path, load_dataset, load_status

OBSERVED = datetime(2026, 5, 28, 12, 45, tzinfo=UTC)
LATER = OBSERVED + timedelta(hours=25)
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(params=[heroes, warp], ids=["hero", "timewarped"])
def stored(request, tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("unexpected network activity")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/fixture")
    mod = request.param
    if mod == heroes:
        refresh = heroes.refresh_bg_hero_stats
        file = "hsreplay_bg_hero_stats/top50_last7.json.gz"
    else:
        refresh = warp.refresh_bg_timewarped
        file = "hsreplay_bg_timewarped/premium_top50_last7.json.gz"
    with gzip.open(FIXTURES / file, "rt") as fp:
        payload = json.load(fp)
    specs = mod.DEFAULT_SLICES[:2]

    def start(fetch, selected=specs, at=OBSERVED):
        return asyncio.run(refresh(slices=selected, fetch=fetch, now=at))

    read = AsyncMock(return_value=payload)
    assert start(read)["ok"]
    assert read.await_count == 2
    path = dataset_path(mod.SOURCE_ID)
    return mod, start, specs, path, payload


@pytest.mark.parametrize(
    "damage",
    [
        "digest",
        "count",
        "rows",
        "row",
        "level",
        "period",
        "mmr",
        "stamp",
        "future",
        "naive",
        "tiny",
        "duplicate",
        "bad_number",
        "bad_boolean",
    ],
)
def test_partial_corruption_does_not_count_as_a_full_fallback(stored, damage):
    mod, start, (one, two), path, _ = stored
    dataset = load_dataset(mod.SOURCE_ID)
    s = dataset["data"]["structured"]["slices"][one.key]
    rows = s["rows"]
    if damage == "digest":
        s["content_hash"] = "0" * 16
    elif damage == "count":
        s["count"] = "999"
    elif damage == "rows":
        s["rows"] = None
    elif damage == "row":
        rows[0] = None
    elif damage == "level":
        s["stats_level"] = "invalid"
    elif damage == "period":
        s["period"] = two.period
    elif damage == "mmr":
        s["mmr"] = "TOP_50_PERCENT"
    elif damage == "stamp":
        s["checked_at"] = "unknown"
    elif damage == "future":
        s["checked_at"] = "2099-12-27T00:00:00Z"
    elif damage == "naive":
        s["checked_at"] = "2026-01-03T00:00:00"
    else:
        if damage == "tiny":
            del rows[1:]
        elif damage == "duplicate":
            rows[1] = rows[0]
        elif damage == "bad_number":
            rows[0]["pick_rate"] = 101.0
        else:
            rows[0]["dbf_id"] = True
        s["count"] = len(rows)
        s["content_hash"] = mod.content_hash(rows)
    path.write_text(json.dumps(dataset))
    before = path.read_bytes()
    refused = AsyncMock(side_effect=phoenix.PhoenixError("challenge_confirmed", 403))
    result = start(refused, at=LATER)
    refused.assert_awaited_once()
    assert not result["serving_cached_dataset"] and not result["published"]
    assert not result["ok"] and result["fetched_at"] == OBSERVED.isoformat()
    assert not load_status(mod.SOURCE_ID)["serving_cached_dataset"]
    assert path.read_bytes() == before
    assert list(mod._published_slices()) == [two.key]
    assert len(mod.available_slices(now=LATER)) == 1
    assert mod.available_slices(now=LATER)[0]["stale"] is True
    assert start(refused, (two,), LATER)["serving_cached_dataset"]
    assert not start(refused, (one,), LATER)["serving_cached_dataset"]


@pytest.mark.parametrize(
    "damage",
    [
        "json",
        "payload",
        "wrong_type",
        "wrong_clock",
        "wrong_state",
        "wrong_source",
        "empty",
        "wrong_shape",
    ],
)
def test_broken_publication_is_unavailable_after_local_hold(stored, damage):
    mod, start, _, path, _ = stored
    source = mod.SOURCE_ID
    dataset = load_dataset(source)
    envelope = dataset["data"]["structured"]
    if damage == "json":
        path.write_text("{")
    else:
        if damage == "payload":
            dataset = ["bad"]
        elif damage == "wrong_type":
            envelope["type"] = "wrong"
        elif damage == "wrong_clock":
            dataset["fetched_at"] = "2099-01-01T00:00:00Z"
        elif damage == "wrong_state":
            dataset["state"] = "fetch_error"
        elif damage == "wrong_source":
            dataset["source_id"] = "other"
        elif damage == "empty":
            envelope["slices"] = {}
        else:
            dataset["data"] = ["bad"]
        path.write_text(json.dumps(dataset))
    before = path.read_bytes()
    paused = AsyncMock(side_effect=phoenix.PhoenixError("account_challenge_pause"))
    result = start(paused, at=LATER)
    paused.assert_awaited_once()
    assert result["fetched_at"] is None
    assert not result["serving_cached_dataset"] and not result["published"]
    assert result["state"] == "fetch_error"
    assert mod.available_slices() == []
    assert mod.cache_revision() == "not-cached"
    assert path.read_bytes() == before
    assert load_status(source)["rows_total"] == 0


def test_replacement_same_date_changes_etag_and_preserves_checked_at(stored):
    mod, _, specs, path, _ = stored
    rev = mod.cache_revision()
    dataset = load_dataset(mod.SOURCE_ID)
    s = dataset["data"]["structured"]["slices"][specs[0].key]
    s["rows"][0]["pick_rate"] = 5.67891
    s["content_hash"] = mod.content_hash(s["rows"])
    path.write_text(json.dumps(dataset))
    assert mod.cache_revision() not in ("not-cached", rev)
    assert len(mod.available_slices()) == 2
    assert mod.slice_is_stale(s, OBSERVED - timedelta(seconds=3))
    assert not mod.slice_is_stale(s, OBSERVED)


def test_several_readers_share_the_same_validated_version(stored, monkeypatch):
    mod, _, _, path, _ = stored
    load = Mock(wraps=mod.load_dataset)
    monkeypatch.setattr(mod, "load_dataset", load)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: mod.cache_revision(), range(16)))
    assert len(set(results)) == 1 and results[0] != "not-cached"
    assert load.call_count == 1
    path.write_text("null")
    assert mod.available_slices() == []


def test_refresh_discards_only_invalid_entries_on_next_publication(stored):
    mod, start, specs, path, payload = stored
    doc = load_dataset(mod.SOURCE_ID)
    doc["data"]["structured"]["slices"][specs[0].key]["count"] = 9999
    path.write_text(json.dumps(doc))
    result = start(AsyncMock(return_value=deepcopy(payload)), (specs[1],), LATER)
    assert result["published"] and result["ok"]
    saved = load_dataset(mod.SOURCE_ID)
    assert list(saved["data"]["structured"]["slices"]) == [specs[1].key]
    assert saved["fetched_at"] == LATER.isoformat()


def test_reader_does_not_mutate_a_stored_distribution(stored, monkeypatch):
    mod, _, specs, _, _ = stored
    if mod == heroes:
        monkeypatch.setattr(heroes, "_composition_catalog", lambda: ({}, False))
        monkeypatch.setattr(heroes, "cards_by_dbfid", dict)
        monkeypatch.setattr(heroes, "cards_by_id", lambda *a, **k: {})
        read = mod.list_hero_stats
    else:
        monkeypatch.setattr(warp, "_card_lookup", lambda: (lambda _: {}, False))
        read = mod.list_timewarped
    spec = specs[0]
    rows = read(mmr=spec.mmr, period=spec.period)["rows"]
    row = next(item for item in rows if item["placement_distribution"])
    original = row["placement_distribution"][0]
    row["placement_distribution"][0] = -1
    rows = read(mmr=spec.mmr, period=spec.period)["rows"]
    assert (
        next(item for item in rows if item["placement_distribution"])[
            "placement_distribution"
        ][0]
        == original
    )


def test_raw_dataset_must_not_serve_corrupt_slices_or_old_tag(stored):
    from starlette.testclient import TestClient

    from app.main import app

    mod, _, specs, path, _ = stored
    client = TestClient(app, raise_server_exceptions=False)
    endpoint = "/datasets/" + mod.SOURCE_ID
    saved = client.get(endpoint)
    assert saved.status_code == 200 and saved.headers.get("etag")
    old = {"If-None-Match": saved.headers["etag"]}
    for method in (client.get, client.head):
        hit = method(endpoint, headers=old)
        assert hit.status_code == 304 and hit.content == b""
    doc = load_dataset(mod.SOURCE_ID)
    first = doc["data"]["structured"]["slices"][specs[0].key]
    first["rows"][0]["pick_rate"] = 5.67891
    first["content_hash"] = mod.content_hash(first["rows"])
    path.write_text(json.dumps(doc))
    updated = client.get(endpoint, headers=old)
    assert updated.status_code == 200
    assert updated.headers["etag"] != saved.headers["etag"]
    assert updated.json()["fetched_at"] == saved.json()["fetched_at"]
    first["count"] += 1
    for damaged in (json.dumps(doc), "{", "[]", "false"):
        path.write_text(damaged)
        for method in (client.get, client.head):
            response = method(endpoint, headers={"If-None-Match": "*"})
            assert response.status_code == 503
            assert "no-store" in response.headers["cache-control"]
            assert "etag" not in response.headers


def test_raw_rejects_an_invalid_clock_but_individual_valid_slices_stay_available(
    stored,
):
    from starlette.testclient import TestClient

    from app.main import app

    mod, _, _, path, _ = stored
    client = TestClient(app, raise_server_exceptions=False)
    dataset = load_dataset(mod.SOURCE_ID)
    dataset["fetched_at"] = dataset["data"]["structured"]["fetched_at"] = (
        LATER.isoformat()
    )
    path.write_text(json.dumps(dataset))
    response = client.get("/datasets/" + mod.SOURCE_ID)
    assert (
        response.status_code == 503 and "no-store" in response.headers["cache-control"]
    )
    assert len(mod.available_slices()) == 2


def test_raw_respects_policy_and_does_not_replace_earlier_publication(
    stored, monkeypatch
):
    from starlette.testclient import TestClient

    from app import parser_control
    from app.main import app

    mod, _, _, path, _ = stored
    client = TestClient(app, raise_server_exceptions=False)
    url = "/datasets/" + mod.SOURCE_ID
    previous = load_dataset(mod.SOURCE_ID)
    old = client.get(url)
    assert old.status_code == 200
    dataset = deepcopy(previous)
    dataset["data"]["structured"]["slices"] = {}
    path.write_text(json.dumps(dataset))
    monkeypatch.setattr(parser_control, "resolve_public_dataset", lambda *_: previous)
    assert client.get(url).json() == old.json()
    monkeypatch.setattr(parser_control, "resolve_public_dataset", lambda *_: None)
    response = client.get(url, headers={"If-None-Match": "*"})
    assert response.status_code == 404 and "etag" not in response.headers


def test_selected_slice_rejects_invalid_data_and_keeps_healthy_sibling(stored):
    from starlette.testclient import TestClient

    from app.main import app

    mod, _, (first, second), path, _ = stored
    client = TestClient(app, raise_server_exceptions=False)
    endpoint = "/v1/battlegrounds/" + (
        "heroes/stats" if mod == heroes else "timewarped"
    )
    dataset = load_dataset(mod.SOURCE_ID)
    dataset["data"]["structured"]["slices"][first.key]["content_hash"] = "0" * 16
    path.write_text(json.dumps(dataset))
    response = client.get(endpoint, params={"mmr": first.mmr, "period": first.period})
    assert response.status_code == 503 and "etag" not in response.headers
    remaining = client.get(endpoint + "/slices")
    assert remaining.status_code == 200
    assert [(s["mmr"], s["period"]) for s in remaining.json()["data"]] == [
        (second.mmr, second.period)
    ]


@pytest.mark.parametrize(
    ("cause", "code", "reason"),
    [
        ("challenge_confirmed", 403, "phoenix_challenge_confirmed"),
        ("account_http", 401, "phoenix_access_denied"),
        ("account_challenge_pause", None, "phoenix_account_challenge_pause"),
        ("account_http", 429, "phoenix_rate_limited"),
        ("account_service_pause", None, "phoenix_account_service_pause"),
    ],
)
def test_one_stop_keeps_publication_and_attempt_status_separate(
    stored, cause, code, reason
):
    mod, start, _, path, _ = stored
    original = path.read_bytes()
    fetch = AsyncMock(side_effect=phoenix.PhoenixError(cause, code or 0))
    result = start(fetch, at=LATER)
    fetch.assert_awaited_once()
    stored_status = load_status(mod.SOURCE_ID)
    assert stored_status["http_status"] == 200
    assert path.read_bytes() == original
    for report in (result, stored_status):
        assert report["serving_cached_dataset"]
        assert report["fetched_at"] == OBSERVED.isoformat()
        assert report["last_refresh_at"] == LATER.isoformat()
        assert report["last_refresh_stop_reason"] == reason
        assert report["last_refresh_http_status"] == code
        assert report["slices"][0].get("http_status") == code
        assert report["slices"][1].get("http_status") is None


def test_single_denial_after_first_good_slice_is_attributed_to_the_right_read(stored):
    mod, start, _, _, payload = stored
    fetch = AsyncMock(side_effect=[payload, phoenix.PhoenixError("account_http", 403)])
    result = start(fetch, at=LATER)
    assert fetch.await_count == 2 and result["state"] == "partial"
    for report in (result, load_status(mod.SOURCE_ID)):
        assert report["last_refresh_http_status"] == 403
        assert report["slices"][0].get("http_status") is None
        assert report["slices"][1].get("http_status") == 403
