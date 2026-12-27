"""An open package list cannot replace the full Arena coverage with one bucket."""

import asyncio
import copy
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_client
from app import hsreplay_legendaries_api as legend
from app import phoenix_transport as phoenix

SOURCE = "hsreplay_arena_legendaries"


@pytest.fixture
def public(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/nonexistent/test.sock")
    denied = AsyncMock(side_effect=AssertionError("unexpected additional channel"))
    monkeypatch.setattr(legend, "fetch_legendary_groups_via_firecrawl", denied)
    monkeypatch.setattr(legend, "_load_arena_card_stats_index", denied)
    monkeypatch.setattr(hsreplay_client, "_download_response_direct_unproxied", denied)
    monkeypatch.setattr(
        phoenix, "_exchange", Mock(side_effect=AssertionError("socket"))
    )
    monkeypatch.setattr(legend, "card_from_id", lambda *_a, **_kw: {})
    monkeypatch.setattr(legend, "_class_name_from_card", lambda *_a: "Mage")
    monkeypatch.setattr(legend, "resolve_card_name", lambda *_a, **_kw: "fixture")
    monkeypatch.setattr(legend, "get_hsreplay_json_target_headers", lambda *_a: {})
    yield denied
    denied.assert_not_awaited()


def _packages():
    rows = [
        {
            "package_key_card_id": f"CARD_{i}",
            "package_card_ids": [f"CARD_{i}"],
            "win_rate": 53.0,
            "offer_rate": 20.0,
            "pick_rate": 10.0,
            "score": 1.25,
        }
        for i in range(12)
    ]
    return {bucket: copy.deepcopy(rows) for bucket in legend.HS_BUCKET_TO_CLASS_KEY}


def _run():
    return asyncio.run(legend.fetch_legendary_groups(source_id=SOURCE, locale="enUS"))


def test_free_collection_checks_all_buckets_before_publishing(public, monkeypatch):
    api = AsyncMock(return_value={"data": _packages()})
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    report = _run()
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL_FREE, source_id=SOURCE)
    assert report["source"]["api_url"] == legend.LEGENDARIES_API_URL_FREE
    assert report["source"]["class_buckets"] == 12
    assert len(report["groups"]) == 12
    assert not report["row_retrieval"]["bucket_coverage"]["missing_buckets"]
    assert report["source"]["enrich"]["stats_backend"] == "none"


@pytest.mark.parametrize(
    "change",
    [
        "all_only",
        "not_object",
        "empty",
        "no_rows",
        "short",
        "missing",
        "unknown",
        "repeated",
        "malformed",
        "bad_cards",
        "wrong_type",
        "empty_bucket",
        "collision",
    ],
)
def test_incomplete_packets_do_not_seek_another_endpoint(public, monkeypatch, change):
    data = _packages()
    if change == "all_only":
        data = {"ALL": data["ALL"]}
    elif change == "not_object":
        data = ["private raw data"]
    elif change == "empty":
        data = {}
    elif change == "no_rows":
        data = {k: [] for k in data}
    elif change == "short":
        data = {k: v[:3] for k, v in data.items()}
    elif change == "missing":
        del data["MAGE"]
    elif change == "unknown":
        data["unexpected raw bucket"] = data["MAGE"]
    elif change == "repeated":
        data["MAGE"].append(data["MAGE"][0])
    elif change == "malformed":
        data["MAGE"][0] = 123
    elif change == "bad_cards":
        data["MAGE"][0]["package_card_ids"] = None
    elif change == "wrong_type":
        data["MAGE"] = None
    elif change == "empty_bucket":
        data["MAGE"] = []
    elif change == "collision":
        data["mage"] = data["MAGE"][1:]
    api = AsyncMock(return_value={"data": data})
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    with pytest.raises(legend.ArenaPackageRejected) as caught:
        _run()
    assert caught.value.failure_reason_code == "contract"
    assert caught.value.skip_browser_fallback
    assert "private" not in str(caught.value) and "bucket" not in str(caught.value)
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL_FREE, source_id=SOURCE)


@pytest.mark.parametrize(
    "reason,status",
    [
        ("access_denied", 403),
        ("challenge_confirmed", 403),
        ("paused", 429),
        ("overloaded", 503),
        ("upstream", 500),
        ("invalid_json", 200),
    ],
)
def test_free_request_failure_stops_locally(public, monkeypatch, reason, status):
    exc = phoenix.PhoenixError(reason, status)
    api = AsyncMock(side_effect=exc)
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    with pytest.raises(phoenix.PhoenixError) as caught:
        _run()
    assert caught.value is exc
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL_FREE, source_id=SOURCE)


def test_no_free_packet_is_ever_augmented_with_account_data(public, monkeypatch):
    data = _packages()
    for rows in data.values():
        for row in rows:
            row["offer_rate"] = None
            row["pick_rate"] = None
    api = AsyncMock(return_value={"data": data})
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    with pytest.raises(legend.ArenaPackageRejected):
        _run()
    api.assert_awaited_once()


@pytest.mark.parametrize("error", [RuntimeError, ValueError, TimeoutError])
def test_bad_public_transport_cannot_fall_back_to_rendered_html(
    public, monkeypatch, error
):
    api = AsyncMock(side_effect=error("private"))
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    with pytest.raises(phoenix.PhoenixError) as caught:
        _run()
    assert "private" not in repr(caught.value)
    assert caught.value.status_code == 0
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL_FREE, source_id=SOURCE)
