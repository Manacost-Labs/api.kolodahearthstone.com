"""Exercise public streamer schedules via the configured socket, with offline data only."""

import asyncio
import json
import sqlite3
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from app import cli, parser_control, provider_usage, storage
from app import hsreplay_client as client
from app import hsreplay_streamer_decks as d
from app import phoenix_transport as p
from app.reliability_telemetry import classify_terminal_status
from tests.test_hsreplay_streamer_decks import NOW, _row


def pages():
    return [
        [_row()],
        {"data": [_row(game_type="BGT_RANKED_WILD", fmt="FT_WILD")]},
        [_row(game_type="BGT_TAVERNBRAWL", peak=None, fmt="FT_WILD")],
    ]


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_PHOENIX_SOCKET", str(tmp_path / "offline.sock"))
    monkeypatch.setattr(p, "_pauses", {})
    monkeypatch.setattr(
        p,
        "_replay_account",
        AsyncMock(side_effect=AssertionError("unexpected account call")),
    )
    for name in ("fetch_text_via_flaresolverr", "_fetch_text_via_scrape_do"):
        monkeypatch.setattr(
            client,
            name,
            AsyncMock(side_effect=AssertionError("unexpected legacy call")),
        )
    monkeypatch.setattr(
        d,
        "save_dataset",
        lambda sid, obj: storage.write_json(storage.dataset_path(sid), obj),
    )
    monkeypatch.setattr(
        d,
        "save_status",
        lambda sid, obj: storage.write_json(storage.status_path(sid), obj),
    )
    monkeypatch.setattr(parser_control, "is_source_scheduled_enabled", lambda sid: True)
    ops = []

    def use(values):
        def exchange(request):
            assert request["kind"] == "json"
            i = len(ops)
            ops.append(request)
            v = values[i]
            if isinstance(v, Exception):
                raise v
            if isinstance(v, dict) and "status" in v:
                return v
            return {
                "status": 200,
                "url": request["url"],
                "body": v if isinstance(v, str) else json.dumps(v),
            }

        ops.clear()
        monkeypatch.setattr(p, "_exchange", exchange)
        return ops

    yield use
    p._replay_account.assert_not_awaited()
    client.fetch_text_via_flaresolverr.assert_not_awaited()
    client._fetch_text_via_scrape_do.assert_not_awaited()


def run(local, values, now=NOW):
    operations = local(values)
    result = asyncio.run(d.refresh_hsreplay_streamer_decks(now=now))
    assert [r["url"] for r in operations] == [d.format_url(k) for k in d.FORMATS][
        : len(operations)
    ]
    return result, len(operations)


def test_all_formats_are_public_and_metered_once(local):
    result, calls = run(local, pages())
    assert result["ok"] and result["published"] and calls == 3
    assert result["formats"] == {"standard": 1, "wild": 1, "brawl": 1}
    assert classify_terminal_status(result) == "fresh_published"
    st = storage.load_status(d.SOURCE_ID)
    assert st["backend"] == "phoenix" and st["last_refresh_http_status"] == 200
    with sqlite3.connect(provider_usage.db_path()) as conn:
        assert (
            conn.execute(
                "select provider,source_id,profile,http_status,outcome,cost from calls order by id"
            ).fetchall()
            == [("phoenix", d.SOURCE_ID, "json", 200, "success", 0)] * 3
        )


