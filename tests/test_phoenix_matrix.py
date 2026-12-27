"""An unavailable transport must stop one matrix refresh, including queued retries."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app import hsguru_meta_matrix as matrix
from app import phoenix_transport as phoenix
from app.firecrawl_backend import FirecrawlScrape
from app.storage import load_baseline, load_status


CACHED_AT = "2026-11-14T04:05:01+00:00"


def published_matrix():
    period = matrix.DEFAULT_PATCH_PERIOD
    slices, current, acquisitions = [], [], []
    for spec in matrix.iter_slice_specs():
        row = dict(
            archetype="Mage", games=123, winrate=50, turns=5,
            duration_minutes=3, popularity=10, climbing_speed=-1,
        )
        slices.append({
            "key": spec.key, "source_url": spec.url, "format": spec.format,
            "rank": spec.rank, "period": spec.period, "coin": spec.coin,
            "fetched_at": CACHED_AT, "backend": "phoenix", "rows": [row],
            "row_counts": {str(n): int(row["games"] >= n) for n in matrix.MIN_GAMES},
            "quality": {"duplicate_rows_merged": 0, "duplicate_groups": []},
        })
        if spec.rank == "all" and spec.period == period and spec.coin == "any_player":
            current.extend(matrix._normalize_current_rows(
                [row], format_name=spec.format, period=period, source_url=spec.url,
            ))
            acquisitions.append({
                "format": spec.format, "source_slice": spec.key, "fetched_at": CACHED_AT,
            })
    return {
        "source_id": matrix.SOURCE_ID, "state": "ok", "fetched_at": CACHED_AT,
        "http_status": 200,
        "data": {"structured": {
            "type": matrix.SOURCE_ID, "schema_version": 9, "fetched_at": CACHED_AT,
            "dimensions": {
                "formats": list(matrix.FORMATS), "periods": list(matrix.PERIODS),
                "ranks": list(matrix.RANKS), "coins": list(matrix.COINS),
                "min_games": list(matrix.MIN_GAMES),
            },
            "slices": slices, "base_slice_count": len(slices),
            "fresh_base_slice_count": len(slices), "cached_base_slice_count": 0,
            "logical_slice_count": len(slices) * len(matrix.MIN_GAMES),
            "reused_base_slice_count": 0, "scheduled_economy": {"active": True},
            "current_catalog": {
                "criteria": {"period": period, "rank": "all", "minimum_games": 10,
                             "formats": list(matrix.FORMATS)},
                "total_archetypes": len(current), "archetypes": current,
                "acquisition": acquisitions,
            },
            "quality": {"cached_slices": 0, "cached_current_formats": [], "errors": []},
        }},
    }


@pytest.fixture
def isolated_matrix(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "not-a-live-socket"))
    monkeypatch.setenv("HS_SCRAPE_DO_ECONOMY", "true")
    monkeypatch.setattr(
        matrix, "resolve_current_hsguru_period", lambda _: "patch_37.2.2"
    )
    monkeypatch.setattr(
        matrix, "resolve_current_patch_period", lambda _: "patch_37.2.2"
    )
    monkeypatch.setattr(matrix, "enrich_current_rows_with_cached_decks", Mock())
    monkeypatch.setattr(matrix, "_record_current_history", Mock())
    cached = published_matrix()
    monkeypatch.setattr(matrix, "load_dataset", lambda _: cached)
    monkeypatch.setattr(matrix, "save_dataset", Mock())
    monkeypatch.setattr(matrix, "hsguru_firecrawl_headers", lambda: {})
    monkeypatch.setattr(
        matrix,
        "scrape_source_with_options",
        AsyncMock(side_effect=AssertionError("unexpected scrape")),
    )
    yield
    matrix.save_dataset.assert_not_called()
    matrix._record_current_history.assert_not_called()


def discover():
    return AsyncMock(
        return_value=("patch_37.2.2", {"selected_patch_period": "patch_37.2.2"})
    )


def assert_preserved(result, reason, failure):
    assert not result["ok"] and not result["published"] and not result["complete"]
    assert result["serving_cached_dataset"] and not result["timed_out"]
    assert result["stop_reason"] == reason
    assert result["failure_reason_code"] == failure
    assert not result["fresh_base_slices"]
    assert len(result["errors"]) == 1
    status = load_status(matrix.SOURCE_ID)
    assert status["fetched_at"] == result["fetched_at"] == CACHED_AT
    assert status["last_refresh_at"] != CACHED_AT
    assert status["last_refresh_state"] == result["state"] == "fetch_error"
    assert status["effective_state"] == "ok_cached"
    assert status["stop_reason"] == result["stop_reason"]
    assert not status["fresh_candidate_published"] and not status["published"]


@pytest.mark.parametrize("scheduled", [False, True])
def test_stop_during_discovery_never_starts_matrix_or_replaces_checkpoint(
    isolated_matrix, scheduled
):
    matrix.save_baseline(
        matrix.SOURCE_ID, matrix.CHECKPOINT_LABEL, {"marker": "prior-progress"}
    )
    matrix.scrape_source_with_options.side_effect = phoenix.PhoenixError("paused", 429)
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            concurrency=5,
            attempts=1,
            scheduled=scheduled,
        )
    )
    assert matrix.scrape_source_with_options.await_count == 1
    assert_preserved(result, "phoenix_paused", "rate_limited")
    assert result["retryable"] is False
    assert load_baseline(matrix.SOURCE_ID, matrix.CHECKPOINT_LABEL) == {
        "marker": "prior-progress"
    }


@pytest.mark.parametrize(
    ("cause", "code", "reason", "failure", "retry"),
    [
        ("access_denied", 403, "phoenix_access_denied", "access_blocked", False),
        ("daily_limit", 429, "phoenix_daily_limit", "rate_limited", False),
        ("paused", 429, "phoenix_paused", "rate_limited", False),
        ("upstream", 429, "phoenix_rate_limited", "rate_limited", False),
        ("overloaded", 503, "phoenix_overloaded", "unavailable", True),
        ("FileNotFoundError", 0, "phoenix_FileNotFoundError", "transport", True),
    ],
)
def test_stop_on_first_refusal_during_matrix(
    isolated_matrix, cause, code, reason, failure, retry
):
    calls = []

    async def scrape(spec):
        calls.append(spec.key)
        await asyncio.sleep(0)
        raise phoenix.PhoenixError(cause, code)

    current = AsyncMock()
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            scheduled=False,
            concurrency=5,
            attempts=3,
            discover_patch=discover(),
            scrape=scrape,
            scrape_current=current,
        )
    )
    assert len(calls) == 1
    current.assert_not_awaited()
    assert_preserved(result, reason, failure)
    assert result["retryable"] is retry
    progress = result["job_run"]["progress"]
    assert progress["total_slices"] >= 400
    assert progress["failed_slices"] == progress["started_slices"] == 1
    assert progress["skipped_slices"] == progress["total_slices"] - 1


def test_first_refusal_in_current_catalog_stops_second_format(
    isolated_matrix, monkeypatch
):
    real_specs = matrix.iter_slice_specs
    monkeypatch.setattr(matrix, "iter_slice_specs", lambda periods:
                        real_specs(periods) if tuple(periods) == matrix.PERIODS else ())
    current = AsyncMock(side_effect=phoenix.PhoenixError("access_denied", 403))
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            scheduled=False,
            concurrency=5,
            attempts=3,
            discover_patch=discover(),
            scrape_current=current,
        )
    )
    current.assert_awaited_once()
    assert_preserved(result, "phoenix_access_denied", "access_blocked")


def test_dont_discard_already_completed_slices_on_terminal_failure(
    isolated_matrix, monkeypatch
):
    good = FirecrawlScrape(
        html="matrix",
        markdown="",
        screenshot=None,
        metadata={"backend": "phoenix"},
        status_code=200,
        final_url="https://www.hsguru.com/meta",
    )
    monkeypatch.setattr(
        matrix,
        "parse_meta_table",
        lambda _: Mock(
            rows=[{"games": 200, "archetype": "Quest Mage"}],
            duplicate_groups=[],
            duplicate_rows_merged=0,
        ),
    )
    monkeypatch.setattr(matrix, "_critical_slice_regression", lambda **_: None)
    scrape = AsyncMock(side_effect=[good, phoenix.PhoenixError("paused", 429)])
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            scheduled=True,
            concurrency=5,
            attempts=3,
            discover_patch=discover(),
            scrape=scrape,
        )
    )
    assert_preserved(result, "phoenix_paused", "rate_limited")
    assert scrape.await_count == 2
    checkpoint = load_baseline(matrix.SOURCE_ID, matrix.CHECKPOINT_LABEL)
    assert (
        checkpoint["state"] == "in_progress" and len(checkpoint["matrix_slices"]) == 1
    )
    assert (
        checkpoint["matrix_slices"][0]["key"] == scrape.await_args_list[0].args[0].key
    )


def test_scheduled_cli_with_cached_refusal_degrades_without_immediate_retry(
    isolated_matrix,
    monkeypatch,
    capsys,
):
    import json
    from app import cli, parser_control, reliability_telemetry

    monkeypatch.setattr(parser_control, "is_source_scheduled_enabled", lambda _: True)
    telemetry = Mock()
    monkeypatch.setattr(reliability_telemetry, "record_terminal_results", telemetry)
    matrix.scrape_source_with_options.side_effect = phoenix.PhoenixError(
        "access_denied", 403
    )
    code = cli.main(["refresh-hsguru-meta-matrix", "--scheduled", "--concurrency", "5"])
    result = json.loads(capsys.readouterr().out)
    assert code == 10
    assert not result["retryable"] and result["state"] == "fetch_error"
    assert_preserved(result, "phoenix_access_denied", "access_blocked")
    matrix.scrape_source_with_options.assert_awaited_once()
    telemetry.assert_called_once()


def test_no_prior_data_never_produces_a_synthetic_observation(
    isolated_matrix, monkeypatch
):
    monkeypatch.setattr(matrix, "load_dataset", lambda _: None)
    matrix.scrape_source_with_options.side_effect = phoenix.PhoenixError("paused", 429)
    result = asyncio.run(matrix.refresh_hsguru_meta_matrix(scheduled=True))
    assert not result["serving_cached_dataset"] and result["fetched_at"] is None
    status = load_status(matrix.SOURCE_ID)
    assert status["state"] == "fetch_error" and status["fetched_at"] is None
    assert not status["fresh_candidate_published"]
    matrix.scrape_source_with_options.assert_awaited_once()


def test_cancellation_keeps_progress_without_starting_another_slice(isolated_matrix):
    scrape = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            matrix.refresh_hsguru_meta_matrix(
                scheduled=True,
                concurrency=5,
                attempts=3,
                scrape=scrape,
                discover_patch=discover(),
            )
        )
    scrape.assert_awaited_once()
    checkpoint = load_baseline(matrix.SOURCE_ID, matrix.CHECKPOINT_LABEL)
    assert checkpoint["state"] == "in_progress"
    assert not checkpoint["matrix_slices"]


def test_nonterminal_parse_error_is_not_a_host_stop(isolated_matrix, monkeypatch):
    specs = matrix.iter_slice_specs(("past_week",))[:3]
    real_specs = matrix.iter_slice_specs
    monkeypatch.setattr(matrix, "iter_slice_specs", lambda periods:
                        real_specs(periods) if tuple(periods) == matrix.PERIODS else specs)
    scrape = AsyncMock(
        side_effect=[RuntimeError("parse issue"), phoenix.PhoenixError("paused", 429)]
    )
    result = asyncio.run(
        matrix.refresh_hsguru_meta_matrix(
            scheduled=False,
            concurrency=5,
            attempts=1,
            scrape=scrape,
            discover_patch=discover(),
        )
    )
    assert scrape.await_count == 2
    assert result["job_run"]["progress"]["failed_slices"] == 2
    assert_preserved(result, "phoenix_paused", "rate_limited")

@pytest.mark.parametrize(
    "damage", [
        "wrong_source", "partial", "undated", "future", "different_clock", "wrong_type",
        "wrong_rank", "missing_format", "missing_slice", "duplicate_slice", "missing_period",
        "missing_catalog", "bad_catalog", "wrong_total", "bad_counter", "bad_winrate",
        "not_a_dataset", "invalid_json", "stale_fallback", "missing_rows", "empty",
    ],
)
def test_refusal_does_not_promote_a_bad_cache(isolated_matrix, monkeypatch, damage):
    data = matrix.load_dataset(matrix.SOURCE_ID)
    structured = data["data"]["structured"]
    slices = structured["slices"]
    if damage == "wrong_source":
        data["source_id"] = "hsguru_brawl"
    elif damage == "partial":
        data["state"] = "partial"
    elif damage == "undated":
        data["fetched_at"] = structured["fetched_at"] = "2026-01-01"
    elif damage == "future":
        data["fetched_at"] = structured["fetched_at"] = "2099-01-01T00:00:00Z"
    elif damage == "different_clock":
        structured["fetched_at"] = "2026-01-01T00:00:00Z"
    elif damage == "wrong_type":
        structured["type"] = "hsguru_matchups"
    elif damage == "wrong_rank":
        slices[0]["rank"] = "wrong"
    elif damage == "missing_format":
        structured["dimensions"]["formats"] = ["standard"]
    elif damage == "missing_slice":
        slices.pop()
    elif damage == "duplicate_slice":
        slices[0] = slices[1]
    elif damage == "missing_period":
        structured["dimensions"]["periods"].pop()
    elif damage == "missing_catalog":
        structured.pop("current_catalog")
    elif damage == "bad_catalog":
        structured["current_catalog"]["archetypes"][1]["games"] = -1
    elif damage == "wrong_total":
        structured["logical_slice_count"] = 1
    elif damage == "bad_counter":
        slices[0]["rows"][0]["games"] = True
    elif damage == "bad_winrate":
        slices[0]["rows"][0]["winrate"] = 999
    elif damage == "stale_fallback":
        slices[0]["quality"]["serving_cached_slice"] = True
    elif damage == "missing_rows":
        slices[0].pop("rows")
    elif damage == "empty":
        data = {"data": {}}
    elif damage == "not_a_dataset":
        data = ["invalid"]
    read = Mock(return_value=data)
    if damage == "invalid_json":
        read.side_effect = ValueError("unreadable matrix")
    monkeypatch.setattr(matrix, "load_dataset", read)
    discover_patch = AsyncMock(side_effect=phoenix.PhoenixError("access_denied", 403))
    result = asyncio.run(matrix.refresh_hsguru_meta_matrix(
        scheduled=True, discover_patch=discover_patch,
    ))
    discover_patch.assert_awaited_once_with(None)
    assert not result["serving_cached_dataset"] and result["fetched_at"] is None
    status = load_status(matrix.SOURCE_ID)
    assert status["state"] == "fetch_error" and status["fetched_at"] is None
    assert status["base_slices"] == status["rows_total"] == 0
    assert not status["serving_cached_dataset"] and not status["fresh_candidate_published"]
    assert status["failure_reason_code"] == "access_blocked"


def test_matrix_timeout_rejects_an_invalid_cache(isolated_matrix, monkeypatch):
    monkeypatch.setattr(matrix, "load_dataset", Mock(side_effect=ValueError("truncated")))
    run = matrix.JobRunContext.start(timeout_seconds=1, total_slices=1)
    result = matrix._hard_timeout_outcome(run)
    assert result["timed_out"] and not result["serving_cached_dataset"]
    assert result["fetched_at"] is None
    assert not load_status(matrix.SOURCE_ID)["serving_cached_dataset"]


def test_scheduled_cli_with_invalid_cache_fails(isolated_matrix, monkeypatch, capsys):
    import json
    from app import cli, parser_control, reliability_telemetry

    monkeypatch.setattr(parser_control, "is_source_scheduled_enabled", lambda _: True)
    monkeypatch.setattr(reliability_telemetry, "record_terminal_results", Mock())
    monkeypatch.setattr(matrix, "load_dataset", lambda _: {"data": {}})
    matrix.scrape_source_with_options.side_effect = phoenix.PhoenixError("access_denied", 403)
    code = cli.main(["refresh-hsguru-meta-matrix", "--scheduled"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert not result["serving_cached_dataset"] and not result["published"]


def test_published_matrix_checks_every_observation_inside_the_release_window():
    from datetime import UTC, datetime, timedelta

    cached = published_matrix()
    data = cached["data"]["structured"]
    item = next(i for i in data["slices"] if i["period"] == "past_week")
    at = datetime.fromisoformat(CACHED_AT)
    earlier = at - timedelta(hours=12)
    item["quality"]["reused_by_cadence"] = True
    item["fetched_at"] = earlier.isoformat()
    data["fresh_base_slice_count"] -= 1
    data["reused_base_slice_count"] += 1
    check = matrix.valid_published_matrix
    assert check(cached, now=at, captured_since=earlier)
    assert not check(cached, now=at, captured_since=earlier + timedelta(seconds=1))
    assert check(cached, now=at+timedelta(days=2))
    assert not check(cached, now=at+timedelta(days=2), captured_since=earlier)
    item["fetched_at"] = (at + timedelta(seconds=1)).isoformat()
    assert not check(cached, now=at)
    item["fetched_at"] = "2026-01-01T04:05:01"
    assert not check(cached, now=at)
    item["fetched_at"] = earlier.astimezone(UTC).isoformat()
    data["reused_base_slice_count"] += 1
    assert not check(cached, now=at)


@pytest.mark.parametrize("damage", ["wrong_clock", "wrong_join", "no_period", "bool_count", "nonfinite"])
def test_invalid_publication_details_are_not_reusable(damage):
    from datetime import datetime

    cached = published_matrix()
    data = cached["data"]["structured"]
    if damage == "wrong_clock":
        data["current_catalog"]["acquisition"][1]["fetched_at"] = "2025-01-01T00:00:00Z"
    elif damage == "wrong_join":
        data["current_catalog"]["acquisition"][1]["source_slice"] = data["slices"][0]["key"]
    elif damage == "no_period":
        data["current_catalog"]["criteria"].pop("period")
    elif damage == "bool_count":
        data["reused_base_slice_count"] = False
    elif damage == "nonfinite":
        data["slices"][0]["rows"][0]["climbing_speed"] = float("inf")
    assert not matrix.valid_published_matrix(cached, now=datetime.fromisoformat(CACHED_AT))


@pytest.fixture
def matrix_views(isolated_matrix, monkeypatch):
    import json
    from app import storage
    from app.routers import hsguru_meta as api

    dataset = matrix.load_dataset(matrix.SOURCE_ID)
    path = storage.dataset_path(matrix.SOURCE_ID)
    path.write_text(json.dumps(dataset))
    # The acquisition fixture supplies a static document. Readers must
    # exercise the physical replacements in the temporary publication.
    monkeypatch.setattr(matrix, "load_dataset", storage.load_dataset)
    assert matrix.phoenix.enabled()

    def meta():
        return api.hsguru_meta(
            format_name="standard", rank="all", period="past_day", coin="any_player", min_games=10,
        )

    def catalog():
        return api.hsguru_current_archetypes(
            format_name="all", period=None, q=None, min_games=10, has_decks=None,
            sort="games", order="desc", limit=20, offset=0,
        )
    return path, meta, catalog


def test_meta_and_archetypes_recheck_status_without_reloading_rows(matrix_views, monkeypatch):
    from app import storage

    path, meta, catalog = matrix_views
    load = Mock(wraps=matrix.load_dataset)
    monkeypatch.setattr(matrix, "load_dataset", load)
    sid = matrix.SOURCE_ID
    good = {
        "source_id": sid, "state": "ok", "last_refresh_state": "ok",
        "fetched_at": CACHED_AT, "published": True, "fresh_candidate_published": True,
    }
    storage.save_status(sid, good)
    for endpoint in (meta, catalog):
        status = endpoint()["meta"]
        assert status["fresh_candidate_published"] and not status["serving_cached_dataset"]
    storage.save_status(sid, {**good, "fresh_candidate_published": False})
    assert not meta()["meta"]["fresh_candidate_published"]
    storage.save_status(sid, {
        **good, "serving_cached_dataset": True, "last_refresh_state": "fetch_error",
        "failure_reason_code": "access_blocked",
    })
    for endpoint in (meta, catalog):
        status = endpoint()["meta"]
        assert status["cached_after_failure"] and status["serving_cached_dataset"]
        assert not status["fresh_candidate_published"]
        assert status["fetched_at"] == CACHED_AT
    storage.save_status(sid, {**good, "source_id": "unrelated"})
    assert not meta()["meta"]["fresh_candidate_published"]
    storage.save_status(sid, {**good, "fetched_at": "2026-01-01T00:00:00Z"})
    assert not catalog()["meta"]["fresh_candidate_published"]
    storage.status_path(sid).write_text("{")
    assert not meta()["meta"]["fresh_candidate_published"]
    assert path.is_file() and load.call_count == 1


def test_readers_do_not_reuse_invalidated_generation(matrix_views):
    import os
    from fastapi import HTTPException

    path, meta, catalog = matrix_views
    before = path.stat()
    rows = meta()["data"]["items"]
    assert rows[0]["archetype"] == "Mage"
    rows[0]["archetype"] = "Client modified"
    assert meta()["data"]["items"][0]["archetype"] == "Mage"
    new = path.with_suffix(".tmp")
    new.write_text(path.read_text().replace("Mage", "Test"))
    os.utime(new, ns=(before.st_atime_ns, before.st_mtime_ns))
    new.replace(path)
    assert path.stat().st_size == before.st_size
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert meta()["data"]["items"][0]["archetype"] == "Test"
    assert catalog()["data"][0]["archetype"] == "Test"
    for content in ('{"state":"ok","data":{}}', '{', '[]'):
        path.write_text(content)
        for endpoint in (meta, catalog):
            with pytest.raises(HTTPException) as exc:
                endpoint()
            assert exc.value.status_code == 503
    path.unlink()
    with pytest.raises(HTTPException) as exc:
        meta()
    assert exc.value.status_code == 503


def test_concurrent_matrix_readers_share_one_parse(matrix_views, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import time

    _, meta, catalog = matrix_views
    real = matrix.load_dataset

    def slow(*args):
        time.sleep(0.01)
        return real(*args)

    load = Mock(side_effect=slow)
    monkeypatch.setattr(matrix, "load_dataset", load)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda fn: fn()["meta"]["count"], [meta, catalog] * 3))
    assert results == [1, 2] * 3
    assert load.call_count == 1


def test_raw_matrix_etag_tracks_same_date_replacements_and_corruption(matrix_views, monkeypatch):
    import os
    from starlette.testclient import TestClient
    from app.main import app
    from app import main

    client = TestClient(app, raise_server_exceptions=False)
    path, meta, _ = matrix_views
    before = path.stat()
    url = "/datasets/hsguru_meta_matrix"
    initial = client.get(url)
    assert initial.status_code == 200 and initial.headers.get("etag")
    headers = {"If-None-Match": initial.headers["etag"]}
    assert client.get(url, headers=headers).status_code == 304
    data = initial.json()
    assert data["fetched_at"] == CACHED_AT
    assert meta()["data"]["items"][0]["archetype"] == "Mage"
    new = path.with_suffix(".tmp")
    new.write_text(path.read_text().replace("Mage", "Test"))
    os.utime(new, ns=(before.st_atime_ns, before.st_mtime_ns))
    new.replace(path)
    updated = client.get(url, headers=headers)
    assert updated.status_code == 200
    assert updated.json()["data"]["structured"]["slices"][0]["rows"][0]["archetype"] == "Test"
    assert updated.headers["etag"] != initial.headers["etag"]
    assert updated.json()["fetched_at"] == CACHED_AT
    headers = {"If-None-Match": updated.headers["etag"]}
    # A conditional hit should skip serialization of a full 50 MB response.
    monkeypatch.setattr(main, "public_dataset_payload", Mock(side_effect=AssertionError("full response")))
    for method in (client.get, client.head):
        hit = method(url, headers=headers)
        assert hit.status_code == 304 and hit.content == b""
        assert hit.headers["etag"] == updated.headers["etag"]
    main.public_dataset_payload.assert_not_called()
    for bad in ('{"source_id":"hsguru_meta_matrix","data":{}}', '{', '[]'):
        path.write_text(bad)
        failed = client.get(url, headers=headers)
        assert failed.status_code == 503
        assert "no-store" in failed.headers["Cache-Control"]
        assert "etag" not in failed.headers


def test_raw_matrix_never_serves_an_unvalidated_or_provisional_snapshot(matrix_views):
    import json
    from starlette.testclient import TestClient
    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    path, _, _ = matrix_views
    data = json.loads(path.read_text())
    url = "/datasets/hsguru_meta_matrix"
    for bad in ({}, ["bogus"], {"source_id": matrix.SOURCE_ID, "data": {}}):
        path.write_text(json.dumps(bad))
        assert client.get(url).status_code == 503
    data["data"]["structured"]["provisional"] = True
    path.write_text(json.dumps(data))
    assert client.get(url).status_code == 503


def test_corrupt_matrix_cannot_break_unrelated_cache_keys(matrix_views):
    from app.public_cache import _dataset_timestamp, _latest_dataset_timestamp

    path, _, _ = matrix_views
    path.write_text('["invalid"]')
    assert _dataset_timestamp(matrix.SOURCE_ID) is None
    assert isinstance(_latest_dataset_timestamp(), (str, type(None)))


def test_matrix_readers_respect_a_disabled_source(matrix_views, monkeypatch):
    from fastapi import HTTPException
    from app import config

    _, meta, catalog = matrix_views
    assert meta()["meta"]["count"] == 1
    monkeypatch.setattr(config, "source_operationally_enabled", lambda _: False)
    for endpoint in (meta, catalog):
        with pytest.raises(HTTPException) as exc:
            endpoint()
        assert exc.value.status_code == 503


def test_period_resolution_shares_current_validated_generation(
    matrix_views, monkeypatch
):
    import json
    from app import hsguru_mulligan as m
    from app.routers import hsguru_meta as api

    path, meta, catalog = matrix_views
    data = json.loads(path.read_text())
    expected = data["data"]["structured"]["current_catalog"]["criteria"]["period"]
    read = Mock(wraps=matrix.load_dataset)
    for module in (api, matrix, m):
        monkeypatch.setattr(module, "load_dataset", read)
    assert m.current_period() == expected
    meta()
    catalog()
    assert m.current_period() == expected
    assert read.call_count == 1

    # An intact period string in a structurally broken matrix is not evidence.
    data["data"]["structured"]["slices"] = []
    path.write_text(json.dumps(data))
    assert m.current_period() is None
    path.write_text("{")
    assert m.current_period() is None
    path.unlink()
    assert m.current_period() is None
