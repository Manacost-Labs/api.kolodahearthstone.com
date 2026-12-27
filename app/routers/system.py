from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from ..convergence_store import ConvergenceStore
from ..reliability_telemetry import build_reliability_report
from ..source_catalog import (
    inventory_status,
    public_catalog_metadata,
    source_schedule_view,
    source_summary,
)
from ..source_contracts import (
    HSREPLAY_FRESHNESS_GATED_SOURCE_IDS,
    HSREPLAY_META_FRESHNESS_GATED_SOURCE_IDS,
)
from ..sources import SOURCES
from ..stale_while_revalidate import StaleWhileRevalidate
from ..storage import load_status
from .models import ApiMeta, Envelope, freshest_timestamp, timestamp_is_stale

router = APIRouter(prefix="/v1/system", tags=["v1-system"])
canonical_router = APIRouter(prefix="/v1", tags=["v1-system"])

_RELIABILITY_REPORT_CACHE_TTL_SECONDS = 15.0
_reliability_report_cache_lock = threading.Lock()
_reliability_report_cache_payload: dict[str, Any] | None = None
_reliability_report_cache_at = 0.0
_reliability_report_refresh_in_progress = False


def _build_reliability_report_payload() -> dict[str, Any]:
    return {
        **build_reliability_report(),
        "convergence": ConvergenceStore().public_summary(),
    }


def _refresh_reliability_report_cache() -> None:
    global _reliability_report_cache_at
    global _reliability_report_cache_payload
    global _reliability_report_refresh_in_progress

    try:
        payload = _build_reliability_report_payload()
    finally:
        with _reliability_report_cache_lock:
            if "payload" in locals():
                _reliability_report_cache_payload = payload
                _reliability_report_cache_at = time.monotonic()
            _reliability_report_refresh_in_progress = False


def _cached_reliability_report() -> dict[str, Any]:
    """Return a short-lived report cache without blocking reads on refresh.

    The public route remains ``Cache-Control: no-store``. This only coalesces
    duplicate local SQLite aggregations. A stale snapshot starts one background
    refresh, so operational polling never waits on a report aggregation.
    """

    global _reliability_report_cache_at
    global _reliability_report_cache_payload
    global _reliability_report_refresh_in_progress

    now = time.monotonic()
    with _reliability_report_cache_lock:
        if _reliability_report_cache_payload is not None:
            if (
                now - _reliability_report_cache_at >= _RELIABILITY_REPORT_CACHE_TTL_SECONDS
                and not _reliability_report_refresh_in_progress
            ):
                _reliability_report_refresh_in_progress = True
                threading.Thread(
                    target=_refresh_reliability_report_cache,
                    name="reliability-report-refresh",
                    daemon=True,
                ).start()
            return _reliability_report_cache_payload

        _reliability_report_refresh_in_progress = True

    _refresh_reliability_report_cache()
    with _reliability_report_cache_lock:
        if _reliability_report_cache_payload is None:
            raise RuntimeError("reliability report cache was not populated")
        return _reliability_report_cache_payload


def _reset_reliability_report_cache_for_tests() -> None:
    global _reliability_report_cache_at
    global _reliability_report_cache_payload
    global _reliability_report_refresh_in_progress

    with _reliability_report_cache_lock:
        _reliability_report_cache_payload = None
        _reliability_report_cache_at = 0.0
        _reliability_report_refresh_in_progress = False


class SourceFreshnessSummary(BaseModel):
    enabled: bool = True
    freshness_state: str = "unknown"
    stale: bool = True
    age_hours: float | None = None
    stale_after_hours: float | None = None
    last_success_at: str | None = None
    last_attempt_at: str | None = None
    next_run_at: str | None = None
    next_run_basis: str = "nominal"
    completeness: dict[str, Any] | None = None
    diagnostics: dict[str, Any] | None = None


class SourceSummary(SourceFreshnessSummary):
    model_config = ConfigDict(extra="allow")

    id: str
    site: str
    category: str
    url: str
    has_dataset: bool
    dataset_fetched_at: str | None = None
    upstream_freshness: dict[str, Any] | None = None
    fresh_only_eligible: bool | None = None
    site_name: str | None = None
    site_url: str | None = None
    group_ru: str | None = None
    title_ru: str | None = None
    description_ru: str | None = None
    schedule_label: str | None = None
    recovery_schedule_label: str | None = None


