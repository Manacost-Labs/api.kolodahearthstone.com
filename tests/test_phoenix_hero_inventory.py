"""On-demand lists may reuse a known exact observation, never a different MMR."""

import asyncio
import copy
import json
import socket
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.testclient import TestClient

from app import bg_hero_slices as demand
from app import cards_index
from app import hsreplay_bg_hero_details as details
from app import hsreplay_bg_hero_stats as stats
from app import phoenix_account_pause as pause
from app import phoenix_transport as phoenix
from app.storage import dataset_path, load_status

TOP5 = "TOP_5_PERCENT"
TOP20 = "TOP_20_PERCENT"
TOP1 = "TOP_1_PERCENT"
PERIOD = details.BG_TIME_RANGE


def at(hours=0):
    return datetime.now(UTC) - timedelta(hours=hours)


def example(mmr=TOP5, mode="solo", clock=None):
    rows = []
    for hero in range(1000, 1063):
        places = [12.5] * 8 if mode == "solo" else [25.0] * 4
        rows.append(
            {
                "hero_dbf_id": hero,
                "pick_rate": 18.5,
                "armor": 11,
                "avg_final_placement": 3.78 if mode == "solo" else 2.24,
                "adjusted_avg_final_placement": None,
                "final_placement_distribution": places,
                "tier_v2": "A",
                "anomaly_adjusted": False,
                "best_composition": 11,
                "key_minions_top3": [139, 140, 141],
            }
        )
    # Low-sample heroes are still included with null averages.
    rows[0].update(
        tier_v2=None, avg_final_placement=None, final_placement_distribution=None
    )
    return {"data": rows}


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    from app.main import app

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/no/fixture")

    def no_network(*args, **kwargs):
        pytest.fail("No network from public snapshot readers")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(cards_index.httpx, "get", no_network)
    cards = {
        i: {"id": f"ID_{i}", "dbfId": i, "name": f"Test {i}"}
        for i in [139, 140, 141, *range(1000, 1063)]
    }
    path = tmp_path / "hearthstonejson.cards.enUS.json"
    path.write_text(json.dumps({"fetched_at": 1, "cards": list(cards.values())}))
    monkeypatch.setattr(cards_index, "CACHE_PATH_EN", path)
    monkeypatch.setattr(details, "cards_by_dbfid", lambda: cards)
    fetch = AsyncMock(return_value=example())
    monkeypatch.setattr(details, "_fetch_json", fetch)
    demand._reset_for_tests()
    with TestClient(app) as client:
        yield client, fetch
    demand._reset_for_tests()


def url(mmr=TOP5, mode="solo"):
    return f"/api/bg/heroes?mode={mode}&mmr={mmr}"


def scheduled(mmr=TOP5, period=PERIOD, age=1):
    stamp = at(age)
    reply = asyncio.run(
        stats.refresh_bg_hero_stats(
            slices=(stats.HeroStatsSlice(mmr, period),),
            fetch=AsyncMock(return_value=example(mmr)),
            now=stamp,
        )
    )
    assert reply["published"]
    return stamp.isoformat()


def seed(fetch, mmr=TOP5, mode="solo", hours=2):
    fetch.return_value = example(mmr, mode)
    body = asyncio.run(details.fetch_hero_index(duos=mode == "duos", mmr=mmr))
    doc = {"fetched_at": at(hours).isoformat(), "payload": body}
    path = demand.slice_path(mode, mmr)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))
    fetch.reset_mock()
    fetch.side_effect = phoenix.PhoenixError("access_denied", 403)
    return path, doc


@pytest.mark.parametrize("mmr", [TOP5, TOP20])
def test_scheduled_solo_is_the_same_list_as_the_live_contract(
    isolated, mmr, monkeypatch
):
    client, fetch = isolated
    stamp = scheduled(mmr)
    ref = asyncio.run(details.fetch_hero_index(mmr=mmr))
    fetch.reset_mock()
    monkeypatch.setattr(
        details, "cards_by_dbfid", Mock(side_effect=AssertionError("cache only"))
    )
    for _ in range(2):
        response = client.get(url(mmr), headers={"If-None-Match": "*"})
        assert response.status_code == 200
        got = response.json()
        assert got["fetched_at"] == stamp and got["stale"] is False
        for key in ("count", "mode", "filters", "heroes"):
            assert got[key] == ref[key]
        for key in ("backend", "api_url"):
            assert got["source"][key] == ref["source"][key]
        assert got["source"]["published_source_id"] == stats.SOURCE_ID
        assert got["heroes"][-1]["avg_placement"] is None
        assert (
            response.headers["cache-control"] == "no-store"
            and "etag" not in response.headers
        )
    assert client.get(url(mmr) + "&q=Test%201012").json()["count"] == 1
    assert not demand.slice_path("solo", mmr).exists()
    fetch.assert_not_awaited()


