from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import subprocess
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient

from app.firestone_bg_match_facts import enrich_library
from app.firestone_bg_match_store import (
    connect,
    get_match,
    group_matches,
    library_path,
    list_matches,
)
from app.firestone_bg_matches import (
    CATALOGUE_URL,
    DETAIL_ORIGIN,
    REPLAY_ORIGIN,
    VIEWER_METADATA,
    _catalogue_record,
    _replay_archive,
    _run,
    collect_history,
    collect_matches,
    collect_shared_matches,
    import_history,
)
from app.main import app

REVIEW = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REPLAY_KEY = "replays/demo/match.zip"
MATCH = {
    "reviewId": REVIEW,
    "replayKey": REPLAY_KEY,
    "playerCardId": "BG_HERO_01",
    "buildNumber": 258741,
    "creationTimestamp": 1796427205000,
    "gameDurationTurns": 12,
    "gameDurationSeconds": 900,
    "playerRank": "7800",
    "bgsAvailableTribes": ["BEAST"],
    "finalComp": "provider final composition",
}
STATS = {
    "boardHistory": [{"turn": 1}],
    "battleResultHistory": [{"turn": 1}],
    "oldMmr": 7800,
    "newMmr": 7885,
}


def _zip(name: str = "replay.xml", content: str = "<HSReplay><Game/></HSReplay>") -> bytes:
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr(name, content)
    return buf.getvalue()


def _collect(handler, *, share_urls=(), limit=1000):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await collect_matches(client, limit=limit, interval=0, share_urls=share_urls)

    return asyncio.run(run())


def _bulk(handler, paths, *, limit=100, timeout=90):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await collect_shared_matches(client, paths=paths, limit=limit, interval=0, timeout=timeout)

    return asyncio.run(run())


def _share_url(review_id):
    return f"https://replays.firestoneapp.com/?reviewId={review_id}"


def _public_metadata(review_id):
    result = {k: v for k, v in MATCH.items() if k not in {"bgsAvailableTribes", "finalComp"}}
    return {**result, "reviewId": review_id, "gameMode": "battlegrounds", "additionalResult": "8"}