@pytest.mark.parametrize(
    "reason,status,actual,code",
    [
        ("upstream", 403, 403, "access_blocked"),
        ("challenge_confirmed", 403, 200, "access_blocked"),
        ("paused", 429, None, "access_blocked"),
        ("upstream", 429, 429, "rate_limited"),
        ("upstream", 503, 503, "upstream_5xx"),
        ("daily_limit", 429, None, "rate_limited"),
    ],
)
@pytest.mark.parametrize("at", [0, 1, 2])
def test_stop_is_global_but_does_not_change_the_publication(
    local, reason, status, actual, code, at
):
    assert run(local, pages())[0]["ok"]
    previous = storage.load_dataset(d.SOURCE_ID)
    values = pages()
    values[at] = {
        "error": reason,
        "status": status,
        "pause_cause": "challenge_confirmed",
        "upstream_status": actual,
    }
    result, calls = run(local, values, NOW + timedelta(minutes=15))
    assert calls == at + 1
    assert not result["ok"] and not result["published"]
    assert classify_terminal_status(result) == "lkg_served"
    assert storage.load_dataset(d.SOURCE_ID) == previous
    for attempt in (result, storage.load_status(d.SOURCE_ID)):
        assert attempt["fetched_at"] == previous["fetched_at"]
        assert attempt["last_refresh_http_status"] == actual
        assert attempt["failure_reason_code"] == code
        assert attempt["serving_cached_dataset"] and attempt["stop_reason"].startswith(
            "phoenix_"
        )
    assert result["decks"] == 3 and result["deferred_formats"] == 2 - at
    assert cli._hsreplay_refresh_exit(d.SOURCE_ID, result, scheduled=True) == 10


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "wrong_type",
        "wrong_source",
        "changed_scope",
        "future",
        "zero",
        "wrong_rows",
        "truncated",
        "format_mismatch",
        "bad_win_count",
        "duplicate",
        "outside_window",
        "missing_standard",
        "wrong_time",
    ],
)
def test_cold_or_unusable_copy_never_reports_a_success(local, damage):
    assert run(local, pages())[0]["ok"]
    path = storage.dataset_path(d.SOURCE_ID)
    doc = json.loads(path.read_bytes())
    q = doc["data"]["structured"]
    row = q["rows"][0]
    if damage == "wrong_type":
        q["type"] = "wrong"
    if damage == "wrong_source":
        doc["source_id"] = "wrong"
    if damage == "changed_scope":
        q["filters"]["ranked_max_legend_rank"] = 50
    if damage == "future":
        row["last_played_at"] = "2199-12-01T04:05:06Z"
    if damage == "zero":
        q["rows"] = []
    if damage == "wrong_rows":
        q["formats"]["standard"]["rows"] = 2
    if damage == "format_mismatch":
        row["game_type"] = d.BRAWL_GAME_TYPE
    if damage == "bad_win_count":
        row["wins"] = True
    if damage == "duplicate":
        q["rows"].append(row)
        q["formats"]["standard"]["rows"] += 1
    if damage == "missing_standard":
        q["rows"].pop(0)
        q["formats"]["standard"]["rows"] = 0
    if damage == "wrong_time":
        doc["fetched_at"] = q["fetched_at"] = "not a time"
    path.write_text(json.dumps(doc))
    if damage == "missing":
        path.unlink()
    if damage == "truncated":
        path.write_text("{")
    tick = NOW + timedelta(hours=73 if damage == "outside_window" else 1)
    result, calls = run(local, [{"status": 403, "error": "upstream"}], tick)
    assert (
        calls == 1
        and not result["published"]
        and classify_terminal_status(result) == "failed"
    )
    for r in (result, storage.load_status(d.SOURCE_ID)):
        assert not r["serving_cached_dataset"] and not r.get("fetched_at")
    assert cli._hsreplay_refresh_exit(d.SOURCE_ID, result, scheduled=True) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"status": 202, "body": "{}"},
        {"status": 204, "body": "{}"},
        {
            "status": 200,
            "body": "[]",
            "url": "https://hsreplay.net/api/v1/streamer-decks/?format_type=FT_STANDARD",
        },
        {"format_type": "FT_STANDARD", "data": []},
        "unrelated []",
        "<html><pre>[]</pre></html>",
        "[1,2,3]",
        [_row()],
    ],
)
def test_isolated_wild_contract_failure_keeps_its_original_clock(local, bad):
    assert run(local, pages())[0]["ok"]
    before = storage.load_dataset(d.SOURCE_ID)["data"]["structured"]
    values = pages()
    values[1] = bad
    result, calls = run(local, values, NOW + timedelta(minutes=15))
    assert calls == 3 and result["published"] and not result["ok"]
    assert result["failed_formats"] == ["wild"]
    after = storage.load_dataset(d.SOURCE_ID)["data"]["structured"]
    assert after["formats"]["wild"]["kept_previous"]
    assert (
        after["formats"]["wild"]["fetched_at"]
        == before["formats"]["wild"]["fetched_at"]
    )
    assert (
        after["formats"]["standard"]["fetched_at"]
        != before["formats"]["standard"]["fetched_at"]
    )
    assert after["rows"] == before["rows"]


def test_repeated_bad_format_does_not_reset_its_observation(local):
    assert run(local, pages())[0]["ok"]
    before = storage.load_dataset(d.SOURCE_ID)["data"]["structured"]
    for delta in [15, 30]:
        values = pages()
        values[1] = RuntimeError("should_never_be_copied_into_public_status")
        result, calls = run(local, values, NOW + timedelta(minutes=delta))
        assert not result["ok"] and result["published"] and calls == 3
        after = storage.load_dataset(d.SOURCE_ID)["data"]["structured"]
        assert (
            after["formats"]["wild"]["fetched_at"]
            == before["formats"]["wild"]["fetched_at"]
        )
        assert "should_never_be_copied" not in repr(
            [result, after, storage.load_status(d.SOURCE_ID)]
        )


