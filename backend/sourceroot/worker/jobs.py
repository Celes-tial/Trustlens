"""Run one persisted investigation. The task calls InvestigationRunner and stores the result.

Deterministic results, including a failed investigation, are not retried.
Connection and timeout errors are retried a bounded number of times by RQ.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sourceroot.observe import StageTimer, log_event
from sourceroot.investigation.models import (
    InvestigationFailure,
    InvestigationResult,
    InvestigationStage,
    InvestigationStatus,
    StageEvent,
)
from sourceroot.persistence.codec import apply_event, apply_status

_RETRYABLE = (TimeoutError, ConnectionError, OSError)
_TERMINAL = frozenset({
    InvestigationStatus.COMPLETE,
    InvestigationStatus.PARTIAL,
    InvestigationStatus.FAILED,
})


class RetryableJobError(Exception):
    """Infrastructure failure. RQ may retry this. The message stays generic."""


def perform(
    investigation_id: str,
    *,
    runner,
    store,
    max_attempts: int = 3,
    coordinator=None,
    cache_ttl_seconds: int = 604_800,
) -> InvestigationResult | None:
    """Load the saved submission, run it, and persist the terminal result.

    A second call after a terminal status does not run the pipeline again.
    ``max_attempts`` is recorded for the worker; the retry itself is raised,
    not looped here, so RQ can apply its own bounded retry.
    """
    del max_attempts
    timer = StageTimer()
    current = store.get(investigation_id)
    if current is None:
        return None
    if current.status in _TERMINAL:
        return current
    fingerprint = current.fingerprint
    pipeline_version = current.pipeline_version
    idempotency_key = current.idempotency_key
    store.update_status(investigation_id, InvestigationStatus.RUNNING.value, current.investigation.current_stage.value)
    artifact = store.get(investigation_id).investigation.input_artifact

    def _record(event: StageEvent) -> None:
        store.append_event(investigation_id, event)

    try:
        result = runner.run(artifact, investigation_id=investigation_id, on_progress=_record)
    except _RETRYABLE as exc:
        raise RetryableJobError("infrastructure failure") from exc
    except Exception:
        failed = fail_investigation(store, investigation_id, "WORKER_FAILED", "investigation failed")
        settle_cache(coordinator, failed, cache_ttl_seconds)
        log_event(
            "investigation_failed",
            investigation_id=investigation_id,
            status="FAILED",
            failure_code="WORKER_FAILED",
            duration_ms=timer.milliseconds(),
        )
        return failed
    result.fingerprint = fingerprint
    result.pipeline_version = pipeline_version
    result.idempotency_key = idempotency_key
    result.cache_hit = False
    if result.completed_at is None:
        result.completed_at = datetime.now(timezone.utc)
    store.put(result)
    settle_cache(coordinator, result, cache_ttl_seconds)
    log_event(
        "investigation_finished",
        investigation_id=investigation_id,
        status=result.status.value,
        current_stage=result.investigation.current_stage.value,
        duration_ms=timer.milliseconds(),
    )
    return result


def settle_cache(coordinator, result: InvestigationResult | None, cache_ttl_seconds: int) -> None:
    """Publish a completed id and drop the active lock. Redis errors stay local."""
    if coordinator is None or result is None or not result.fingerprint:
        return
    try:
        if result.status in {InvestigationStatus.COMPLETE, InvestigationStatus.PARTIAL} and result.reports:
            coordinator.remember_completed(result.fingerprint, result.investigation_id, cache_ttl_seconds)
        coordinator.release_active(result.fingerprint)
    except Exception:
        return


def fail_investigation(store, investigation_id: str, code: str, message: str) -> InvestigationResult | None:
    current = store.get(investigation_id)
    if current is None:
        return None
    failed = apply_status(current, status=InvestigationStatus.FAILED.value, current_stage=InvestigationStage.FAILED.value)
    failed.terminal_code = code
    failed.investigation.terminal_code = code
    failure = InvestigationFailure(
        stage=InvestigationStage.FAILED, code=code, message=message,
    )
    failed.failures.append(failure)
    failed.investigation.failures.append(failure)
    sequence = max((event.sequence for event in failed.stage_events), default=0) + 1
    failed = apply_event(failed, StageEvent(
        stage=InvestigationStage.FAILED,
        status="failed",
        code=code,
        message=message,
        sequence=sequence,
    ))
    store.put(failed)
    return failed


def investigation_job(investigation_id: str) -> None:
    """RQ entry point. Connections are created here, when a worker picks up the job."""
    from rq import get_current_job

    from sourceroot.config import load_settings
    from sourceroot.persistence.postgres import PostgresInvestigationStore
    from sourceroot.runtime import build_runner

    settings = load_settings()
    store = PostgresInvestigationStore(settings.database_url)
    from sourceroot.cache.redis_coord import RedisCoordinator

    coordinator = RedisCoordinator(settings.redis_url)
    try:
        perform(
            investigation_id,
            runner=build_runner(settings),
            store=store,
            max_attempts=settings.worker_max_retries + 1,
            coordinator=coordinator,
            cache_ttl_seconds=settings.investigation_cache_ttl_seconds,
        )
    except RetryableJobError:
        job = get_current_job()
        retries_left = getattr(job, "retries_left", 0) if job is not None else 0
        if not retries_left:
            failed = fail_investigation(store, investigation_id, "WORKER_FAILED", "infrastructure failure")
            settle_cache(coordinator, failed, settings.investigation_cache_ttl_seconds)
        raise
