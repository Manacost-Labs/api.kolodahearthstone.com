from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from urllib.response import addinfourl

import pytest

from app.meta_intelligence.budget import BudgetExceeded, begin_attempt, summary
from app.meta_intelligence.models import Settings
from app.meta_intelligence.store import Store
from app.scrape_do_backend import ScrapeDoTransientError, scrape_url_sync
from app.scrape_do_budget import ScrapeDoBudgetExceeded, open_budgeted


class Response(io.BytesIO):
    status = 200

    def __init__(self, value: bytes, headers=None):
        super().__init__(value)
        self.headers = headers or {}


@pytest.fixture
def local_budget(tmp_path, monkeypatch):
    from app.hsreplay_client import _transport_state

    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_SCRAPE_DO_TOKEN", "test-token")
    monkeypatch.setenv("HS_SCRAPE_DO_MONTHLY_CREDIT_LIMIT", "1000")
    monkeypatch.setenv("HS_SCRAPE_DO_PRIORITY_CREDIT_RESERVE", "0")
    monkeypatch.setattr("app.meta_intelligence.budget.begin_attempt", lambda _url: None)
    # These are independent ledger checks, not all slices of one refresh.
    refresh_context = _transport_state.set(None)
    try:
        yield
    finally:
        _transport_state.reset(refresh_context)


def snapshot(used: int):
    return Response(
        json.dumps(
            {
                "IsActive": True,
                "MaxMonthlyRequest": 250000,
                "RemainingMonthlyRequest": 250000 - used,
            }
        ).encode()
    )


def test_does_not_send_paid_request_when_opening_usage_leaves_no_room(
    local_budget, monkeypatch
):
    def opener(request, timeout):
        path = urllib.parse.urlsplit(request.full_url).path
        if path == "/info":
            return snapshot(998)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "5"})

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)


@pytest.mark.parametrize("redirect_opening", [False, True])
def test_guarded_scrape_do_requests_never_follow_provider_redirects(
    local_budget, monkeypatch, redirect_opening
):
    sent = []

    class FixtureTransport(urllib.request.HTTPSHandler):
        def https_open(self, request):
            path = urllib.parse.urlsplit(request.full_url).path
            sent.append(path)
            headers = Message()
            status, body = 200, b"irrelevant redirected body"
            if path == "/info" and not redirect_opening:
                body = snapshot(800).getvalue()
            if path == ("/info" if redirect_opening else "/"):
                status, body = 302, b"unexpected redirect"
                headers["Location"] = "https://api.scrape.do/redirected"
                headers["Scrape.do-Request-Cost"] = "200"
            response = addinfourl(io.BytesIO(body), headers, request.full_url, status)
            response.msg = "fixture"
            return response

    monkeypatch.setattr(urllib.request, "HTTPSHandler", FixtureTransport)
    monkeypatch.setattr(urllib.request, "_opener", None)
    request = urllib.request.Request("https://api.scrape.do/?token=test-token")
    expected_error = ScrapeDoBudgetExceeded if redirect_opening else urllib.error.HTTPError
    with pytest.raises(expected_error):
        open_budgeted(request, timeout=1, token="test-token")

    if not redirect_opening:
        # A redirect never grants a second send, but its original receipt is billed.
        with pytest.raises(ScrapeDoBudgetExceeded, match="monthly credit limit reached"):
            open_budgeted(request, timeout=1, token="test-token")
    assert sent == (["/info"] if redirect_opening else ["/info", "/"])


def test_screenshot_is_always_sent_with_rendering(local_budget, monkeypatch):
    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(800)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        assert params["render"] == ["true"]
        return Response(
            b'{"content":"fresh","screenShots":[{"image":"offline-image"}]}',
            {"Scrape.do-Request-Cost": "5"},
        )

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    result = scrape_url_sync("https://www.hsguru.com/meta", render=False, screenshot=True)
    assert result.request_cost == 5


def test_monthly_cap_reserves_for_provider_price_override(local_budget, monkeypatch):
    monkeypatch.setenv("HS_SCRAPE_DO_MONTHLY_CREDIT_LIMIT", "215000")

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(214995)
        pytest.fail("provider could bill eight credits against the remaining five")

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)