def test_invalid_or_empty_standard_cannot_displace_last_complete_result(local):
    assert run(local, pages())[0]["ok"]
    previous = storage.load_dataset(d.SOURCE_ID)
    result, calls = run(local, [[], [], []], NOW + timedelta(minutes=15))
    assert calls == 3
    assert not result["published"] and not result["ok"]
    assert storage.load_dataset(d.SOURCE_ID) == previous
    assert result["serving_cached_dataset"]


def test_verify_format_filter_before_any_call(local):
    calls = local(pages())
    with pytest.raises(ValueError):
        asyncio.run(d._default_fetch("https://hsreplay.net/api/v1/other/", "x"))
    assert not calls


def test_empty_wild_and_brawl_are_allowed_when_the_source_reports_no_games(local):
    result, calls = run(local, [pages()[0], [], {"data": []}])
    assert result["ok"] and calls == 3
    assert result["formats"] == {"standard": 1, "wild": 0, "brawl": 0}


@pytest.mark.parametrize(
    "past,exit_code,classification", [(True, 10, "lkg_served"), (False, 1, "failed")]
)
def test_scheduled_cli_keeps_auth_denials_separate_from_local_pauses(
    local, monkeypatch, past, exit_code, classification
):
    from unittest.mock import Mock

    from app import reliability_telemetry as metrics

    terminal = Mock()
    monkeypatch.setattr(metrics, "record_terminal_results", terminal)
    original = d.refresh_hsreplay_streamer_decks
    if past:
        assert run(local, pages())[0]["ok"]
    calls = local([{"status": 403, "error": "upstream"}])
    monkeypatch.setattr(
        d,
        "refresh_hsreplay_streamer_decks",
        lambda: original(now=NOW + timedelta(minutes=15)),
    )
    assert cli.main(["refresh-hsreplay-streamer-decks", "--scheduled"]) == exit_code
    assert len(calls) == 1 and terminal.call_count == 1
    item = terminal.call_args.args[1][0]
    assert (
        item["last_refresh_http_status"] == 403
        and classify_terminal_status(item) == classification
    )
    assert item["failure_reason_code"] == "access_blocked"


def test_rejected_completed_snapshot_never_claims_publication(local, monkeypatch):
    monkeypatch.setattr(d, "_usable_snapshot", lambda doc, **kwargs: False)
    result, calls = run(local, pages())
    assert calls == 3 and not result["published"] and not result["ok"]
    assert classify_terminal_status(result) == "failed"
    for r in (result, storage.load_status(d.SOURCE_ID)):
        assert r["failure_reason_code"] == "contract" and r["state"] != "ok"
    assert not storage.dataset_path(d.SOURCE_ID).exists()


@pytest.mark.parametrize(
    "fmt,bad",
    [
        (1, {"wins": 7}),
        (0, {"games": -2}),
        (1, {"games": 2.4}),
        (0, {"wins": False}),
        (0, {"last_played_at": "2026-12-05T15:00:00"}),
    ],
)
def test_bad_streamer_values_are_not_rewritten_as_real_numbers(local, fmt, bad):
    assert run(local, pages())[0]["ok"]
    q = pages()
    values = q[0] if fmt == 0 else q[1]["data"]
    values[0].update(bad)
    result, calls = run(local, q, NOW + timedelta(minutes=15))
    assert calls == 3 and not result["ok"]
    assert result["failed_formats"] == [("standard", "wild")[fmt]]
    assert result["published"] == (fmt != 0)


def test_dont_transfer_old_dates_without_a_current_optional_row(local):
    assert run(local, pages())[0]["ok"]
    q = pages()
    q[0][0]["last_played_at"] = NOW.isoformat()
    q[1] = "broken"
    result, calls = run(local, q, NOW + timedelta(hours=71, minutes=30))
    s = storage.load_dataset(d.SOURCE_ID)["data"]["structured"]
    assert calls == 3 and not result["ok"] and result["published"]
    assert not s["formats"]["wild"]["rows"]
    assert not s["formats"]["wild"].get("fetched_at")


def test_late_response_cannot_overwrite_a_newer_publication(local):
    assert run(local, pages())[0]["ok"]
    before = storage.load_dataset(d.SOURCE_ID)
    result, calls = run(local, pages(), NOW - timedelta(minutes=1))
    assert not result["published"] and not result["ok"] and calls == 0
    assert storage.load_dataset(d.SOURCE_ID) == before