@pytest.mark.parametrize(
    "age,local_age,used",
    [(1, 2, "scheduled"), (2, 1, "demand"), (4, 5, "scheduled"), (5, 4, "demand")],
)
def test_use_newest_usable_observation_keep_its_time_and_do_not_republish(
    isolated, age, local_age, used
):
    client, fetch = isolated
    path, doc = seed(fetch, hours=local_age)
    stamp = scheduled(age=age)
    before = path.read_bytes()
    response = client.get(url())
    assert response.status_code == 200
    got = response.json()
    assert got["fetched_at"] == (stamp if used == "scheduled" else doc["fetched_at"])
    assert got["stale"] is (min(age, local_age) >= 3)
    assert fetch.await_count == (1 if got["stale"] else 0)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "reason",
    ["duos", "top1", "other_mmr", "other_period", "corrupt", "disabled", "wrong_level"],
)
def test_other_report_or_corrupt_snapshot_is_never_substituted(
    isolated, reason, monkeypatch
):
    client, fetch = isolated
    scheduled(
        mmr=TOP20 if reason == "other_mmr" else TOP5,
        period="LAST_7_DAYS" if reason == "other_period" else PERIOD,
    )
    if reason in {"corrupt", "wrong_level"}:
        path = dataset_path(stats.SOURCE_ID)
        doc = json.loads(path.read_bytes())
        part = next(iter(doc["data"]["structured"]["slices"].values()))
        part["stats_level" if reason == "wrong_level" else "content_hash"] = "wrong"
        path.write_text(json.dumps(doc))
    if reason == "disabled":
        from app import config

        monkeypatch.setattr(
            config, "source_operationally_enabled", lambda sid: sid != stats.SOURCE_ID
        )
    fetch.side_effect = phoenix.PhoenixError("access_denied", 403)
    response = client.get(
        url(TOP1 if reason == "top1" else TOP5, "duos" if reason == "duos" else "solo")
    )
    assert response.status_code == 503
    fetch.assert_awaited_once()


@pytest.mark.parametrize(
    "damage",
    [
        "future",
        "mode",
        "mmr",
        "period",
        "url",
        "count",
        "empty",
        "tiny",
        "row",
        "duplicate",
        "no_placement",
        "nan",
        "infinite",
        "pick",
        "dbf",
        "boolean",
        "hash",
    ],
)
def test_invalid_cached_list_cannot_mask_an_access_failure(isolated, damage):
    client, fetch = isolated
    path, doc = seed(fetch, mmr=TOP1)
    body = doc["payload"]
    rows = body["heroes"]
    if damage == "future":
        doc["fetched_at"] = at(-1).isoformat()
    elif damage == "mode":
        body["mode"] = "duos"
    elif damage == "mmr":
        body["filters"]["mmr_percentile"] = TOP20
    elif damage == "period":
        body["filters"]["time_range"] = "LAST_7_DAYS"
    elif damage == "url":
        body["source"]["api_url"] = "https://example.invalid/"
    elif damage == "count":
        body["count"] += 1
    elif damage == "empty":
        rows.clear()
        body["count"] = 0
    elif damage == "tiny":
        del rows[1:]
        body["count"] = 1
    elif damage == "row":
        rows[0] = None
    elif damage == "duplicate":
        rows[0] = copy.deepcopy(rows[1])
    elif damage == "no_placement":
        for row in rows:
            row["avg_placement"] = None
    elif damage == "nan":
        rows[0]["avg_placement"] = float("nan")
    elif damage == "infinite":
        rows[0]["adjusted_avg_placement"] = float("inf")
    elif damage == "pick":
        rows[0]["pick_rate_value"] = 103.0
    elif damage == "dbf":
        rows[0]["dbfId"] = True
    elif damage == "boolean":
        rows[0]["avg_placement"] = False
    elif damage == "hash":
        doc["content_hash"] = "invalid"
    path.write_text(json.dumps(doc))
    before = path.read_bytes()
    response = client.get(url(TOP1))
    assert (
        response.status_code == 503 and response.headers["cache-control"] == "no-store"
    )
    assert path.read_bytes() == before and fetch.await_count == 1


@pytest.mark.parametrize(
    "damage", ["duplicate", "mismatch", "out_of_range", "nan", "boolean"]
)
def test_failure_never_replaces_a_stale_valid_copy(isolated, damage):
    client, fetch = isolated
    path, old = seed(fetch, mmr=TOP1, hours=7)
    before = path.read_bytes()
    candidate = example(TOP1)
    first = candidate["data"][1]
    if damage == "duplicate":
        first["hero_dbf_id"] = candidate["data"][0]["hero_dbf_id"]
    elif damage == "mismatch":
        candidate["filters"] = {"mmr_percentile": TOP5}
    elif damage == "out_of_range":
        first["pick_rate"] = 123
    elif damage == "boolean":
        first["hero_dbf_id"] = True
    elif damage == "nan":
        first["avg_final_placement"] = float("nan")
    fetch.side_effect = None
    fetch.return_value = candidate
    got = client.get(url(TOP1)).json()
    assert got["stale"] and got["fetched_at"] == old["fetched_at"]
    assert got["heroes"] == old["payload"]["heroes"] and path.read_bytes() == before


