"""Source-owned response contracts consumed by the ParsesUnix bridge.

These contracts prove that the acquired document has the expected wire shape.
Dataset semantics, completeness, freshness and publication remain in the
existing application gates.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from web_scraper import ResponseContract

from .post_patch_policy import effective_contract_min_html_bytes
from .source_contracts import get_contract
from .source_tiers import (
    API_FIRST_SOURCE_IDS,
    BROWSER_PATCHRIGHT_IDS,
    LIGHT_API_IDS,
    MEDIUM_API_IDS,
)
from .sources import Source
from .trinket_slices import (
    LEGACY_DEFAULT_TRINKET_SOURCE_IDS,
    TRINKET_SLICE_SOURCE_IDS,
)

STRICT_HSREPLAY_TRINKET_SOURCE_IDS = frozenset(
    (*LEGACY_DEFAULT_TRINKET_SOURCE_IDS, *TRINKET_SLICE_SOURCE_IDS)
)
STRICT_HSREPLAY_HERO_SOURCE_IDS = frozenset(
    {
        "hsreplay_battlegrounds_heroes",
        "hsreplay_battlegrounds_hero_details",
    }
)
STRICT_HSREPLAY_JSON_SOURCE_IDS = frozenset(
    STRICT_HSREPLAY_TRINKET_SOURCE_IDS | STRICT_HSREPLAY_HERO_SOURCE_IDS
)
SPECIALIZED_API_SOURCE_IDS = frozenset(
    LIGHT_API_IDS
    | MEDIUM_API_IDS
    | BROWSER_PATCHRIGHT_IDS
    | API_FIRST_SOURCE_IDS
)


def page_response_contract(source: Source) -> ResponseContract:
    """Return the fail-closed HTML contract for a registered page source."""

    source_contract = get_contract(source.id)
    minimum = effective_contract_min_html_bytes(
        source.id,
        source_contract.min_html_bytes if source_contract else 2_000,
        source_contract.early_min_html_bytes if source_contract else None,
    )
    canary_by_family = {
        ("hsguru", "meta"): "/archetype/",
        ("hsguru", "matchups"): "matchup",
        ("hsguru", "streamer_decks"): "streamer",
        ("heartharena", "arena"): "tierlist",
        ("hearthstone-decks", "ranked"): "hearthstone-decks",
        ("metastats", "ranked"): "hearthstone",
        ("metastats", "matchups"): "matchup",
        ("vicious-syndicate", "matchups"): "vicious",
        ("vicious-syndicate", "meta"): "vicious",
    }
    canary = canary_by_family.get((source.site, source.category))
    if canary is None:
        host = urlsplit(source.fetch_url).hostname or ""
        if not host:
            raise ValueError(f"Source {source.id} has no response-contract host")
        canary = host.removeprefix("www.").split(".", 1)[0]
    return ResponseContract.html(
        canaries=(canary,),
        min_body_bytes=max(200, minimum),
    )


def hsreplay_json_response_contract(url: str) -> ResponseContract:
    """Return a schema proof for a known HSReplay JSON endpoint."""

    path = urlsplit(url).path.rstrip("/") + "/"
    if path == "/api/v1/battlegrounds/trinkets/":
        return ResponseContract.json(
            required_json_paths=(
                "0.trinket_dbf_id",
                "0.group",
                "0.pick_rate",
                # Placement may be explicitly null; the dedicated row
                # parser validates key presence and the full distribution.
            ),
            min_body_bytes=100,
        )
    if path in {
        "/api/v1/battlegrounds/heroes/",
        "/api/v1/battlegrounds/duos/heroes/",
    }:
        # Only the identity of a row is always present. HSReplay answers
        # ``null`` placement statistics for a hero with too few games in the
        # slice (16 of 90 heroes in Top 1% on 2026-11-16), and such a hero can
        # be the first row: requiring the statistics of row 0 rejected a
        # healthy answer. The parsers check that the list as a whole carries
        # placement statistics.
        return ResponseContract.json(
            required_json_paths=(
                "data.0.hero_dbf_id",
                "data.0.pick_rate",
            ),
            min_body_bytes=100,
        )
    if path.startswith(("/analytics/query/", "/api/v1/analytics/query/")):
        return ResponseContract.json(
            required_json_paths=("series.data",),
            min_body_bytes=100,
        )
    if path == "/api/v1/archetypes/":
        return ResponseContract.json(
            required_json_paths=("data.0.id",),
            min_body_bytes=100,
        )
    if path.startswith("/api/v1/"):
        return ResponseContract.json(
            required_json_paths=("data",),
            min_body_bytes=20,
        )
    raise ValueError(f"No HSReplay JSON response contract for path {path}")


def hsreplay_json_contract_for_source(
    source_id: str,
    url: str,
) -> ResponseContract | None:
    """Return the first bounded HSReplay API rollout slice, or no contract yet."""

    if source_id not in STRICT_HSREPLAY_JSON_SOURCE_IDS:
        return None
    return hsreplay_json_response_contract(url)


def specialized_api_response_contract(source: Source) -> ResponseContract:
    """Prove a dedicated adapter returned a typed JSON document before publish."""

    if source.id not in SPECIALIZED_API_SOURCE_IDS:
        raise ValueError(f"Source {source.id} is not a specialized API source")
    source_contract = get_contract(source.id)
    if source_contract is None or not source_contract.structured_type:
        raise ValueError(f"Source {source.id} has no structured response contract")
    required_paths = ("type",)
    if source.id == "vicious_syndicate_radars":
        required_paths = (
            "type",
            "issue",
            "latest_report_issue",
            "upstream_state",
            "diagnostics.radar_urls",
        )
    return ResponseContract.json(
        required_json_paths=required_paths,
        min_body_bytes=20,
    )


def hsguru_deck_detail_response_contract() -> ResponseContract:
    """Require a visible deckstring before a detail page can enrich a row."""

    return ResponseContract.html(
        canaries=("AAE",),
        min_body_bytes=1_000,
    )
