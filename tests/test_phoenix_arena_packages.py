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


def _fresh_reply(monkeypatch, data):
    from datetime import UTC, datetime, timedelta
    from email.utils import format_datetime
    from app.completeness import HSREPLAY_ARENA_EXPECTED_PARAMS

    checked = datetime.now(UTC) - timedelta(minutes=5)
    monkeypatch.setattr(legend, "get_hsreplay_json_target_headers",
                        lambda *_: {"last-modified": format_datetime(checked, usegmt=True)})
    return {"data": data, "metadata": {"meta_period_id": 87},
            "selected_params": list(HSREPLAY_ARENA_EXPECTED_PARAMS)}


@pytest.mark.parametrize("slices", [1, 2, 11])
def test_valid_reduced_scope_reports_coverage_without_second_request(public, monkeypatch, slices):
    from app import hsreplay_package_access as access

    packet = _fresh_reply(monkeypatch, dict(list(_packages().items())[:slices]))
    api = AsyncMock(return_value=packet)
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    monkeypatch.setattr(access, "confirmed", lambda *_: False)
    with pytest.raises(legend.ArenaPackageRejected) as caught:
        _run()
    assert caught.value.reason == "arena_public_partial"
    assert caught.value.status_code == 0  # an in-memory object cannot assert HTTP 200
    assert caught.value.stop_reason is None
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL_FREE, source_id=SOURCE)


@pytest.mark.parametrize("bad", [
    "invalid_key", "duplicate_key", "empty", "no_time", "missing_overall", "missing_card",
    "wrong_scope", "bad_filters", "missing_win_rate", "bad_count", "incomplete_list", "invalid_row",
])
def test_invalid_or_unverifiable_results_cannot_enable_account(public, monkeypatch, bad):
    from app import hsreplay_package_access as access

    data = {"ALL": _packages()["ALL"]}
    packet = _fresh_reply(monkeypatch, data)
    if bad == "invalid_key":
        data["OTHER"] = data["ALL"]
    if bad == "duplicate_key":
        data["ALL"].append(data["ALL"][0])
    if bad == "empty":
        data["MAGE"] = []
    if bad == "no_time":
        monkeypatch.setattr(legend, "get_hsreplay_json_target_headers", lambda *_: {})
    if bad == "missing_overall":
        data["MAGE"] = data.pop("ALL")
    if bad == "missing_card":
        del data["ALL"][0]["package_card_ids"]
    if bad == "wrong_scope":
        packet["metadata"]["meta_period_id"] = False
    if bad == "bad_filters":
        packet["selected_params"] = ["other", "private"]
    if bad == "missing_win_rate":
        data["ALL"][0]["win_rate"] = None
    if bad == "bad_count":
        data["ALL"][0]["win_rate"] = "invalid"
    if bad == "incomplete_list":
        del data["ALL"][5:]
    if bad == "invalid_row":
        data["ALL"].append([])
    api = AsyncMock(return_value=packet)
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    monkeypatch.setattr(access, "confirmed", lambda *_: False)
    with pytest.raises(legend.ArenaPackageRejected) as caught:
        _run()
    assert caught.value.reason == "content_validation"
    assert caught.value.status_code == 0
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL_FREE, source_id=SOURCE)


def test_confirmed_account_reads_one_whole_report_without_enrichment(public, monkeypatch):
    from app import hsreplay_package_access as access

    packet = _fresh_reply(monkeypatch, _packages())
    api = AsyncMock(return_value=packet)
    confirm = Mock(return_value=True)
    monkeypatch.setattr(access, "confirmed", confirm)
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    report = _run()
    confirm.assert_called_once_with(SOURCE)
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL, source_id=SOURCE)
    assert report["source"]["selection"] == "confirmed_account"
    assert report["source"]["api_url"] == access.FULL_URL
    assert report["source"]["enrich"]["stats_backend"] == "none"
    assert report["source"]["class_buckets"] == 12
    assert report["upstream_freshness"]["status"] == "fresh"


@pytest.mark.parametrize("failure", [401, 403, 429, 503, "scope", "quality", "date"])
def test_account_failure_never_changes_client_or_marks_an_open_scope(public, monkeypatch, failure):
    from app import hsreplay_package_access as access

    monkeypatch.setattr(access, "confirmed", lambda *_: True)
    data = _packages()
    packet = _fresh_reply(monkeypatch, data)
    if failure == "scope":
        packet["data"] = {"ALL": data["ALL"]}
    if failure == "quality":
        data["ALL"][1]["win_rate"] = -11.0
    if failure == "date":
        monkeypatch.setattr(legend, "get_hsreplay_json_target_headers", lambda *_: {})
    exc = phoenix.PhoenixError("account_http", failure) if isinstance(failure, int) else None
    api = AsyncMock(return_value=packet, side_effect=exc)
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    with pytest.raises(phoenix.PhoenixError) as caught:
        _run()
    assert caught.value.reason == ("account_http" if exc else "content_validation")
    if exc:
        assert caught.value is exc
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL, source_id=SOURCE)


def test_transport_gates_the_exact_report_in_the_existing_account_slot(public, monkeypatch):
    from app import hsreplay_package_access as access

    assert not phoenix.requires_account(legend.LEGENDARIES_API_URL_FREE)
    assert phoenix.requires_account(legend.LEGENDARIES_API_URL)
    remote = AsyncMock(return_value=phoenix.Page("{}", 200, access.FULL_URL))
    monkeypatch.setattr(phoenix, "_replay_account", remote)
    monkeypatch.setattr(access, "confirmed", lambda *_: False)
    with pytest.raises(phoenix.PhoenixError) as caught:
        asyncio.run(phoenix.replay(access.FULL_URL, SOURCE))
    assert caught.value.status_code == 0
    remote.assert_not_awaited()
    monkeypatch.setattr(access, "confirmed", lambda name: name == SOURCE)
    for url, sid in ((access.FULL_URL, "other"), (access.FULL_URL + "?filter=test", SOURCE)):
        with pytest.raises(phoenix.PhoenixError):
            asyncio.run(phoenix.replay(url, sid))
    remote.assert_not_awaited()
    assert asyncio.run(phoenix.replay(access.FULL_URL, SOURCE)).status_code == 200
    remote.assert_awaited_once_with(access.FULL_URL, SOURCE)


def test_class_coverage_is_the_union_not_the_largest_single_package(public, monkeypatch):
    data = _packages()
    for i, key in enumerate(data):
        if key != "ALL":
            data[key] = [data[key][i]]
    api = AsyncMock(return_value=_fresh_reply(monkeypatch, data))
    monkeypatch.setattr(legend, "fetch_hsreplay_json", api)
    report = _run()
    assert max(len(row["by_class"]) for row in report["groups"]) == 2
    assert report["source"]["class_buckets"] == 12
    api.assert_awaited_once_with(legend.LEGENDARIES_API_URL_FREE, source_id=SOURCE)
