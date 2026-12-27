"""Esports snapshots have independent data dates but share the same source pause."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app import cli, parser_control
from app import hsguru_esports as events
from app import phoenix_transport as phoenix
from app import reliability_telemetry as metrics
from app.storage import dataset_path, load_status, write_json

OLD = "2026-09-11T00:00:00+00:00"
KEYS = events.SOURCE_IDS
CMD = "refresh-hsguru-esports"
LABELS = dict(zip(KEYS, ("tournaments", "points", "legacy"), strict=True))


def publication(source_id, stamp=OLD, *, empty=False):
    data = {"type": source_id, "fetched_at": stamp, "missing": []}
    players = (
        [] if empty else [{"rank": i, "player": {"name": "Fixture"}} for i in [1, 2]]
    )
    if source_id == events.TOURNAMENTS_SOURCE_ID:
        data["tournaments"] = [
            {"tournament_id": str(i), "name": "Cup"} for i in range(len(players))
        ]
    elif source_id == events.POINTS_SOURCE_ID:
        data["seasons"] = [
            {"season": "2026", "leaderboard": "STD", "rows": players},
            {"season": "2026", "leaderboard": "BG_LL", "rows": []},
        ]
    else:
        data.update(mt_stats={"rows": players}, qualifier_stats=[], mt_points=[])
    return {
        "source_id": source_id,
        "state": "ok",
        "fetched_at": stamp,
        "data": {"structured": data},
    }


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    monkeypatch.setattr(phoenix, "_pauses", {})
    monkeypatch.setattr(phoenix.provider_usage, "record_call", Mock())
    request = Mock(
        return_value={
            "status": 403,
            "error": "challenge_confirmed",
            "upstream_status": 403,
        }
    )
    monkeypatch.setattr(phoenix, "_exchange", request)
    monkeypatch.setattr(parser_control, "is_source_scheduled_enabled", lambda _: True)
    terminal = Mock()
    monkeypatch.setattr(metrics, "record_terminal_results", terminal)
    return request, terminal


@pytest.mark.parametrize("scheduled,code", [(True, 10), (False, 1)])
@pytest.mark.parametrize(
    "order",
    [(), ("legacy", "points", "tournaments"), ("points", "legacy", "tournaments")],
)
def test_one_stop_for_entire_run_preserves_each_dataset(
    local, capsys, scheduled, code, order
):
    request, terminal = local
    for key in KEYS:
        write_json(dataset_path(key), publication(key))
    before = {k: dataset_path(k).read_bytes() for k in KEYS}
    args = [CMD] + (["--scheduled"] if scheduled else [])
    for part in order:
        args.extend(["--part", part])
    assert cli.main(args) == code
    result = json.loads(capsys.readouterr().out)
    request.assert_called_once()
    assert terminal.call_count == 3
    assert set(result) == set(KEYS)
    assert sum(v["acquisition"]["pages_failed"] for v in result.values()) == 1
    assert all(v["acquisition"]["scrape_do_credits"] == 0 for v in result.values())
    for call in terminal.call_args_list:
        seen = call.args[1][0]
        key = seen["source_id"]
        assert metrics.classify_terminal_status(seen) == "lkg_served"
        assert (
            not result[key]["published"]
            and not result[key]["ok"]
            and result[key]["rows"] == 0
        )
        for item in (seen, result[key], load_status(key)):
            assert item["rows_total"] == 2 and item["serving_cached_dataset"] is True
            assert (
                item["fetched_at"] == OLD
                and item["failure_reason_code"] == "access_blocked"
            )
        assert before[key] == dataset_path(key).read_bytes()


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "malformed",
        "empty",
        "wrong",
        "future",
        "wrong_state",
        "inconsistent",
        "bad_item",
    ],
)
def test_failed_read_requires_a_valid_previous_table(local, capsys, key, fault):
    request, terminal = local
    path = dataset_path(key)
    data = publication(key, empty=fault == "empty")
    if fault == "future":
        data = publication(key, (datetime.now(UTC) + timedelta(days=2)).isoformat())
    if fault == "wrong":
        data["data"]["structured"]["type"] = "another"
    if fault == "wrong_state":
        data["state"] = "partial"
    if fault == "inconsistent":
        data["data"]["structured"]["fetched_at"] = OLD[:10]
    if fault == "bad_item":
        data["data"]["structured"].update(
            tournaments=[{}], seasons=[{"rows": [3]}], mt_stats={"rows": [{}]}
        )
    if fault == "malformed":
        path.write_text("{", encoding="utf-8")
    elif fault != "none":
        write_json(path, data)
    before = path.read_bytes() if path.exists() else None
    assert cli.main([CMD, "--scheduled", "--part", LABELS[key]]) == 1
    result = json.loads(capsys.readouterr().out)[key]
    request.assert_called_once()
    observed = terminal.call_args.args[1][0]
    assert metrics.classify_terminal_status(observed) == "failed"
    for item in result, load_status(key), observed:
        assert (
            not item["serving_cached_dataset"]
            and not item["fetched_at"]
            and item["rows_total"] == 0
        )
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.parametrize("warm", [True, False])
def test_a_skipped_legacy_check_cannot_mask_cold_failures(local, capsys, warm):
    key = events.LEGACY_SOURCE_ID
    stamp = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    write_json(dataset_path(key), publication(key, stamp))
    if warm:
        for other in KEYS[:2]:
            write_json(dataset_path(other), publication(other))
    assert cli.main([CMD, "--scheduled"]) == (10 if warm else 1)
    results = json.loads(capsys.readouterr().out)
    assert results[key]["skipped"] and results[key]["fetched_at"] == stamp
    assert results[key]["reason"] == "archive_fresh"
    local[0].assert_called_once()


def test_a_header_without_players_cannot_erase_the_leaderboard(local):
    key = events.POINTS_SOURCE_ID
    path = dataset_path(key)
    write_json(path, publication(key))
    before = path.read_bytes()
    result = events._publish(
        key,
        events.POINTS_URL,
        publication(key, empty=True)["data"]["structured"],
        events.PageReader(key),
    )
    assert (
        not result["ok"]
        and not result["published"]
        and result["serving_cached_dataset"]
    )
    assert result["rows_total"] == 2 and path.read_bytes() == before
    assert result["failure_reason_code"] == "contract"
    local[0].assert_not_called()


def test_valid_weekly_archive_skips_with_original_timestamp(local):
    now = datetime.now(UTC)
    source = events.LEGACY_SOURCE_ID
    stamp = (now - timedelta(hours=2)).isoformat()
    path = dataset_path(source)
    write_json(path, publication(source, stamp))
    assert events.legacy_is_fresh(now)
    assert not events.legacy_is_fresh(now + timedelta(days=7))
    skipped = asyncio.run(events.refresh_hsguru_esports_legacy())
    assert (
        skipped["skipped"]
        and skipped["fetched_at"] == stamp
        and skipped["rows_total"] == 2
    )
    local[0].assert_not_called()


@pytest.mark.parametrize("key", KEYS[1:])
def test_empty_player_objects_are_not_standings(local, key):
    prior = publication(key)
    data = prior["data"]["structured"]
    table = data["seasons"][0] if key == events.POINTS_SOURCE_ID else data["mt_stats"]
    table["rows"] = [{"player": {}}]
    assert events._usable_rows(key, data) == 0
