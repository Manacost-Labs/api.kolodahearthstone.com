"""Exercise the distinct public Arena win-rate representation without external I/O."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from app import fetcher, provider_usage, storage
from app import hsreplay_legendaries_api as legend
from app import hsreplay_package_access as access
from app import phoenix_transport as phoenix
from app.sources import SOURCE_BY_ID
from tests.test_phoenix_package_access import _event

URL = "/v1/arena/legendary-winrates"
SOURCE = access.SOURCE
NOW = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=6)
MODE = "ArenaGameTypeFilter.BGT_UNDERGROUND_ARENA"


def report():
    rows = [
        {
            "package_key_card_id": f"CARD_{i}",
            "package_card_ids": [f"UNIT_{i}", f"UNIT_{i}", "UNIT_2"],
            "win_rate": 0 if i == 0 else 31.7 + i,
        }
        for i in range(12)
    ]
    buckets = {k: deepcopy(rows) for k in legend.HS_BUCKET_TO_CLASS_KEY}
    buckets["MAGE"][0]["win_rate"] = None
    return {
        "data": buckets,
        "metadata": {"meta_period_id": 19},
        "selected_params": [MODE, "ArenaTimestampRangeFilter.LAST_4_DAYS"],
    }


def timing(when):
    return {"last-modified": format_datetime(when - timedelta(minutes=2), usegmt=True)}


@pytest.fixture
def env(tmp_path, monkeypatch):
    from app.main import app

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "unavailable"))
    monkeypatch.delenv(access.CONFIRMATION, raising=False)
    path = tmp_path / "usage.db"
    monkeypatch.setattr(provider_usage, "db_path", lambda: path)
    with sqlite3.connect(path) as con:
        con.executescript(provider_usage._SCHEMA)
    forbidden = AsyncMock(side_effect=AssertionError("unexpected network call"))
    monkeypatch.setattr(legend, "fetch_legendary_groups_via_firecrawl", forbidden)
    monkeypatch.setattr(legend, "_load_arena_card_stats_index", forbidden)
    monkeypatch.setattr(
        phoenix, "_exchange", Mock(side_effect=AssertionError("unexpected transport"))
    )
    monkeypatch.setattr(legend, "card_from_id", lambda *_a, **_k: {})
    monkeypatch.setattr(legend, "_class_name_from_card", lambda *_: None)
    monkeypatch.setattr(legend, "resolve_card_name", lambda *_a, **_k: "test")
    client = TestClient(app, raise_server_exceptions=False)
    yield client, path
    forbidden.assert_not_awaited()


def record(env, packet=None, when=NOW, headers=None):
    from app import hsreplay_package_winrates as wr

    return wr.publish(
        report() if packet is None else packet,
        headers=timing(when) if headers is None else headers,
        started=when - timedelta(seconds=2),
        observed=when,
    )


def test_one_confirmed_public_response_saves_win_rates_only(env, monkeypatch):
    client, path = env
    started = datetime.now(UTC) - timedelta(seconds=2)

    async def read(url, *, source_id):
        _event(
            path, url=url, source=source_id, profile="json", moment=datetime.now(UTC)
        )
        access.observe_public(source_id, url, 200, 1)
        return report()

    api = AsyncMock(side_effect=read)
    monkeypatch.setattr(
        legend, "get_hsreplay_json_target_headers", lambda url: timing(started)
    )
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    with pytest.raises(legend.ArenaPackageRejected) as rejected:
        asyncio.run(legend.fetch_legendary_groups())
    api.assert_awaited_once_with(access.PUBLIC_URL, source_id=SOURCE)
    response = client.get(URL)
    assert response.status_code == 200
    assert rejected.value.reason == "arena_public_winrates"
    assert not storage.dataset_path(SOURCE).exists()
    status = fetcher._record_phoenix_failure(
        SOURCE_BY_ID[SOURCE], started.isoformat(), rejected.value
    )
    assert (
        status["http_status"] == 200
        and status["stop_reason"] == "phoenix_arena_public_winrates"
    )
    assert not access._needs_classes(datetime.now(UTC))
    assert status["state"] != "ok"


@pytest.mark.parametrize(
    "bad",
    [
        "no_receipt",
        "different",
        "expired",
        "account",
        "wrong_url",
        "status",
        "denied",
        "stale",
        "wrong_source",
    ],
)
def test_failed_proof_never_publishes_or_changes_scope(env, monkeypatch, bad):
    client, path = env

    async def read(url, *, source_id):
        _event(
            path,
            url=access.FULL_URL if bad == "wrong_url" else url,
            source="other" if bad == "different" else source_id,
            moment=NOW if bad == "expired" else datetime.now(UTC),
            profile="account" if bad == "account" else "json",
            http=403 if bad == "status" else 200,
            outcome="failed" if bad == "denied" else "success",
        )
        if bad != "no_receipt":
            access.observe_public(source_id, url, 200, 1)
        return report()

    api = AsyncMock(side_effect=read)
    monkeypatch.setattr(
        legend,
        "get_hsreplay_json_target_headers",
        lambda url: timing(NOW - timedelta(days=1) if bad == "stale" else NOW),
    )
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    with pytest.raises(legend.ArenaPackageRejected) as rejected:
        asyncio.run(
            legend.fetch_legendary_groups(
                source_id="other" if bad == "wrong_source" else SOURCE
            )
        )
    assert rejected.value.reason == "content_validation"
    assert client.get(URL).status_code == 503
    api.assert_awaited_once()


def test_no_account_or_dashboard_enrichment_for_win_rates(env, monkeypatch):
    client, _ = env
    monkeypatch.setattr(access, "confirmed", lambda *_: True)
    api = AsyncMock(return_value=report())
    monkeypatch.setattr(
        legend, "get_hsreplay_json_target_headers", lambda url: timing(NOW)
    )
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    with pytest.raises(legend.ArenaPackageRejected) as rejected:
        asyncio.run(legend.fetch_legendary_groups())
    assert rejected.value.reason == "content_validation"
    assert client.get(URL).status_code == 503
    api.assert_awaited_once_with(access.FULL_URL, source_id=SOURCE)


def test_paginated_body_keeps_zero_null_duplicates_and_no_rich_metrics(env):
    client, _ = env
    assert record(env)
    first = client.get(URL)
    assert first.status_code == 200 and first.headers["cache-control"] == "no-cache"
    full = first.json()
    meta = full["meta"]
    assert (
        meta["count"] == 144
        and meta["available_win_rates"] == 143
        and not meta["stale"]
    )
    assert (
        meta["class_buckets"] == 12
        and meta["groups"] == 12
        and meta["scope"] == "public_winrates"
    )
    assert (
        meta["game_type"] == "underground"
        and meta["time_range"] == "LAST_4_DAYS"
        and meta["meta_period_id"] == 19
    )
    assert (
        meta["fetched_at"] == (NOW - timedelta(seconds=2)).isoformat()
        and meta["observed_at"] == NOW.isoformat()
    )
    assert len(full["data"]) == 144
    assert all(
        set(r) == {"bucket", "package_key_card_id", "package_card_ids", "win_rate"}
        for r in full["data"]
    )
    g = client.get(URL + "?bucket=ALL&limit=2").json()
    assert (
        g["meta"]["count"] == 12
        and len(g["data"]) == 2
        and g["data"][0]["win_rate"] == 0
    )
    assert g["data"][0]["package_card_ids"] == ["UNIT_0", "UNIT_0", "UNIT_2"]
    mage = client.get(URL + "?bucket=MAGE&limit=1").json()
    assert (
        mage["meta"]["available_win_rates"] == 11
        and mage["data"][0]["win_rate"] is None
    )
    assert (
        client.get(URL + "?bucket=MAGE&limit=1&offset=1").json()["data"][0]["win_rate"]
        == 32.7
    )
    assert client.get(URL + "?bucket=MAGE&offset=20").json()["data"] == []
    assert client.get(URL + "?bucket=NOT_REAL").status_code == 422
    assert client.get(URL + "?limit=0").status_code == 422
    assert client.get(URL + "?offset=-1").status_code == 422
    tag = first.headers["etag"]
    assert client.head(URL).headers["etag"] == tag
    for method in (client.get, client.head):
        assert method(URL, headers={"If-None-Match": "W/" + tag}).status_code == 304
        assert (
            method(URL + "?bucket=ALL", headers={"If-None-Match": tag}).status_code
            == 200
        )


@pytest.mark.parametrize(
    "issue",
    [
        "absent",
        "bad_json",
        "changed_row",
        "removed",
        "added",
        "duplicated",
        "clock",
        "age",
        "late",
        "unknown",
        "swapped",
        "extra_key",
        "empty",
        "wrong_origin",
    ],
)
def test_a_corrupt_public_copy_is_never_passed_to_the_cache(env, issue):
    from app import hsreplay_package_winrates as wr

    client, _ = env
    tag = "*"
    target = wr.path()
    if issue != "absent":
        assert record(env)
        tag = client.get(URL).headers["etag"]
        doc = json.loads(target.read_text())
        if issue == "bad_json":
            target.write_bytes(b"\xff")
        else:
            body = doc["report"]
            if issue == "changed_row":
                body["data"]["ALL"][0]["win_rate"] = 88
            if issue == "removed":
                body["data"]["MAGE"].pop()
            if issue == "added":
                body["data"]["ALL"][0]["token"] = "private"
            if issue == "duplicated":
                body["data"]["HUNTER"].append(body["data"]["HUNTER"][0])
            if issue == "clock":
                body["observed_at"] = "broken"
            if issue == "age":
                body["headers"]["age"] = "1000"
            if issue == "late":
                body["observed_at"] = (NOW + timedelta(days=1)).isoformat()
            if issue == "unknown":
                body["data"]["UNKNOWN"] = []
            if issue == "swapped":
                body["data"]["ALL"][0]["package_card_ids"] = ["OTHER"]
            if issue == "extra_key":
                body["extra"] = "private"
            if issue == "empty":
                body["data"]["PRIEST"] = []
            if issue == "wrong_origin":
                body["origin"] = "account"
            if issue != "changed_row":
                doc["sha256"] = wr.digest(body)
            target.write_text(json.dumps(doc))
    response = client.get(URL, headers={"If-None-Match": tag})
    assert (
        response.status_code == 503 and response.headers["cache-control"] == "no-store"
    )
    assert "etag" not in response.headers and "private" not in response.text


@pytest.mark.parametrize(
    "issue",
    [
        "empty",
        "few",
        "missing_all",
        "missing_class",
        "bad_type",
        "case_collision",
        "missing_rate",
        "rating_str",
        "bool",
        "nan",
        "negative",
        "high",
        "null_all",
        "null_class",
        "mismatch",
        "unknown_group",
        "lost_group",
        "bad_card",
        "extra",
        "key",
        "without_cards",
        "unknown_bucket",
        "duplicate",
        "no_filters",
        "stale",
        "no_clock",
        "bad_period",
        "other_metric",
    ],
)
def test_invalid_public_response_cannot_replace_the_real_snapshot(env, issue):
    from app import hsreplay_package_winrates as wr

    assert record(env)
    before = wr.path().read_bytes()
    packet = report()
    d = packet["data"]
    r = d["MAGE"][0]
    h = timing(NOW + timedelta(seconds=1))
    if issue == "empty":
        d["MAGE"] = []
    if issue == "few":
        packet["data"] = {k: v[:6] for k, v in d.items()}
    if issue == "missing_all":
        del d["ALL"]
    if issue == "missing_class":
        del d["HUNTER"]
    if issue == "bad_type":
        d["SHAMAN"] = "private"
    if issue == "case_collision":
        d["mage"] = deepcopy(d["MAGE"])
    if issue == "missing_rate":
        del r["win_rate"]
    if issue == "rating_str":
        r["win_rate"] = "22.0"
    if issue == "bool":
        r["win_rate"] = False
    if issue == "nan":
        r["win_rate"] = float("nan")
    if issue == "negative":
        r["win_rate"] = -0.5
    if issue == "high":
        r["win_rate"] = 100.01
    if issue == "null_all":
        d["ALL"][2]["win_rate"] = None
    if issue == "null_class":
        for q in d["MAGE"]:
            q["win_rate"] = None
    if issue == "mismatch":
        r["package_card_ids"].pop()
    if issue == "unknown_group":
        r["package_key_card_id"] = "MISSING"
    if issue == "lost_group":
        for k in d:
            if k != "ALL":
                d[k].pop()
    if issue == "bad_card":
        r["package_card_ids"] = [" "]
    if issue == "extra":
        r["session"] = "private"
    if issue == "key":
        r["package_key_card_id"] = False
    if issue == "without_cards":
        r["package_card_ids"] = []
    if issue == "unknown_bucket":
        d["UNKNOWN"] = d["HUNTER"]
    if issue == "duplicate":
        d["WARRIOR"].append(d["WARRIOR"][0])
    if issue == "no_filters":
        packet["selected_params"] = []
    if issue == "stale":
        h = timing(NOW - timedelta(days=2))
    if issue == "no_clock":
        h = {}
    if issue == "bad_period":
        packet["metadata"]["meta_period_id"] = True
    if issue == "other_metric":
        r["score"] = 3
    assert not record(env, packet, when=NOW + timedelta(seconds=1), headers=h)
    assert wr.path().read_bytes() == before


@pytest.mark.parametrize(
    "regression",
    [
        "older",
        "older_modified",
        "period",
        "group_removed",
        "class_shorter",
        "changed_ids",
        "same_clock_new_values",
    ],
)
def test_older_or_shrunk_public_observation_stays_unpublished(env, regression):
    from app import hsreplay_package_winrates as wr

    assert record(env)
    prior = wr.path().read_bytes()
    when = NOW + timedelta(seconds=2)
    packet = report()
    headers = None
    if regression == "older":
        when = NOW - timedelta(seconds=1)
    if regression == "older_modified":
        headers = timing(NOW - timedelta(seconds=3))
    if regression == "period":
        packet["metadata"]["meta_period_id"] = 18
    if regression == "group_removed":
        for b in packet["data"].values():
            b.pop()
    if regression == "class_shorter":
        packet["data"]["WARRIOR"].pop()
    if regression == "changed_ids":
        for b in packet["data"].values():
            b[1]["package_card_ids"] = ["CHANGED"]
    if regression == "same_clock_new_values":
        headers = timing(NOW)
        packet["data"]["ALL"][0]["win_rate"] = 99
    assert not record(env, packet, when=when, headers=headers)
    assert wr.path().read_bytes() == prior


def test_new_report_is_visible_and_concurrency_cannot_roll_it_back(env):
    from app import hsreplay_package_winrates as wr

    client, _ = env
    assert record(env)
    inode = wr.path().stat().st_ino
    assert record(env) and wr.path().stat().st_ino == inode
    before = client.get(URL)

    def write(n):
        packet = report()
        packet["data"]["ALL"][0]["win_rate"] = n
        return record(env, packet, when=NOW + timedelta(seconds=n))

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(write, [1, 5, 4, 3, 2]))
    updated = client.get(URL, headers={"If-None-Match": before.headers["etag"]})
    assert (
        updated.status_code == 200 and updated.headers["etag"] != before.headers["etag"]
    )
    assert updated.json()["data"][0]["win_rate"] == 5
    assert wr.path().with_name("previous.json").is_file()
    assert not list(wr.path().parent.glob("*.tmp"))
    assert not storage.dataset_path(SOURCE).exists()


def test_source_age_makes_conditional_request_expire_without_file_changes(
    env, monkeypatch
):
    from app import hsreplay_package_winrates as wr

    client, _ = env
    assert record(env)
    before = client.get(URL)
    monkeypatch.setattr(wr, "utcnow", lambda: NOW + timedelta(hours=7))
    response = client.get(URL, headers={"If-None-Match": before.headers["etag"]})
    assert response.status_code == 200 and response.json()["meta"]["stale"]
    assert response.headers["etag"] != before.headers["etag"]
    assert response.json()["data"] == before.json()["data"]


@pytest.mark.parametrize(
    "change",
    ["same", "short", "old", "new", "different_mode", "older_source", "bad_reference"],
)
def test_full_reference_only_contributes_identity_and_age_guards(
    env, monkeypatch, change
):
    from app import hsreplay_package_publication as full
    from app import hsreplay_package_winrates as wr

    packet = report()
    ref = {
        "data": {
            "structured": {
                "groups": [
                    {
                        "key_card": {"card_id": "CARD_11"},
                        "by_class": {"all": {}, "warrior": {}},
                        "cards": [
                            {"card_id": "UNIT_11", "count": 2},
                            {"card_id": "UNIT_2", "count": 1},
                        ],
                    }
                ],
                "upstream_freshness": {
                    "meta_period_id": 19,
                    "response_headers": timing(NOW),
                    "selected_params": list(packet["selected_params"]),
                },
            }
        }
    }
    src = ref["data"]["structured"]["upstream_freshness"]
    if change in {"short", "new", "different_mode"}:
        packet["data"]["WARRIOR"].pop()
    if change == "different_mode":
        src["selected_params"] = [
            "ArenaGameTypeFilter.BGT_NORMAL_ARENA",
            "ArenaTimestampRangeFilter.CURRENT_META_PERIOD",
        ]
    if change == "old":
        src["meta_period_id"] = 20
    if change == "new":
        src["meta_period_id"] = 18
    if change == "older_source":
        src["response_headers"] = timing(NOW + timedelta(seconds=30))
    monkeypatch.setattr(
        full,
        "valid_snapshot",
        lambda doc, now: doc is ref and change != "bad_reference",
    )
    monkeypatch.setattr(
        storage, "load_dataset", lambda key: ref if key == SOURCE else None
    )
    assert record(env, packet) == (change in {"same", "new", "different_mode"})
    if wr.path().exists():
        assert json.loads(wr.path().read_bytes())["report"]["data"] == packet["data"]


def test_recover_corrupt_current_only_with_a_new_verified_report(env):
    from app import hsreplay_package_winrates as wr

    client, _ = env
    assert record(env)
    assert record(env, when=NOW + timedelta(seconds=1))
    archive = wr.path().with_name("previous.json")
    prior = archive.read_bytes()
    wr.path().write_bytes(b"{")
    assert client.get(URL).status_code == 503
    assert not record(env, when=NOW - timedelta(seconds=10))
    assert not record(env, headers={})
    assert wr.path().read_bytes() == b"{" and archive.read_bytes() == prior
    assert record(env, when=NOW + timedelta(seconds=5))
    assert client.get(URL).status_code == 200 and archive.read_bytes() == prior


def test_cannot_restore_an_unknown_body_without_any_membership_reference(env):
    from app import hsreplay_package_winrates as wr

    assert record(env)
    wr.path().write_bytes(b"{")
    assert not record(env, when=NOW + timedelta(seconds=5))
    assert wr.path().read_bytes() == b"{"


def test_storage_failure_leaves_previous_copy_and_cleans_up(env, monkeypatch):
    from app import hsreplay_package_winrates as wr

    assert record(env)
    old = wr.path().read_bytes()
    monkeypatch.setattr(wr.os, "fsync", Mock(side_effect=OSError("test")))
    assert not record(env, when=NOW + timedelta(seconds=2))
    assert not list(wr.path().parent.glob("*.tmp"))
    assert wr.path().read_bytes() == old
