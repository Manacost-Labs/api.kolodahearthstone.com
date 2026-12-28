from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from . import phoenix_transport as phoenix
from .config import source_operationally_enabled
from .exit_codes import ExitCode
from .fetcher import refresh_sources
from .source_state import SourceState
from .sources import SOURCE_BY_ID

DEFAULT_ENV_FILE = Path("/etc/hs-data-api.env")
logger = logging.getLogger(__name__)
_API_TOKEN_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{12}")


def _normalize_api_token_revoke_argv(argv: list[str]) -> list[str]:
    """Keep valid token IDs that begin with ``-`` positional for argparse."""

    if (
        len(argv) == 3
        and argv[:2] == ["api-token", "revoke"]
        and argv[2].startswith("-")
        and _API_TOKEN_ID_PATTERN.fullmatch(argv[2]) is not None
    ):
        return [*argv[:2], "--", argv[2]]
    return argv


def _run_pipeline_command_with_telemetry(
    source_id: str,
    operation: Callable[[], dict[str, object]],
    *,
    diagnostic: bool = False,
    refresh_window_id: str | None = None,
    allow_scrape_source: bool = False,
) -> dict[str, object]:
    """Run one dedicated pipeline and persist its terminal outcome best-effort.

    The UUID makes the logical run process-safe. Telemetry always receives a
    copy of the command result, so normalization cannot alter the JSON payload,
    exit code, or exception observed by the scheduler.
    """

    run_id = f"pipeline:{source_id}:{uuid.uuid4().hex}"

    def record(status: dict[str, object]) -> None:
        try:
            from .reliability_telemetry import record_terminal_results

            source = SOURCE_BY_ID.get(source_id)
            if source is None or (
                source.kind != "pipeline"
                and not (allow_scrape_source and source.kind == "scrape")
            ):
                raise ValueError(f"Unregistered pipeline source: {source_id}")
            if refresh_window_id is None:
                record_terminal_results(run_id, [status])
            else:
                record_terminal_results(
                    run_id,
                    [status],
                    refresh_window_id=refresh_window_id,
                )
        except Exception as telemetry_exc:  # noqa: BLE001 - telemetry is best-effort
            logger.warning(
                "Pipeline reliability telemetry write failed for %s: %s",
                source_id,
                type(telemetry_exc).__name__,
            )

    try:
        result = operation()
    except Exception as exc:
        terminal: dict[str, object]
        if diagnostic:
            terminal = {
                "source_id": source_id,
                "state": "skipped",
                "skipped": True,
                "reason": "diagnostic_run",
            }
        else:
            terminal = {
                "source_id": source_id,
                "state": (
                    SourceState.TIMED_OUT
                    if isinstance(exc, TimeoutError)
                    else SourceState.FETCH_ERROR
                ),
                "failure_reason_code": (
                    "timeout" if isinstance(exc, TimeoutError) else "unknown"
                ),
            }
        if not diagnostic and source_id == "hsreplay_archetypes" and (stop := phoenix.batch_stop(exc)):
            terminal.update(phoenix.stop_fields(stop.reason))
            terminal.update(phoenix.observed_stop_http(exc))
        screenshot_contract_failure = isinstance(exc, ValueError) or (
            isinstance(exc, RuntimeError)
            and str(exc) == "Firecrawl response did not include screenshot"
        )
        if (
            not diagnostic
            and source_id == "hsreplay_battlegrounds_compositions_screenshot"
        ):
            from .hsreplay_bg_screenshots import CaptureTransportError

            if isinstance(exc, CaptureTransportError):
                terminal.update(exc.fields)
            if screenshot_contract_failure or terminal["failure_reason_code"] == "contract":
                terminal.update(
                    state=SourceState.QUALITY_ERROR,
                    failure_reason_code="contract",
                )
        record(terminal)
        raise

    terminal = dict(result)
    for name, value in phoenix.pipeline_fields(source_id, result).items():
        if name == "state":
            terminal[name] = value
        else:
            terminal.setdefault(name, value)
    terminal["source_id"] = source_id
    if (
        source_id == "hsguru_meta_matrix"
        and terminal.get("scheduled_targets_complete") is True
        and terminal.get("fresh_candidate_published") is False
    ):
        # The reliability classifier treats any ordinary OK as a fresh
        # publication, which is not true for a mixed-cadence snapshot.
        terminal.update(skipped=True, reason="mixed_cadence_publication")
    state = str(terminal.get("state") or "").strip().lower()
    diagnostic_run = (
        diagnostic
        or terminal.get("diagnostic") is True
        or state in {"diagnostic", "diagnostic_failed"}
    )
    if diagnostic_run:
        terminal.update(
            state="skipped",
            skipped=True,
            reason="diagnostic_run",
        )
    skipped = terminal.get("skipped") is True or state in {"locked", "skipped"}
    if not skipped and source_id == "hsreplay_battlegrounds_compositions_screenshot":
        mime_suffixes = {
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
        }
        mime = str(terminal.get("image_mime") or "").strip().lower()
        image_path = Path(str(terminal.get("image_path") or ""))
        image_bytes = terminal.get("image_bytes")
        validated_capture = (
            terminal.get("ok") is True
            and mime in mime_suffixes
            and image_path.suffix.casefold() == mime_suffixes.get(mime)
            and isinstance(image_bytes, int)
            and not isinstance(image_bytes, bool)
            and image_bytes > 0
        )
        terminal["state"] = (
            SourceState.OK if validated_capture else SourceState.QUALITY_ERROR
        )
        if not validated_capture:
            terminal["failure_reason_code"] = "contract"
    elif (
        not skipped and terminal.get("ok") is True and terminal.get("published") is True
    ):
        if state == SourceState.PARTIAL:
            terminal["state"] = SourceState.OK
            terminal["provisional"] = True
        elif not state:
            terminal["state"] = SourceState.OK

    record(terminal)
    return result


def _hsguru_refresh_exit(
    source_id: str, result: dict[str, object], *, scheduled: bool
) -> int:
    if result.get("ok") and result.get("published"):
        return int(ExitCode.OK)
    if scheduled:
        if result.get("state") == "locked" or result.get("published"):
            return int(ExitCode.DEGRADED)
        if phoenix.nothing_due(source_id, result):
            return int(ExitCode.OK)
        stop = result.get("stop_reason")
        if (
            result.get("serving_cached_dataset") is True
            and result.get("fetched_at")
            and isinstance(stop, str)
            and stop.startswith("phoenix_")
            and phoenix.stop_fields(stop)
        ):
            return int(ExitCode.DEGRADED)
    return int(ExitCode.ERROR)


def _hsreplay_refresh_exit(
    source_id: str, result: dict[str, object], *, scheduled: bool
) -> int:
    if scheduled and result.get("state") == "locked":
        return int(ExitCode.DEGRADED)
    if result.get("ok") and (
        result.get("published")
        or (source_id == "hsreplay_assemble" and not scheduled and result.get("state") == "locked")
        or ((scheduled or source_id == "hsreplay_assemble") and phoenix.nothing_due(source_id, result))
    ):
        return int(ExitCode.OK)
    if result.get("published") or (
        scheduled
        and result.get("serving_cached_dataset") is True
        and result.get("fetched_at")
    ):
        return int(ExitCode.DEGRADED)
    return int(ExitCode.ERROR)


def _is_fresh_refresh_result(result: dict[str, object]) -> bool:
    return (
        result.get("state") == SourceState.OK
        and not result.get("serving_cached_dataset")
    )


def _is_handled_refresh_degradation(result: dict[str, object]) -> bool:
    if result.get("serving_cached_dataset"):
        return True
    return (
        result.get("state") == "locked"
        and result.get("skipped") is True
        and result.get("reason") == "resource_locked"
    )


def _scheduled_refresh_exit_code(
    results: list[dict[str, object]],
    *,
    expected_ids: set[str] | None = None,
) -> int:
    """Keep schedulers green only when every source remains serviceable."""
    if expected_ids:
        returned_ids = {
            str(result.get("source_id") or "")
            for result in results
        }
        if not expected_ids.issubset(returned_ids):
            return int(ExitCode.ERROR)

    degraded = False
    for result in results:
        if result.get("skipped") is True and result.get("reason") in {
            "matrix_slice_not_newer",
            "matrix_slice_reused",
        }:
            continue
        if _is_fresh_refresh_result(result):
            continue
        if _is_handled_refresh_degradation(result):
            degraded = True
            continue
        return int(ExitCode.ERROR)
    return int(ExitCode.DEGRADED if degraded else ExitCode.OK)


async def _refresh_scheduled_api_tiers(
    *,
    schedule_id: str | None = None,
) -> tuple[list[dict[str, object]], int]:
    refresh_window_id: str | None = None
    if schedule_id is not None:
        from .schedule_ledger import claim_occurrence_or_unscheduled
        from .source_tiers import LIGHT_API_IDS, MEDIUM_API_IDS

        refresh_window_id = claim_occurrence_or_unscheduled(
            schedule_id,
            sorted(LIGHT_API_IDS | MEDIUM_API_IDS),
        )
    tier_runs: list[dict[str, object]] = []
    exit_codes: list[int] = []
    for tier in ("light_api", "medium_api"):
        if refresh_window_id is None:
            results = await refresh_sources(
                None,
                tier=tier,
                respect_section_controls=True,
            )
        else:
            results = await refresh_sources(
                None,
                tier=tier,
                respect_section_controls=True,
                refresh_window_id=refresh_window_id,
            )
        exit_code = _scheduled_refresh_exit_code(results)
        tier_runs.append(
            {
                "tier": tier,
                "exit_code": exit_code,
                "results": results,
            }
        )
        exit_codes.append(exit_code)

    if int(ExitCode.ERROR) in exit_codes:
        return tier_runs, int(ExitCode.ERROR)
    if int(ExitCode.DEGRADED) in exit_codes:
        return tier_runs, int(ExitCode.DEGRADED)
    return tier_runs, int(ExitCode.OK)


