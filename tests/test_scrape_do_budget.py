from __future__ import annotations

import io
import json
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.meta_intelligence.budget import BudgetExceeded
from app.scrape_do_backend import scrape_url_sync


class Response(io.BytesIO):
    status = 200

    def __init__(self, value: bytes, headers=None):
        super().__init__(value)
        self.headers = headers or {}


@pytest.fixture
def local_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HS_SCRAPE_DO_TOKEN", "test-token")
    monkeypatch.setenv("HS_SCRAPE_DO_MONTHLY_CREDIT_LIMIT", "100")
    monkeypatch.setenv("HS_SCRAPE_DO_PRIORITY_CREDIT_RESERVE", "0")
    monkeypatch.setattr("app.meta_intelligence.budget.begin_attempt", lambda _url: None)


def snapshot(used: int):
    return Response(
        json.dumps(
            {
                "IsActive": True,
                "MaxMonthlyRequest": 1000,
                "RemainingMonthlyRequest": 1000 - used,
            }
        ).encode()
    )


def test_does_not_send_paid_request_when_opening_usage_leaves_no_room(
    local_budget, monkeypatch
):
    def opener(request, timeout):
        path = urllib.parse.urlsplit(request.full_url).path
        if path == "/info":
            return snapshot(98)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "5"})

    monkeypatch.setattr("urllib.request.urlopen", opener)
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=True)


def test_two_workers_cannot_spend_the_same_final_slot(local_budget, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(95)
        entered.set()
        release.wait(5)
        return Response(
            b"fresh",
            {"Scrape.do-Request-Cost": "5", "Scrape.do-Remaining-Credits": "900"},
        )

    monkeypatch.setattr("urllib.request.urlopen", opener)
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
            return snapshot(90)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "3"})

    monkeypatch.setattr("urllib.request.urlopen", opener)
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
            return snapshot(95)
        return Response(b"fresh")

    monkeypatch.setattr("urllib.request.urlopen", opener)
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
            return snapshot(99)
        return Response(
            b"fresh",
            {"Scrape.do-Request-Cost": "1", "Scrape.do-Target-Status-Code": "200"},
        )

    monkeypatch.setattr("urllib.request.urlopen", opener)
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

    monkeypatch.setattr("urllib.request.urlopen", opener)
    with pytest.raises(BudgetExceeded, match="opening account usage"):
        scrape_url_sync("https://www.hsguru.com/meta", render=False)


def test_charge_above_price_bound_stops_the_account(local_budget, monkeypatch):
    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(80)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "8"})

    monkeypatch.setattr("urllib.request.urlopen", opener)
    assert scrape_url_sync("https://www.hsguru.com/meta", render=True).request_cost == 8
    with pytest.raises(BudgetExceeded):
        scrape_url_sync("https://www.hsguru.com/meta", render=False)


def test_priority_reserve_never_bypasses_the_hard_limit(local_budget, monkeypatch):
    from app.provider_usage import usage_source

    monkeypatch.setenv("HS_SCRAPE_DO_PRIORITY_CREDIT_RESERVE", "10")

    def opener(request, timeout):
        if urllib.parse.urlsplit(request.full_url).path == "/info":
            return snapshot(90)
        return Response(b"fresh", {"Scrape.do-Request-Cost": "5"})

    monkeypatch.setattr("urllib.request.urlopen", opener)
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
