"""Only the actual, structurally valid streamer publication can produce 200 or 304."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import hsreplay_streamer_decks as d
from app import main, storage
from tests.test_hsreplay_streamer_decks import NOW
from tests.test_phoenix_streamer_decks import local, pages, run  # noqa: F401

PATH = "/datasets/" + d.SOURCE_ID


class Clock(datetime):
    instant = NOW

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz)


@pytest.fixture()
def shot(local, monkeypatch):  # noqa: F811
    monkeypatch.setattr(Clock, "instant", NOW)
    monkeypatch.setattr(main, "datetime", Clock)
    monkeypatch.setattr(d, "datetime", Clock)
    result, count = run(local, pages())
    assert result["ok"] and count == 3
    return TestClient(main.app, raise_server_exceptions=False)


def test_current_and_cached_generations_are_distinct_even_with_equal_data(shot, local):  # noqa: F811
    request = shot.get(PATH)
    assert request.status_code == 200
    assert request.headers["cache-control"] == "no-cache"
    info = request.json()["publication"]
    assert info["stale"] is False
    assert info["serving_cached_dataset"] is False
    tag = request.headers["etag"]
    for method in ("GET", "HEAD"):
        response = shot.request(method, PATH, headers={"If-None-Match": tag})
        assert response.status_code == 304 and not response.content
    Clock.instant = NOW + timedelta(minutes=15)
    result, calls = run(local, [{"status": 403, "error": "upstream"}], Clock.instant)
    assert not result["published"] and result["serving_cached_dataset"]
    assert calls == 1
    cached = shot.get(PATH, headers={"If-None-Match": tag})
    assert cached.status_code == 200 and cached.headers["etag"] != tag
    assert cached.json()["data"] == request.json()["data"]
    assert cached.json()["publication"]["published_at"] == info["published_at"]
    assert cached.json()["publication"]["serving_cached_dataset"] is True
    assert cached.json()["publication"]["stale"] is False
    Clock.instant = NOW + timedelta(hours=4)
    changed = shot.get(PATH, headers={"If-None-Match": cached.headers["etag"]})
    assert changed.status_code == 200
    assert changed.json()["publication"]["stale"] is True
    assert changed.json()["data"] == cached.json()["data"]
    Clock.instant += timedelta(days=4)
    assert shot.get(PATH).json()["publication"]["stale"] is True
    assert d._read_previous(Clock.instant) is None


@pytest.mark.parametrize("damage", [
    "count", "prefix", "clock", "negative", "missing", "decks", "reversed",
    "bad_label", "future", "no_time", "scope", "truncated", "contents",
])
def test_bad_streamer_files_never_produce_a_conditional_hit(shot, damage):
    old = shot.get(PATH)
    assert old.status_code == 200
    raw = storage.dataset_path(d.SOURCE_ID)
    original = raw.read_bytes()
    doc = storage.load_dataset(d.SOURCE_ID)
    section = doc["data"]["structured"]
    row = section["rows"][0]
    if damage == "count":
        section["formats"]["standard"]["rows"] += 1
    if damage == "prefix":
        doc["source_id"] = "elsewhere"
    if damage == "clock":
        section["formats"]["wild"]["fetched_at"] = NOW.date().isoformat()
    if damage == "negative":
        row["games"] = -1
    if damage == "missing":
        row.pop("wins")
    if damage == "decks":
        row["deck_code"] = "incomplete"
    if damage == "reversed":
        row["first_played_at"] = NOW.isoformat()
    if damage == "bad_label":
        row["deck_format"] = "FT_WILD"
    if damage == "future":
        Clock.instant = NOW - timedelta(hours=1)
    if damage == "no_time":
        doc["fetched_at"] = "bad"
    if damage == "scope":
        section["filters"]["ranked_max_legend_rank"] = 2
    if damage == "contents":
        doc["data"] = False
    storage.write_json(raw, doc)
    if damage == "truncated":
        raw.write_text("{")
    for method in ("GET", "HEAD"):
        r = shot.request(method, PATH, headers={"If-None-Match": old.headers["etag"]})
        assert r.status_code == 503
        assert r.headers.get("cache-control") == "no-store" and not r.headers.get("etag")
    with pytest.raises(ValueError):
        main._diagnostic_document(d.SOURCE_ID)
    raw.write_bytes(original)
    Clock.instant = NOW
    assert shot.get(PATH).json()["data"] == old.json()["data"]


@pytest.mark.parametrize("damage", ["future", "foreign", "recent_other", "truncated", "missing"])
def test_unrelated_or_unreadable_status_has_no_power_to_mark_a_file_current(shot, damage):
    path = storage.status_path(d.SOURCE_ID)
    note = storage.load_status(d.SOURCE_ID)
    if damage == "foreign":
        note["source_id"] = "elsewhere"
    if damage == "recent_other":
        note["fetched_at"] = (NOW - timedelta(hours=2)).isoformat()
    if damage == "future":
        note["last_refresh_at"] = (NOW + timedelta(hours=2)).isoformat()
    storage.write_json(path, note)
    if damage == "truncated":
        path.write_text("{")
    if damage == "missing":
        path.unlink()
    r = shot.get(PATH)
    assert r.status_code == 200
    assert r.json()["publication"]["serving_cached_dataset"] is None
    assert r.json()["publication"]["published_at"] == NOW.isoformat()


def test_old_optional_format_keeps_its_clock_and_age(shot, local):  # noqa: F811
    prior = shot.get(PATH)
    Clock.instant = NOW + timedelta(hours=4)
    current = pages()
    current[1] = "not json"
    result, _ = run(local, current, now=Clock.instant)
    assert result["published"] and result["state"] == "partial"
    r = shot.get(PATH, headers={"If-None-Match": prior.headers["ETag"]})
    assert r.status_code == 200
    assert r.json()["publication"]["stale"] is True
    assert r.json()["publication"]["serving_cached_dataset"] is False
    data = r.json()["data"]["structured"]
    assert data["formats"]["wild"]["fetched_at"] == NOW.isoformat()
    assert data["formats"]["standard"]["fetched_at"] == Clock.instant.isoformat()


def test_an_absent_streamer_document_has_no_etag(shot):
    storage.dataset_path(d.SOURCE_ID).unlink()
    r = shot.get(PATH)
    assert r.status_code == 404 and not r.headers.get("etag")


@pytest.mark.parametrize("damage", [
    "zero_rate", "tampered_url", "wrong_source", "legacy_mix",
    "excess_invalid", "bad_capture", "inconsistent_flag", "suspended_format",
])
def test_preservation_requires_the_same_proof_as_the_original_refresh(shot, damage):
    raw = storage.dataset_path(d.SOURCE_ID)
    doc = storage.load_dataset(d.SOURCE_ID)
    info = doc["data"]["structured"]["formats"]["standard"]
    row = doc["data"]["structured"]["rows"][0]
    if damage == "zero_rate":
        row.update(wins=0, losses=row["games"], winrate=False)
    if damage == "wrong_source":
        doc["data"]["source_id"] = "elsewhere"
    if damage == "tampered_url":
        doc["final_url"] = "https://hsreplay.net/"
    if damage == "legacy_mix":
        doc["backend"] = "other"
    if damage == "excess_invalid":
        info.update(raw_rows=3, skipped={"invalid_time": 2})
    if damage == "bad_capture":
        part = doc["data"]["structured"]["formats"]["wild"]
        part.update(state="fetch_error", kept_previous=True)
    if damage == "inconsistent_flag":
        info.update(kept_previous=0)
    if damage == "suspended_format":
        info["stop_reason"] = "access_denied"
    storage.write_json(raw, doc)
    assert not d._usable_snapshot(doc, now=NOW)
    assert shot.get(PATH).status_code == 503


def test_pre_migration_and_exact_filter_boundary_keep_real_zero_percent(shot):
    raw = storage.dataset_path(d.SOURCE_ID)
    doc = storage.load_dataset(d.SOURCE_ID)
    doc["backend"] = "hsreplay_json"
    info = doc["data"]["structured"]["formats"]["standard"]
    info.update(raw_rows=2, skipped={"invalid_time": 1})
    row = doc["data"]["structured"]["rows"][0]
    row.update(wins=0, losses=row["games"], winrate=0)
    storage.write_json(raw, doc)
    assert d._usable_snapshot(doc, now=NOW)
    assert shot.get(PATH).json()["data"] == doc["data"]