def test_recover_after_a_truncated_publication(local):
    assert run(local, pages())[0]["ok"]
    path = storage.dataset_path(d.SOURCE_ID)
    path.write_text("{")
    result, calls = run(local, pages(), NOW + timedelta(minutes=15))
    assert result["published"] and result["ok"] and calls == 3
    assert d._usable_snapshot(
        json.loads(path.read_bytes()), now=NOW + timedelta(minutes=15)
    )


@pytest.mark.parametrize(
    ("value", "issue"),
    [
        ("2026-12-05T17:00:01Z", "after_last_play"),
        ("2026-12-05T23:59:59Z", "after_last_play"),
        ("2026-12-05T17:00:00", "invalid_time"),
        ("2026-02-30", "invalid_time"),
        (True, "invalid_time"),
        (None, None),
        ("", None),
        ("2026-12-05T17:00:00Z", None),
        ("2026-12-05T18:00:00+01:00", None),
    ],
)
def test_first_played_is_optional_and_never_guessed(local, value, issue):
    source = pages()
    raw = source[0][0]
    raw["first_played_at"] = value
    result, calls = run(local, source)
    assert result["ok"] and calls == 3
    saved = storage.load_dataset(d.SOURCE_ID)
    row = saved["data"]["structured"]["rows"][0]
    assert row["first_played_at"] == ("" if issue else value or "")
    assert row.get("first_played_at_issue") == issue
    assert row["last_played_at"] == raw["last_played_at"]
    assert row["games"] == raw["games"] and row["wins"] == raw["wins"]
    assert d._usable_snapshot(saved, now=NOW)


@pytest.mark.parametrize("reverse", [False, True])
def test_subsecond_order_chooses_newest_and_sorts_times_chronologically(local, reverse):
    earlier = _row(games=2, wins=1)
    later = _row(games=3, wins=2)
    later["last_played_at"] = earlier["last_played_at"].replace("Z", ".000001Z")
    other = _row(streamer="second")
    rows = [earlier, later, other]
    parsed, skipped = d.normalize_format(rows[::-1] if reverse else rows, "standard", now=NOW)
    assert not skipped
    assert [row["games"] for row in parsed] == [3, 6]
    assert parsed[0]["last_played_at"] == later["last_played_at"]


@pytest.mark.parametrize("damage", [
    "first_order", "first_invalid", "first_missing_issue", "first_conflict",
    "deck_format", "label_conflict", "short_raw", "impossible_skip",
    "negative_skip", "boolean_rows", "overflow",
])
def test_conflicting_cached_rows_do_not_claim_success_after_a_refusal(local, damage):
    assert run(local, pages())[0]["ok"]
    doc = storage.load_dataset(d.SOURCE_ID)
    field = doc["data"]["structured"]
    row = field["rows"][0]
    info = field["formats"]["standard"]
    if damage == "first_order":
        row["first_played_at"] = NOW.isoformat()
    if damage == "first_invalid":
        row["first_played_at"] = "unknown"
    if damage == "first_missing_issue":
        row["first_played_at"] = ""
        row["first_played_at_issue"] = "unrecognized"
    if damage == "first_conflict":
        row["first_played_at_issue"] = "after_last_play"
    if damage == "deck_format":
        row["deck_format"] = "FT_WILD"
    if damage == "label_conflict":
        row["deck_format"] = "FT_UNKNOWN"
    if damage == "short_raw":
        info["raw_rows"] = 0
    if damage == "impossible_skip":
        info["skipped"] = {"outside_window": 1}
    if damage == "negative_skip":
        info["skipped"] = {"outside_window": -5}
    if damage == "boolean_rows":
        info["raw_rows"] = True
    if damage == "overflow":
        row.update(games=2**64, wins=2**63, losses=2**63, winrate=50)
    storage.write_json(storage.dataset_path(d.SOURCE_ID), doc)
    result, calls = run(local, [{"status": 403, "error": "upstream"}], NOW+timedelta(minutes=30))
    assert calls == 1 and not result["serving_cached_dataset"]
    assert not result["fetched_at"] and not result["published"]


def test_open_feed_rejects_an_explicit_unrelated_ranked_label(local):
    rows = pages()
    rows[0][0]["format"] = "FT_UNKNOWN"
    result, calls = run(local, rows)
    assert calls == 3 and not result["published"]
    assert result["failed_formats"] == ["standard"]