@pytest.mark.parametrize(
    ("status", "reason", "cost", "basis", "blocked"),
    [
        (None, "timeout", 0, "reported", True),
        (None, "IncompleteRead", 0, "reported", True),
        (200, None, 1, "estimated", True),
        (200, "content_error", 1, "reported", True),
        (502, "http_502", 0, "reported", False),
    ],
)
def test_opening_reserves_unpriced_legacy_calls_after_account_renewal(
    local_budget, monkeypatch, status, reason, cost, basis, blocked
):
    import time
    from datetime import UTC, datetime, timedelta

    from app import provider_usage, scrape_do_budget

    target = "https://www.hsguru.com/meta"
    for known in (200, 200, 200, 100):
        assert provider_usage.record_call(
            "scrape_do", url=target, started=time.monotonic(), status=200, cost=known
        ) is not None
    assert provider_usage.record_call(
        "scrape_do", url=target, started=time.monotonic(), status=status,
        reason=reason, cost=cost, cost_basis=basis, outcome="failed" if reason else None,
    ) is not None
    now = datetime.now(UTC) + timedelta(seconds=2)
    monkeypatch.setattr(scrape_do_budget, "_utcnow", lambda: now)

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(0)  # Provider billing cycle renewed during the UTC month.
        if blocked:
            pytest.fail("unpriced pre-cutover request could exhaust the UTC budget")
        return Response(b"fresh", {"Scrape.do-Request-Cost": "5"})

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    if blocked:
        with pytest.raises(BudgetExceeded):
            scrape_url_sync(target)
    else:
        assert scrape_url_sync(target).html == "fresh"


@pytest.mark.parametrize("submitted", [False, True])
def test_meta_lab_only_counts_refusal_if_a_request_was_sent(
    local_budget, monkeypatch, submitted
):
    store = Store()
    settings = Settings(enabled=True)
    monkeypatch.setattr(
        "app.meta_intelligence.budget.begin_attempt",
        lambda url: begin_attempt(url, store=store, settings=settings),
    )

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(800 if submitted else 1000)
        if not submitted:
            pytest.fail("pre-flight refusal sent a paid request")
        return Response(b"fresh", {"Scrape.do-Request-Cost": "5"})

    def settlement_unavailable(*_args):
        raise ScrapeDoBudgetExceeded("credit ledger unavailable")

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    monkeypatch.setattr("app.scrape_do_budget._settle", settlement_unavailable)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)
    state = summary(store, settings)
    assert state["requests"] == int(submitted)
    assert state["unknown_cost_requests"] == int(submitted)
    assert state["reserved_or_unknown_credits"] == (settings.reserve if submitted else 0)


def test_two_workers_cannot_spend_the_same_final_slot(local_budget, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(800)
        entered.set()
        release.wait(5)
        return Response(
            b"fresh",
            {"Scrape.do-Request-Cost": "5", "Scrape.do-Remaining-Credits": "249195"},
        )

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(scrape_url_sync, "https://www.hsguru.com/meta", render=True)
        try:
            assert entered.wait(3)
            with pytest.raises(BudgetExceeded):
                scrape_url_sync("https://hsreplay.net/meta/", render=True)
        finally:
            release.set()
        assert first.result(timeout=3).html == "fresh"


def test_receipt_releases_only_unused_reservation(local_budget, monkeypatch):
    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(795)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "3"})

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    for _ in range(2):
        assert (
            scrape_url_sync("https://www.hsguru.com/meta", render=True).request_cost
            == 3
        )
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)


def test_missing_receipt_keeps_full_reservation(local_budget, monkeypatch):
    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(800)
        return Response(b"fresh")

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    assert scrape_url_sync("https://www.hsguru.com/meta", render=True).html == "fresh"
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)


def test_parsesunix_uses_the_same_credit_balance(local_budget, monkeypatch):
    from web_scraper.providers.base import (
        ProviderError,
        ProviderErrorKind,
        ProviderRequest,
    )

    from app.parsesunix_transport import _ConfiguredScrapeDoProvider

    def opener(request, timeout):
        path = urllib.parse.urlsplit(request.full_url).path
        if path == "/info":
            return snapshot(800)
        return Response(
            b"fresh",
            {"Scrape.do-Request-Cost": "1", "Scrape.do-Target-Status-Code": "200"},
        )

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    assert scrape_url_sync("https://www.hsguru.com/meta", render=False).html == "fresh"
    with pytest.raises(ProviderError) as error:
        _ConfiguredScrapeDoProvider(("normal",)).fetch(
            ProviderRequest("https://www.hsguru.com/meta", "normal")
        )
    assert error.value.kind is ProviderErrorKind.QUOTA and not error.value.retryable


def test_invalid_opening_usage_does_not_allow_paid_call(local_budget, monkeypatch):
    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            raise TimeoutError("account lookup timed out")
        pytest.fail("sent a paid request without establishing opening usage")

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with pytest.raises(BudgetExceeded, match="opening account usage"):
        scrape_url_sync("https://www.hsguru.com/meta", render=False)


def test_charge_above_price_bound_stops_the_account(local_budget, monkeypatch):
    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(100)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "201"})

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    assert scrape_url_sync("https://www.hsguru.com/meta", render=True).request_cost == 201
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=False)