def test_new_files_are_checked_after_restart_even_if_numbers_look_possible(isolated):
    client, fetch = isolated
    assert client.get(url(TOP1)).status_code == 200
    path = demand.slice_path("solo", TOP1)
    doc = json.loads(path.read_bytes())
    doc["payload"]["heroes"][0]["avg_placement"] = 4.123
    path.write_text(json.dumps(doc))
    demand._reset_for_tests()
    fetch.side_effect = phoenix.PhoenixError("access_denied", 403)
    assert client.get(url(TOP1)).status_code == 503


def test_hold_shares_expiry_but_never_turns_into_a_different_response(isolated):
    client, fetch = isolated
    _, prior = seed(fetch, hours=7)
    pause.remember("account_challenge_pause", "2400")
    hold = pause.current()
    assert hold and hold["retry_after"] > 2300
    response = client.get(url())
    assert (
        response.status_code == 200
        and response.json()["fetched_at"] == prior["fetched_at"]
    )
    assert response.json()["stale"]
    cold = client.get(url(TOP1))
    assert (
        cold.status_code == 503
        and abs(int(cold.headers["retry-after"]) - hold["retry_after"]) <= 1
    )
    assert cold.headers["cache-control"] == "no-store" and "etag" not in cold.headers
    fetch.assert_not_awaited()
    pause.path().unlink()
    fetch.side_effect = None
    assert client.get(url(TOP1)).status_code == 200
    fetch.assert_awaited_once()


def test_explicit_server_wait_is_observed_even_on_the_first_response(isolated):
    client, fetch = isolated
    fetch.side_effect = phoenix.PhoenixError("access_denied", 403, retry_after="1780")
    for _ in range(2):
        resp = client.get(url(TOP1))
        assert (
            resp.status_code == 503 and 1777 <= int(resp.headers["retry-after"]) <= 1780
        )
    fetch.assert_awaited_once()


def test_first_failed_index_does_not_require_optional_names(isolated, monkeypatch):
    _, fetch = isolated
    fetch.side_effect = phoenix.PhoenixError("challenge_confirmed", 403)
    labels = AsyncMock(return_value={})
    monkeypatch.setattr(details, "_composition_names", labels)
    result = asyncio.run(details.refresh_bg_hero_details())
    assert not result["published"] and not result["serving_cached_dataset"]
    fetch.assert_awaited_once()
    labels.assert_not_awaited()
    for rec in result, load_status(details.SOURCE_ID):
        assert rec["last_refresh_http_status"] == 403
        assert rec["failure_reason_code"] == "access_blocked"


def test_scheduled_rows_need_no_catalog_download_when_local_labels_missing(isolated):
    client, fetch = isolated
    stamp = scheduled()
    cards_index.CACHE_PATH_EN.unlink()
    fetch.side_effect = phoenix.PhoenixError("access_denied", 403)
    response = client.get(url())
    assert response.status_code == 200
    body = response.json()
    assert body["fetched_at"] == stamp and body["count"] == 63
    assert all(r["hero"] == f"Hero {r['dbfId']}" for r in body["heroes"])
    assert [r["dbfId"] for r in body["heroes"][0]["key_minions_top3"]] == [
        139,
        140,
        141,
    ]
    fetch.assert_not_awaited()


@pytest.mark.parametrize(
    "damage",
    [
        "diff",
        "missing",
        "oversized",
        "dist_bad",
        "truthy",
        "non_finite",
        "tier",
        "other_source",
    ],
)
def test_inconsistent_rows_and_wrong_provenance_never_become_the_held_copy(
    isolated, damage
):
    client, fetch = isolated
    path, doc = seed(fetch, mmr=TOP1)
    row = doc["payload"]["heroes"][0]
    if damage == "diff":
        row["pick_rate"] = "98.55%"
    elif damage == "missing":
        row.pop("hero")
    elif damage == "oversized":
        row["placement_distribution"] = ["25.00%"] * 20
    elif damage == "dist_bad":
        row["placement_distribution"][0] = "-25.00%"
    elif damage == "truthy":
        row["anomaly_adjusted"] = "false"
    elif damage == "non_finite":
        row["placement_distribution"][0] = "NaN%"
    elif damage == "tier":
        row["tier"] = "???"
    elif damage == "other_source":
        doc["payload"]["source"]["published_source_id"] = "other"
    path.write_text(json.dumps(doc))
    pause.remember("account_service_pause", "60")
    assert client.get(url(TOP1)).status_code == 503
    fetch.assert_not_awaited()


def test_hold_in_the_account_client_does_not_invent_http_403(isolated, monkeypatch):
    _, fetch = isolated
    fetch.side_effect = phoenix.PhoenixError("account_challenge_pause")
    names = AsyncMock()
    monkeypatch.setattr(details, "_composition_names", names)
    output = asyncio.run(details.refresh_bg_hero_details())
    for item in output, load_status(details.SOURCE_ID):
        assert item["last_refresh_http_status"] is None
        assert item["stop_reason"] == "phoenix_account_challenge_pause"
    names.assert_not_awaited()
