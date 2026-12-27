from __future__ import annotations

import base64
import os
from collections.abc import Awaitable, Callable
from typing import Any

from hearthstone.deckstrings import Deck

from . import phoenix_transport as phoenix
from .hsguru_decks import (
    HSGuruCatalogPartial,
    _catalog_snapshot,
    _lookup_key,
    _minimum_catalog_rows,
    current_hsguru_deck_period,
    hsguru_catalog_period_formats,
    hsguru_catalog_periods,
    refresh_hsguru_deck_catalog,
    refresh_hsguru_fallback_deck_catalog,
    reset_hsguru_catalog_provider_state,
)
from .hsguru_meta_matrix import refresh_current_catalog_deck_join
from .resource_locks import ResourceLocked, ResourceLockSet
from .storage import load_dataset

# One run owns every deck catalog: two runs (an orphaned container and a new
# start) once interleaved, and the older code overwrote the newer catalogs.
CATALOG_LOCK_ID = "hsguru_deck_catalog"

CatalogRefresh = Callable[..., Awaitable[list[dict[str, Any]]]]
CatalogFallbackRefresh = Callable[..., Awaitable[dict[str, Any]]]
CatalogJoin = Callable[[], dict[str, Any]]
CatalogDatasetLoader = Callable[[str], dict[str, Any] | None]
CatalogPeriods = Callable[[], tuple[str, ...]]
CatalogPeriodFormats = Callable[[str], tuple[str, ...]]


def _error_summary(exc: Exception) -> str:
    return f"{type(exc).__name__}: {str(exc)[:500]}"


def _partial_dataset(exc: HSGuruCatalogPartial) -> dict[str, Any]:
    return {
        "decks": len(exc.rows),
        "state": "partial",
        "missing_archetypes": len(exc.missing_archetypes),
        "zero_sample_archetypes": len(exc.zero_sample_archetypes),
    }


def _persisted_all_rank_summary(
    format_name: str,
    period: str,
    *,
    expected_decks: int,
    load_persisted: CatalogDatasetLoader,
) -> dict[str, Any]:
    unavailable = {
        "missing_archetypes": None,
        "zero_sample_archetypes": None,
        "sample_state": None,
    }
    source_id = f"hsguru_deck_catalog_{format_name}_all"
    try:
        payload = load_persisted(source_id)
    except (OSError, TypeError, ValueError):
        return unavailable
    if not isinstance(payload, dict):
        return unavailable

    criteria = payload.get("criteria")
    rows = payload.get("data")
    missing = payload.get("missing_archetypes")
    zero_sample = payload.get("zero_sample_archetypes")
    sample_state = payload.get("sample_state")
    if (
        payload.get("source_id") != source_id
        or payload.get("state") != "ok"
        or payload.get("period") != period
        or not isinstance(criteria, dict)
        or criteria.get("format") != format_name
        or criteria.get("rank") != "all"
        or criteria.get("period") != period
        or not isinstance(rows, list)
        or len(rows) != expected_decks
        or not isinstance(missing, list)
        or bool(missing)
        or not isinstance(zero_sample, list)
        or not isinstance(sample_state, str)
        or not sample_state.strip()
    ):
        return unavailable
    return {
        "missing_archetypes": 0,
        "zero_sample_archetypes": len(zero_sample),
        "sample_state": sample_state,
    }


def _usable_compositions(rows: list[dict[str, Any]], mode: str, period: str) -> bool:
    """Check the codes used by the rank fallback, independently of any Legend statistics."""
    if len(rows) < _minimum_catalog_rows(period):
        return False
    seen: set[str] = set()
    for row in rows:
        code = row.get("deck_code")
        name = row.get("archetype") or row.get("title")
        if (
            str(row.get("format") or "").strip().lower() != mode
            or row.get("sample_period", period) != period
            or row.get("sample_rank", "all") != "all"
            or not isinstance(name, str)
            or not _lookup_key(name)
            or not isinstance(code, str)
            or not 27 <= len(code) <= 4096
            or code in seen
        ):
            return False
        try:
            base64.b64decode(code, validate=True)
            deck = Deck.from_deckstring(code)
            cards = deck.get_dbf_id_list()
            if (
                int(deck.format) != (2 if mode == "standard" else 1)
                or len(deck.heroes) != 1
                or not cards
                or any(i <= 0 or n <= 0 for i, n in cards)
            ):
                return False
        except (ValueError, EOFError, IndexError, TypeError, OverflowError):
            return False
        seen.add(code)
    return True


