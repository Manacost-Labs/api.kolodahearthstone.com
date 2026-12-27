"""An incomplete free Arena observation is a sizing signal, never an access grant."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app import hsreplay_package_access as access
from app import provider_usage
from app.hsreplay_mulligan import ACCOUNT_API

NOW = datetime(2026, 12, 27, 17, tzinfo=UTC)
CHECK = NOW - timedelta(minutes=70)
FLAG = "HS_HSREPLAY_ARENA_PACKAGES_CONFIRMED"
SOURCE = "hsreplay_arena_legendaries"
ACCOUNT = "hsreplay_mulligan"


def _event(
    path,
    *,
    url=ACCOUNT_API,
    source=ACCOUNT,
    moment=CHECK,
    http=200,
    outcome="success",
    profile="account",
    provider="phoenix",
):
    host, label = provider_usage._url_identity(url)
    with sqlite3.connect(path) as con:
        con.execute(
            "INSERT INTO calls(source_id,provider,host,url_hash,profile,ts,day,http_status,outcome) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                source,
                provider,
                host,
                label,
                profile,
                moment.isoformat(timespec="seconds"),
                moment.date().isoformat(),
                http,
                outcome,
            ),
        )


@pytest.fixture()
def confirmed(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_PHOENIX_SOCKET", "/tmp/fixture")
    monkeypatch.setenv(FLAG, "1")
    path = tmp_path / "usage.db"
    monkeypatch.setattr(provider_usage, "db_path", lambda: path)
    with sqlite3.connect(path) as con:
        con.executescript(provider_usage._SCHEMA)
    _event(path)
    monkeypatch.setattr(access.account_pause, "current", lambda: None)
    files = {
        ACCOUNT: {
            "source_id": ACCOUNT,
            "backend": "phoenix",
            "premium_session": {"state": "ok", "checked_at": CHECK.isoformat()},
        },
        SOURCE: {
            "source_id": SOURCE,
            "state": "ok",
            "fetched_at": (NOW - timedelta(days=1)).isoformat(),
            "last_refresh_backend": "phoenix",
            "last_refresh_state": "quality_error",
            "last_refresh_stop_reason": "phoenix_arena_public_partial",
            "last_refresh_failure_reason_code": "contract",
            "last_refresh_http_status": 200,
            "last_refresh_at": (NOW - timedelta(hours=11)).isoformat(),
            "serving_cached_dataset": True,
            "fresh_candidate_published": False,
        },
    }
    monkeypatch.setattr(access, "load_status", lambda name: files.get(name))
    monkeypatch.setattr(access, "load_dataset", lambda name: None)
    return path, files


def test_report_opt_in_and_verified_premium_both_required(confirmed, monkeypatch):
    path, files = confirmed
    baseline = path.read_bytes()
    assert access.confirmed(SOURCE, now=NOW)
    assert not access.confirmed("hsreplay_arena", now=NOW)
    for value in ("0", "true", "yes", " 1", "active", "2", ""):
        monkeypatch.setenv(FLAG, value)
        assert not access.confirmed(SOURCE, now=NOW)
    monkeypatch.delenv(FLAG)
    assert not access.confirmed(SOURCE, now=NOW)
    assert path.read_bytes() == baseline


@pytest.mark.parametrize(
    "change",
    [
        {"state": "denied"},
        {"state": "unknown"},
        {"state": "not_premium"},
        {"state": True},
        {"local_hold": True},
        {"failure_reason_code": "authentication"},
        {"http_status": 403},
        {"http_status": True},
        {"checked_at": "bad time"},
        {"checked_at": None},
        {"checked_at": "2026-12-27T15:50:00"},
        {"checked_at": (NOW - timedelta(hours=3)).isoformat()},
        {"checked_at": (NOW + timedelta(seconds=1)).isoformat()},
    ],
)
def test_subscription_must_be_current_and_verified(confirmed, change):
    path, files = confirmed
    files[ACCOUNT]["premium_session"].update(change)
    if change.get("checked_at") and "+" in change["checked_at"]:
        _event(path, moment=datetime.fromisoformat(change["checked_at"]))
    assert not access.confirmed(SOURCE, now=NOW)


@pytest.mark.parametrize(
    "change",
    [
        {"http": 403},
        {"outcome": "failed"},
        {"http": 204},
        {"http": 401},
        {"profile": "json"},
        {"provider": "scrape_do"},
        {"source": SOURCE},
        {"url": "https://hsreplay.net/api/v1/arena/card_packages/"},
        {"moment": CHECK - timedelta(hours=1)},
        {"moment": NOW + timedelta(hours=1)},
    ],
)
def test_receipt_must_be_the_actual_account_check(confirmed, change):
    path, files = confirmed
    with sqlite3.connect(path) as con:
        con.execute("DELETE FROM calls")
    _event(path, **change)
    assert not access.confirmed(SOURCE, now=NOW)


@pytest.mark.parametrize("http", [401, 403])
def test_any_subsequent_account_denial_cancels_confirmation(confirmed, http):
    path, files = confirmed
    metadata = dict(
        source="hsreplay_arena",
        url="https://hsreplay.net/api/v1/arena/card_stats/",
        http=http,
        outcome="failed",
    )
    _event(path, moment=CHECK - timedelta(minutes=15), **metadata)
    _event(path, moment=CHECK + timedelta(minutes=7), profile="json", **metadata)
    assert access.confirmed(SOURCE, now=NOW)
    _event(path, moment=CHECK + timedelta(minutes=10), **metadata)
    assert not access.confirmed(SOURCE, now=NOW)


@pytest.mark.parametrize(
    "change",
    [
        {"last_refresh_state": "fetch_error"},
        {"last_refresh_http_status": None},
        {"last_refresh_http_status": 403},
        {"last_refresh_stop_reason": "phoenix_access_denied"},
        {"last_refresh_stop_reason": "phoenix_content_validation"},
        {"last_refresh_backend": "other"},
        {"source_id": "wrong"},
        {"last_refresh_at": (NOW + timedelta(minutes=1)).isoformat()},
        {"last_refresh_at": "yesterday"},
    ],
)
def test_only_a_measured_public_scope_gap_can_change_the_next_job(confirmed, change):
    path, files = confirmed
    files[SOURCE].update(change)
    assert not access.confirmed(SOURCE, now=NOW)


def test_same_policy_applies_without_previous_publication(confirmed):
    path, files = confirmed
    s = files[SOURCE]
    files[SOURCE] = {
        "source_id": SOURCE,
        "fetched_at": s["last_refresh_at"],
        **{
            k.removeprefix("last_refresh_"): v
            for k, v in s.items()
            if k.startswith("last_refresh_")
        },
    }
    assert access.confirmed(SOURCE, now=NOW)
    files[SOURCE]["http_status"] = 429
    assert not access.confirmed(SOURCE, now=NOW)


def test_only_our_previous_full_publication_carries_the_scope_forward(
    confirmed, monkeypatch
):
    path, files = confirmed
    published = (NOW - timedelta(hours=10)).isoformat()
    files[SOURCE] = {"source_id": SOURCE, "state": "ok", "fetched_at": published}
    from app.completeness import ARENA_LEGENDARY_EXPECTED_BUCKETS

    body = {
        "source_id": SOURCE,
        "state": "ok",
        "fetched_at": published,
        "data": {
            "structured": {
                "type": "arena_legendary_groups",
                "source": {"api_url": access.FULL_URL},
                "groups": [{}] * 127,
                "row_retrieval": {
                    "normalized_rows": 127,
                    "unexplained_drops": 0,
                    "bucket_coverage": {
                        "observed_buckets": list(ARENA_LEGENDARY_EXPECTED_BUCKETS),
                        "unknown_buckets": [],
                        "missing_buckets": [],
                        "duplicate_bucket_package_keys": [],
                    },
                },
            }
        },
    }
    monkeypatch.setattr(
        access, "load_dataset", lambda name: body if name == SOURCE else None
    )
    assert not access.confirmed(SOURCE, now=NOW)  # legacy full report is not evidence
    body["data"]["structured"]["source"]["selection"] = "confirmed_account"
    assert access.confirmed(SOURCE, now=NOW)
    files[SOURCE]["last_refresh_state"] = "fetch_error"
    assert not access.confirmed(SOURCE, now=NOW)
    del files[SOURCE]["last_refresh_state"]
    body["fetched_at"] = NOW.isoformat()
    assert not access.confirmed(SOURCE, now=NOW)


def test_missing_corrupt_or_unreadable_state_never_enables_a_report(
    confirmed, monkeypatch
):
    path, files = confirmed
    monkeypatch.setattr(
        access.account_pause, "current", lambda: {"reason": "account_challenge_pause"}
    )
    assert not access.confirmed(SOURCE, now=NOW)
    monkeypatch.setattr(access.account_pause, "current", lambda: None)
    path.unlink()
    assert not access.confirmed(SOURCE, now=NOW)
    assert not path.exists()
    path.write_text("invalid sqlite")
    assert not access.confirmed(SOURCE, now=NOW)
    for wrong in (
        None,
        [],
        {"premium_session": []},
        {"source_id": ACCOUNT, "premium_session": []},
    ):
        files[ACCOUNT] = wrong
        assert not access.confirmed(SOURCE, now=NOW)
    monkeypatch.setattr(access, "load_status", lambda name: json.loads("not json"))
    assert not access.confirmed(SOURCE, now=NOW)


def test_partial_report_requires_a_real_success_not_a_cache_hit(confirmed):
    path, files = confirmed

    def latest():
        with sqlite3.connect(path) as con:
            return con.execute("SELECT max(id) FROM calls").fetchone()[0]

    at = CHECK.isoformat()
    assert not access.open_observed(at, latest(), now=NOW)
    url = access.PUBLIC_URL
    _event(
        path,
        url=url,
        source=SOURCE,
        profile="json",
        moment=CHECK - timedelta(seconds=2),
    )
    _event(path, url=url, source=SOURCE, http=403, outcome="failed", profile="json")
    assert not access.open_observed(at, latest(), now=NOW)
    _event(
        path,
        url=url,
        source=SOURCE,
        profile="json",
        moment=CHECK + timedelta(seconds=1),
    )
    assert access.open_observed(at, latest(), now=NOW)
    _event(
        path,
        url=url,
        source=SOURCE,
        profile="json",
        moment=CHECK + timedelta(seconds=2),
        http=200,
        outcome="failed",
    )
    assert not access.open_observed(at, latest(), now=NOW)
    assert not access.open_observed("bad date", latest(), now=NOW)
    record = latest()
    path.unlink()
    assert not access.open_observed(at, record, now=NOW)
    assert not path.exists()


def test_a_recent_authorisation_cannot_be_reused_after_missing_checks(confirmed):
    path, files = confirmed
    assert access.confirmed(SOURCE, now=NOW)
    for wrong in (
        None,
        {},
        {"premium_session": []},
        {"source_id": ACCOUNT, "backend": "other"},
        {"source_id": ACCOUNT, "backend": "phoenix", "premium_session": []},
    ):
        files[ACCOUNT] = wrong
        assert not access.confirmed(SOURCE, now=NOW)


def test_open_result_does_not_authorise_private_reads_indefinitely(confirmed):
    path, files = confirmed
    files[SOURCE]["last_refresh_at"] = (NOW - timedelta(days=1)).isoformat()
    assert not access.confirmed(SOURCE, now=NOW)


def test_receipt_identity_does_not_cross_requests_or_reuse_an_old_200(confirmed):
    path, files = confirmed
    _event(path, url=access.PUBLIC_URL, source=SOURCE, profile="json")
    with sqlite3.connect(path) as con:
        call = con.execute("SELECT max(id) FROM calls").fetchone()[0]
    with access.collect_public_receipt() as outer:
        access.observe_public(SOURCE, access.PUBLIC_URL, 200, call)
        with access.collect_public_receipt() as cached:
            assert cached == {}
            access.observe_public(SOURCE, access.FULL_URL, 200, call)
            access.observe_public("other", access.PUBLIC_URL, 200, call)
            access.observe_public(SOURCE, access.PUBLIC_URL, 202, call)
            assert cached == {}
        assert outer == {"id": call}
    with access.collect_public_receipt() as after:
        assert after == {}
    _event(path, url=access.PUBLIC_URL, source=SOURCE, profile="json")
    assert access.open_observed(CHECK.isoformat(), call, now=NOW)
    assert not access.open_observed(CHECK.isoformat(), None, now=NOW)
    assert not access.open_observed(CHECK.isoformat(), True, now=NOW)
    assert not access.open_observed(CHECK.isoformat(), 1, now=NOW)
    assert not access.open_observed(CHECK.isoformat(), 1 << 64, now=NOW)


@pytest.mark.parametrize("cached", [False, True])
def test_preferred_report_follows_the_real_publication_envelope(
    confirmed, monkeypatch, cached
):
    from app.completeness import ARENA_LEGENDARY_EXPECTED_BUCKETS

    path, files = confirmed
    when = (NOW - timedelta(hours=13)).isoformat()
    files[SOURCE] = {
        "source_id": SOURCE,
        "state": "ok",
        "fetched_at": when,
        "serving_cached_dataset": cached,
    }
    body = {
        "source_id": SOURCE,
        "backend": "hsreplay_api",
        "fetched_at": when,
        "data": {
            "structured": {
                "type": "arena_legendary_groups",
                "source": {
                    "api_url": access.FULL_URL,
                    "selection": "confirmed_account",
                },
                "row_retrieval": {
                    "normalized_rows": 127,
                    "unexplained_drops": 0,
                    "bucket_coverage": {
                        "observed_buckets": list(ARENA_LEGENDARY_EXPECTED_BUCKETS),
                        "unknown_buckets": [],
                        "missing_buckets": [],
                        "duplicate_bucket_package_keys": [],
                    },
                },
                "groups": [{}] * 127,
            }
        },
    }
    monkeypatch.setattr(access, "load_dataset", lambda name: body)
    assert access.confirmed(SOURCE, now=NOW) is (not cached)
    body["state"] = "error"
    assert not access.confirmed(SOURCE, now=NOW)
    del body["state"]
    body["data"]["structured"]["row_retrieval"]["bucket_coverage"][
        "observed_buckets"
    ].pop()
    assert not access.confirmed(SOURCE, now=NOW)
    body["data"]["structured"]["row_retrieval"] = None
    assert not access.confirmed(SOURCE, now=NOW)