def load_env_file(path: Path = DEFAULT_ENV_FILE) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        # Always trust /etc/hs-data-api.env for app settings (avoid stale shell exports).
        if key.startswith(
            (
                "HS_API_",
                "HS_BRIGHTDATA_",
                "HS_FETCH_",
                "HS_FIRESTONE_",
                "HS_HSGURU_",
                "HS_FLARESOLVERR_",
                "HS_IPROYAL_",
                "HS_PROXY_",
                "HSREPLAY_",
                "VICIOUS_SYNDICATE_",
                "TELEGRAM_",
            )
        ) or key not in os.environ:
            os.environ[key] = value


def parse_args(argv: list[str]) -> argparse.Namespace:
    argv = _normalize_api_token_revoke_argv(argv)
    parser = argparse.ArgumentParser(description="Refresh Hearthstone data sources.")
    sub = parser.add_subparsers(dest="command", required=True)
    refresh = sub.add_parser("refresh")
    refresh.add_argument("--all", action="store_true", help="Refresh every configured source.")
    refresh.add_argument("--source", action="append", default=[], help="Refresh one source id.")
    refresh.add_argument(
        "--require-all-ok",
        action="store_true",
        help="Exit non-zero unless every selected source publishes a fresh dataset.",
    )
    refresh.add_argument(
        "--tier",
        choices=[
            "light_api",
            "medium_api",
            "browser_patchright",
            "browser_protected",
        ],
        help="Refresh only sources in this tier (for split cron).",
    )
    refresh.add_argument(
        "--lab-backends",
        action="store_true",
        help="Use HS_FETCH_BACKENDS_LAB (includes cloakbrowser) for this run only.",
    )
    refresh.add_argument(
        "--scheduled",
        action="store_true",
        help="Honor per-section enable/disable controls for a scheduled run.",
    )
    refresh.add_argument(
        "--firestone-bg-heroes",
        action="store_true",
        help="Select the configured Firestone Solo and Duos hero snapshots.",
    )
    refresh.add_argument(
        "--schedule-id",
        help="Bind a scheduled run to an existing durable ledger occurrence.",
    )
    refresh_post_patch = sub.add_parser(
        "refresh-post-patch",
        help=(
            "Refresh every operational early-policy scrape source while the "
            "bounded post-patch window is active."
        ),
    )
    refresh_post_patch.add_argument(
        "--schedule-id",
        help="Bind the post-patch run to a durable ledger occurrence.",
    )
    refresh_api_tiers = sub.add_parser(
        "refresh-api-tiers",
        help=(
            "Refresh scheduled light_api and medium_api tiers and aggregate "
            "their exit status."
        ),
    )
    refresh_api_tiers.add_argument(
        "--schedule-id",
        help="Bind both API tier batches to one durable ledger occurrence.",
    )
    reconcile_ledger = sub.add_parser(
        "reconcile-schedule-ledger",
        help="Materialize future expected parser runs in durable telemetry.",
    )
    reconcile_ledger.add_argument(
        "--horizon-hours",
        type=float,
        default=48.0,
        help="How far ahead to materialize expected runs (1-48 hours).",
    )
    brightdata_init = sub.add_parser(
        "brightdata-init-usage",
        help=(
            "Initialize the local Bright Data usage ledger once from the "
            "provider dashboard baseline."
        ),
    )
    brightdata_init.add_argument(
        "--billed-requests",
        type=int,
        required=True,
        help="Requests already billed in the current UTC month.",
    )
    scheduled_check = sub.add_parser(
        "scheduled-check",
        help="Exit 0 when a source's scheduled section is enabled, otherwise exit 1.",
    )
    scheduled_check.add_argument("--source", required=True, help="Configured source id.")
    sub.add_parser("proxy-check", help="Verify HS_FETCH_PROXY_URL egress IP.")
    sub.add_parser(
        "proxy-rotation-check",
        help="Sample egress IPs (rotation test; set HS_IPROYAL_ROTATE_PER_FETCH=true for max spread).",
    )
    pf = sub.add_parser("preflight", help="Run refresh preflight checks (proxy, FlareSolverr, HSReplay probe).")
    pf.add_argument("--strict", action="store_true", help="Exit 1 if any required check fails.")
    canary = sub.add_parser("canary", help="Run parser canary checks for proxy, auth and key API endpoints.")
    canary.add_argument("--strict", action="store_true", help="Exit 1 if any canary check fails.")
    freshness = sub.add_parser(
        "freshness-check",
        help="Audit stale/cached-after-failure datasets and optionally send stale alerts.",
    )
    freshness.add_argument("--since-hours", type=float, default=24.0)
    freshness.add_argument("--alert", action="store_true", help="Send configured stale Telegram alerts.")
    freshness.add_argument(
        "--exit-mode",
        choices=["health", "execution"],
        default="health",
        help=(
            "health returns an error for stale data; execution reports handled "
            "degradation separately for schedulers."
        ),
    )
    game_audit = sub.add_parser(
        "game-change-audit",
        help="Compare patch, HearthstoneJSON, wiki changes and critical site feeds.",
    )
    game_audit.add_argument("--alert", action="store_true", help="Send a Telegram alert when attention is required.")
    quality = sub.add_parser(
        "quality-check",
        help="Audit cached datasets with parser validation, source contracts and quality scores.",
    )
    quality.add_argument("--min-quality-score", type=float, default=0.85)
    quality.add_argument("--warn-quality-score", type=float, default=0.95)
    hsguru_recon = sub.add_parser("hsguru-recon", help="Inspect a HSGuru page for embedded JSON/API candidates.")
    hsguru_recon.add_argument("--url", default="https://www.hsguru.com/meta?format=2&min_games=100&rank=legend")
    sub.add_parser(
        "firecrawl-map-hsreplay",
        help="Compatibility alias for the configured HSReplay sitemap reader.",
    )
    sub.add_parser(
        "scrape-do-map-hsreplay",
        help="Fetch HSReplay sitemaps and rebuild the derived HSReplay index.",
    )
    sub.add_parser(
        "rebuild-hsreplay-index",
        help="Rebuild the derived HSReplay index from current cached datasets without Firecrawl credits.",
    )
    archetypes = sub.add_parser(
        "refresh-hsreplay-archetypes",
        help="Refresh the local SQLite database with HSReplay Standard archetype snapshots.",
    )
    archetypes.add_argument("--rank-range", default="LEGEND")
    archetypes.add_argument("--game-type", default="RANKED_STANDARD")
    archetypes.add_argument("--region", default="REGION_EU")
    archetypes.add_argument("--summary-time-range", default="LAST_7_DAYS")
    archetypes.add_argument("--deck-time-range", default="LAST_30_DAYS")
    archetypes.add_argument("--mulligan-time-range", default="LAST_30_DAYS")
    archetypes.add_argument(
        "--limit",
        type=int,
        default=None,
        help=(
            "Read-only diagnostic: fetch only the first N archetypes without "
            "publishing or writing snapshots."
        ),
    )
    archetypes.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    archetypes.add_argument("--schedule-id")
    bg_minions = sub.add_parser(
        "refresh-bg-minions-db",
        help="Refresh the local SQLite database with HSReplay Battlegrounds minion snapshots.",
    )
    bg_minions.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    bg_minions.add_argument("--schedule-id")
    bg_minion_stats = sub.add_parser(
        "refresh-bg-minion-stats",
        help=(
            "Refresh full HSReplay Battlegrounds minion statistics (per-round, positions, "
            "purchases, medians) for every configured MMR/time-range slice."
        ),
    )
    bg_minion_stats.add_argument(
        "--slice",
        action="append",
        default=None,
        metavar="MMR:TIME_RANGE",
        help="Diagnostic: refresh only this slice (repeatable), e.g. TOP_50_PERCENT:LAST_7_DAYS.",
    )
    bg_minion_stats.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    bg_minion_stats.add_argument("--schedule-id")
    bg_timewarped = sub.add_parser(
        "refresh-bg-timewarped",
        help=(
            "Refresh HSReplay Battlegrounds timewarped card statistics (one premium JSON "
            "read per MMR/time-range slice)."
        ),
    )
    bg_timewarped.add_argument(
        "--slice",
        action="append",
        default=None,
        metavar="MMR:TIME_RANGE",
        help="Diagnostic: refresh only this slice (repeatable), e.g. TOP_50_PERCENT:LAST_7_DAYS.",
    )
    bg_timewarped.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    bg_timewarped.add_argument("--schedule-id")
    bg_hero_stats = sub.add_parser(
        "refresh-bg-hero-stats",
        help=(
            "Refresh HSReplay Battlegrounds hero statistics (one premium JSON read per "
            "MMR/time-range slice)."
        ),
    )
    bg_hero_stats.add_argument(
        "--slice",
        action="append",
        default=None,
        metavar="MMR:TIME_RANGE",
        help="Diagnostic: refresh only this slice (repeatable), e.g. TOP_50_PERCENT:LAST_7_DAYS.",
    )
    bg_hero_stats.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    bg_hero_stats.add_argument("--schedule-id")
    bg_hero_details = sub.add_parser(
        "refresh-bg-hero-details",
        help="Refresh HSReplay Battlegrounds hero detail statistics and duos hero tier list.",
    )
    bg_hero_details.add_argument("--limit", type=int, default=None, help="Debug: refresh only first N solo heroes.")
    bg_hero_details.add_argument("--concurrency", type=int, default=3)
    bg_hero_details.add_argument("--mmr", default="TOP_50_PERCENT")
    bg_hero_details.add_argument("--time-range", default="CURRENT_BATTLEGROUNDS_PATCH")
    bg_hero_details.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    bg_hero_details.add_argument("--schedule-id")
    hsguru_matrix = sub.add_parser(
        "refresh-hsguru-meta-matrix",
        help="Refresh the unified HSGuru Standard/Wild meta matrix through Firecrawl.",
    )
    hsguru_matrix.add_argument("--concurrency", type=int, default=2)
    hsguru_matrix.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    hsguru_matrix.add_argument("--schedule-id")
    fun_decks = sub.add_parser(
        "refresh-fun-decks",
        help="Rebuild the derived fun/off-meta decks dataset from streamer candidates.",
    )
    fun_decks.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    fun_decks.add_argument("--schedule-id")
    fun_decks.add_argument(
        "--format",
        choices=("standard", "wild", "all"),
        default="all",
        help="Restrict candidate hunt to one format (standard refresh timer uses this).",
    )
    leaderboards = sub.add_parser(
        "refresh-blizzard-leaderboards",
        help=(
            "Read the official Blizzard leaderboards: live seasons in full or the "
            "past-season backfill within its page budget."
        ),
    )
    leaderboards.add_argument(
        "--scope",
        choices=("live", "history", "all"),
        default="live",
        help="live: newest season of every mode and region; history: past seasons once.",
    )
    leaderboards.add_argument(
        "--max-boards",
        type=int,
        default=None,
        help="Read at most this many boards (diagnostic runs).",
    )
    leaderboards.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    leaderboards.add_argument("--schedule-id")
    hsguru_mulligan = sub.add_parser(
        "refresh-hsguru-mulligan",
        help=(
            "Read the most overdue HSGuru mulligan and class-matchup pages of archetypes "
            "and decks using the configured data transport."
        ),
    )
    hsguru_mulligan.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Page budget of this run (default HS_HSGURU_MULLIGAN_MAX_PAGES or 10000).",
    )
    hsguru_mulligan.add_argument(
        "--estimate",
        action="store_true",
        help="Print the planned targets and steady-state pages per day; fetch nothing.",
    )
    hsguru_mulligan.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    hsguru_mulligan.add_argument("--schedule-id")
    hsguru_streamers = sub.add_parser(
        "refresh-hsguru-streamers",
        help=(
            "Read HSGuru /streaming-now, new /streamer-decks rows down to the last "
            "complete walk, and due Twitch channel profiles."
        ),
    )
    hsguru_streamers.add_argument(
        "--no-profiles",
        action="store_true",
        help="Skip the Twitch channel profiles in this run.",
    )
    hsguru_streamers.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    hsguru_streamers.add_argument("--schedule-id")
    hsreplay_mulligan = sub.add_parser(
        "refresh-hsreplay-mulligan",
        help=(
            "Read the most overdue HSReplay deck mulligan (v2) slices "
            "within the run and daily limits."
        ),
    )
    hsreplay_mulligan.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help="Limit Phoenix requests or legacy provider credits for this run.",
    )
    hsreplay_mulligan.add_argument(
        "--public-only", action="store_true",
        help="Manually check overdue public Bronze-Gold totals only. Requires Phoenix and --max-requests.",
    )
    hsreplay_mulligan.add_argument(
        "--estimate",
        action="store_true",
        help="Print the stored deck pool's targets and requests per day; fetch nothing.",
    )
    hsreplay_mulligan.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    hsreplay_mulligan.add_argument("--schedule-id")
    hsguru_matchups = sub.add_parser(
        "refresh-hsguru-matchups",
        help=(
            "Read the overdue HSGuru archetype matchup matrices "
            "for each configured slice."
        ),
    )
    hsguru_matchups.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Page budget of this run (default HS_HSGURU_MATCHUPS_MAX_PAGES or 400).",
    )
    hsguru_matchups.add_argument(
        "--estimate",
        action="store_true",
        help="Estimate the daily page budget without fetching data.",
    )
    hsguru_matchups.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    hsguru_matchups.add_argument("--schedule-id")
    hsguru_brawl = sub.add_parser(
        "refresh-hsguru-brawl",
        help="Refresh HSGuru Tavern Brawl archetype meta and decks.",
    )
    hsguru_brawl.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    hsguru_brawl.add_argument("--schedule-id")
    hsguru_esports = sub.add_parser(
        "refresh-hsguru-esports",
        help=(
            "Refresh HSGuru tournaments (standings, lineups), HSEsports points and "
            "the legacy Masters Tour archive."
        ),
    )
    hsguru_esports.add_argument(
        "--part",
        action="append",
        choices=("tournaments", "points", "legacy"),
        help="Refresh only this dataset (repeatable; default all three).",
    )
    hsguru_esports.add_argument(
        "--force-legacy",
        action="store_true",
        help="Read the legacy archive even when the last snapshot is under a week old.",
    )
    hsguru_esports.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip datasets whose admin section is disabled.",
    )
    hsguru_esports.add_argument("--schedule-id")
    card_choices = sub.add_parser(
        "refresh-hsreplay-card-choices",
        help=(
            "Read due HSReplay card choice statistics (Discover/Adapt picks) "
            "within the run and daily limits."
        ),
    )
    card_choices.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help="Limit Phoenix requests or legacy provider credits for this run.",
    )
    card_choices.add_argument(
        "--estimate",
        action="store_true",
        help="Print the planned targets and requests per week; fetch nothing.",
    )
    card_choices.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    card_choices.add_argument("--schedule-id")
    assemble = sub.add_parser(
        "refresh-hsreplay-assemble",
        help=(
            "Read the due HSReplay Assemble formats (one request "
            "each) within the daily limit."
        ),
    )
    assemble.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help="Limit Phoenix requests or legacy provider credits for this run.",
    )
    assemble.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    assemble.add_argument("--schedule-id")
    streamer_decks = sub.add_parser(
        "refresh-hsreplay-streamer-decks",
        help=(
            "Read HSReplay streamer decks (Standard/Wild Legend top 1000, Tavern "
            "Brawl; last 72 h): one JSON request per format."
        ),
    )
    streamer_decks.add_argument(
        "--scheduled",
        action="store_true",
        help="Skip this scheduled pipeline when its admin section is disabled.",
    )
    streamer_decks.add_argument("--schedule-id")
    donor_report = sub.add_parser(
        "assemble-donor-pool-report",
        help=(
            "Check the Assemble donor pool rules against the HSReplay snapshot "
            "(no network): uncovered pairs, foreign-class shows, surplus donors."
        ),
    )
    donor_report.add_argument(
        "--format", choices=("standard", "wild"), default=None, dest="format_name"
    )
    donor_report.add_argument(
        "--snapshot",
        help="JSON of /datasets/hsreplay_assemble (default: the stored dataset).",
    )
    donor_report.add_argument("--json", action="store_true", dest="as_json")
    hsguru_analysis = sub.add_parser(
        "refresh-hsguru-archetype-analysis",
        help="Refresh Legend class matchups and card stats for active HSGuru archetypes.",
    )
    hsguru_analysis.add_argument("--concurrency", type=int, default=3)
    hsguru_analysis.add_argument(
        "--scheduled",
        action="store_true",
        help="Report a usable partial refresh as handled degradation.",
    )
    hsguru_analysis.add_argument("--schedule-id")
    hsguru_scope = hsguru_analysis.add_mutually_exclusive_group()
    hsguru_scope.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Debug: refresh only the first N active archetypes.",
    )
    hsguru_scope.add_argument(
        "--recover-checkpoint",
        action="store_true",
        help="Resume a recent incomplete checkpoint with bounded provider usage.",
    )
    bg_compositions_screenshot = sub.add_parser(
        "capture-bg-compositions-screenshot",
        help="Capture a validated screenshot of HSReplay Battlegrounds compositions.",
    )
    bg_compositions_screenshot.add_argument("--scheduled", action="store_true")
    bg_compositions_screenshot.add_argument("--schedule-id")
    bg_compositions_screenshot.add_argument(
        "--stale-only",
        action="store_true",
        help="Skip provider requests while the current screenshot is less than 23 hours old.",
    )
    sub.add_parser("hsreplay-login", help="Log into HSReplay Premium and save browser session.")
    imp = sub.add_parser(
        "hsreplay-import-storage",
        help="Import Playwright storage_state JSON (export from logged-in browser).",
    )
    imp.add_argument("path", type=Path, help="Path to storage_state JSON file.")
    vicious_imp = sub.add_parser(
        "vicious-import-storage",
        help="Import Vicious Syndicate Playwright storage_state or Cookie-Editor JSON.",
    )
    vicious_imp.add_argument("path", type=Path, help="Path to exported cookie JSON file.")
    enrich = sub.add_parser("enrich-links", help="Rebuild structured data from cached links (no refetch).")
    enrich.add_argument("--source", action="append", default=[], help="Source id to enrich.")
    enrich.add_argument("--all-hsreplay", action="store_true", help="All HSReplay sources.")
    sub.add_parser(
        "telegram-setup",
        help="Fetch latest Telegram bot updates, automatically detect chat ID, and configure notifications.",
    )
    api_token = sub.add_parser(
        "api-token",
        help="Issue, list or revoke scoped API tokens.",
    )
    api_token_commands = api_token.add_subparsers(dest="token_command", required=True)
    token_issue = api_token_commands.add_parser(
        "issue",
        help="Issue a token and print its secret once.",
    )
    token_issue.add_argument("--name", required=True, help="Human-readable consumer name.")
    token_issue.add_argument(
        "--scope",
        action="append",
        required=True,
        help="Scope to grant; repeat for multiple scopes.",
    )
    token_issue.add_argument("--expires-in-days", type=int, default=90)
    api_token_commands.add_parser("list", help="List token metadata without secrets.")
    token_revoke = api_token_commands.add_parser("revoke", help="Revoke a token by id.")
    token_revoke.add_argument("token_id")
    arch_tr = sub.add_parser(
        "archetype-translations",
        help="Manage unified archetype translations store.",
    )
    arch_tr_commands = arch_tr.add_subparsers(dest="arch_tr_command", required=True)
    arch_tr_import = arch_tr_commands.add_parser(
        "import-sqlite",
        help="Import archetype_translations and archetype_deck_codes from HearthPulse SQLite.",
    )
    arch_tr_import.add_argument("source_sqlite", help="Path to HearthPulse users.sqlite.")
    arch_tr_import.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing entries when importing.",
    )
    arch_tr_commands.add_parser(
        "stats",
        help="Print counts and current revision of archetype translations.",
    )
    options = parser.parse_args(argv)
    if (
        options.command == "refresh-bg-hero-details"
        and options.limit is not None
        and not 1 <= options.limit <= 500
    ):
        bg_hero_details.error("--limit must be an integer from 1 to 500")
    return options


