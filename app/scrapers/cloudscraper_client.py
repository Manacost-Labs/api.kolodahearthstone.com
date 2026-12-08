from __future__ import annotations

import asyncio

from ..scrape_do_budget import check_paid_provider_send
from ..sources import Source
from .base import FetchResult
from .proxy import assert_proxy_configured, cloudscraper_proxies


def _fetch_sync(source: Source) -> FetchResult:
    import cloudscraper

    assert_proxy_configured()
    session = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "linux", "mobile": False},
    )
    url = source.fetch_url or source.url
    proxies = cloudscraper_proxies(source.id, page_url=url)
    if source.site == "hsreplay":
        session.trust_env = False
    if proxies:
        # A challenge or redirect can cause more than one prepared request.
        original_send = session.send

        def guarded_send(request, **kwargs):
            check_paid_provider_send(url)
            return original_send(request, **kwargs)

        session.send = guarded_send
    response = session.get(url, proxies=proxies, timeout=60)
    response.raise_for_status()
    return FetchResult(
        html=response.text,
        final_url=str(response.url),
        backend="cloudscraper",
        http_status=response.status_code,
    )


async def fetch_via_cloudscraper(source: Source) -> FetchResult:
    return await asyncio.to_thread(_fetch_sync, source)