def test_platform_history_keeps_the_exact_published_bytes_across_atomic_replacement(local, tmp_path):
    import hashlib

    folder = tmp_path / ".phoenix" / "streamer-history"
    result, calls = run(local, pages())
    assert result["ok"] and calls == 3
    live = storage.dataset_path(d.SOURCE_ID)
    original = live.read_bytes()
    stamp = NOW.strftime("%Y%m%dT%H%M%S%fZ")
    first = folder / f"{stamp}.{hashlib.sha256(original).hexdigest()}.json"
    assert first.is_file() and first.samefile(live)
    assert folder.stat().st_mode & 0o077 == 0
    assert run(local, pages(), NOW + timedelta(minutes=15))[0]["ok"]
    assert first.read_bytes() == original and not first.samefile(live)
    assert len(list(folder.iterdir())) == 2
    latest = next(f for f in folder.iterdir() if f != first)
    assert latest.samefile(live)
    assert latest.read_bytes() == live.read_bytes()


def test_platform_history_is_bounded_and_only_prunes_its_own_versions(local, tmp_path):
    folder = tmp_path / ".phoenix" / "streamer-history"
    folder.mkdir(parents=True, mode=0o700)
    keep = folder / "unrelated.json"
    keep.write_text("untouched")
    observed = []
    for i in range(11):
        result, calls = run(local, pages(), NOW + timedelta(minutes=i * 15))
        assert result["ok"] and calls == 3
        observed.append(storage.dataset_path(d.SOURCE_ID).read_bytes())
    copies = sorted(f for f in folder.iterdir() if f != keep)
    assert len(copies) == 8
    assert [f.read_bytes() for f in copies] == observed[-8:]
    assert keep.read_text() == "untouched"
    assert run(local, pages(), NOW + timedelta(minutes=150))[0]["ok"]
    assert len(list(folder.iterdir())) == 9


def test_platform_history_cannot_promote_a_partial_or_failed_run(local, tmp_path):
    folder = tmp_path / ".phoenix" / "streamer-history"
    assert run(local, pages())[0]["ok"]
    saved = {f.name: f.read_bytes() for f in folder.iterdir()}
    batch = pages()
    batch[1] = RuntimeError("fixture")
    partial, calls = run(local, batch, NOW + timedelta(minutes=15))
    assert partial["published"] and not partial["ok"] and calls == 3
    denied, calls = run(
        local, [{"status": 403, "error": "access_denied"}], NOW + timedelta(minutes=30)
    )
    assert not denied["published"] and calls == 1
    assert len(saved) == 1 and saved == {f.name: f.read_bytes() for f in folder.iterdir()}


@pytest.mark.parametrize("problem", ["unavailable", "wrong_document", "truncated", "oversized"])
def test_failed_retention_does_not_change_freshness_or_trigger_new_requests(
    local, tmp_path, monkeypatch, caplog, problem,
):
    folder = tmp_path / ".phoenix" / "streamer-history"
    save = d.save_dataset

    def write(source, doc):
        save(source, doc)
        path = storage.dataset_path(source)
        if problem == "wrong_document":
            path.write_text(json.dumps({**doc, "state": "partial"}))
        elif problem == "truncated":
            path.write_text("{")
        elif problem == "oversized":
            with path.open("ab") as stream:
                stream.truncate(8 * 1024 * 1024 + 1)

    if problem == "unavailable":
        folder.parent.mkdir()
        folder.write_text("not a directory")
    monkeypatch.setattr(d, "save_dataset", write)
    result, calls = run(local, pages())
    assert calls == 3 and result["ok"]
    assert storage.load_status(d.SOURCE_ID)["fetched_at"] == result["fetched_at"]
    assert not folder.is_dir() or not list(folder.iterdir())
    assert "Cannot retain streamer" in caplog.text
    assert "not a directory" not in caplog.text


def test_platform_history_keeps_live_file_if_hard_links_are_unavailable(local, monkeypatch, tmp_path):
    import os

    def no_link(*args, **kwargs):
        raise OSError("no hard links")

    monkeypatch.setattr(os, "link", no_link)
    result, calls = run(local, pages())
    assert result["ok"] and result["published"] and calls == 3
    assert storage.load_dataset(d.SOURCE_ID)["fetched_at"] == result["fetched_at"]
    assert not list((tmp_path / ".phoenix" / "streamer-history").glob("*.json"))


def test_platform_history_never_replaces_a_link_with_different_contents(local, tmp_path, caplog):
    folder = tmp_path / ".phoenix" / "streamer-history"
    assert run(local, pages())[0]["ok"]
    first = next(folder.iterdir())
    first.unlink()
    first.write_bytes(b"damaged")
    assert run(local, pages())[0]["ok"]
    assert first.read_bytes() == b"damaged"
    assert "Cannot retain streamer" in caplog.text
    assert d._usable_snapshot(storage.load_dataset(d.SOURCE_ID), now=NOW)