class DatasetSummary(SourceFreshnessSummary):
    model_config = ConfigDict(extra="allow")

    source_id: str
    has_dataset: bool
    fetched_at: str | None = None
    state: str | None = None
    upstream_freshness: dict[str, Any] | None = None
    fresh_only_eligible: bool | None = None


def _public_upstream_freshness(
    source_id: str,
    dataset: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, bool | None]:
    """Expose bounded freshness evidence for sources with a fresh-only gate."""

    if source_id not in HSREPLAY_FRESHNESS_GATED_SOURCE_IDS:
        return None, None
    data = (dataset or {}).get("data") if isinstance(dataset, dict) else None
    structured = data.get("structured") if isinstance(data, dict) else None
    freshness = (
        structured.get("upstream_freshness") if isinstance(structured, dict) else None
    )
    if not isinstance(freshness, dict):
        return {"status": "unknown", "reason": "missing_evidence"}, False
    status = freshness.get("status")
    if status not in {"fresh", "stale", "unknown"}:
        return {"status": "unknown", "reason": "invalid_status"}, False
    reason = freshness.get("reason")
    if reason not in (None, "") and (
        not isinstance(reason, str) or not 0 < len(reason) <= 128
    ):
        return {"status": "unknown", "reason": "invalid_evidence"}, False
    if status == "fresh" and reason not in (None, ""):
        return {"status": "unknown", "reason": "invalid_evidence"}, False
    age = freshness.get("age_seconds")
    if status in {"fresh", "stale"} and (
        isinstance(age, bool)
        or not isinstance(age, int)
        or age < 0
        or age > 365 * 24 * 60 * 60
    ):
        return {"status": "unknown", "reason": "invalid_age"}, False
    body_as_of = freshness.get("body_as_of")
    if (
        source_id in HSREPLAY_META_FRESHNESS_GATED_SOURCE_IDS
        and status
        in {
            "fresh",
            "stale",
        }
        and (
            not isinstance(body_as_of, str)
            or len(body_as_of) > 64
            or _parse_iso_timestamp(body_as_of) is None
        )
    ):
        return {"status": "unknown", "reason": "invalid_body_as_of"}, False
    public = {
        key: freshness.get(key)
        for key in ("status", "reason", "age_seconds", "body_as_of")
        if freshness.get(key) is not None
    }
    return public, status == "fresh"


def _parse_iso_timestamp(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


class ReliabilityCounts(BaseModel):
    fresh_published: int = Field(ge=0)
    provisional: int = Field(ge=0)
    lkg_served: int = Field(ge=0)
    failed: int = Field(ge=0)
    timed_out: int = Field(ge=0)
    skipped: int = Field(ge=0)


class ReliabilityOutcomeRecoveryCounts(BaseModel):
    events: int = Field(ge=0)
    recovered_to_fresh: int = Field(ge=0)
    reclassified_upstream_pending: int = Field(ge=0)
    unresolved: int = Field(ge=0)


class ReliabilityOutcomeRecovery(BaseModel):
    provisional: ReliabilityOutcomeRecoveryCounts
    lkg_served: ReliabilityOutcomeRecoveryCounts


class ReliabilityFailureReasons(BaseModel):
    proxy_payment: int = Field(ge=0)
    authentication: int = Field(ge=0)
    rate_limited: int = Field(ge=0)
    access_blocked: int = Field(ge=0)
    upstream_4xx: int = Field(ge=0)
    upstream_5xx: int = Field(ge=0)
    timeout: int = Field(ge=0)
    transport: int = Field(ge=0)
    unavailable: int = Field(ge=0)
    contract: int = Field(ge=0)
    parse_error: int = Field(ge=0)
    regression: int = Field(ge=0)
    backend_policy: int = Field(ge=0)
    ai_quarantine: int = Field(ge=0)
    publication_sync: int = Field(ge=0)
    preflight: int = Field(ge=0)
    dependency: int = Field(ge=0)
    unknown: int = Field(ge=0)


class ReliabilitySLO(BaseModel):
    target_rate_pct: float = Field(ge=0.0, le=100.0)
    objective_status: Literal["collecting", "meeting", "breached"]
    good_attempts: int = Field(ge=0)
    bad_attempts: int = Field(ge=0)
    allowed_bad_attempts: float = Field(ge=0.0)
    bad_attempts_over_budget: int = Field(ge=0)
    error_budget_remaining_attempts: float
    error_budget_consumed_pct: float | None = Field(default=None, ge=0.0)


class VerifiedCompletenessStates(BaseModel):
    complete: int = Field(ge=0)
    incomplete: int = Field(ge=0)
    unknown: int = Field(ge=0)


class VerifiedCompletenessSummary(BaseModel):
    instrumented_sources: int = Field(ge=0)
    catalog_sources: int = Field(ge=0)
    source_catalog_coverage_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    observed_instrumented_sources: int = Field(ge=0)
    instrumented_source_observation_coverage_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    sources_meeting_target: int = Field(ge=0)
    sources_below_target: int = Field(ge=0)
    sources_without_observations: int = Field(ge=0)
    source_target_attainment_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    macro_complete_fresh_rate_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description=(
            "Unweighted mean across every instrumented source; sources without "
            "observations contribute zero."
        ),
    )
    macro_target_met: bool = Field(
        description=(
            "Whether the exact, unrounded mean of per-source complete-fresh "
            "ratios meets the target."
        )
    )
    worst_observed_source_rate_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    tracked_attempts: int = Field(ge=0)
    complete_fresh: int = Field(ge=0)
    states: VerifiedCompletenessStates
    coverage_of_all_parser_attempts_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    complete_fresh_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    target_rate_pct: float = Field(ge=0.0, le=100.0)
    objective_status: Literal["collecting", "met", "miss"]