def _cached_compositions(
    period: str, load_persisted: CatalogDatasetLoader,
) -> dict[str, dict[str, Any]]:
    """Only credit current-period all-rank builds still available to the actual catalog reader."""
    cached = {}
    for mode in ("standard", "wild"):
        try:
            snapshot = _catalog_snapshot(mode, "all", expected_period=period)
            raw = load_persisted(f"hsguru_deck_catalog_{mode}_all")
        except (OSError, ValueError, TypeError, OverflowError):
            return {}
        if (
            not snapshot
            or not isinstance(raw, dict)
            or raw.get("fetched_at") != snapshot.fetched_at
            or raw.get("data") != snapshot.rows
        ):
            return {}
        summary = _persisted_all_rank_summary(
            mode, period, expected_decks=len(snapshot.rows), load_persisted=lambda _, value=raw: value,
        )
        if (
            summary["sample_state"] not in {"complete", "capped", "sparse_post_patch"}
            or not _usable_compositions(snapshot.rows, mode, period)
        ):
            return {}
        cached[f"{mode}_all"] = {
            "decks": len(snapshot.rows),
            "rank": "all",
            "period": period,
            "fetched_at": snapshot.fetched_at,
        }
    return cached


async def refresh_all_deck_catalogs(
    *,
    refresh: CatalogRefresh = refresh_hsguru_deck_catalog,
    refresh_fallback: CatalogFallbackRefresh = refresh_hsguru_fallback_deck_catalog,
    join: CatalogJoin = refresh_current_catalog_deck_join,
    load_persisted: CatalogDatasetLoader = load_dataset,
    catalog_periods: CatalogPeriods = hsguru_catalog_periods,
    period_formats: CatalogPeriodFormats = hsguru_catalog_period_formats,
) -> dict[str, Any]:
    """Refresh every catalog unless another run already owns them."""
    locks = ResourceLockSet(
        [CATALOG_LOCK_ID],
        metadata={"operation": "refresh_all_deck_catalogs"},
    )
    try:
        locks.acquire()
    except ResourceLocked as exc:
        return {"datasets": {}, "errors": {}, **exc.as_outcome()}
    try:
        return await _refresh_all_deck_catalogs_unlocked(
            refresh=refresh,
            refresh_fallback=refresh_fallback,
            join=join,
            load_persisted=load_persisted,
            catalog_periods=catalog_periods,
            period_formats=period_formats,
        )
    finally:
        locks.release()


