"""The hero detail batch must stop on a refusal, even during optional lookups."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_bg_hero_details as details
from app import phoenix_transport as phoenix
from app.storage import load_status


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    index = AsyncMock(return_value={"heroes": [{"dbfId": n + 1} for n in range(35)]})
    labels = AsyncMock(return_value={})
    fetch = AsyncMock(return_value=None)
    save = Mock()
    monkeypatch.setattr(details, "fetch_hero_index", index)
    monkeypatch.setattr(details, "_composition_names", labels)
    monkeypatch.setattr(details, "fetch_hero_detail", fetch)
    monkeypatch.setattr(details, "save_dataset", save)
    return index, labels, fetch, save


@pytest.mark.parametrize("reason,code", [
    ("challenge_confirmed", 403), ("access_denied", 403), ("rate_limited", 429),
    ("browser_access_pause", None),
])
def test_stop_during_composition_names(local, reason, code):
    index, labels, fetch, save = local
    labels.side_effect = (
        phoenix.PhoenixError(reason, code) if code is not None
        else phoenix.PhoenixError("paused", pause_reason="phoenix_" + reason)
    )
    result = asyncio.run(details.refresh_bg_hero_details())
    assert index.await_count == 2
    labels.assert_awaited_once()
    fetch.assert_not_awaited()
    save.assert_not_called()
    for entry in result, load_status(details.SOURCE_ID):
        assert entry["fetched_at"] is None
        assert entry["last_refresh_http_status"] == code
        assert entry["stop_reason"] == "phoenix_" + reason


def test_optional_label_parsing_failure_does_not_stop_required_details(local):
    _, labels, fetch, save = local
    labels.side_effect = ValueError("fixture")
    asyncio.run(details.refresh_bg_hero_details())
    assert fetch.await_count == 35
    save.assert_not_called()


@pytest.mark.parametrize("limit", [0, -3, False, 0.1, 501])
def test_invalid_limit_never_fans_out_to_a_full_refresh(local, limit):
    with pytest.raises(ValueError):
        asyncio.run(details.refresh_bg_hero_details(limit=limit))
    for client in local[:3]:
        client.assert_not_awaited()
    local[3].assert_not_called()
    assert not load_status(details.SOURCE_ID)


@pytest.mark.parametrize("value", ["-1", "0", "501"])
def test_cli_rejects_bad_diagnostic_limits(value):
    from app.cli import parse_args

    with pytest.raises(SystemExit) as exc:
        parse_args(["refresh-bg-hero-details", "--limit", value])
    assert exc.value.code == 2


@pytest.mark.parametrize("value", [1, 500])
def test_cli_keeps_in_range_limits(value):
    from app.cli import parse_args

    args = parse_args(["refresh-bg-hero-details", "--limit", str(value)])
    assert args.limit == value


def index_fixture(duos=False, count=35):
    places = 4 if duos else 8
    return details.hero_index_rows(
        [
            {
                "hero_dbf_id": n + 101, "pick_rate": 3.5, "tier_v2": "A",
                "avg_final_placement": 2.4, "final_placement_distribution": [100 / places] * places,
            }
            for n in range(count)
        ],
        duos=duos, mmr=details.BG_MMR, time_range=details.BG_TIME_RANGE, cards={},
    )


def detail_fixture(hero):
    return {
        "mode": "solo",
        "filters": {"mmr_percentile": details.BG_MMR, "time_range": details.BG_TIME_RANGE},
        "hero": {**hero},
        **{section: [{"num_games": 300}] for section in details.CORE_DETAIL_SECTIONS},
    }


def snapshot():
    index = index_fixture()
    rows = [{**hero, "detail_available": True} for hero in index["heroes"]]
    timestamp = "2026-09-11T01:02:03+00:00"
    data = {
        "type": "bg_hero_details", "mode": "solo", "fetched_at": timestamp,
        "filters": index["filters"], "heroes": rows, "duos": index_fixture(True),
        "source": {"backend": "hsreplay_json_api", "hero_count": 35, "detail_count": 35, "duos_hero_count": 35},
        "details": {str(row["dbfId"]): detail_fixture(row) for row in rows},
    }
    return {
        "state": "ok", "fetched_at": timestamp, "backend": "hsreplay_json_api",
        "data": {"structured": data},
    }


def daily_fixture():
    stamp = "2026-09-13T04:05:06+00:00"
    rows = index_fixture()["heroes"]
    return {
        "source_id": details.HEROES_SOURCE_ID, "state": "ok", "fetched_at": stamp,
        "data": {"structured": {
            "type": "bg_heroes", "heroes": rows, "blocked": False,
            "filters": {"mmr_percentile": details.BG_MMR, "time_range": details.BG_TIME_RANGE},
        }},
    }


def store(source, data):
    from app.storage import dataset_path, write_json

    write_json(dataset_path(source), data)


@pytest.mark.parametrize("damage", [
    "none", "wrong_id", "orphan", "wrong_key", "duplicate", "count", "duos_id", "duos_mode",
    "future", "clock", "filter", "flag", "nested_filter", "mode", "source", "core", "bool", "name",
])
def test_failure_serves_only_an_intact_bundle(local, damage):
    index, _, fetch, save = local
    published = snapshot()
    data = published["data"]["structured"]
    hero = data["heroes"][0]
    child = data["details"][str(hero["dbfId"])]
    if damage == "wrong_id":
        child["hero"]["dbfId"] = 99999
    elif damage == "orphan":
        child["hero"]["dbfId"] = 99999
        data["details"]["99999"] = data["details"].pop(str(hero["dbfId"]))
    elif damage == "wrong_key":
        data["details"]["0" + str(hero["dbfId"])] = data["details"].pop(str(hero["dbfId"]))
    elif damage == "duplicate":
        data["heroes"][1] = hero
    elif damage == "count":
        data["source"]["hero_count"] -= 1
    elif damage == "duos_id":
        data["duos"]["heroes"][0]["dbfId"] = 0
    elif damage == "duos_mode":
        data["duos"]["mode"] = "solo"
    elif damage == "future":
        published["fetched_at"] = data["fetched_at"] = "2999-01-01T10:00:00Z"
    elif damage == "clock":
        data["fetched_at"] = "2026-09-11T02:03:04+00:00"
    elif damage == "filter":
        data["filters"]["mmr_percentile"] = "TOP_1_PERCENT"
    elif damage == "flag":
        hero["detail_available"] = False
    elif damage == "nested_filter":
        child["filters"]["time_range"] = "LAST_7_DAYS"
    elif damage == "mode":
        child["mode"] = "duos"
    elif damage == "source":
        published["source_id"] = "not_the_detail_bundle"
    elif damage == "core":
        child["compositions"] = ["bad"]
    elif damage == "bool":
        hero["dbfId"] = True
    elif damage == "name":
        hero["hero"] = []
    store(details.SOURCE_ID, published)
    index.side_effect = phoenix.PhoenixError("challenge_confirmed", 403)
    result = asyncio.run(details.refresh_bg_hero_details())
    valid = damage == "none"
    for record in result, load_status(details.SOURCE_ID):
        assert record["serving_cached_dataset"] is valid
        assert record["fetched_at"] == (published["fetched_at"] if valid else None)
        assert record["last_refresh_http_status"] == 403
    entry = details.get_bg_hero(101)
    assert (entry is not None) is valid
    if entry:
        assert entry["hero"]["dbfId"] == 101
    save.assert_not_called()
    fetch.assert_not_awaited()


@pytest.mark.parametrize("damage", ["none", "wrong_id", "wrong_key", "wrong_scope", "small", "repeat"])
def test_quality_checks_precede_both_publications(local, damage):
    index, _, fetch, save = local
    solo = index_fixture()
    if damage == "repeat":
        solo["heroes"][0] = solo["heroes"][1]
    elif damage == "small":
        solo["heroes"] = solo["heroes"][:2]
    index.side_effect = [solo, index_fixture(True)]
    lookup = {row["dbfId"]: row for row in solo["heroes"]}
    def child(key, **kwargs):
        item = detail_fixture(lookup[key])
        if damage == "wrong_id" and key == 101:
            item["hero"]["dbfId"] = 102
        if damage == "wrong_key":
            item["hero"]["dbfId"] = 101 + (key - 100) % 35
        return item

    fetch.side_effect = child
    args = {"mmr": "TOP_5_PERCENT"} if damage == "wrong_scope" else {}
    result = asyncio.run(details.refresh_bg_hero_details(**args))
    assert result["published"] is (damage == "none")
    if result["published"]:
        assert [c.args[0] for c in save.call_args_list] == [details.SOURCE_ID, details.HEROES_SOURCE_ID]
    else:
        save.assert_not_called()
        assert result["fetched_at"] is None
        assert result["last_refresh_at"]
        if damage == "wrong_scope":
            fetch.assert_not_awaited()
            index.assert_not_awaited()


@pytest.mark.parametrize("damage", [
    "none", "wrong_source", "wrong_mmr", "future", "nested_time", "blocked", "state",
    "null", "corrupt", "duplicate", "boolean", "negative", "placement", "empty", "share",
    "nan", "bad_total", "name", "tombstone", "unparseable", "wrong_type", "wrong_mode",
])
def test_daily_numbers_must_belong_to_valid_solo_copy(local, damage):
    data = daily_fixture()
    listing = data["data"]["structured"]
    row = listing["heroes"][0]
    if damage == "wrong_source":
        data["source_id"] = "unrelated_source"
    elif damage == "wrong_mmr":
        listing["filters"]["mmr_percentile"] = "TOP_20_PERCENT"
    elif damage == "future":
        data["fetched_at"] = "2999-12-27T18:17:26+00:00"
    elif damage == "nested_time":
        listing["fetched_at"] = "2021-08-03T11:04:10+00:00"
    elif damage == "blocked":
        listing["blocked"] = True
    elif damage == "state":
        data["state"] = "fetch_error"
    elif damage == "null":
        data["data"] = None
    elif damage == "corrupt":
        data["data"] = ["invalid"]
    elif damage == "duplicate":
        listing["heroes"][2] = row
    elif damage == "boolean":
        row["dbfId"] = True
    elif damage == "negative":
        row["dbfId"] = -2
    elif damage == "placement":
        row["avg_placement"] = "10.5"
    elif damage == "empty":
        listing["heroes"] = []
    elif damage == "share":
        row["pick_rate"] = "101.2%"
    elif damage == "nan":
        row["pick_rate"] = "NaN%"
    elif damage == "bad_total":
        row["placement_distribution"][0] = "99.2%"
    elif damage == "name":
        row["hero"] = []
    elif damage == "tombstone":
        data["fetched_at"] = None
    elif damage == "unparseable":
        data["fetched_at"] = "tomorrow"
    elif damage == "wrong_type":
        listing["type"] = "other"
    elif damage == "wrong_mode":
        listing["mode"] = "duos"
    store(details.HEROES_SOURCE_ID, data)
    daily_ok = damage == "none"
    without_bundle = details.list_bg_heroes()
    assert without_bundle["count"] == (35 if daily_ok else 0)
    assert without_bundle["details_fetched_at"] is None
    assert without_bundle["fetched_at"] == (data["fetched_at"] if daily_ok else None)
    if daily_ok:
        assert without_bundle["list_source_id"] == details.HEROES_SOURCE_ID
    assert not details.list_bg_heroes(mode="duos")["heroes"]
    published = snapshot()
    store(details.SOURCE_ID, published)
    expected = data if daily_ok else published
    source = details.HEROES_SOURCE_ID if daily_ok else details.SOURCE_ID
    result = details.list_bg_heroes()
    assert result["count"] == 35 and result["list_source_id"] == source
    assert result["fetched_at"] == result["list_fetched_at"] == expected["fetched_at"]
    assert result["details_fetched_at"] == published["fetched_at"]


def test_newer_daily_rows_do_not_need_a_card_lookup(local, monkeypatch):
    labels = Mock(side_effect=AssertionError("network lookup in read-only list API"))
    monkeypatch.setattr(details, "cards_by_dbfid", labels)
    store(details.SOURCE_ID, snapshot())
    daily = daily_fixture()
    heroes = daily["data"]["structured"]["heroes"]
    heroes[0].update(dbfId=333, hero="Daily Hero", id=None)
    store(details.HEROES_SOURCE_ID, daily)
    result = details.list_bg_heroes(q="daily hero")
    assert result["count"] == 1
    assert result["heroes"][0]["hero"] == "Daily Hero"
    labels.assert_not_called()


def test_projection_reads_once_and_drops_changed_or_broken_revisions(local, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from os import utime
    from app.storage import dataset_path

    store(details.SOURCE_ID, snapshot())
    daily = daily_fixture()
    store(details.HEROES_SOURCE_ID, daily)
    reads = Mock(wraps=details.load_dataset)
    monkeypatch.setattr(details, "load_dataset", reads)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda i: details.list_bg_heroes(mode="duos" if i % 2 else "solo"), range(12)))
    assert all(r["count"] == 35 for r in results)
    assert sum(c.args[0] == details.SOURCE_ID for c in reads.call_args_list) == 1
    results[0]["heroes"][0]["hero"] = "bad mutation"
    results[1]["heroes"][0]["placement_distribution"].clear()
    assert details.list_bg_heroes(q="bad mutation")["count"] == 0
    assert details.list_bg_heroes(mode="duos")["heroes"][0]["placement_distribution"]
    path = dataset_path(details.HEROES_SOURCE_ID)
    old = path.stat()
    daily["data"]["structured"]["heroes"][0]["tier"] = "S"
    store(details.HEROES_SOURCE_ID, daily)
    utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert path.stat().st_size == old.st_size
    assert details.list_bg_heroes()["heroes"][0]["tier"] == "S"
    dataset_path(details.SOURCE_ID).write_text("{")
    assert details.list_bg_heroes()["details_fetched_at"] is None
    assert not details.list_bg_heroes(mode="duos")["heroes"]
    path.write_text("{")
    assert details.list_bg_heroes()["count"] == 0


def test_public_list_age_and_fallback_cannot_be_pinned_by_a_date_etag(local):
    from fastapi.testclient import TestClient
    from app.main import app

    store(details.SOURCE_ID, snapshot())
    store(details.HEROES_SOURCE_ID, daily_fixture())
    with TestClient(app) as client:
        for route in ("/v1/bg/heroes", "/v1/battlegrounds/heroes", "/api/bg/heroes", "/api/bg/heroes/duos"):
            result = client.get(route, headers={"If-None-Match": "*"})
            assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
            assert "etag" not in result.headers and "x-hs-degraded-response" not in result.headers


@pytest.mark.parametrize("layout", ["daily", "mirror", "both_missing", "error", "bad_status"])
def test_accept_the_distinct_fetcher_and_mirror_envelopes(local, layout):
    data = daily_fixture()
    if layout in {"daily", "both_missing", "error", "bad_status"}:
        data.pop("state")
        data["data"]["structured"]["source"] = {
            "backend": "hsreplay_json_api", "status": 200, "api_rows": 35,
        }
    if layout in {"mirror", "both_missing"}:
        data.pop("source_id")
    if layout == "error":
        data["state"] = "fetch_error"
    if layout == "bad_status":
        data["data"]["structured"]["source"]["status"] = 403
    store(details.HEROES_SOURCE_ID, data)
    assert details.list_bg_heroes()["count"] == (35 if layout in {"daily", "mirror"} else 0)


@pytest.mark.parametrize("sid", [details.SOURCE_ID, details.HEROES_SOURCE_ID])
def test_raw_documents_and_conditional_responses_respect_the_same_contract(local, sid):
    from app.main import app
    from app.storage import dataset_path
    from starlette.testclient import TestClient

    bundle = sid == details.SOURCE_ID
    doc = snapshot() if bundle else daily_fixture()
    store(sid, doc)
    url = "/datasets/" + sid
    client = TestClient(app, raise_server_exceptions=False)
    first = client.get(url)
    assert first.status_code == 200 and first.headers.get("etag")
    old = {"If-None-Match": first.headers["etag"]}
    for method in (client.get, client.head):
        assert method(url, headers=old).status_code == 304
    data = doc["data"]["structured"]
    data["heroes"][0]["hero"] = "Valid correction"
    store(sid, doc)
    changed = client.get(url, headers=old)
    assert changed.status_code == 200 and changed.headers["etag"] != old["If-None-Match"]
    assert changed.json()["fetched_at"] == doc["fetched_at"]
    if bundle:
        data["details"]["101"]["hero"]["dbfId"] = 102
    else:
        data["heroes"][0]["dbfId"] = -1
    store(sid, doc)
    for broken in (False, True):
        if broken:
            dataset_path(sid).write_text("{")
        for method in (client.get, client.head):
            response = method(url, headers={"If-None-Match": "*"})
            assert response.status_code == 503
            assert "no-store" in response.headers["cache-control"]
            assert "etag" not in response.headers


def test_composition_projection_is_immutable_to_callers_and_refuses_a_bad_replacement(local, monkeypatch):
    from app.storage import dataset_path

    monkeypatch.setattr(details, "_card", lambda dbf: {"id": f"HERO_{dbf}"})
    data = snapshot()
    store(details.SOURCE_ID, data)
    first = details.list_bg_hero_compositions()
    assert first["count"] == 35
    first["heroes"].clear()
    assert len(details.list_bg_hero_compositions()["heroes"]) == 35
    dataset_path(details.SOURCE_ID).write_text("{")
    assert details.list_bg_hero_compositions()["count"] == 0
    store(details.SOURCE_ID, data)
    assert details.list_bg_hero_compositions()["count"] == 35