class AIReviewVerdicts(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)

    pass_: int = Field(alias="pass", ge=0)
    fail: int = Field(ge=0)
    uncertain: int = Field(ge=0)


class AICandidateReviewSummary(BaseModel):
    all_parser_attempts: int = Field(ge=0)
    attempted: int = Field(ge=0)
    completed: int = Field(ge=0)
    errors: int = Field(ge=0)
    skipped: int = Field(ge=0)
    coverage_of_all_parser_attempts_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    valid_response_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    verdicts: AIReviewVerdicts
    quarantined: int = Field(ge=0)


class AIDiagnosisClassifications(BaseModel):
    healthy: int = Field(ge=0)
    anomalous: int = Field(ge=0)
    inconclusive: int = Field(ge=0)


class AIDiagnosisDomains(BaseModel):
    model_config = ConfigDict(serialize_by_alias=True)

    identity: int = Field(ge=0)
    protection: int = Field(ge=0)
    auth: int = Field(ge=0)
    scope: int = Field(ge=0)
    schema_: int = Field(alias="schema", ge=0)
    completeness: int = Field(ge=0)
    semantics: int = Field(ge=0)
    freshness: int = Field(ge=0)
    regression: int = Field(ge=0)
    backend_policy: int = Field(ge=0)
    unknown: int = Field(ge=0)


class AIFailureDiagnosisSummary(BaseModel):
    all_problem_attempts: int = Field(ge=0)
    attempted: int = Field(ge=0)
    completed: int = Field(ge=0)
    errors: int = Field(ge=0)
    coverage_of_all_problem_attempts_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    valid_response_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    classifications: AIDiagnosisClassifications
    failure_domains: AIDiagnosisDomains


class AICalibrationSummary(BaseModel):
    status: Literal["not_calibrated"]
    human_labeled_examples: int = Field(ge=0)
    precision_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    recall_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    false_positive_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    limitation: Literal["human_labels_not_collected"]


class AIQualitySummary(BaseModel):
    candidate_review: AICandidateReviewSummary
    failure_diagnosis: AIFailureDiagnosisSummary
    calibration: AICalibrationSummary


class ScheduledReliabilitySummary(BaseModel):
    ledger_status: Literal["absent", "partial", "covered"]
    measurement_status: Literal["collecting", "observed"]
    schedule_coverage_ratio: float = Field(ge=0.0, le=1.0)
    temporal_coverage_ratio: float = Field(ge=0.0, le=1.0)
    coverage_started_at: str | None = None
    materialized_through: str | None = None
    tracked_schedules: int = Field(ge=0)
    catalog_schedules: int = Field(ge=0)
    expected_slots: int = Field(ge=0)
    eligible_slots: int = Field(ge=0)
    excluded_slots: int = Field(ge=0)
    pending_slots: int = Field(ge=0)
    due_slots: int = Field(ge=0)
    on_time_fresh: int = Field(ge=0)
    on_time_upstream_pending: int = Field(ge=0)
    on_time_nonfresh: int = Field(ge=0)
    late: int = Field(ge=0)
    missing: int = Field(ge=0)
    on_time_fresh_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    parser_eligible_due_slots: int = Field(ge=0)
    parser_on_time_fresh_rate_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    target_rate_pct: float = Field(ge=0.0, le=100.0)
    objective_status: Literal["collecting", "meeting", "breached"]
    parser_objective_status: Literal["collecting", "meeting", "breached"]


