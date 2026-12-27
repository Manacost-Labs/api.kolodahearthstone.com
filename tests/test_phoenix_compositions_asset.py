"""Exercise the existing screenshot path against an offline transport only."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsreplay_bg_screenshots as shots
from app import phoenix_transport as phoenix
from app import storage
from tests.test_hsreplay_bg_screenshots import _valid_png_bytes, _valid_png_data_uri

SOURCE = shots.SCREENSHOT_SOURCE_ID
DATE = "2026-08-03T01:00:00+00:00"


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    monkeypatch.setattr(phoenix, "_pauses", {})
    monkeypatch.setattr(shots, "log_action", Mock())
    monkeypatch.setattr(shots, "_now", lambda: "2026-08-04T01:00:00+00:00")
    monkeypatch.setattr(shots, "_hsreplay_cookie_header", Mock(return_value="unused"))
    return shots._screenshot_dir()


def cache(folder, **extra):
    path = folder / "20260803T010000Z.png"
    path.write_bytes(_valid_png_bytes())
    doc = {
        "ok": True,
        "source_id": SOURCE,
        "captured_at": DATE,
        "status_code": 200,
        "image_path": str(path),
        "metadata": {"backend": "scrape_do"},
        **extra,
    }
    raw = json.dumps(doc)
    path.with_suffix(".json").write_text(raw)
    (folder / "latest.json").write_text(raw)
    return doc


def test_phoenix_is_attributed_to_the_confirmed_provider_only(local, monkeypatch):
    exchange = Mock(
        return_value={
            "body": "<h1>Battlegrounds</h1>",
            "status": 200,
            "image": _valid_png_data_uri(),
            "url": shots.COMPOSITIONS_URL,
        }
    )
    monkeypatch.setattr(phoenix, "_exchange", exchange)
    result = asyncio.run(shots.capture_compositions_screenshot())
    assert result["ok"] and result["metadata"] == {"backend": "phoenix"}
    assert exchange.call_count == 1
    assert exchange.call_args.args[0]["kind"] == "screenshot"
    shots._hsreplay_cookie_header.assert_not_called()
    assert shots.log_action.call_args.kwargs["backend"] == "phoenix"
    assert storage.load_status(SOURCE)["backend"] == "phoenix"
    loaded = shots.latest_compositions_screenshot()
    assert loaded["metadata"] == {"backend": "phoenix"}
    assert loaded["serving_cached_asset"] is False
    public = shots.public_compositions_screenshot(loaded)
    assert public["metadata"] == {"backend": "phoenix"}
    assert not any(k in public for k in ("image_path", "latest_path", "metadata_path"))
    for name in ("provider=phoenix", "unknown", "phoenix_extra", "phoenix/call", None):
        assert shots._public_capture_metadata({"backend": name}) == {
            "backend": "unknown"
        }
    shots._observe_capture_failure({"backend": "phoenix", "http_status": 403})
    assert shots.log_action.call_args.kwargs["backend"] == "phoenix"


@pytest.mark.parametrize(
    "bad",
    [
        [],
        0,
        "not a document",
        None,
        True,
        {"source_id": "unrelated"},
        {"status_code": 403},
        {"status_code": "200"},
        {"status_code": True},
        {"status_code": 200.0},
        {"captured_at": "2026-08-03T10:00:00"},
        {"captured_at": "2026-08-06T00:00:00Z"},
        {"captured_at": "invalid"},
        {"captured_at": {"note": "opaque"}},
        {"captured_at": "0001-01-01T00:00:00+23:00"},
        {"markdown_length": "opaque"},
        {"markdown_length": False},
        {"markdown_length": -1},
    ],
)
def test_bad_pointer_falls_back_to_real_history_without_promoting_it(local, bad):
    good = cache(local)
    invalid = {**good, **bad} if isinstance(bad, dict) else bad
    latest = local / "latest.json"
    latest.write_text(json.dumps(invalid))
    before = latest.read_bytes()
    copy = shots.latest_compositions_screenshot()
    assert copy["serving_cached_asset"] is True
    assert copy["captured_at"] == DATE
    assert copy["metadata"] == {"backend": "scrape_do"}
    assert "opaque" not in repr(shots.public_compositions_screenshot(copy))
    assert latest.read_bytes() == before


@pytest.mark.parametrize(
    "url,status",
    [
        ("https://hsreplay.net/login/", 200),
        ("https://hsreplay.net/battlegrounds/compositions-offer/", 200),
        ("https://example.invalid/battlegrounds/compositions/", 200),
        (shots.COMPOSITIONS_URL, 403),
        (shots.COMPOSITIONS_URL, None),
        (shots.COMPOSITIONS_URL, "200"),
        (shots.COMPOSITIONS_URL, True),
    ],
)
def test_a_non_report_response_cannot_be_a_valid_phoenix_image(local, url, status):
    value = SimpleNamespace(
        status_code=status,
        metadata={"backend": "phoenix"},
        final_url=url,
        screenshot=_valid_png_data_uri(),
    )
    assert not shots._accept_compositions_capture(value)


@pytest.mark.parametrize(
    "reason,http,expected,kind",
    [
        ("challenge_confirmed", 403, 403, "access_blocked"),
        ("access_denied", 403, 403, "access_blocked"),
        ("upstream", 429, 429, "rate_limited"),
        ("upstream", 503, 503, "upstream_5xx"),
        ("paused", 429, None, "rate_limited"),
        ("content_validation", 200, 200, "contract"),
    ],
)
def test_known_refusals_do_not_replace_the_cached_date_or_backend(
    local, monkeypatch, reason, http, expected, kind
):
    cache(local)
    before = (local / "latest.json").read_bytes()
    fake = AsyncMock(side_effect=phoenix.PhoenixError(reason, http))
    monkeypatch.setattr(shots, "scrape_source_with_options", fake)
    result = asyncio.run(
        shots.capture_compositions_screenshot(allow_cached_on_failure=True)
    )
    assert result["published"] is False and result["serving_cached_dataset"] is True
    assert (
        result["failure_reason_code"] == kind
        and result["last_refresh_http_status"] == expected
    )
    assert fake.await_count == 1
    shots._hsreplay_cookie_header.assert_not_called()
    status = storage.load_status(SOURCE)
    assert (
        status["backend"] == "scrape_do" and status["last_refresh_backend"] == "phoenix"
    )
    assert (
        status["http_status"] == 200 and status["last_refresh_http_status"] == expected
    )
    assert status["failure_reason_code"] == kind and status["fetched_at"] == DATE
    assert status["last_refresh_error_code"] != "provider_chain_failed"
    assert (local / "latest.json").read_bytes() == before
    assert shots.latest_compositions_screenshot()["serving_cached_asset"] is True
    status["fetched_at"] = "2026-08-02T00:00:00Z"
    storage.save_status(SOURCE, status)
    assert shots.latest_compositions_screenshot()["serving_cached_asset"] is False


def test_no_guessing_a_fresh_time_for_undated_legacy_image(local, monkeypatch):
    doc = cache(local)
    doc.pop("captured_at")
    (local / "latest.json").write_text(json.dumps(doc))
    mock = AsyncMock(side_effect=phoenix.PhoenixError("access_denied", 403))
    monkeypatch.setattr(shots, "scrape_source_with_options", mock)
    result = asyncio.run(
        shots.capture_compositions_screenshot(
            allow_cached_on_failure=True, stale_only=True
        )
    )
    assert not result["published"] and mock.await_count == 1
    assert storage.load_status(SOURCE)["fetched_at"] is None
    assert shots.latest_compositions_screenshot()["serving_cached_asset"] is True


def test_no_image_on_a_denial_means_no_observation(local, monkeypatch):
    mock = AsyncMock(side_effect=phoenix.PhoenixError("challenge_confirmed", 403))
    monkeypatch.setattr(shots, "scrape_source_with_options", mock)
    with pytest.raises(RuntimeError, match="phoenix_challenge_confirmed"):
        asyncio.run(shots.capture_compositions_screenshot(allow_cached_on_failure=True))
    status = storage.load_status(SOURCE)
    assert status["failure_reason_code"] == "access_blocked"
    assert status["last_refresh_http_status"] == 403
    assert status["fetched_at"] is None and status["last_refresh_at"] == shots._now()
    assert not list(local.iterdir()) and mock.await_count == 1


@pytest.mark.parametrize("event", ["wrong_page", "denied", "empty_page"])
def test_scheduled_transport_failure_does_not_replace_the_last_report(
    local, monkeypatch, event
):
    import sqlite3

    from app import provider_usage

    cache(local)
    original = (local / "latest.json").read_bytes()
    response = {
        "status": 403 if event == "denied" else 200,
        "url": "https://hsreplay.net/login/"
        if event == "wrong_page"
        else shots.COMPOSITIONS_URL,
        "body": "<h1>not a report</h1>",
        "image": _valid_png_data_uri() if event != "empty_page" else "invalid",
    }
    exchange = Mock(return_value=response)
    monkeypatch.setattr(phoenix, "_exchange", exchange)
    result = asyncio.run(
        shots.capture_compositions_screenshot(allow_cached_on_failure=True)
    )
    assert not result["published"] and result["serving_cached_dataset"]
    assert exchange.call_count == 1
    shots._hsreplay_cookie_header.assert_not_called()
    assert storage.load_status(SOURCE)["fetched_at"] == DATE
    assert (local / "latest.json").read_bytes() == original
    assert shots.latest_compositions_screenshot()["serving_cached_asset"] is True
    with sqlite3.connect(provider_usage.db_path()) as db:
        records = db.execute(
            "select provider,profile,http_status,outcome,cost from calls"
        ).fetchall()
    assert len(records) == 1
    provider, profile, http, outcome, cost = records[0]
    assert provider == "phoenix" and profile == "screenshot"
    assert http == response["status"] and outcome != "success" and cost == 0


def test_bad_status_file_cannot_hide_a_good_complete_screenshot(local):
    cache(local)
    storage.status_path(SOURCE).write_text("{")
    assert shots.latest_compositions_screenshot()["serving_cached_asset"] is False
    assert shots.compositions_screenshot_asset_quality_report()["ok"]


def test_corrupt_primary_and_metadata_history_return_unavailable_instead_of_crashing(
    local,
):
    for name in ("latest", "20260803T010000Z", "20260802T030000Z"):
        (local / f"{name}.json").write_text("null")
    assert shots.latest_compositions_screenshot() is None
    assert not shots.compositions_screenshot_asset_quality_report()["ok"]


def test_cli_preserves_reason_when_there_is_no_image(local, monkeypatch):
    from app import cli, reliability_telemetry

    recorder = Mock()
    monkeypatch.setattr(reliability_telemetry, "record_terminal_results", recorder)
    mock = AsyncMock(side_effect=phoenix.PhoenixError("challenge_confirmed", 403))
    monkeypatch.setattr(shots, "scrape_source_with_options", mock)
    with pytest.raises(RuntimeError, match="phoenix_challenge_confirmed"):
        cli._run_pipeline_command_with_telemetry(
            SOURCE,
            lambda: asyncio.run(
                shots.capture_compositions_screenshot(allow_cached_on_failure=True)
            ),
        )
    terminal = recorder.call_args.args[1][0]
    assert terminal["failure_reason_code"] == "access_blocked"
    assert terminal["last_refresh_http_status"] == 403
    assert reliability_telemetry.classify_terminal_status(terminal) == "failed"
    assert mock.await_count == 1


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("kind", ["metadata", "image"])
def test_etag_tracks_the_selected_asset_even_if_all_dataset_dates_are_equal(
    local, monkeypatch, method, kind
):
    from io import BytesIO

    from PIL import Image
    from starlette.testclient import TestClient

    from app import public_cache
    from app.main import app

    monkeypatch.setattr(public_cache, "_latest_dataset_timestamp", lambda: "unchanged")
    client = TestClient(app)
    original = cache(local)
    path = "/api/bg/compositions/screenshot/latest" + (
        "/image" if kind == "image" else ""
    )
    initial = client.get(path)
    assert initial.status_code == 200 and initial.headers["etag"]
    old = {"If-None-Match": initial.headers["etag"]}
    if kind == "image":
        with Image.open(BytesIO(initial.content)) as im:
            im.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(original["image_path"])
    else:
        storage.save_status(
            SOURCE,
            {
                "source_id": SOURCE,
                "fetched_at": DATE,
                "serving_cached_dataset": True,
                "last_refresh_state": "fetch_error",
            },
        )
    changed = client.request(method, path, headers=old)
    assert (
        changed.status_code == 200 and changed.headers["etag"] != old["If-None-Match"]
    )
    assert changed.headers["cache-control"] == "no-cache"
    if method == "HEAD":
        assert not changed.content
    elif kind == "metadata":
        assert changed.json()["serving_cached_asset"] is True
    else:
        assert changed.content != initial.content
        partial = client.get(path, headers={"Range": "bytes=0-31"})
        assert partial.status_code == 206 and partial.content == changed.content[:32]
    current = {"If-None-Match": changed.headers["etag"]}
    same = client.request(method, path, headers=current)
    assert same.status_code == 304 and not same.content
    assert same.headers["etag"] == current["If-None-Match"]
    for p in local.glob("*.json"):
        p.write_text("null")
    missing = client.request(method, path, headers=current)
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store"
    assert "etag" not in missing.headers