def _game_change_audit_exit_code(result: dict[str, object]) -> int:
    """Map an audit report to a systemd outcome.

    OK: nothing needs attention. ERROR: a critical source has a hard issue
    (missing dataset, non-ok state, stale without a failed refresh). DEGRADED:
    attention is required, but only because of patch/content changes or
    sources serving their last known good dataset after an upstream refresh
    failure; the report and alert stay visible without failing the unit.
    """

    if result.get("ok"):
        return int(ExitCode.OK)
    issues = result.get("source_issues")
    issues = issues if isinstance(issues, list) else []
    errors = sorted(
        str(issue.get("source_id"))
        for issue in issues
        if isinstance(issue, dict) and issue.get("severity") != "degraded"
    )
    degraded = sorted(
        str(issue.get("source_id"))
        for issue in issues
        if isinstance(issue, dict) and issue.get("severity") == "degraded"
    )
    patch = result.get("patch")
    patch_changed = isinstance(patch, dict) and bool(patch.get("changed"))
    if errors:
        print(
            "game-change-audit: failed; critical source errors: "
            + ", ".join(errors),
            file=sys.stderr,
        )
        return int(ExitCode.ERROR)
    print(
        "game-change-audit: degraded (attention required, not failed); "
        f"patch_changed={patch_changed}; "
        "upstream refresh failing, serving cached data: "
        + (", ".join(degraded) or "none"),
        file=sys.stderr,
    )
    return int(ExitCode.DEGRADED)