class ParsesUnixRolloutSummary(BaseModel):
    observed_attempts: int = Field(ge=0)
    observed_sources: int = Field(ge=0)
    shadow_attempts: int = Field(ge=0)
    active_attempts: int = Field(ge=0)
    transport_checked: int = Field(ge=0)
    transport_validated: int = Field(ge=0)
    transport_validated_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    candidate_checked: int = Field(ge=0)
    candidate_validated: int = Field(ge=0)
    candidate_validated_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    publication_checked: int = Field(ge=0)
    publication_validated: int = Field(ge=0)
    publication_validated_rate_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
    )
    http_status_compared: int = Field(ge=0)
    http_status_matches: int = Field(ge=0)
    http_status_match_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    content_hash_compared: int = Field(ge=0)
    content_hash_matches: int = Field(ge=0)
    content_hash_match_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    paid_requests_known_attempts: int = Field(ge=0)
    paid_requests: int | None = Field(default=None, ge=0)
    paid_cost_known_attempts: int = Field(ge=0)
    paid_cost_usd: str | None = Field(default=None, pattern=r"^\d+\.\d{6}$")


class ConvergenceChainStates(BaseModel):
    waiting: int = Field(ge=0)
    running: int = Field(ge=0)
    fresh: int = Field(ge=0)
    upstream_pending: int = Field(ge=0)
    paused: int = Field(ge=0)
    quarantined: int = Field(ge=0)
    diagnosis_required: int = Field(ge=0)
    exhausted: int = Field(ge=0)
    cancelled: int = Field(ge=0)


class ConvergenceAttemptStates(BaseModel):
    queued: int = Field(ge=0)
    running: int = Field(ge=0)
    succeeded: int = Field(ge=0)
    failed: int = Field(ge=0)
    cancelled: int = Field(ge=0)


class ConvergencePlannerSummary(BaseModel):
    mode: Literal["off", "shadow"]
    last_run_at: str | None = None
    scanned_terminal_events: int = Field(ge=0)
    scanned_missing_slots: int = Field(ge=0)
    planned_chains: int = Field(ge=0)
    planned_sources: int = Field(ge=0)
    skipped_events: int = Field(ge=0)


class ConvergenceSummary(BaseModel):
    ledger_status: Literal["not_initialized", "empty", "observed"]
    policy_version: int = Field(ge=1)
    total_chains: int = Field(ge=0)
    affected_sources: int = Field(ge=0)
    chain_states: ConvergenceChainStates
    total_attempts: int = Field(ge=0)
    attempt_states: ConvergenceAttemptStates
    paid_requests: int = Field(ge=0)
    paid_cost_usd: str = Field(pattern=r"^\d+\.\d{6}$")
    last_updated_at: str | None = None
    planner: ConvergencePlannerSummary


class ReliabilityWindow(BaseModel):
    window: Literal["24h", "7d", "30d"]
    from_at: str
    to_at: str
    measurement_status: Literal["collecting", "observed"]
    coverage_ratio: float = Field(ge=0.0, le=1.0)
    physical_attempts: int | None = Field(default=None, ge=0)
    total_attempts: int = Field(ge=0)
    observed_eligible_attempts: int = Field(ge=0)
    missing_terminal_windows: int = Field(ge=0)
    eligible_attempts: int = Field(ge=0)
    upstream_pending_attempts: int = Field(ge=0)
    end_to_end_attempts: int = Field(ge=0)
    counts: ReliabilityCounts
    outcome_recovery: ReliabilityOutcomeRecovery
    failure_reasons: ReliabilityFailureReasons
    full_fresh_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    end_to_end_fresh_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    accepted_fresh_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    data_available_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    freshness_slo: ReliabilitySLO
    end_to_end_freshness_slo: ReliabilitySLO
    availability_slo: ReliabilitySLO
    verified_completeness: VerifiedCompletenessSummary
    parsesunix_rollout: ParsesUnixRolloutSummary
    ai_quality: AIQualitySummary
    scheduled_reliability: ScheduledReliabilitySummary