def test_priority_reserve_never_bypasses_the_hard_limit(local_budget, monkeypatch):
    from app.provider_usage import usage_source

    monkeypatch.setenv("HS_SCRAPE_DO_PRIORITY_CREDIT_RESERVE", "10")

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(795)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "5"})

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=False)
    with usage_source("hsguru_meta_matrix:standard|legend|past_day|any_player"):
        for _ in range(2):
            assert (
                scrape_url_sync("https://www.hsguru.com/meta", render=True).request_cost
                == 5
            )
        with pytest.raises(BudgetExceeded):
            scrape_url_sync("https://www.hsguru.com/meta", render=True)


def test_unresolved_request_carries_across_month_even_after_one_hour(
    local_budget, monkeypatch
):
    from datetime import UTC, datetime

    from app import scrape_do_budget

    moment = datetime(2026, 11, 30, 21, tzinfo=UTC)
    monkeypatch.setattr(scrape_do_budget, "_utcnow", lambda: moment)

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(0 if moment.month == 11 else 800)
        raise TimeoutError("receipt unknown")

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with pytest.raises(ScrapeDoTransientError, match="timed out"):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)
    moment = datetime(2026, 12, 1, 2, tzinfo=UTC)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)


def test_late_price_drift_blocks_new_month(local_budget, monkeypatch):
    from datetime import UTC, datetime

    from app import scrape_do_budget

    moment = datetime(2026, 11, 30, 23, 58, tzinfo=UTC)
    monkeypatch.setattr(scrape_do_budget, "_utcnow", lambda: moment)

    def opener(request, timeout):
        nonlocal moment
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(2)
        moment = datetime(2026, 12, 1, 0, 0, 30, tzinfo=UTC)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "201"})

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    scrape_url_sync("https://www.hsguru.com/meta", render=True)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=False)


def test_opening_usage_includes_legacy_parsesunix_charges(
    local_budget, monkeypatch, tmp_path
):
    import sqlite3
    from datetime import UTC, datetime

    from web_scraper.budget import BudgetLedger

    from app import scrape_do_budget

    moment = datetime(2026, 12, 8, 12, tzinfo=UTC)
    monkeypatch.setattr(scrape_do_budget, "_utcnow", lambda: moment)
    path = tmp_path / "parsesunix" / "provider_budget.sqlite3"
    path.parent.mkdir()
    BudgetLedger(path, daily_credit_limit=100)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO usage_events(request_id, day, provider, credits, money) VALUES(?,?,?,?,?)",
            ("old-call", "2026-12-01", "scrape.do", "801", "0"),
        )

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(2)
        pytest.fail("legacy charges were not accounted for")

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)


@pytest.mark.parametrize("hold_day", ["2026-11-30", "2026-12-01"])
def test_opening_keeps_legacy_uncertain_hold_separate(
    local_budget, monkeypatch, tmp_path, hold_day
):
    import sqlite3
    from datetime import UTC, datetime

    from web_scraper.budget import BudgetLedger

    from app import scrape_do_budget

    monkeypatch.setattr(
        scrape_do_budget, "_utcnow", lambda: datetime(2026, 12, 8, 12, tzinfo=UTC)
    )
    path = tmp_path / "parsesunix" / "provider_budget.sqlite3"
    path.parent.mkdir()
    BudgetLedger(path, daily_credit_limit=100)
    with sqlite3.connect(path) as db:
        db.execute(
            """INSERT INTO reservations(reservation_id, day, provider, strategy_id,
               target_hash, credits, state, created_at) VALUES(?,?,?,?,?,?,?,?)""",
            ("old-hold", hold_day, "scrape.do", "normal", "target", "10", "UNKNOWN", 0),
        )

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(800)
        return Response(b"would overspend", {"Scrape.do-Request-Cost": "5"})

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)


def test_legacy_sdk_unknown_hold_reserves_possible_provider_price(
    local_budget, monkeypatch, tmp_path
):
    import sqlite3
    from datetime import UTC, datetime

    from web_scraper.budget import BudgetLedger

    from app import scrape_do_budget

    monkeypatch.setattr(
        scrape_do_budget, "_utcnow", lambda: datetime(2026, 12, 8, 12, tzinfo=UTC)
    )
    path = tmp_path / "parsesunix" / "provider_budget.sqlite3"
    path.parent.mkdir()
    BudgetLedger(path, daily_credit_limit=100)
    with sqlite3.connect(path) as db:
        db.execute(
            """INSERT INTO reservations(reservation_id, day, provider, strategy_id,
               target_hash, credits, state, created_at) VALUES(?,?,?,?,?,?,?,?)""",
            ("old-hold", "2026-11-30", "scrape.do", "normal", "target", "3", "UNKNOWN", 0),
        )

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(650)
        pytest.fail("the old three-credit hold may represent a 200-credit charge")

    monkeypatch.setattr("app.scrape_do_budget._open_single_request", opener)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta")