def main(argv: list[str] | None = None) -> int:
    load_env_file()
    args = parse_args(argv or sys.argv[1:])
    dedicated_refresh_window_id: str | None = None
    dedicated_schedule_sources: dict[str, frozenset[str]] = {
        "refresh-hsreplay-archetypes": frozenset({"hsreplay_archetypes"}),
        "refresh-bg-minions-db": frozenset({"hsreplay_battlegrounds_minions"}),
        "refresh-bg-hero-details": frozenset(
            {"hsreplay_battlegrounds_hero_details"}
        ),
        "refresh-bg-minion-stats": frozenset(
            {"hsreplay_battlegrounds_minion_stats"}
        ),
        "refresh-bg-timewarped": frozenset({"hsreplay_battlegrounds_timewarped"}),
        "refresh-bg-hero-stats": frozenset({"hsreplay_battlegrounds_hero_stats"}),
        "refresh-hsguru-meta-matrix": frozenset({"hsguru_meta_matrix"}),
        "refresh-fun-decks": frozenset({"hsguru_fun_decks"}),
        "refresh-hsguru-archetype-analysis": frozenset(
            {"hsguru_archetype_analysis"}
        ),
        "refresh-hsguru-mulligan": frozenset({"hsguru_mulligan"}),
        "refresh-hsguru-streamers": frozenset({"hsguru_streamers"}),
        "refresh-hsreplay-mulligan": frozenset({"hsreplay_mulligan"}),
        "refresh-hsreplay-card-choices": frozenset({"hsreplay_card_choices"}),
        "refresh-hsreplay-assemble": frozenset({"hsreplay_assemble"}),
        "refresh-hsreplay-streamer-decks": frozenset({"hsreplay_streamer_decks"}),
        "refresh-hsguru-matchups": frozenset({"hsguru_matchups"}),
        "refresh-hsguru-brawl": frozenset({"hsguru_brawl"}),
        "refresh-hsguru-esports": frozenset(
            {
                "hsguru_esports_tournaments",
                "hsguru_esports_points",
                "hsguru_esports_legacy",
            }
        ),
        "refresh-blizzard-leaderboards": frozenset({"blizzard_leaderboards"}),
        "capture-bg-compositions-screenshot": frozenset(
            {"hsreplay_battlegrounds_compositions_screenshot"}
        ),
    }
    if args.command == "refresh-post-patch":
        from .post_patch_policy import EARLY_SOURCE_IDS

        dedicated_schedule_sources[args.command] = EARLY_SOURCE_IDS
    schedule_id = getattr(args, "schedule_id", None)
    if args.command in dedicated_schedule_sources and schedule_id:
        if args.command != "refresh-post-patch" and not getattr(
            args, "scheduled", False
        ):
            print("--schedule-id requires --scheduled", file=sys.stderr)
            return 2
        try:
            from .schedule_ledger import claim_occurrence_or_unscheduled

            dedicated_refresh_window_id = claim_occurrence_or_unscheduled(
                schedule_id,
                sorted(dedicated_schedule_sources[args.command]),
            )
        except Exception as exc:  # noqa: BLE001 - bounded scheduler failure
            print(
                f"Schedule ledger claim failed: {type(exc).__name__}",
                file=sys.stderr,
            )
            return int(ExitCode.ERROR)
    if args.command == "archetype-translations":
        from pathlib import Path as _Path

        from .archetype_translations import (
            get_dictionary_snapshot,
            import_from_hearthpulse_sqlite,
        )

        if args.arch_tr_command == "import-sqlite":
            try:
                result = import_from_hearthpulse_sqlite(
                    _Path(args.source_sqlite),
                    overwrite_existing=bool(args.overwrite),
                )
            except FileNotFoundError as exc:
                print(str(exc), file=sys.stderr)
                return int(ExitCode.ERROR)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(ExitCode.OK)
        if args.arch_tr_command == "stats":
            snapshot = get_dictionary_snapshot()
            print(
                json.dumps(
                    {
                        "revision": snapshot.revision,
                        "updated_at": snapshot.updated_at,
                        "stats": snapshot.stats,
                        "duplicates": len(snapshot.duplicates),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return int(ExitCode.OK)
        return 2

    if args.command == "api-token":
        from .api_tokens import ApiTokenError, get_api_token_store

        store = get_api_token_store()

        def metadata_payload(token) -> dict[str, object]:
            return {
                "id": token.id,
                "name": token.name,
                "scopes": list(token.scopes),
                "created_at": token.created_at.isoformat(),
                "expires_at": token.expires_at.isoformat(),
                "last_used_at": (
                    token.last_used_at.isoformat() if token.last_used_at else None
                ),
                "revoked_at": token.revoked_at.isoformat() if token.revoked_at else None,
                "created_by": token.created_by,
                "revoked_by": token.revoked_by,
            }

        try:
            if args.token_command == "issue":
                issued = store.issue(
                    name=args.name,
                    scopes=args.scope,
                    expires_in_days=args.expires_in_days,
                    created_by="cli",
                )
                payload = metadata_payload(issued)
                payload["token"] = issued.token
                print(
                    json.dumps(
                        {
                            "data": payload,
                            "meta": {"secret_shown_once": True},
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            if args.token_command == "list":
                tokens = [metadata_payload(token) for token in store.list_tokens()]
                print(
                    json.dumps(
                        {"data": tokens, "meta": {"count": len(tokens)}},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            revoked = store.revoke(args.token_id, revoked_by="cli")
            print(
                json.dumps(
                    {"ok": revoked, "id": args.token_id, "revoked": revoked},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0 if revoked else 1
        except ApiTokenError as error:
            print(
                json.dumps(
                    {"ok": False, "error": {"code": error.code, "message": error.message}},
                    ensure_ascii=False,
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 2
    if args.command == "scheduled-check":
        if args.source not in SOURCE_BY_ID:
            print(json.dumps({
                "ok": False,
                "enabled": False,
                "source_id": args.source,
                "error": "unknown_source",
            }, ensure_ascii=False, indent=2))
            return 2
        from .parser_control import is_source_scheduled_enabled
        from .parser_control_registry import SOURCE_TO_SECTION

        enabled = is_source_scheduled_enabled(args.source)
        print(json.dumps({
            "ok": True,
            "enabled": enabled,
            "source_id": args.source,
            "section_id": SOURCE_TO_SECTION[args.source],
        }, ensure_ascii=False, indent=2))
        return 0 if enabled else 1
    if args.command == "proxy-check":
        from .scrapers.proxy import check_proxy_health

        info = asyncio.run(check_proxy_health())
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    if args.command == "brightdata-init-usage":
        from .brightdata_state import (
            BrightDataStateError,
            initialize_usage_state,
        )
        from .config import brightdata_monthly_billable_limit

        try:
            snapshot = initialize_usage_state(
                monthly_limit=brightdata_monthly_billable_limit(),
                billed_requests=args.billed_requests,
            )
        except BrightDataStateError as exc:
            print(
                json.dumps(
                    {"ok": False, "error": str(exc)},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return int(ExitCode.ERROR)
        print(
            json.dumps(
                {
                    "ok": True,
                    "billed_requests": snapshot.billed_requests,
                    "remaining_requests": snapshot.remaining_requests,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return int(ExitCode.OK)
    if args.command == "proxy-rotation-check":
        from .scrapers.proxy import check_proxy_rotation

        info = asyncio.run(check_proxy_rotation(8))
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info.get("rotating") or info.get("unique_ips", 0) >= 1 else 1
    if args.command == "preflight":
        from .preflight import run_refresh_preflight

        async def _pf() -> dict:
            return (
                await run_refresh_preflight(needs_proxy=True, needs_flaresolverr=True)
            ).to_dict()

        result = asyncio.run(_pf())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.strict and not result.get("ok"):
            return 1
        return 0
    if args.command == "canary":
        from .canary import run_canary

        result = asyncio.run(run_canary(strict=bool(args.strict)))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.strict and not result.get("ok"):
            return 1
        return 0
    if args.command == "freshness-check":
        from .fetcher import _maybe_cached_after_failure_alert
        from .refresh_log import build_summary
        from .stale_monitor import alert_stale_sources
        from .storage import load_status

        async def _send_freshness_alerts(cached_source_ids: list[str]) -> dict[str, int]:
            stale_alerts = await alert_stale_sources()
            cached_attempts = 0
            for source_id in cached_source_ids:
                source = SOURCE_BY_ID.get(source_id)
                if source is None:
                    continue
                status = load_status(source_id) or {}
                await _maybe_cached_after_failure_alert(source, status)
                cached_attempts += 1
            return {
                "stale_alerts_sent": stale_alerts,
                "cached_after_failure_alerts_attempted": cached_attempts,
            }

        summary = build_summary(since_hours=args.since_hours)
        cached_after_failure_sources = summary.get("cached_after_failure_sources", [])
        payload = {
            "ok": bool(summary.get("freshness", {}).get("ok")),
            "freshness": summary.get("freshness"),
            "stale_datasets": summary.get("stale_datasets", []),
            "cached_after_failure_sources": cached_after_failure_sources,
            "stale_hours_threshold": summary.get("stale_hours_threshold"),
        }
        if args.alert:
            payload["alerts"] = asyncio.run(_send_freshness_alerts(cached_after_failure_sources))
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if payload["ok"]:
            return int(ExitCode.OK)
        if args.exit_mode == "execution":
            return int(ExitCode.DEGRADED)
        return int(ExitCode.ERROR)
    if args.command == "game-change-audit":
        from .game_change_audit import run_game_change_audit

        result = run_game_change_audit()
        if args.alert and result.get("requires_attention"):
            from .fetcher import send_telegram_alert

            patch = result.get("patch") or {}
            detail = (
                f"patch={patch.get('current')} changed={patch.get('changed')}; "
                f"card changes={result.get('card_changes')}; "
                f"source issues={result.get('source_issue_count')}"
            )
            asyncio.run(
                send_telegram_alert(
                    "_game_change_audit",
                    "attention",
                    detail[:1000],
                    "https://arena.hs-manacost.ru/admin",
                )
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return _game_change_audit_exit_code(result)
    if args.command == "quality-check":
        from collections import Counter

        from .hsreplay_bg_screenshots import (
            SCREENSHOT_SOURCE_ID,
            compositions_screenshot_asset_quality_report,
        )
        from .parser_control import load_resolved_public_dataset
        from .publish_gate import is_usable_vicious_temporal_lkg
        from .scrapers.quality import quality_metrics, validate_parsed_data
        from .source_contracts import contract_quality_report, get_contract
        from .storage import load_status

        sources = []
        bad = []
        warn = []
        excluded_sources = []
        for source in SOURCE_BY_ID.values():
            if not source_operationally_enabled(source.id):
                excluded_sources.append(
                    {
                        "source_id": source.id,
                        "site": source.site,
                        "category": source.category,
                        "state": "excluded",
                        "exclusion_reason": "operationally-disabled",
                    }
                )
                continue
            status = load_status(source.id) or {}
            is_screenshot_asset = source.id == SCREENSHOT_SOURCE_ID
            dataset = (
                {}
                if is_screenshot_asset
                else load_resolved_public_dataset(source.id) or {}
            )
            data = dataset.get("data") or {}
            structured = data.get("structured") or data.get("hsreplay_extracted") or {}
            error_type = None
            asset_report = None
            verified_upstream_pending_lkg = False
            try:
                if is_screenshot_asset:
                    asset_report = compositions_screenshot_asset_quality_report()
                    metrics = {}
                    contract_report = None
                    state = status.get("state", SourceState.NEVER_FETCHED)
                    asset_ok = asset_report.get("ok") is True
                    validate_ok = state == SourceState.OK and asset_ok
                    reason = str(
                        asset_report.get("reason")
                        if state == SourceState.OK
                        else f"pipeline status invalid (state={state})"
                    )
                else:
                    metrics = quality_metrics(source, data) if data else {}
                    contract = get_contract(source.id)
                    contract_report = (
                        contract_quality_report(source.id, structured)
                        if contract is not None and structured
                        else None
                    )
                    upstream_state = str(
                        status.get("last_refresh_upstream_state")
                        or status.get("upstream_state")
                        or ""
                    )
                    verified_upstream_pending_lkg = bool(
                        status.get("serving_cached_dataset")
                        and status.get("cached_content_temporally_grandfathered")
                        and upstream_state == "upstream_publication_pending"
                        and data
                        and is_usable_vicious_temporal_lkg(source, data)
                    )
                    if verified_upstream_pending_lkg:
                        validate_ok = True
                        reason = (
                            "valid temporal LKG while upstream publication is pending"
                        )
                    elif source.kind == "pipeline":
                        state = status.get("state", SourceState.NEVER_FETCHED)
                        validate_ok = state == SourceState.OK and bool(structured)
                        reason = (
                            "ok"
                            if validate_ok
                            else f"pipeline status/structured data invalid (state={state})"
                        )
                    else:
                        validate_ok, reason = (
                            validate_parsed_data(source, data)
                            if data
                            else (False, "missing dataset")
                        )
            except Exception as exc:
                validate_ok = False
                reason = f"quality-check raised {type(exc).__name__}: {exc}"
                metrics = {}
                contract_report = None
                error_type = type(exc).__name__
            quality_score = metrics.get("quality_score")
            row = {
                "source_id": source.id,
                "site": source.site,
                "category": source.category,
                "state": status.get("state", SourceState.NEVER_FETCHED),
                "backend": status.get("backend"),
                "serving_cached_dataset": bool(
                    status.get("serving_cached_dataset")
                    or (
                        asset_report
                        and asset_report.get("serving_cached_asset") is True
                    )
                ),
                "classification": (
                    "upstream_publication_pending"
                    if verified_upstream_pending_lkg
                    else None
                ),
                "structured_type": structured.get("type"),
                "rows_total": metrics.get("rows_total"),
                "quality_score": quality_score,
                "validate_ok": validate_ok,
                "validate_reason": reason,
                "error_type": error_type,
                "contract_ok": None if contract_report is None else contract_report.get("ok"),
                "contract_warnings": None if contract_report is None else contract_report.get("warnings"),
                "asset_type": None if asset_report is None else asset_report.get("asset_type"),
                "asset_mime": None if asset_report is None else asset_report.get("asset_mime"),
                "asset_bytes": None if asset_report is None else asset_report.get("asset_bytes"),
                "asset_captured_at": None
                if asset_report is None
                else asset_report.get("captured_at"),
            }
            sources.append(row)
            low_score = isinstance(quality_score, (int, float)) and quality_score < args.min_quality_score
            warn_score = (
                isinstance(quality_score, (int, float))
                and args.min_quality_score <= quality_score < args.warn_quality_score
            )
            if (
                not validate_ok
                or row["contract_ok"] is False
                or low_score
            ):
                bad.append(row)
            elif row["serving_cached_dataset"]:
                if verified_upstream_pending_lkg:
                    warn.append(row)
                else:
                    bad.append(row)
            elif warn_score:
                warn.append(row)
        payload = {
            "ok": not bad,
            "sources": len(SOURCE_BY_ID),
            "checked_sources": len(sources),
            "excluded_count": len(excluded_sources),
            "excluded_sources": excluded_sources,
            "by_site": dict(
                Counter(source.site for source in SOURCE_BY_ID.values())
            ),
            "min_quality_score": args.min_quality_score,
            "warn_quality_score": args.warn_quality_score,
            "bad_count": len(bad),
            "bad_sources": bad,
            "warn_count": len(warn),
            "warn_sources": warn,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload["ok"] else 1
    if args.command == "hsguru-recon":
        import httpx

        from .hsguru_api import discover_hsguru_api_candidates
        from .scrapers.http_resilience import build_fetch_headers
        from .scrapers.proxy import httpx_client_kwargs

        async def _recon() -> dict:
            async with httpx.AsyncClient(
                headers=build_fetch_headers(args.url),
                **httpx_client_kwargs("hsguru_recon", page_url=args.url, timeout=45.0),
            ) as client:
                response = await client.get(args.url)
                payload = discover_hsguru_api_candidates(response.text, page_url=args.url)
                payload["http_status"] = response.status_code
                payload["bytes"] = len(response.content)
                return payload

        result = asyncio.run(_recon())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    if args.command in {"firecrawl-map-hsreplay", "scrape-do-map-hsreplay"}:
        from .firecrawl_map import refresh_hsreplay_map_and_index
        from .resource_locks import ResourceLocked, ResourceLockSet

        try:
            with ResourceLockSet(
                ["derived:hsreplay-index", "derived:hsreplay-map"],
            ):
                result = refresh_hsreplay_map_and_index()
        except ResourceLocked as exc:
            result = {"ok": True, **exc.as_outcome()}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    if args.command == "rebuild-hsreplay-index":
        from .firecrawl_map import build_hsreplay_index
        from .resource_locks import ResourceLocked, ResourceLockSet

        try:
            with ResourceLockSet(["derived:hsreplay-index"]):
                result = build_hsreplay_index()
        except ResourceLocked as exc:
            result = {"ok": True, **exc.as_outcome()}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    if args.command == "refresh-hsreplay-archetypes":
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled("hsreplay_archetypes"):
                result = _run_pipeline_command_with_telemetry(
                    "hsreplay_archetypes",
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": "hsreplay_archetypes",
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_archetypes_db import refresh_hsreplay_archetype_database

        result = _run_pipeline_command_with_telemetry(
            "hsreplay_archetypes",
            lambda: asyncio.run(
                refresh_hsreplay_archetype_database(
                    rank_range=args.rank_range,
                    game_type=args.game_type,
                    region=args.region,
                    summary_time_range=args.summary_time_range,
                    deck_time_range=args.deck_time_range,
                    mulligan_time_range=args.mulligan_time_range,
                    limit=args.limit,
                )
            ),
            diagnostic=args.limit is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.scheduled and result.get("state") == "locked":
            return int(ExitCode.DEGRADED)
        if args.scheduled and result.get("serving_cached_dataset"):
            return int(ExitCode.DEGRADED)
        return 0 if result.get("ok") else 1
    if args.command == "refresh-bg-minions-db":
        source_id = "hsreplay_battlegrounds_minions"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    allow_scrape_source=True,
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_bg_minions_db import refresh_bg_minion_database_sync

        if args.scheduled:
            result = _run_pipeline_command_with_telemetry(
                source_id,
                refresh_bg_minion_database_sync,
                allow_scrape_source=True,
                refresh_window_id=dedicated_refresh_window_id,
            )
        else:
            result = refresh_bg_minion_database_sync()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.scheduled:
            return _hsreplay_refresh_exit(source_id, result, scheduled=True)
        return 0 if result.get("ok") else 1
    if args.command == "refresh-bg-minion-stats":
        source_id = "hsreplay_battlegrounds_minion_stats"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_bg_minion_stats import refresh_bg_minion_stats, slices_from_cli

        selected_slices = slices_from_cli(args.slice)
        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(refresh_bg_minion_stats(slices=selected_slices)),
            diagnostic=args.slice is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        if args.scheduled and result.get("state") == "locked":
            return int(ExitCode.DEGRADED)
        if args.scheduled and result.get("serving_cached_dataset"):
            return int(ExitCode.DEGRADED)
        if result.get("ok") and result.get("published"):
            return int(ExitCode.OK)
        return int(ExitCode.ERROR)
    if args.command == "refresh-bg-timewarped":
        source_id = "hsreplay_battlegrounds_timewarped"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_bg_timewarped import refresh_bg_timewarped
        from .hsreplay_bg_timewarped import slices_from_cli as timewarped_slices

        selected_timewarped = timewarped_slices(args.slice)
        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(refresh_bg_timewarped(slices=selected_timewarped)),
            diagnostic=args.slice is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        if args.scheduled and result.get("state") == "locked":
            return int(ExitCode.DEGRADED)
        if result.get("ok"):
            return int(ExitCode.OK)
        if result.get("published") or result.get("serving_cached_dataset"):
            return int(ExitCode.DEGRADED)
        return int(ExitCode.ERROR)
    if args.command == "refresh-bg-hero-stats":
        source_id = "hsreplay_battlegrounds_hero_stats"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_bg_hero_stats import refresh_bg_hero_stats
        from .hsreplay_bg_hero_stats import slices_from_cli as hero_stats_slices

        selected_hero_stats = hero_stats_slices(args.slice)
        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(refresh_bg_hero_stats(slices=selected_hero_stats)),
            diagnostic=args.slice is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        if args.scheduled and result.get("state") == "locked":
            return int(ExitCode.DEGRADED)
        if result.get("ok"):
            return int(ExitCode.OK)
        if result.get("published") or result.get("serving_cached_dataset"):
            return int(ExitCode.DEGRADED)
        return int(ExitCode.ERROR)
    if args.command == "refresh-bg-hero-details":
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled("hsreplay_battlegrounds_hero_details"):
                result = _run_pipeline_command_with_telemetry(
                    "hsreplay_battlegrounds_hero_details",
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": "hsreplay_battlegrounds_hero_details",
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_bg_hero_details import refresh_bg_hero_details

        result = _run_pipeline_command_with_telemetry(
            "hsreplay_battlegrounds_hero_details",
            lambda: asyncio.run(
                refresh_bg_hero_details(
                    limit=args.limit,
                    concurrency=args.concurrency,
                    mmr=args.mmr,
                    time_range=args.time_range,
                )
            ),
            diagnostic=args.limit is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.scheduled and result.get("state") == "locked":
            return int(ExitCode.DEGRADED)
        if args.scheduled and result.get("serving_cached_dataset"):
            return int(ExitCode.DEGRADED)
        if result.get("ok") and result.get("published"):
            return int(ExitCode.OK)
        return int(ExitCode.ERROR)
    if args.command == "refresh-hsguru-meta-matrix":
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled("hsguru_meta_matrix"):
                result = _run_pipeline_command_with_telemetry(
                    "hsguru_meta_matrix",
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": "hsguru_meta_matrix",
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsguru_meta_matrix import refresh_hsguru_meta_matrix

        result = _run_pipeline_command_with_telemetry(
            "hsguru_meta_matrix",
            lambda: asyncio.run(
                refresh_hsguru_meta_matrix(
                    concurrency=max(1, min(args.concurrency, 5)),
                    scheduled=args.scheduled,
                )
            ),
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.scheduled:
            if result.get("retryable"):
                return int(ExitCode.ERROR)
            if result.get("serving_cached_dataset") or result.get("state") == "locked":
                return int(ExitCode.DEGRADED)
            if (
                result.get("scheduled_targets_complete") is True
                and result.get("published") is True
                and result.get("state") == SourceState.OK
            ):
                return int(ExitCode.OK)
            if result.get("ok") and (
                result.get("state") != SourceState.OK
                or result.get("complete") is False
            ):
                return int(ExitCode.DEGRADED)
        if result.get("ok"):
            return int(ExitCode.OK)
        return int(ExitCode.ERROR)
    if args.command == "refresh-fun-decks":
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled("hsguru_fun_decks"):
                result = _run_pipeline_command_with_telemetry(
                    "hsguru_fun_decks",
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": "hsguru_fun_decks",
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .fun_decks import refresh_fun_decks

        focus = (
            None
            if getattr(args, "format", "all") in (None, "all")
            else str(args.format)
        )
        result = _run_pipeline_command_with_telemetry(
            "hsguru_fun_decks",
            lambda: refresh_fun_decks(
                scheduled=bool(args.scheduled),
                format_focus=focus,
            ),
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.scheduled and (
            result.get("state") == "locked"
            or (result.get("serving_cached_dataset") is True and result.get("fetched_at"))
        ):
            return int(ExitCode.DEGRADED)
        return 0 if result.get("ok") else 1
    if args.command == "refresh-blizzard-leaderboards":
        source_id = "blizzard_leaderboards"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .blizzard_leaderboards import refresh_blizzard_leaderboards

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(
                refresh_blizzard_leaderboards(scope=args.scope, max_boards=args.max_boards)
            ),
            diagnostic=args.max_boards is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        if args.scheduled and result.get("state") == "locked":
            return int(ExitCode.DEGRADED)
        if result.get("ok") and result.get("state") == "ok":
            return int(ExitCode.OK)
        if result.get("published"):
            return int(ExitCode.DEGRADED)
        return int(ExitCode.ERROR)
    if args.command == "refresh-hsguru-mulligan":
        source_id = "hsguru_mulligan"
        if args.estimate:
            from .hsguru_mulligan import Settings, estimate_plan, load_deck_catalogs
            from .storage import load_dataset

            result = estimate_plan(
                load_dataset("hsguru_meta_matrix"), load_deck_catalogs(), Settings.from_env()
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsguru_mulligan import refresh_hsguru_mulligan

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(refresh_hsguru_mulligan(max_pages=args.max_pages)),
            diagnostic=args.max_pages is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return _hsguru_refresh_exit(source_id, result, scheduled=args.scheduled)
    if args.command == "refresh-hsguru-streamers":
        source_id = "hsguru_streamers"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsguru_streamers import refresh_hsguru_streamers

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(refresh_hsguru_streamers(profiles=not args.no_profiles)),
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return _hsguru_refresh_exit(source_id, result, scheduled=args.scheduled)
    if args.command == "refresh-hsreplay-mulligan":
        source_id = "hsreplay_mulligan"
        if args.public_only and (
            args.scheduled or args.schedule_id or args.estimate or not phoenix.enabled()
            or args.max_requests is None or args.max_requests <= 0
        ):
            print("--public-only requires manual Phoenix mode and a positive --max-requests", file=sys.stderr)
            return int(ExitCode.ERROR)
        if args.estimate:
            from .db import get_db_connection, init_db
            from .hsreplay_mulligan import estimate_plan
            from .hsreplay_mulligan_store import active_decks

            init_db()
            conn = get_db_connection()
            try:
                result = estimate_plan(active_decks(conn))
            finally:
                conn.close()
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_mulligan import refresh_hsreplay_mulligan

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(
                refresh_hsreplay_mulligan(
                    max_requests=args.max_requests, public_only=args.public_only
                )
            ),
            diagnostic=args.max_requests is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return _hsreplay_refresh_exit(source_id, result, scheduled=args.scheduled)
    if args.command == "refresh-hsguru-matchups":
        source_id = "hsguru_matchups"
        if args.estimate:
            from .hsguru_matchups import estimate_plan, matrix_structured, planned_periods

            result = estimate_plan(planned_periods(matrix_structured()))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsguru_matchups import refresh_hsguru_matchups

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(refresh_hsguru_matchups(max_pages=args.max_pages)),
            diagnostic=args.max_pages is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return _hsguru_refresh_exit(source_id, result, scheduled=args.scheduled)
    if args.command == "refresh-hsguru-brawl":
        source_id = "hsguru_brawl"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsguru_brawl import refresh_hsguru_brawl

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(refresh_hsguru_brawl()),
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return _hsguru_refresh_exit(source_id, result, scheduled=args.scheduled)
    if args.command == "refresh-hsguru-esports":
        from .hsguru_esports import (
            LEGACY_SOURCE_ID,
            POINTS_SOURCE_ID,
            REFRESHERS,
            TOURNAMENTS_SOURCE_ID,
        )

        parts = {
            "tournaments": TOURNAMENTS_SOURCE_ID,
            "points": POINTS_SOURCE_ID,
            "legacy": LEGACY_SOURCE_ID,
        }
        selected = [parts[name] for name in dict.fromkeys(args.part or parts)]
        results: dict[str, dict[str, object]] = {}
        batch_stop: str | None = None
        for source_id in selected:
            if args.scheduled:
                from .parser_control import is_source_scheduled_enabled

                if not is_source_scheduled_enabled(source_id):
                    results[source_id] = _run_pipeline_command_with_telemetry(
                        source_id,
                        lambda source_id=source_id: {
                            "ok": True,
                            "skipped": True,
                            "reason": "section_disabled",
                            "source_id": source_id,
                        },
                        refresh_window_id=dedicated_refresh_window_id,
                    )
                    continue
            refresh = REFRESHERS[source_id]
            # The weekly archive answers "skipped" while its snapshot is fresh.
            options: dict[str, object] = {}
            if source_id == LEGACY_SOURCE_ID and args.force_legacy:
                options["force"] = True
            if batch_stop:
                options["stop_reason"] = batch_stop
            results[source_id] = _run_pipeline_command_with_telemetry(
                source_id,
                lambda refresh=refresh, options=options: asyncio.run(refresh(**options)),
                refresh_window_id=dedicated_refresh_window_id,
            )
            reason = results[source_id].get("stop_reason")
            if isinstance(reason, str) and reason.startswith("phoenix_") and phoenix.stop_fields(reason):
                batch_stop = reason
        print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
        if all(item.get("ok") for item in results.values()):
            return int(ExitCode.OK)
        # A skipped archive is not evidence that an active part has data.
        active = {k: v for k, v in results.items() if not v.get("skipped")}
        if any(item.get("published") for item in active.values()):
            return int(ExitCode.DEGRADED)
        if args.scheduled and active and all(
            _hsguru_refresh_exit(key, item, scheduled=True) == ExitCode.DEGRADED
            for key, item in active.items()
        ):
            return int(ExitCode.DEGRADED)
        return int(ExitCode.ERROR)
    if args.command == "refresh-hsreplay-card-choices":
        source_id = "hsreplay_card_choices"
        if args.estimate:
            from .card_choice_pools import load_card_base
            from .hsreplay_card_choices import Settings, estimate_plan, plan_targets

            result = estimate_plan(plan_targets(load_card_base(), Settings.from_env()))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_card_choices import refresh_hsreplay_card_choices

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(
                refresh_hsreplay_card_choices(max_requests=args.max_requests)
            ),
            diagnostic=args.max_requests is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return _hsreplay_refresh_exit(source_id, result, scheduled=args.scheduled)
    if args.command == "assemble-donor-pool-report":
        from . import assemble_pool_report as donor_report
        from . import card_choice_pools
        from .hsreplay_assemble import FORMATS as assemble_formats
        from .hsreplay_assemble import _load_state as load_assemble_state

        card_base = card_choice_pools.load_card_base()
        formats = (
            donor_report.load_snapshot_file(args.snapshot)
            if args.snapshot
            else load_assemble_state()[0]
        )
        names = (args.format_name,) if args.format_name else tuple(assemble_formats)
        report = donor_report.build_report(card_base, formats, names)
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(donor_report.render_table(report))
        return 0 if report["ok"] else int(ExitCode.DEGRADED)
    if args.command == "refresh-hsreplay-streamer-decks":
        source_id = "hsreplay_streamer_decks"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_streamer_decks import refresh_hsreplay_streamer_decks

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(refresh_hsreplay_streamer_decks()),
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        if phoenix.enabled():
            return _hsreplay_refresh_exit(source_id, result, scheduled=args.scheduled)
        if result.get("ok"):
            return int(ExitCode.OK)
        if result.get("published"):
            return int(ExitCode.DEGRADED)
        return int(ExitCode.ERROR)
    if args.command == "refresh-hsreplay-assemble":
        source_id = "hsreplay_assemble"
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(source_id):
                result = _run_pipeline_command_with_telemetry(
                    source_id,
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": source_id,
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_assemble import refresh_hsreplay_assemble

        result = _run_pipeline_command_with_telemetry(
            source_id,
            lambda: asyncio.run(
                refresh_hsreplay_assemble(max_requests=args.max_requests)
            ),
            diagnostic=args.max_requests is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return _hsreplay_refresh_exit(source_id, result, scheduled=args.scheduled)
    if args.command == "refresh-hsguru-archetype-analysis":
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled("hsguru_archetype_analysis"):
                result = _run_pipeline_command_with_telemetry(
                    "hsguru_archetype_analysis",
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": "hsguru_archetype_analysis",
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsguru_archetype_analysis import refresh_hsguru_archetype_analysis

        result = _run_pipeline_command_with_telemetry(
            "hsguru_archetype_analysis",
            lambda: asyncio.run(
                refresh_hsguru_archetype_analysis(
                    concurrency=max(1, min(args.concurrency, 10)),
                    limit=args.limit,
                    checkpoint_recovery=bool(args.recover_checkpoint),
                )
            ),
            diagnostic=args.limit is not None,
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.scheduled and result.get("state") == "locked":
            return int(ExitCode.DEGRADED)
        if (
            args.scheduled
            and args.recover_checkpoint
            and result.get("recovery_batch_complete")
        ):
            return int(ExitCode.DEGRADED)
        if args.scheduled and result.get("retryable"):
            return int(ExitCode.ERROR)
        if args.scheduled and (
            result.get("serving_cached_dataset")
            or result.get("state") not in {SourceState.OK, "locked"}
        ):
            return int(ExitCode.DEGRADED)
        if result.get("ok"):
            return int(ExitCode.OK)
        if args.scheduled and int(result.get("archetypes") or 0) > 0:
            return int(ExitCode.DEGRADED)
        return int(ExitCode.ERROR)
    if args.command == "capture-bg-compositions-screenshot":
        if args.scheduled:
            from .parser_control import is_source_scheduled_enabled

            if not is_source_scheduled_enabled(
                "hsreplay_battlegrounds_compositions_screenshot"
            ):
                result = _run_pipeline_command_with_telemetry(
                    "hsreplay_battlegrounds_compositions_screenshot",
                    lambda: {
                        "ok": True,
                        "skipped": True,
                        "reason": "section_disabled",
                        "source_id": (
                            "hsreplay_battlegrounds_compositions_screenshot"
                        ),
                    },
                    refresh_window_id=dedicated_refresh_window_id,
                )
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0
        from .hsreplay_bg_screenshots import capture_compositions_screenshot

        result = _run_pipeline_command_with_telemetry(
            "hsreplay_battlegrounds_compositions_screenshot",
            lambda: asyncio.run(
                capture_compositions_screenshot(
                    allow_cached_on_failure=bool(args.scheduled),
                    stale_only=bool(args.stale_only),
                )
            ),
            refresh_window_id=dedicated_refresh_window_id,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    if args.command == "hsreplay-login":
        from .config import hsreplay_storage_path
        from .hsreplay_auth import ensure_hsreplay_login
        from .scrapers.browser_pool import PatchrightPool
        from .scrapers.proxy import playwright_proxy

        async def _login() -> bool:
            pool = await PatchrightPool.get()
            ctx_kw: dict = {"viewport": {"width": 1440, "height": 900}}
            px = playwright_proxy("hsreplay_login")
            if px:
                ctx_kw["proxy"] = px
            context = await pool._browser.new_context(**ctx_kw)
            page = await context.new_page()
            try:
                return await ensure_hsreplay_login(page, context)
            finally:
                await context.close()

        ok = asyncio.run(_login())
        print(json.dumps({"ok": ok, "storage": str(hsreplay_storage_path())}, indent=2))
        return 0 if ok else 1
    if args.command == "hsreplay-import-storage":
        from .hsreplay_auth import import_storage_state

        dest = import_storage_state(args.path)
        print(json.dumps({"ok": True, "storage": str(dest)}, indent=2))
        return 0
    if args.command == "vicious-import-storage":
        from .vicious_syndicate_auth import import_vicious_syndicate_storage

        dest = import_vicious_syndicate_storage(args.path)
        print(json.dumps({"ok": True, "storage": str(dest)}, indent=2))
        return 0
    if args.command == "telegram-setup":
        import httpx

        from .config import telegram_bot_token

        token = telegram_bot_token()
        if not token:
            print("ERROR: TELEGRAM_BOT_TOKEN is not configured in /etc/hs-data-api.env", file=sys.stderr)
            return 1

        redacted = f"{token[:6]}...{token[-4:]}" if len(token) > 12 else "***"
        print(f"Connecting to Telegram Bot with token: {redacted}")
        print("Please send a message (e.g. /start) to your bot in Telegram now.")
        print("Waiting for updates...")

        async def _setup() -> int:
            url = f"https://api.telegram.org/bot{token}/getUpdates"
            async with httpx.AsyncClient(timeout=10.0) as client:
                for attempt in range(1, 11):
                    try:
                        resp = await client.get(url)
                        resp.raise_for_status()
                        data = resp.json()
                        updates = data.get("result", [])
                        if updates:
                            last_update = updates[-1]
                            message = last_update.get("message") or last_update.get("edited_message")
                            if message and "chat" in message:
                                chat = message["chat"]
                                chat_id = str(chat["id"])
                                first_name = chat.get("first_name", "")
                                username = chat.get("username", "")
                                print("\nDetected Telegram Chat!")
                                print(f"  Chat ID: {chat_id}")
                                print(f"  Name: {first_name} (@{username})")
                                
                                env_path = Path("/etc/hs-data-api.env")
                                if env_path.exists():
                                    lines = env_path.read_text(encoding="utf-8").splitlines()
                                    new_lines = []
                                    updated = False
                                    for line in lines:
                                        if line.strip().startswith("TELEGRAM_CHAT_ID="):
                                            new_lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
                                            updated = True
                                        else:
                                            new_lines.append(line)
                                    if not updated:
                                        new_lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
                                    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
                                    print(f"Updated /etc/hs-data-api.env with TELEGRAM_CHAT_ID={chat_id}")
                                    os.environ["TELEGRAM_CHAT_ID"] = chat_id
                                else:
                                    print("WARNING: /etc/hs-data-api.env not found, could not save chat ID automatically.")

                                test_url = f"https://api.telegram.org/bot{token}/sendMessage"
                                test_msg = (
                                    "✅ <b>Hearthstone Parser Alert</b>\n\n"
                                    "Уведомления успешно настроены и подключены к этому чату! "
                                    "Вы будете получать сообщения о критических ошибках сбора данных."
                                )
                                try:
                                    await client.post(test_url, json={
                                        "chat_id": chat_id,
                                        "text": test_msg,
                                        "parse_mode": "HTML"
                                    })
                                    print("Sent test notification message to Telegram!")
                                except Exception as e:
                                    print(f"Failed to send test message: {e}", file=sys.stderr)
                                return 0
                    except Exception as e:
                        print(f"Error checking updates: {e}", file=sys.stderr)
                    print(f"Attempt {attempt}/10: No new messages found yet. Checking again in 3s...")
                    await asyncio.sleep(3)
                print("\nTimeout: No messages found in Telegram. Did you send a message to the bot?", file=sys.stderr)
                return int(ExitCode.ERROR)

        return asyncio.run(_setup())
    if args.command == "enrich-links":
        from .hsreplay_extract import (
            extract_arena_cards_from_links,
            extract_arena_winning_decks_from_links,
            extract_bg_comps_from_links,
            extract_ranked_cards_from_links,
        )
        from .sources import SOURCES, STATUS_ONLY_SOURCE_IDS
        from .storage import load_dataset, save_dataset
        from .structured import build_structured

        ids = args.source or []
        if args.all_hsreplay:
            ids = [
                s.id
                for s in SOURCES
                if s.site == "hsreplay" and s.id not in STATUS_ONLY_SOURCE_IDS
            ]
        if not ids:
            print("Use --source ID or --all-hsreplay", file=sys.stderr)
            return 2
        for sid in ids:
            source = SOURCE_BY_ID[sid]
            ds = load_dataset(sid)
            if not ds:
                print(sid, "skip: no dataset")
                continue
            data = ds["data"]
            links = data.get("links") or []
            extracted: dict = {}
            if sid == "hsreplay_battlegrounds_comps":
                extracted = {"type": "bg_comps", "comps": extract_bg_comps_from_links(links), "blocked": False}
            elif sid.startswith("hsreplay_cards_"):
                extracted = {
                    "type": "card_stats",
                    "cards": extract_ranked_cards_from_links(links),
                    "blocked": False,
                }
            elif sid == "hsreplay_arena_winning_decks":
                extracted = {
                    "type": "arena_winning_decks",
                    "decks": extract_arena_winning_decks_from_links(
                        links, data.get("text_preview") or []
                    ),
                }
            elif sid == "hsreplay_arena_cards_advanced":
                extracted = {
                    "type": "arena_card_tiers",
                    "cards": extract_arena_cards_from_links(links),
                    "total_cards": None,
                }
            else:
                extracted = build_structured(source, data)
            data["hsreplay_extracted"] = extracted
            data["structured"] = extracted
            ds["data"] = data
            save_dataset(sid, ds)
            summary = {
                k: len(v) if isinstance(v, list) else v
                for k, v in extracted.items()
                if k != "type"
            }
            print(sid, json.dumps(summary, ensure_ascii=False))
        return 0
    if args.command == "refresh-api-tiers":
        try:
            tier_runs, exit_code = asyncio.run(
                _refresh_scheduled_api_tiers(schedule_id=args.schedule_id)
            )
        except Exception as exc:  # noqa: BLE001 - scheduler needs a bounded failure
            print(
                f"Schedule ledger claim failed: {type(exc).__name__}",
                file=sys.stderr,
            )
            return int(ExitCode.ERROR)
        print(json.dumps({"tiers": tier_runs}, ensure_ascii=False, indent=2))
        return exit_code
    if args.command == "reconcile-schedule-ledger":
        if not 1.0 <= args.horizon_hours <= 48.0:
            print("--horizon-hours must be between 1 and 48", file=sys.stderr)
            return 2
        from .schedule_ledger import reconcile_schedule_ledger

        result = reconcile_schedule_ledger(
            horizon=timedelta(hours=args.horizon_hours),
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "refresh-post-patch":
        from .parser_control import filter_scheduled_source_ids
        from .post_patch_policy import active_post_patch_refresh_source_ids

        selected = list(active_post_patch_refresh_source_ids())
        if not selected:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "skipped": True,
                        "reason": "post_patch_policy_inactive",
                        "source_ids": [],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return int(ExitCode.OK)
        expected_ids = set(filter_scheduled_source_ids(selected))
        if dedicated_refresh_window_id is None:
            results = asyncio.run(
                refresh_sources(
                    selected,
                    respect_section_controls=True,
                )
            )
        else:
            results = asyncio.run(
                refresh_sources(
                    selected,
                    respect_section_controls=True,
                    refresh_window_id=dedicated_refresh_window_id,
                )
            )
        exit_code = _scheduled_refresh_exit_code(
            results,
            expected_ids=expected_ids,
        )
        print(
            json.dumps(
                {
                    "ok": exit_code == int(ExitCode.OK),
                    "skipped": False,
                    "source_ids": selected,
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return exit_code
    if args.command == "refresh":
        if args.firestone_bg_heroes:
            from .firestone_bg_sources import FIRESTONE_BG_HERO_SOURCE_IDS

            args.source = sorted(set(args.source) | FIRESTONE_BG_HERO_SOURCE_IDS)
        if not args.all and not args.source and not args.tier:
            print("Use --all, --tier TIER, or --source SOURCE_ID", file=sys.stderr)
            return 2
        if getattr(args, "lab_backends", False):
            from .config import fetch_backends_lab

            os.environ["HS_FETCH_BACKENDS"] = ",".join(fetch_backends_lab())
        missing = [source_id for source_id in args.source if source_id not in SOURCE_BY_ID]
        if missing:
            print(f"Unknown source ids: {', '.join(missing)}", file=sys.stderr)
            return 2
        pipeline = [
            source_id
            for source_id in args.source
            if SOURCE_BY_ID[source_id].kind == "pipeline"
        ]
        if pipeline:
            print(
                f"Pipeline sources (own systemd timers, not scraped by refresh): {', '.join(pipeline)}. "
                "Use their dedicated commands (e.g. refresh-bg-hero-details, refresh-hsreplay-archetypes).",
                file=sys.stderr,
            )
            return 2
        source_ids = None if args.all else (args.source or None)
        if args.schedule_id and not args.scheduled:
            print("--schedule-id requires --scheduled", file=sys.stderr)
            return 2
        refresh_window_id: str | None = None
        if args.schedule_id:
            from .schedule_ledger import claim_occurrence_or_unscheduled

            declared_source_ids = {
                source_id
                for source_id, source in SOURCE_BY_ID.items()
                if source.kind == "scrape"
            } if args.all else set(args.source)
            if args.tier:
                from .source_tiers import SourceTier, tier_for

                selected_tier = SourceTier(args.tier)
                declared_source_ids = {
                    source_id
                    for source_id in declared_source_ids
                    if tier_for(source_id) == selected_tier
                }
            try:
                refresh_window_id = claim_occurrence_or_unscheduled(
                    args.schedule_id,
                    sorted(declared_source_ids),
                )
            except Exception as exc:  # noqa: BLE001 - scheduler needs bounded output
                print(
                    f"Schedule ledger claim failed: {type(exc).__name__}",
                    file=sys.stderr,
                )
                return int(ExitCode.ERROR)
        if args.scheduled:
            if refresh_window_id is None:
                results = asyncio.run(
                    refresh_sources(
                        source_ids,
                        tier=args.tier,
                        respect_section_controls=True,
                    )
                )
            else:
                results = asyncio.run(
                    refresh_sources(
                        source_ids,
                        tier=args.tier,
                        respect_section_controls=True,
                        refresh_window_id=refresh_window_id,
                    )
                )
        else:
            results = asyncio.run(refresh_sources(source_ids, tier=args.tier))
        print(json.dumps(results, ensure_ascii=False, indent=2))
        expected_ids: set[str] = set()
        if args.require_all_ok:
            expected_ids = set(args.source)
            if args.all:
                expected_ids = {
                    source_id
                    for source_id, source in SOURCE_BY_ID.items()
                    if source.kind == "scrape"
                    and source_operationally_enabled(source_id)
                }
            if args.scheduled and expected_ids:
                from .parser_control import filter_scheduled_source_ids

                expected_ids = set(filter_scheduled_source_ids(list(expected_ids)))
            if args.scheduled:
                return _scheduled_refresh_exit_code(
                    results,
                    expected_ids=expected_ids,
                )
            fresh_ids = {
                str(result.get("source_id") or "")
                for result in results
                if result.get("state") == "ok"
                and not result.get("serving_cached_dataset")
            }
            if expected_ids and (not results or not expected_ids.issubset(fresh_ids)):
                return int(ExitCode.ERROR)
            if any(
                result.get("state") != "ok" or result.get("serving_cached_dataset")
                for result in results
            ):
                return int(ExitCode.ERROR)
        if args.scheduled:
            return _scheduled_refresh_exit_code(results)
        return int(ExitCode.OK)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
