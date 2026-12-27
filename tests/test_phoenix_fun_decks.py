"""An upstream refusal is not another observation of a generated HSGuru deck."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app import cli, hsguru_decks, storage
from app import fun_decks as fun
from app.source_state import SourceState

NOW = datetime(2026, 12, 27, 7, 45, tzinfo=UTC)
LAST = (NOW - timedelta(hours=2)).isoformat()
OLD = (NOW - timedelta(days=4)).isoformat()
STREAM = fun.CANDIDATE_SOURCE_IDS[0]
SOURCE = fun.SOURCE_ID
STANDARD = "hsguru_deck_catalog_standard_all"
WILD = "hsguru_deck_catalog_wild_all"


class AtRefresh(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz or UTC)


def write(source, dataset):
    path = storage.dataset_path(source)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dataset))


def failed(reason="phoenix_browser_access_pause"):
    path = storage.status_path(STREAM)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "source_id": STREAM,
                "fetched_at": OLD,
                "state": "ok",
                "serving_cached_dataset": True,
                "last_refresh_state": "fetch_error",
                "last_refresh_at": (NOW - timedelta(minutes=2)).isoformat(),
                "last_refresh_failure_reason_code": "access_blocked",
                "last_refresh_stop_reason": reason,
            }
        )
    )


def column(kind="standard", stamp=OLD):
    return {
        "state": "ok",
        "source_id": STANDARD if kind == "standard" else WILD,
        "fetched_at": stamp,
        "period": "current",
        "data": [
            {
                "format": kind,
                "deck_code": "abc",
                "games": 65,
                "title": "fixture",
                "win_rate": 53,
            }
        ],
    }


def publication():
    return {
        "source_id": SOURCE,
        "state": "ok",
        "fetched_at": LAST,
        "data": {
            "source_id": SOURCE,
            "structured": {
                "type": SOURCE,
                "detector_version": fun.DETECTOR_VERSION,
                "rows": [
                    {
                        "format": "Standard",
                        "deck_code": "fixture",
                        "fun_score": 1.1,
                        "last_seen_at": LAST,
                        "first_seen_at": LAST,
                    }
                ],
                "filters": {"format_focus": "standard"},
            },
        },
    }


@pytest.fixture(autouse=True)
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "unused.sock"))
    monkeypatch.setattr(fun, "datetime", AtRefresh)
    monkeypatch.setattr(hsguru_decks, "datetime", AtRefresh)
    monkeypatch.setattr(hsguru_decks, "current_hsguru_deck_period", lambda: "current")
    monkeypatch.setattr(hsguru_decks, "_current_deck_period", lambda: "current")
    monkeypatch.setattr(hsguru_decks, "_catalog_memory", {})
    monkeypatch.setattr(fun, "save_status", Mock())
    write(SOURCE, publication())
    failed()
    write(STANDARD, column())
    write(WILD, column("wild"))
    write(
        STREAM,
        {
            "source_id": STREAM,
            "state": "ok",
            "fetched_at": OLD,
            "data": {"structured": {"rows": []}},
        },
    )
    expensive = Mock(side_effect=AssertionError("expensive rebuild attempted"))
    monkeypatch.setattr(fun, "compute_fun_decks", expensive)
    return expensive


@pytest.mark.parametrize(
    "reason",
    [
        "phoenix_browser_access_pause",
        "phoenix_challenge_confirmed",
        "phoenix_access_denied",
    ],
)
@pytest.mark.parametrize("scheduled", [True, False])
def test_old_inputs_do_not_republish_after_a_refusal(world, scheduled, reason):
    failed(reason)
    before = storage.dataset_path(SOURCE).read_bytes()
    result = fun.refresh_fun_decks(scheduled=scheduled, format_focus="standard")
    assert result["ok"] is False and result["published"] is False
    assert result["state"] == SourceState.FETCH_ERROR
    assert result["serving_cached_dataset"] and result["fun_retained"] == 1
    assert result["failure_reason_code"] == "access_blocked"
    assert result["fetched_at"] == LAST and result["last_refresh_at"] == NOW.isoformat()
    assert result["fun_fresh"] == 0 and result["fresh_candidate_published"] is False
    assert (
        result.get("http_status") is None
        and result.get("last_refresh_http_status") is None
    )
    status = fun.save_status.call_args.args[1]
    assert status["rows_total"] == status["rows"] == 1
    assert status["fetched_at"] == LAST and status["serving_cached_dataset"] is True
    assert storage.dataset_path(SOURCE).read_bytes() == before
    world.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("state", "pending"),
        ("source_id", "other"),
        ("fetched_at", "broken"),
        ("fetched_at", "2026-12-27T06:00:00"),
        ("fetched_at", (NOW + timedelta(seconds=1)).isoformat()),
        ("type", "other"),
        ("detector_version", "unknown"),
        ("rows", []),
        ("rows", [{}]),
        ("rows", [{"deck_code": "", "fun_score": 1}]),
        ("rows", [{"deck_code": "str", "fun_score": True}]),
    ],
)
def test_unusable_cached_copy_never_gives_a_degraded_success(world, field, value):
    data = publication()
    if field in data:
        data[field] = value
    else:
        data["data"]["structured"][field] = value
    write(SOURCE, data)
    result = fun.refresh_fun_decks(scheduled=True, format_focus="standard")
    assert result["serving_cached_dataset"] is False
    assert result["fetched_at"] is None and result["fun_retained"] == 0
    assert not result["published"] and not result["ok"]
    assert storage.load_dataset(SOURCE) == data


def test_missing_publication_stays_missing_after_a_refusal(world):
    storage.dataset_path(SOURCE).unlink()
    result = fun.refresh_fun_decks(scheduled=True)
    assert not result["serving_cached_dataset"] and not result["published"]
    assert not storage.dataset_path(SOURCE).exists()


@pytest.mark.parametrize(
    "damage",
    [
        "other_format",
        "bad_date",
        "future",
        "wrong_period",
        "empty",
        "wrong_origin",
        "no_deck",
        "same_time",
    ],
)
def test_newer_but_unusable_or_unrelated_catalog_not_enough(world, damage):
    fresh = (NOW - timedelta(minutes=5)).isoformat()
    catalog = column("standard", fresh)
    if damage == "other_format":
        write(WILD, column("wild", fresh))
    else:
        if damage == "bad_date":
            catalog["fetched_at"] = "not a date"
        if damage == "future":
            catalog["fetched_at"] = (NOW + timedelta(minutes=4)).isoformat()
        if damage == "wrong_period":
            catalog["period"] = "other"
        if damage == "empty":
            catalog["data"] = []
        if damage == "wrong_origin":
            catalog["source_id"] = WILD
        if damage == "no_deck":
            catalog["data"] = [{"format": "standard"}]
        if damage == "same_time":
            catalog["fetched_at"] = LAST
        write(STANDARD, catalog)
    assert fun.refresh_fun_decks(scheduled=True, format_focus="standard")[
        "serving_cached_dataset"
    ]


@pytest.mark.parametrize(
    "change", ["recovered", "updated_catalog", "all_formats", "legacy"]
)
def test_fresh_inputs_or_unaffected_mode_reach_detector(world, change, monkeypatch):
    focus = "standard"
    if change == "recovered":
        storage.status_path(STREAM).write_text(
            '{"state":"ok","last_refresh_state":"ok"}'
        )
    if change == "legacy":
        monkeypatch.delenv("HS_PHOENIX_SOCKET")
    if change == "updated_catalog":
        write(STANDARD, column(stamp=(NOW - timedelta(minutes=12)).isoformat()))
    if change == "all_formats":
        write(WILD, column("wild", (NOW - timedelta(minutes=12)).isoformat()))
        focus = None
    with pytest.raises(AssertionError, match="expensive rebuild attempted"):
        fun.refresh_fun_decks(scheduled=True, format_focus=focus)
    world.assert_called_once()


@pytest.mark.parametrize(
    "warm,scheduled,expected", [(True, True, 10), (False, True, 1), (True, False, 1)]
)
def test_cli_exits_and_no_fresh_telemetry(
    world, monkeypatch, warm, scheduled, expected
):
    import app.parser_control as control
    import app.reliability_telemetry as rt

    if not warm:
        storage.dataset_path(SOURCE).unlink()
    monkeypatch.setattr(control, "is_source_scheduled_enabled", lambda *a: True)
    terminal = Mock()
    monkeypatch.setattr(rt, "record_terminal_results", terminal)
    assert (
        cli.main(
            [
                "refresh-fun-decks",
                "--format",
                "standard",
                *(["--scheduled"] if scheduled else []),
            ]
        )
        == expected
    )
    result = terminal.call_args.args[1][0]
    assert result["failure_reason_code"] == "access_blocked"
    assert result["state"] == SourceState.FETCH_ERROR
    assert result["serving_cached_dataset"] == warm and not result["published"]


@pytest.mark.parametrize(
    "when", [None, "2026-12-27T06:00:00", "bad", "2026-12-27T11:00:00Z"]
)
def test_bad_history_clock_cannot_crash_or_prolong_retention(when):
    previous = {"deck_code": "abc", "format": "Standard", "last_seen_at": when}
    assert not fun._merge_history([previous], [], retention_hours=168, now=NOW)


def test_empty_or_expired_inputs_cannot_clear_the_usable_dataset(world, monkeypatch):
    storage.status_path(STREAM).write_text('{"state":"ok","last_refresh_state":"ok"}')
    before = storage.dataset_path(SOURCE).read_bytes()
    empty = fun.FunDecksRun(
        focus="standard",
        seen_at=NOW.isoformat(),
        index=fun.CatalogIndex([]),
        candidates=[],
        scored=[],
        fresh=[],
        published=[],
    )
    monkeypatch.setattr(fun, "compute_fun_decks", Mock(return_value=empty))
    result = fun.refresh_fun_decks(scheduled=True, format_focus="standard")
    assert (
        result["failure_reason_code"] == "unavailable"
        and not result["published"]
        and not result["ok"]
    )
    assert result["serving_cached_dataset"] and result["fun_retained"] == 1
    assert storage.dataset_path(SOURCE).read_bytes() == before


def test_invalid_cache_cannot_be_used_as_success_while_parent_is_blocked(world):
    storage.dataset_path(SOURCE).write_text("{")
    result = fun.refresh_fun_decks(scheduled=True)
    assert not result["published"] and not result["serving_cached_dataset"]


def test_cached_data_must_cover_the_requested_format(world):
    data = publication()
    data["data"]["structured"]["rows"][0]["format"] = "Wild"
    write(SOURCE, data)
    result = fun.refresh_fun_decks(scheduled=True, format_focus="standard")
    assert not result["serving_cached_dataset"] and not result["published"]
    assert storage.load_dataset(SOURCE) == data


def test_historical_rows_do_not_make_a_later_unrelated_source_look_new(world):
    failed("phoenix_challenge_confirmed")
    stored = publication()
    stored["fetched_at"] = NOW.isoformat()
    write(SOURCE, stored)
    write(STANDARD, column(stamp=(NOW - timedelta(days=1)).isoformat()))
    status = fun.refresh_fun_decks(scheduled=True, format_focus="standard")
    assert status["fun_fresh"] == 0 and not status["published"]
