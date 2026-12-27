"""The same public trinket snapshot must win on the raw and composed routes."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import main, parser_control, storage
from app.post_patch_policy import STABLE_PUBLICATION_BASELINE_LABEL as BASE
from app.trinket_slices import (
    LEGACY_DEFAULT_TRINKET_SOURCE_IDS,
    TRINKET_SLICE_BY_SOURCE_ID,
)
from tests.test_hsreplay_bg_trinkets_api import _contract_rows

SMALL, BIG = LEGACY_DEFAULT_TRINKET_SOURCE_IDS
COMBINED = "hsreplay_battlegrounds_trinkets_top_5_percent_last_7_days"
ROOT = "/api/bg/trinkets"
OLD = "2026-03-08T22:00:00+00:00"
MORE = "2026-03-08T23:10:00+00:00"
NEW = "2026-03-09T01:00:00+00:00"


def document(key, *, candidate=False, stamp=OLD, name="Stable"):
    count = 10 if candidate else (114 if key in (SMALL, BIG) else 220)
    rows = _contract_rows(count)
    expected = TRINKET_SLICE_BY_SOURCE_ID.get(key, ("TOP_1_PERCENT", "LAST_7_DAYS"))
    for i, r in enumerate(rows):
        if key in (SMALL, BIG):
            r["trinket_tier"] = "Lesser" if key == SMALL else "Greater"
        r["name"] = f"{name} Trinket {i}"
    data = {
        "type": "bg_trinkets",
        "parser_level": "primary",
        "trinkets": rows,
        "source": {
            "mmr_percentile": expected[0],
            "time_range": expected[1],
            "rows": count,
        },
        "row_retrieval": {
            "raw_rows": count,
            "eligible_rows": count,
            "normalized_rows": count,
            "unexplained_drops": 0,
            "explained_drops": 0,
            "scope": "hsreplay_trinkets:" + ":".join(expected),
        },
        "active_trinkets": count,
        "dropped_rows": 0,
    }
    if candidate:
        data["provisional"] = True
    return {
        "source_id": key,
        "backend": "hsreplay_trinkets_api",
        "fetched_at": stamp,
        "data": {"structured": data, "hsreplay_extracted": deepcopy(data)},
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        parser_control, "effective_publication_mode", lambda *a, **kw: "stable"
    )
    for key in (SMALL, BIG, COMBINED):
        storage.write_json(
            storage.dataset_path(key),
            document(key, candidate=True, stamp=NEW, name="Hidden"),
        )
        storage.save_baseline(
            key, BASE, document(key, stamp=MORE if key == BIG else OLD)
        )
    return TestClient(main.app, raise_server_exceptions=False)


def path(key):
    if key == COMBINED:
        return ROOT + "?mmr=TOP_5_PERCENT&timeRange=LAST_7_DAYS"
    return ROOT + "?trinket_tier=" + ("greater" if key == BIG else "lesser")


@pytest.mark.parametrize("key", [SMALL, BIG, COMBINED])
def test_one_snapshot_owns_rows_and_dates_in_all_views(client, key):
    stamp = MORE if key == BIG else OLD
    raw = client.get("/datasets/" + key).json()
    with patch.object(storage, "read_json", wraps=storage.read_json) as reads:
        r = client.get(path(key))
    assert r.status_code == 200
    assert r.json()["fetched_at"] == stamp == raw["fetched_at"]
    assert r.json()["count"] == len(raw["data"]["structured"]["trinkets"])
    assert all(v["name"].startswith("Stable") for v in r.json()["trinkets"])
    files = [
        c.args[0].name
        for c in reads.call_args_list
        if c.args and c.args[0].parent.name == "datasets"
    ]
    assert files == [key + ".json"]


def test_combined_dates_use_real_instants_and_preserve_both_sources(client):
    small_stamp = "2026-03-09T01:00:00+04:00"
    storage.save_baseline(SMALL, BASE, document(SMALL, stamp=small_stamp))
    data = client.get(ROOT).json()
    assert data["count"] == 228 and data["fetched_at"] == MORE
    assert data["source_fetched_at"] == {SMALL: small_stamp, BIG: MORE}
    assert data["oldest_fetched_at"] == small_stamp


@pytest.mark.parametrize("key", [SMALL, BIG])
def test_missing_half_is_not_a_complete_combination_or_a_blocker_for_the_other_tier(
    client, key
):
    storage.baseline_path(key, BASE).unlink()
    bad = client.get(ROOT, headers={"If-None-Match": "*"})
    assert (
        bad.status_code == 503
        and bad.headers["cache-control"] == "no-store"
        and not bad.headers.get("etag")
    )
    assert client.get(path(key)).status_code == 503
    sibling = BIG if key == SMALL else SMALL
    ok = client.get(path(sibling))
    assert ok.status_code == 200 and ok.json()["count"] == 114


@pytest.mark.parametrize(
    "endpoint", [ROOT, path(COMBINED), "/datasets/" + SMALL, "/datasets/" + COMBINED]
)
def test_conditional_headers_track_baseline_content_even_when_candidate_and_date_are_identical(
    client, endpoint
):
    key = COMBINED if "5" in endpoint else SMALL
    initial = client.get(endpoint)
    assert initial.status_code == 200
    tag = initial.headers["etag"]
    assert initial.headers["cache-control"] == "no-cache"
    headers = {"If-None-Match": "W/" + tag}
    for method in (client.get, client.head):
        assert method(endpoint, headers=headers).status_code == 304
    head = client.head(endpoint)
    assert (
        head.status_code == 200 and head.headers["etag"] == tag and head.content == b""
    )
    storage.save_baseline(key, BASE, document(key, name="Replacement"))
    reply = client.get(endpoint, headers=headers)
    assert (
        reply.status_code == 200
        and reply.headers["etag"] != tag
        and "Replacement" in reply.text
    )
    storage.write_json(
        storage.dataset_path(key),
        document(key, candidate=True, stamp=NEW, name="Hidden change"),
    )
    assert (
        client.get(
            endpoint, headers={"If-None-Match": reply.headers["etag"]}
        ).status_code
        == 304
    )


@pytest.mark.parametrize(
    "damage",
    [
        "wrong_source",
        "tier",
        "time",
        "mmr",
        "period",
        "duplicate",
        "placement",
        "coverage",
        "lost_row",
        "other_copy",
        "bad_json",
        "float",
        "rows_type",
        "wrong_mirror",
        "missing_data",
    ],
)
@pytest.mark.parametrize("raw", [False, True])
def test_broken_published_file_does_not_get_304_or_expose_the_candidate(
    client, damage, raw
):
    key = SMALL
    baseline = document(key)
    s = baseline["data"]["structured"]
    row = s["trinkets"][0]
    if damage == "wrong_source":
        baseline["source_id"] = BIG
    elif damage == "time":
        baseline["fetched_at"] = "not-a-date"
    elif damage == "tier":
        row["trinket_tier"] = "Greater"
    elif damage == "mmr":
        s["source"]["mmr_percentile"] = "TOP_50_PERCENT"
    elif damage == "period":
        s["source"]["time_range"] = "CURRENT_BATTLEGROUNDS_PATCH"
    elif damage == "duplicate":
        s["trinkets"][1] = deepcopy(row)
    elif damage == "placement":
        row["avg_placement"] = "xyz"
    elif damage == "coverage":
        s["row_retrieval"]["normalized_rows"] -= 1
    elif damage == "lost_row":
        s["trinkets"].pop()
    elif damage == "float":
        row["pick_rate"] = float("nan")
    elif damage == "rows_type":
        s["trinkets"] = [None] * 114
    elif damage == "wrong_mirror":
        baseline["data"]["hsreplay_extracted"] = None
    if damage not in ("other_copy", "wrong_mirror"):
        baseline["data"]["hsreplay_extracted"] = deepcopy(s)
    if damage == "other_copy":
        baseline["data"]["hsreplay_extracted"]["trinkets"][0]["name"] = "Hidden"
    if damage == "missing_data":
        del baseline["data"]
    if damage == "bad_json":
        storage.baseline_path(key, BASE).write_text("{")
    else:
        storage.save_baseline(key, BASE, baseline)
    r = client.get(
        ("/datasets/" + key) if raw else ROOT, headers={"If-None-Match": "*"}
    )
    assert r.status_code in (404, 503) and "Hidden" not in r.text
    assert r.headers["cache-control"] == "no-store" and not r.headers.get("ETag")


def test_publication_switch_recomputes_response_without_any_file_writes(
    client, monkeypatch
):
    old = client.get(ROOT)
    monkeypatch.setattr(
        parser_control, "effective_publication_mode", lambda *a, **kw: "early"
    )
    early = client.get(ROOT, headers={"If-None-Match": old.headers["etag"]})
    assert early.status_code == 200 and early.headers["etag"] != old.headers["etag"]
    assert early.json()["count"] == 20 and early.json()["fetched_at"] == NEW
    assert all(x["name"].startswith("Hidden") for x in early.json()["trinkets"])
    assert client.get("/datasets/" + SMALL).json()["publication"]["mode"] == "early"


@pytest.mark.parametrize("key,query", list(TRINKET_SLICE_BY_SOURCE_ID.items()))
def test_stable_slices_split_by_tier_without_losing_variants(client, key, query):
    data = document(key)
    storage.write_json(storage.dataset_path(key), data)
    for tier, size in [("all", 220), ("lesser", 110), ("greater", 110)]:
        reply = client.get(
            ROOT, params={"trinket_tier": tier, "mmr": query[0], "timeRange": query[1]}
        )
        assert reply.status_code == 200 and reply.json()["count"] == size
        assert all(r["source_id"] == key for r in reply.json()["trinkets"])
        assert len({r["variant_key"] for r in reply.json()["trinkets"]}) == size


def test_catalog_is_optional_read_only_and_tied_to_the_returned_content(
    client, tmp_path, monkeypatch
):
    import json

    from app import cards_index, structured

    labels = tmp_path / "labels.json"
    monkeypatch.setattr(cards_index, "CACHE_PATH_EN", tmp_path / "missing.json")
    monkeypatch.setattr(cards_index, "CACHE_PATH_RU", labels)
    with (
        patch.object(
            structured, "cards_by_id", side_effect=RuntimeError("remote")
        ) as lookup,
        patch.object(
            cards_index, "_read_cache_file", wraps=cards_index._read_cache_file
        ) as read,
    ):
        initial = client.get(ROOT)
        assert initial.status_code == 200 and read.call_count == 0
        labels.write_text("{bad")
        assert client.get(ROOT).headers["etag"] == initial.headers["etag"]
        for title in ["Замена", "Версия"]:
            labels.write_text(
                json.dumps(
                    {
                        "fetched_at": 1,
                        "cards": [
                            {
                                "type": "BATTLEGROUND_TRINKET",
                                "id": "BG_TEST_0",
                                "name": title,
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
            )
            refreshed = client.get(
                ROOT, headers={"If-None-Match": initial.headers["etag"]}
            )
            assert refreshed.status_code == 200 and title in refreshed.text
            assert refreshed.headers["etag"] != initial.headers["etag"]
            initial = refreshed
            assert client.get(ROOT).headers["etag"] == initial.headers["etag"]
        assert read.call_count == 3
        lookup.assert_not_called()