def test_bulk_share_file_resumes_unprocessed_links_and_accepts_losses(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    other = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    share_file = tmp_path / "shares.txt"
    share_file.write_text(f"# Shared by players\n{_share_url(REVIEW)}\n{_share_url(other)}\n")
    more = tmp_path / "more.txt"
    more.write_text(f"\n{_share_url(REVIEW)}\nhttps://replays.firestoneapp.com@other.test/\n")
    link = tmp_path / "link.txt"
    link.symlink_to(share_file)
    calls = []

    def serve(request):
        url = str(request.url)
        calls.append(url)
        for review in (REVIEW, other):
            if url == f"{VIEWER_METADATA}/{review}":
                metadata = _public_metadata(review)
                if review == other:
                    del metadata["gameMode"]
                return httpx.Response(200, json=metadata)
            if url == f"{DETAIL_ORIGIN}/{review}.gz.json":
                return httpx.Response(200, json=STATS)
        if url == f"{REPLAY_ORIGIN}/{REPLAY_KEY}":
            return httpx.Response(200, content=_zip())
        raise AssertionError(f"Unexpected source {url}")

    first = _bulk(serve, [share_file, more, link], limit=1)
    assert first["links_seen"] == 4 and first["invalid_links"] == 1
    assert first["invalid_files"] == 1
    assert first["unique_links"] == first["newly_queued_links"] == 2
    assert first["selected_links"] == first["public_matches_queued"] == 1
    assert first["components"] == {"post_match_downloaded": 1, "replay_downloaded": 1}
    second = _bulk(serve, [])
    assert second["public_matches_queued"] == 1
    assert second["metadata_outcomes"] == {"verified_by_combat_detail": 1}
    assert second["components"] == {"replay_downloaded": 1}
    assert _bulk(serve, [share_file])["selected_links"] == 0
    assert len(calls) == 6 and not any(call.startswith(CATALOGUE_URL) for call in calls)
    for review in (REVIEW, other):
        saved = get_match(review)
        assert saved["complete"]
        assert saved["catalogue"]["placement"] == 8
        assert saved["catalogue"]["discovery"] == "shared_replay"


def test_bulk_share_does_not_publish_previously_private_history(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    export = tmp_path / "private.json"
    export.write_text(json.dumps({"results": [{**MATCH, "gameMode": "battlegrounds"}]}))
    assert import_history([export], now=10)["matches_written"] == 1
    with connect(write=True) as db:
        # Simulate the library schema used before the bulk queue was added.
        db.execute("DROP TABLE bg_shared_review_queue")
    shares = tmp_path / "shares.txt"
    shares.write_text(_share_url(REVIEW))

    def deny_network(request):
        raise AssertionError(f"Unexpected source {request.url}")

    result = _bulk(deny_network, [shares])
    assert result["newly_queued_links"] == result["selected_links"] == 0
    assert get_match(REVIEW) is None
    assert group_matches(day=None, patch=None, tribe=None, history_only=True)[0]["total"] == 1


def test_bulk_share_retries_unavailable_metadata_without_rereading_file(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    clock = 2_000_000_000
    monkeypatch.setattr("app.firestone_bg_matches.time.time", lambda: clock)
    paths = tmp_path / "shares.txt"
    paths.write_text(_share_url(REVIEW))
    calls = []

    def serve(request):
        url = str(request.url)
        calls.append(url)
        if url == f"{VIEWER_METADATA}/{REVIEW}":
            if len(calls) == 1:
                return httpx.Response(503)
            return httpx.Response(200, json=_public_metadata(REVIEW))
        if url == f"{DETAIL_ORIGIN}/{REVIEW}.gz.json":
            return httpx.Response(200, json=STATS)
        if url == f"{REPLAY_ORIGIN}/{REPLAY_KEY}":
            return httpx.Response(200, content=_zip())
        raise AssertionError(f"Unexpected source {url}")

    assert _bulk(serve, [paths])["metadata_outcomes"] == {"metadata_http_503": 1}
    assert get_match(REVIEW) is None
    clock += 3599
    assert _bulk(serve, [])["selected_links"] == 0 and len(calls) == 1
    clock += 1
    assert _bulk(serve, [])["public_matches_queued"] == 1
    assert get_match(REVIEW)["complete"]


def test_bulk_share_keeps_link_after_time_budget_expires(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    shares = tmp_path / "shares.txt"
    shares.write_text(_share_url(REVIEW))

    async def hang(_request):
        await asyncio.Future()

    first = _bulk(hang, [shares], timeout=0.01)
    assert first["resumes_next_run"] is True
    assert first["newly_queued_links"] == first["selected_links"] == 1
    assert get_match(REVIEW) is None

    def serve(request):
        url = str(request.url)
        if url == f"{VIEWER_METADATA}/{REVIEW}":
            return httpx.Response(200, json=_public_metadata(REVIEW))
        if url == f"{DETAIL_ORIGIN}/{REVIEW}.gz.json":
            return httpx.Response(200, json=STATS)
        if url == f"{REPLAY_ORIGIN}/{REPLAY_KEY}":
            return httpx.Response(200, content=_zip())
        raise AssertionError(f"Unexpected source {url}")

    assert _bulk(serve, [])["public_matches_queued"] == 1
    assert get_match(REVIEW)["complete"]


def test_bulk_share_obeys_firestone_authorization(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("HS_FIRESTONE_BG_AUTHORIZED", raising=False)

    def deny_network(request):
        raise AssertionError(f"Unexpected source {request.url}")

    with pytest.raises(PermissionError):
        _bulk(deny_network, [])
    assert not library_path().exists()


def test_scheduled_share_import_works_when_perfect_games_is_down(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    inbox = tmp_path / "firestone-share-inbox"
    inbox.mkdir()
    (inbox / "batch.txt").write_text(_share_url(REVIEW))

    def serve(request):
        url = str(request.url)
        if url == f"{VIEWER_METADATA}/{REVIEW}":
            return httpx.Response(200, json=_public_metadata(REVIEW))
        if url == f"{DETAIL_ORIGIN}/{REVIEW}.gz.json":
            return httpx.Response(200, json=STATS)
        if url == f"{REPLAY_ORIGIN}/{REPLAY_KEY}":
            return httpx.Response(200, content=_zip())
        if url.startswith(CATALOGUE_URL + "?"):
            return httpx.Response(503)
        raise AssertionError(f"Unexpected source {url}")

    client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.firestone_bg_matches.httpx.AsyncClient",
        lambda **kw: client(**kw, transport=httpx.MockTransport(serve)),
    )
    args = Namespace(
        share_file=[], share_inbox=True, share_limit=100,
        share=[], limit=1000, history_file=[], history_inbox=True, history_limit=250,
    )
    result = asyncio.run(_run(args))
    assert result["catalogue_failed"] == "HTTPStatusError"
    assert result["shared"]["public_matches_queued"] == 1
    assert result["history"]["attempted"] == 0
    assert get_match(REVIEW)["complete"]


def test_catalogue_rejects_noncanonical_archive_urls_and_invalid_identity():
    assert _catalogue_record({**MATCH, "replayKey": "https://example.test/a.zip"}) is None
    assert _catalogue_record({**MATCH, "replayKey": "../archive.zip"}) is None
    assert _catalogue_record({**MATCH, "reviewId": "../another-id"}) is None
    assert _catalogue_record(MATCH)["rating"] == 7800


@pytest.mark.parametrize(
    "archive",
    [
        _zip("../replay.xml"),
        _zip(content="<unrelated/>"),
        _zip(content="<!DOCTYPE HTML><HSReplay/>"),
        _zip(content="<HSReplay><Game>"),
    ],
)
def test_archive_rejects_unknown_file_or_non_replay(archive):
    with pytest.raises(ValueError):
        _replay_archive(archive)


def test_partial_match_is_retried_without_redownloading_details(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    calls = []
    zip_bytes = _zip()
    transient = True
    published = True

    def serve(request):
        url = str(request.url)
        calls.append(url)
        if url.partition("?")[0] == CATALOGUE_URL:
            assert request.url.params["ts"].isdigit()
            return httpx.Response(200, json=[MATCH] if published else [])
        if url == f"{DETAIL_ORIGIN}/{REVIEW}.gz.json":
            return httpx.Response(200, json=STATS)
        assert url == f"{REPLAY_ORIGIN}/{REPLAY_KEY}"
        if transient:
            return httpx.Response(503)
        return httpx.Response(200, content=zip_bytes)

    result = _collect(serve)
    assert result["library_partial"] == 1
    assert result["components"]["replay_http_503"] == 1
    assert list_matches(hero=None, build=None, complete=False, limit=10, offset=0)[1] == 1
    with connect(write=True) as conn:
        conn.execute("UPDATE bg_matches SET next_attempt_at = 0")

    transient = False
    published = False
    result = _collect(serve)
    assert result["library_complete"] == 1
    assert result["catalogue_rows"] == 0
    assert result["outside_catalogue_attempted"] == 1
    assert calls.count(f"{DETAIL_ORIGIN}/{REVIEW}.gz.json") == 1
    assert _collect(serve)["attempted"] == 0

    client = TestClient(app)
    prefix = "/v1/battlegrounds/matches"
    found = client.get(prefix, params={"hero": "BG_HERO_01", "build": 258741, "complete": True})
    assert found.status_code == 200 and found.json()["meta"]["count"] == 1
    assert client.get(prefix, params={"hero": "OTHER"}).json()["meta"]["count"] == 0
    detail = client.get(f"{prefix}/{REVIEW}").json()["data"]
    assert detail["post_match"] == STATS
    assert detail["catalogue"]["finalComp"] == MATCH["finalComp"]
    assert "replay_key" not in detail
    download = client.get(detail["replay_url"])
    assert download.content == zip_bytes and download.headers["Content-Type"] == "application/zip"
    assert client.get(detail["replay_url"], headers={"If-None-Match": download.headers["ETag"]}).status_code == 304

    monkeypatch.delenv("HS_FIRESTONE_BG_AUTHORIZED")
    assert client.get(f"{prefix}/{REVIEW}").status_code == 404


def test_import_acknowledges_only_a_committed_revision(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")

    def serve(request):
        if str(request.url).partition("?")[0] == CATALOGUE_URL:
            assert request.url.params["ts"].isdigit()
            return httpx.Response(200, json=[MATCH])
        if str(request.url).startswith(DETAIL_ORIGIN):
            return httpx.Response(200, json=STATS)
        return httpx.Response(200, content=_zip())

    assert _collect(serve)["library_complete"] == 1
    filename = Path(__file__).resolve().parents[1] / "platform" / "scripts" / "import-bg-matches.py"
    spec = importlib.util.spec_from_file_location("bg_match_import", filename)
    importer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(importer)

    def fail(_script):
        raise subprocess.CalledProcessError(1, ["psql"])

    with pytest.raises(subprocess.CalledProcessError):
        importer.sync_matches(library_path(), fail)
    with connect() as conn:
        assert conn.execute("SELECT synced_revision FROM bg_matches").fetchone()[0] == 0

    statements = []
    assert importer.sync_matches(library_path(), statements.append) == 1
    assert REVIEW in statements[0]
    assert "\\x" in statements[0]
    assert importer.sync_matches(library_path(), statements.append) == 0


def test_shared_replay_import_resolves_only_the_supplied_public_match(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    calls = []

    def serve(request):
        url = str(request.url)
        calls.append(url)
        if url == f"{VIEWER_METADATA}/{REVIEW}":
            metadata = dict(MATCH)
            del metadata["creationTimestamp"]
            return httpx.Response(200, json={
                **metadata, "creationDate": "2026-12-05T00:00:00Z",
            })
        if url == f"{DETAIL_ORIGIN}/{REVIEW}.gz.json":
            return httpx.Response(200, json=STATS)
        if url == f"{REPLAY_ORIGIN}/{REPLAY_KEY}":
            return httpx.Response(200, content=_zip())
        raise AssertionError("Unexpected source")

    shared = f"https://replays.firestoneapp.com/?reviewId={REVIEW}"
    with pytest.raises(ValueError):
        _collect(serve, share_urls=(f"https://replays.firestoneapp.com@other.test/?reviewId={REVIEW}",))
    assert calls == []
    result = _collect(serve, share_urls=(shared, shared))
    assert result["catalogue_rows"] == result["catalogue_complete"] == 1
    assert len(calls) == 3 and not any(call.startswith(CATALOGUE_URL) for call in calls)


def test_player_history_resumes_backlog_and_classifies_missing_public_material(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    patches = [
        (datetime.fromisoformat("2026-11-17T19:00:00Z"), 255790, "37.0.3", True),
        (datetime.fromisoformat("2026-12-01T19:00:00Z"), 258741, "37.2", True),
    ]
    monkeypatch.setattr("app.firestone_bg_match_facts.load_patch_calendar", lambda *a, **k: patches)
    monkeypatch.setattr("app.firestone_bg_match_facts.load_build_cards", lambda *a: {
        "BG_DUAL": {"races": ["BEAST", "DRAGON"]}, "BG_BEAST": {"race": "BEAST"},
    })
    other = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    previous_day = int(datetime.fromisoformat("2026-11-30T12:15:00Z").timestamp() * 1000)
    board = [{"cardID": card, "tags": {"CARDTYPE": 4, "ZONE": 1, "CARDRACE": 20}}
             for card in ("BG_DUAL", "BG_BEAST")]
    solo = {k: v for k, v in MATCH.items() if k != "replayKey"}
    solo.update(gameMode="battlegrounds", additionalResult="8", result="lost", playerName="PrivatePlayer",
                postMatchStats={"boardHistory": [{"turn": 8, "board": board}]})
    duos = {**solo, "reviewId": other, "gameMode": "battlegrounds-duo", "buildNumber": None,
            "creationTimestamp": str(previous_day), "additionalResult": "4"}
    export = tmp_path / "history.json"
    export.write_text(json.dumps({"results": [solo, duos, {**solo, "gameMode": "ranked"}, None]}))
    calls = []

    def serve(request):
        url = str(request.url)
        calls.append(url)
        if url == f"{VIEWER_METADATA}/{REVIEW}":
            return httpx.Response(200, json=MATCH)
        if url == f"{DETAIL_ORIGIN}/{REVIEW}.gz.json":
            return httpx.Response(200, json=STATS)
        if url == f"{REPLAY_ORIGIN}/{REPLAY_KEY}":
            return httpx.Response(200, content=_zip())
        if url in {f"{VIEWER_METADATA}/{other}", f"{DETAIL_ORIGIN}/{other}.gz.json"}:
            return httpx.Response(404)
        raise AssertionError(f"Unexpected source {url}")

    async def run(paths):
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            return await collect_history(client, limit=1, interval=0, paths=paths)

    first = asyncio.run(run([export]))
    assert first["history_rows"] == first["matches_written"] == 2
    assert first["other_modes"] == first["invalid_rows"] == first["attempted"] == 1
    second = asyncio.run(run([export]))
    assert second["unchanged_files"] == second["attempted"] == 1
    assert second["components"]["post_match_http_404"] == 1
    assert asyncio.run(run([]))["attempted"] == 0
    assert calls.count(f"{DETAIL_ORIGIN}/{REVIEW}.gz.json") == 1
    assert enrich_library()["indexed_matches"] == 2
    groups = group_matches(day=None, patch=None, tribe="BEAST", history_only=True)
    assert {(g["patch"], g["game_mode"], g["with_board"], g["complete"]) for g in groups} == {
        ("37.2", "battlegrounds", 1, 1), ("37.0.3", "battlegrounds-duo", 1, 0),
    }
    with connect() as db:
        row = db.execute("""SELECT f.final_board, m.catalogue FROM bg_matches m JOIN bg_match_facts f
                            USING(review_id) WHERE review_id=?""", (REVIEW,)).fetchone()
        assert json.loads(row["final_board"])["tribe_counts"] == {"BEAST": 2, "DRAGON": 1}
        assert json.loads(row["catalogue"])["placement"] == 8
        assert "PrivatePlayer" not in row["catalogue"]

    client = TestClient(app)
    prefix = "/v1/battlegrounds/matches"
    assert client.get(prefix).json()["data"] == []
    assert client.get(prefix + "/groups").json()["data"] == []
    assert client.get(f"{prefix}/{REVIEW}").status_code == 404
    assert client.get(f"{prefix}/{REVIEW}/replay").status_code == 404
    filename = Path(__file__).resolve().parents[1] / "platform" / "scripts" / "import-bg-matches.py"
    spec = importlib.util.spec_from_file_location("bg_match_import", filename)
    importer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(importer)
    assert importer.sync_matches(library_path(), lambda _: pytest.fail("Player history sent to mirror")) == 0


def test_player_history_does_not_replace_already_public_match(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    from app.firestone_bg_match_store import get_match, save_match

    save_match(_catalogue_record(MATCH), STATS, None, now=10, retry_at=20)
    export = tmp_path / "legacy-history.json"
    export.write_text(json.dumps([{**MATCH, "gameMode": "battlegrounds-friendly", "additionalResult": "3"}]))
    assert import_history([export], now=30)["matches_written"] == 0
    assert get_match(REVIEW)["catalogue"]["finalComp"] == MATCH["finalComp"]
    assert "historyOnly" not in get_match(REVIEW)["catalogue"]


def test_catalogue_persists_unattempted_matches_before_the_window_rotates(monkeypatch, tmp_path):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_FIRESTONE_BG_AUTHORIZED", "true")
    other = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    other_key = "replays/demo/second.zip"
    listing = [MATCH, {**MATCH, "reviewId": other, "replayKey": other_key}]

    def serve(request):
        url = str(request.url)
        if url.partition("?")[0] == CATALOGUE_URL:
            return httpx.Response(200, json=listing)
        if url in {f"{DETAIL_ORIGIN}/{review}.gz.json" for review in (REVIEW, other)}:
            return httpx.Response(200, json=STATS)
        assert url in {f"{REPLAY_ORIGIN}/{key}" for key in (REPLAY_KEY, other_key)}
        return httpx.Response(200, content=_zip())

    first = _collect(serve, limit=1)
    assert first["catalogue_newly_queued"] == first["library_matches"] == 2
    assert first["attempted"] == first["library_complete"] == first["library_partial"] == 1
    listing = []
    second = _collect(serve, limit=1)
    assert second["catalogue_newly_queued"] == second["catalogue_rows"] == second["library_partial"] == 0
    assert second["outside_catalogue_attempted"] == 1 and second["library_complete"] == 2
    assert _collect(serve)["attempted"] == 0


def test_board_history_coverage_reports_missing_turns_without_faking_boards():
    from app.firestone_bg_match_store import _board_history_coverage

    history = {"boardHistory": [
        {"turn": 1, "board": []}, {"turn": 3, "board": [{"cardID": "TEST"}]},
        {"turn": 3, "board": []}, {"turn": 4}, {"turn": True, "board": []},
    ]}
    assert _board_history_coverage(history, 4) == {
        "expected_turns": 4, "recorded_turns": [1, 3], "missing_turns": [2, 4], "complete": False,
    }
    assert _board_history_coverage(history, 2**31)["complete"] is None
    assert _board_history_coverage(None, 4)["complete"] is None
    assert _board_history_coverage({"boardHistory": [{"turn": 1, "board": []}]}, 1)["complete"] is True