class ReliabilityMethodology(BaseModel):
    version: str
    unit: str
    scope: Literal["observed_scrape_and_pipeline_sources"]
    completeness: Literal["observed_attempts_plus_recorded_run_deficits"]
    limitations: list[str]
    coverage_method: Literal["complete_generic_refresh_per_24h_bucket"]
    coverage_scope: Literal["generic_scrape_sources_only"]
    coverage_max_gap_hours: float = Field(gt=0.0)
    coverage_cohort_method: Literal["current_canonical_scrape_registry_hash"]
    combined_slo_readiness: Literal[
        "collecting_pipeline_schedule_ledger",
        "ready",
    ]
    eligible_outcomes: list[str]
    excluded_outcomes: list[str]
    independently_ineligible_method: Literal[
        "verified_upstream_absence_is_excluded_from_parser_slo_but_included_"
        "in_end_to_end_freshness"
    ]
    slo_target_rate_pct: float = Field(ge=0.0, le=100.0)
    failure_reason_values: list[str]
    physical_attempts_method: str | None = None
    missing_terminal_method: Literal[
        "sum_positive_expected_minus_distinct_terminal_rows_per_recorded_logical_refresh"
    ]
    ai_accuracy_method: Literal["human_labels_required"]


class ReliabilityReport(BaseModel):
    methodology: ReliabilityMethodology
    generated_at: str
    coverage_cohort_hash: str | None = Field(
        default=None,
        pattern=r"^[a-f0-9]{64}$",
    )
    coverage_started_at: str | None = None
    convergence: ConvergenceSummary
    windows: list[ReliabilityWindow]


@router.get(
    "/sources",
    response_model=Envelope[list[SourceSummary]],
    response_model_exclude_none=True,
    deprecated=True,
)
def sources(
    site: str | None = Query(None, min_length=1, max_length=80),
    category: str | None = Query(None, min_length=1, max_length=80),
) -> Envelope[list[SourceSummary]]:
    selected = [
        source
        for source in SOURCES
        if (not site or source.site == site)
        and (not category or source.category == category)
    ]
    rows: list[dict[str, Any]] = []
    now = datetime.now(UTC)
    next_runs, schedule_labels = source_schedule_view(now)
    for source in selected:
        dataset = public_catalog_metadata(source.id)
        upstream_freshness, fresh_only_eligible = _public_upstream_freshness(
            source.id,
            dataset,
        )
        rows.append(
            {
                "id": source.id,
                "site": source.site,
                "category": source.category,
                "url": source.url,
                "has_dataset": dataset is not None,
                "dataset_fetched_at": dataset.get("fetched_at") if dataset else None,
                **source_summary(
                    source,
                    now=now,
                    next_runs=next_runs,
                    projection=dataset,
                    schedule_labels=schedule_labels,
                ),
                "upstream_freshness": upstream_freshness,
                "fresh_only_eligible": fresh_only_eligible,
            }
        )
    fetched_at = freshest_timestamp(rows, "dataset_fetched_at")
    return Envelope(
        data=[SourceSummary.model_validate(row) for row in rows],
        meta=ApiMeta(
            source_id="source_registry",
            fetched_at=fetched_at,
            stale=timestamp_is_stale(fetched_at),
            count=len(rows),
        ),
    )


@router.get(
    "/datasets",
    response_model=Envelope[list[DatasetSummary]],
    response_model_exclude_none=True,
    deprecated=True,
)
def datasets() -> Envelope[list[DatasetSummary]]:
    rows: list[dict[str, Any]] = []
    now = datetime.now(UTC)
    next_runs, schedule_labels = source_schedule_view(now)
    for source in SOURCES:
        dataset = public_catalog_metadata(source.id)
        status = inventory_status(source.id, load_status)
        upstream_freshness, fresh_only_eligible = _public_upstream_freshness(
            source.id,
            dataset,
        )
        rows.append(
            {
                "source_id": source.id,
                "has_dataset": dataset is not None,
                "fetched_at": dataset.get("fetched_at") if dataset else None,
                "state": status.get("state"),
                **source_summary(
                    source,
                    now=now,
                    next_runs=next_runs,
                    projection=dataset,
                    schedule_labels=schedule_labels,
                ),
                "upstream_freshness": upstream_freshness,
                "fresh_only_eligible": fresh_only_eligible,
            }
        )
    fetched_at = freshest_timestamp(rows, "fetched_at")
    return Envelope(
        data=[DatasetSummary.model_validate(row) for row in rows],
        meta=ApiMeta(
            source_id="all_datasets",
            fetched_at=fetched_at,
            stale=timestamp_is_stale(fetched_at),
            count=len(rows),
        ),
    )