async def _refresh_all_deck_catalogs_unlocked(
    *,
    refresh: CatalogRefresh,
    refresh_fallback: CatalogFallbackRefresh,
    join: CatalogJoin,
    load_persisted: CatalogDatasetLoader,
    catalog_periods: CatalogPeriods,
    period_formats: CatalogPeriodFormats,
) -> dict[str, Any]:
    """Refresh every HSGuru catalog even when an independent slice fails.

    Each catalog is persisted by ``refresh`` as soon as it succeeds. A partial
    catalog receives one immediate continuation so its bounded retry queue can
    advance without rerunning already successful format/rank combinations.
    Other failures are reported without preventing independent combinations
    from becoming fresh. Archetypes that the all-rank catalog leaves without
    a build then get one from a wider HSGuru window or from their replays
    before the join. Secondary windows (the Bans catalog and the matrix's current
    patch) get all-rank builds
    of their own afterwards and the same fallback, starting with the whole
    current release; every borrowed build is labelled with its window.
    """
    reset_hsguru_catalog_provider_state()
    run_period = current_hsguru_deck_period()
    datasets: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    continuations: dict[str, dict[str, Any]] = {}
    stop: phoenix.BatchStop | None = None
    local_pause_seconds = 0
    economy = os.getenv("HS_SCRAPE_DO_ECONOMY", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    specs = (
        ("standard", "legend"),
        ("wild", "legend"),
        ("standard", "all"),
        ("wild", "all"),
    )

    async def refresh_one(
        key: str,
        format_name: str,
        rank: str,
        period: str,
    ) -> list[dict[str, Any]] | None:
        nonlocal stop, local_pause_seconds
        if stop:
            return None
        try:
            return await refresh(format_name, rank, period=period)
        except HSGuruCatalogPartial as exc:
            initial_error = _error_summary(exc)
            continuations[key] = {
                "state": "pending",
                "initial_error": initial_error,
            }
            try:
                rows = await refresh(format_name, rank, period=period)
            except HSGuruCatalogPartial as continuation_exc:
                final_error = _error_summary(continuation_exc)
                datasets[key] = _partial_dataset(continuation_exc)
                errors[key] = final_error
                continuations[key].update(
                    state="partial",
                    final_error=final_error,
                )
                return None
            except Exception as continuation_exc:
                stop = phoenix.batch_stop(continuation_exc)
                final_error = _error_summary(continuation_exc)
                datasets[key] = _partial_dataset(exc)
                errors[key] = final_error
                continuations[key].update(
                    state="error",
                    final_error=final_error,
                )
                return None
            continuations[key]["state"] = "ok"
            return rows
        except Exception as exc:
            stop = phoenix.batch_stop(exc)
            if (
                isinstance(exc, phoenix.PhoenixError) and exc.reason == "paused"
                and exc.local_hold and exc.status_code == 0 and 0 < exc.delay <= 86400
            ):
                local_pause_seconds = exc.delay
            errors[key] = _error_summary(exc)
            return None

    for format_name, rank in specs:
        key = f"{format_name}_{rank}"
        rows = await refresh_one(key, format_name, rank, run_period)
        if rows is None:
            continue
        summary: dict[str, Any] = {"decks": len(rows), "state": "ok"}
        if rank == "all":
            summary.update(
                _persisted_all_rank_summary(
                    format_name,
                    run_period,
                    expected_decks=len(rows),
                    load_persisted=load_persisted,
                )
            )
        datasets[key] = summary

    fallbacks: dict[str, dict[str, Any]] = {}

    async def refresh_one_fallback(
        name: str, key: str, format_name: str, period: str
    ) -> None:
        nonlocal stop
        if stop:
            return
        options = {"include_replays": False} if economy else {}
        try:
            summary = await refresh_fallback(format_name, period=period, **options)
        except Exception as exc:
            stop = phoenix.batch_stop(exc)
            errors[key] = _error_summary(exc)
            return
        fallbacks[name] = summary
        failed = summary.get("failed_archetypes") or []
        if failed:
            errors[key] = f"{len(failed)} archetypes could not be fetched"

    for format_name in ("standard", "wild"):
        if f"{format_name}_all" not in datasets:
            continue
        await refresh_one_fallback(
            format_name, f"{format_name}_fallback", format_name, run_period
        )

    try:
        secondary_periods = () if stop else catalog_periods()
    except Exception as exc:  # noqa: BLE001 - the current catalogs still join
        secondary_periods = ()
        errors["catalog_periods"] = _error_summary(exc)
    for period in secondary_periods:
        if stop:
            break
        if period == run_period:
            continue
        try:
            formats = period_formats(period)
        except Exception:  # noqa: BLE001 - fall back to both formats
            formats = ("standard", "wild")
        # A format the matrix has no slice of for this window (Wild for a
        # patch) is not collected: no archetypes means no paid page.
        for format_name in formats:
            key = f"{format_name}_all_{period}"
            rows = await refresh_one(key, format_name, "all", period)
            if rows is None:
                continue
            datasets[key] = {"decks": len(rows), "state": "ok"}
            fallback_key = f"{format_name}_fallback_{period}"
            await refresh_one_fallback(fallback_key, fallback_key, format_name, period)

    archetype_join: dict[str, Any] | None = None
    current_period = current_hsguru_deck_period()
    if current_period != run_period:
        errors["period"] = (
            "HSGuru current period changed during catalog refresh: "
            f"{run_period} -> {current_period}"
        )
    elif not stop and {"standard_all", "wild_all"}.issubset(datasets):
        try:
            archetype_join = join()
        except Exception as exc:
            errors["archetype_join"] = f"{type(exc).__name__}: {str(exc)[:500]}"

    # A provider-wide local hold stops every slice. No retry or join is safe.
    # Only the existing all-rank code fallback can remain usable during this pause.
    cached = {}
    if (
        local_pause_seconds
        and not datasets
        and not continuations
        and set(errors) == {"standard_legend"}
        and run_period == current_period
    ):
        cached = _cached_compositions(run_period, load_persisted)
    partial = bool(errors) or any(
        summary.get("deferred_replay_archetypes") for summary in fallbacks.values()
    )
    return {
        "state": "partial" if partial else "ok",
        **({
            "stop_reason": stop.reason,
            "failure_reason_code": stop.failure,
            "retryable": stop.retryable,
        } if stop else {}),
        **({"local_pause_seconds": local_pause_seconds} if local_pause_seconds else {}),
        **({"cached_compositions": cached} if cached else {}),
        "datasets": datasets,
        "errors": errors,
        "continuations": continuations,
        "fallbacks": fallbacks,
        "archetype_join": archetype_join,
        "period": run_period,
        "secondary_periods": list(secondary_periods),
        **{f"{key}_decks": int(value["decks"]) for key, value in datasets.items()},
    }