def _public_freshest_timestamp() -> str | None:
    newest = None
    latest = None
    now = datetime.now(UTC)
    for source in SOURCES:
        try:
            stamp = (public_catalog_metadata(source.id) or {}).get("fetched_at")
        except OSError:
            continue
        observed = _parse_iso_timestamp(stamp) if isinstance(stamp, str) else None
        if observed is not None and observed <= now and (newest is None or observed > newest):
            newest, latest = observed, stamp
    return latest


def _build_public_freshest_snapshot() -> StaleWhileRevalidate[str | None]:
    from ..main import _HEALTH_CACHE_SECONDS, _HEALTH_MAX_STALE_SECONDS

    return StaleWhileRevalidate(
        "health-public-freshest",
        lambda: _public_freshest_timestamp(),
        ttl_seconds=_HEALTH_CACHE_SECONDS,
        max_stale_seconds=_HEALTH_MAX_STALE_SECONDS,
    )


_public_freshest: StaleWhileRevalidate[str | None] | None = None


def _cached_public_freshest_timestamp() -> str | None:
    """Bound health polling like ``cached_health_diagnostics``.

    Read bounded publication metadata. An unchanged document does not need
    a second full decode to find its clock. A stale value is served while a
    single background refresh recomputes it. Tests keep the exact value.
    """
    global _public_freshest
    from ..config import python_environment

    if python_environment() == "test":
        return _public_freshest_timestamp()
    if _public_freshest is None:
        _public_freshest = _build_public_freshest_snapshot()
    return _public_freshest.get()


HEALTH_DESCRIPTION = (
    "Serving and freshness diagnostics for every source. The diagnostics are "
    "a process-local snapshot refreshed in the background every 15 seconds "
    "while polled; `X-Health-Snapshot-Age` gives its age in seconds. A "
    "snapshot older than 10 minutes is rebuilt before responding."
)


@router.get(
    "/health",
    response_model=Envelope[dict[str, Any]],
    deprecated=True,
    description=HEALTH_DESCRIPTION,
)
def health(response: Response) -> Envelope[dict[str, Any]]:
    from ..main import cached_health_diagnostics_with_age

    diagnostics, age = cached_health_diagnostics_with_age()
    fetched_at = _cached_public_freshest_timestamp()
    response.headers["X-Health-Snapshot-Age"] = str(int(age))
    return Envelope(
        data=diagnostics,
        meta=ApiMeta(
            source_id="system_health",
            fetched_at=fetched_at,
            stale=bool(diagnostics.get("stale_count")),
            count=len(SOURCES),
        ),
    )


@router.get(
    "/parsing-reliability",
    response_model=Envelope[ReliabilityReport],
    response_model_exclude_none=True,
)
def parsing_reliability(response: Response) -> Envelope[ReliabilityReport]:
    response.headers["Cache-Control"] = "no-store"
    report_payload = _cached_reliability_report()
    report = ReliabilityReport.model_validate(report_payload)
    day = next((window for window in report.windows if window.window == "24h"), None)
    eligible_attempts = day.eligible_attempts if day is not None else 0
    return Envelope(
        data=report,
        meta=ApiMeta(
            source_id="parser_reliability",
            fetched_at=report.generated_at,
            stale=eligible_attempts == 0,
            count=eligible_attempts,
        ),
    )


canonical_router.add_api_route(
    "/sources",
    sources,
    methods=["GET"],
    response_model=Envelope[list[SourceSummary]],
    response_model_exclude_none=True,
)
canonical_router.add_api_route(
    "/datasets",
    datasets,
    methods=["GET"],
    response_model=Envelope[list[DatasetSummary]],
    response_model_exclude_none=True,
)
canonical_router.add_api_route(
    "/health",
    health,
    methods=["GET"],
    response_model=Envelope[dict[str, Any]],
    description=HEALTH_DESCRIPTION,
)
