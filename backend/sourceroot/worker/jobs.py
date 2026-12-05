"""Run one persisted investigation. The task calls InvestigationRunner and stores the result.

Deterministic results, including a failed investigation, are not retried.
Connection and timeout errors are retried a bounded number of times by RQ.

Reliability rules, in the order they apply to one delivery of a job:

* **Claim.** ``perform`` first takes the investigation with an atomic
  QUEUED -> RUNNING transition. A second delivery (an RQ retry, a duplicate
  enqueue) finds it RUNNING and does nothing, so one investigation is never
  executed by two workers at once.
* **Deadline.** The run has a wall-clock budget. It is checked on every progress
  event and raises a ``BaseException`` so the runner's own ``except Exception``
  blocks cannot swallow it. RQ's hard timeout sits above it as a backstop.
* **Terminal state.** Whatever ends the run, the investigation is left COMPLETE,
  PARTIAL or FAILED with a typed code and a fixed, safe message. Exception text
  is logged here and never stored.
* **No re-execution.** A worker that vanished leaves a RUNNING row with a stale
  heartbeat. That is marked FAILED (``WORKER_LOST``); it is never re-run.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from rq.timeouts import BaseTimeoutException

from sourceroot.cache.policy import capability_degraded
from sourceroot.observe import StageTimer, log_event
from sourceroot.investigation.models import InvestigationResult, InvestigationStatus, StageEvent
from sourceroot.persistence.codec import mark_failed
from sourceroot.persistence.lease import (
    CLAIMED,
    HELD,
    JOB_TIMEOUT,
    JOB_TIMEOUT_DETAIL,
    JOB_TIMEOUT_MESSAGE,
    MISSING,
    STALE,
    TERMINAL,
    WORKER_LOST,
    WORKER_LOST_DETAIL,
    WORKER_LOST_MESSAGE,
)

_LOG = logging.getLogger("sourceroot.worker")

_RETRYABLE = (TimeoutError, ConnectionError, OSError)
_TERMINAL = frozenset({
    InvestigationStatus.COMPLETE,
    InvestigationStatus.PARTIAL,
    InvestigationStatus.FAILED,
})
_DEFAULT_TIMEOUT_SECONDS = 1_800
_DEFAULT_STALE_SECONDS = 2_160
_GENERIC_MESSAGE = "investigation failed"


class RetryableJobError(Exception):
    """Infrastructure failure. RQ may retry this. The message stays generic."""


class InvestigationDeadline(BaseException):
    """The cooperative wall-clock limit passed.

    A ``BaseException`` on purpose: the runner isolates stage errors with
    ``except Exception``, and a timeout must not be mistaken for one.
    """


def perform(
    investigation_id: str,
    *,
    runner,
    store,
    max_attempts: int = 3,
    coordinator=None,
    cache_ttl_seconds: int = 604_800,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    stale_after_seconds: float = _DEFAULT_STALE_SECONDS,
    monotonic=time.monotonic,
) -> InvestigationResult | None:
    """Claim the saved submission, run it, and persist the terminal result.

    A second call after a terminal status does not run the pipeline again, and a
    call while another worker holds the run does nothing. ``max_attempts`` is
    recorded for the worker; the retry itself is raised, not looped here, so RQ
    can apply its own bounded retry.
    """
    del max_attempts
    timer = StageTimer()
    outcome, current = store.claim_for_run(investigation_id, stale_after_seconds=stale_after_seconds)
    if outcome == MISSING:
        return None
    if outcome == TERMINAL:
        return current
    if outcome == HELD:
        log_event("investigation_already_running", investigation_id=investigation_id)
        return current
    if outcome == STALE:
        recovered = store.fail_if_stale(investigation_id, stale_after_seconds=stale_after_seconds)
        settle_cache(coordinator, recovered, cache_ttl_seconds)
        log_event(
            "investigation_recovered", investigation_id=investigation_id,
            status="FAILED", failure_code=WORKER_LOST,
        )
        return recovered if recovered is not None else store.get(investigation_id)
    assert outcome == CLAIMED and current is not None

    fingerprint = current.fingerprint
    pipeline_version = current.pipeline_version
    idempotency_key = current.idempotency_key
    artifact = current.investigation.input_artifact
    deadline = monotonic() + timeout_seconds

    def _record(event: StageEvent) -> None:
        store.append_event(investigation_id, event)
        if monotonic() > deadline:
            raise InvestigationDeadline

    try:
        result = runner.run(artifact, investigation_id=investigation_id, on_progress=_record)
    except (InvestigationDeadline, BaseTimeoutException):
        failed = fail_investigation(
            store, investigation_id, JOB_TIMEOUT, JOB_TIMEOUT_MESSAGE, detail=JOB_TIMEOUT_DETAIL,
        )
        settle_cache(coordinator, failed, cache_ttl_seconds)
        log_event(
            "investigation_failed",
            investigation_id=investigation_id,
            status="FAILED",
            failure_code=JOB_TIMEOUT,
            duration_ms=timer.milliseconds(),
        )
        return failed
    except _RETRYABLE as exc:
        # Hand the claim back so the retried delivery can take it. Without this the retry
        # would find the row RUNNING and do nothing.
        _LOG.warning("investigation %s hit a retryable failure: %r", investigation_id, exc)
        try:
            store.update_status(
                investigation_id, InvestigationStatus.QUEUED.value, current.investigation.current_stage.value,
            )
        except Exception:
            # The store may be what failed. The row stays RUNNING and is recovered as stale.
            _LOG.exception("could not release the claim on investigation %s", investigation_id)
        raise RetryableJobError("infrastructure failure") from exc
    except Exception:
        _LOG.exception("investigation %s failed", investigation_id)
        failed = fail_investigation(store, investigation_id, "WORKER_FAILED", _GENERIC_MESSAGE)
        settle_cache(coordinator, failed, cache_ttl_seconds)
        log_event(
            "investigation_failed",
            investigation_id=investigation_id,
            status="FAILED",
            failure_code="WORKER_FAILED",
            duration_ms=timer.milliseconds(),
        )
        return failed

    latest = store.get(investigation_id)
    if latest is not None and latest.status in _TERMINAL:
        # Recovery (or a timeout handler elsewhere) already ended this investigation. A late
        # finish must not overwrite that, and must not publish a second result.
        log_event("investigation_already_finished", investigation_id=investigation_id, status=latest.status.value)
        return latest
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
        cache_hit=False,
    )
    return result


def settle_cache(coordinator, result: InvestigationResult | None, cache_ttl_seconds: int) -> None:
    """Publish a completed id and drop the active lock. Redis errors stay local."""
    if coordinator is None or result is None or not result.fingerprint:
        return
    try:
        reusable = (
            result.status in {InvestigationStatus.COMPLETE, InvestigationStatus.PARTIAL}
            and bool(result.reports)
            and not capability_degraded(result)
        )
        if reusable:
            coordinator.remember_completed(result.fingerprint, result.investigation_id, cache_ttl_seconds)
        coordinator.release_active(result.fingerprint)
    except Exception:
        return


def fail_investigation(
    store,
    investigation_id: str,
    code: str,
    message: str,
    detail: dict | None = None,
) -> InvestigationResult | None:
    """Persist FAILED with a typed code. ``message`` must already be safe to show."""
    current = store.get(investigation_id)
    if current is None:
        return None
    failed = mark_failed(current, code=code, message=message, detail=detail)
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
            timeout_seconds=settings.investigation_timeout_seconds,
            stale_after_seconds=settings.stale_after_seconds,
        )
    except RetryableJobError:
        job = get_current_job()
        retries_left = getattr(job, "retries_left", 0) if job is not None else 0
        if not retries_left:
            failed = fail_investigation(store, investigation_id, "WORKER_FAILED", "infrastructure failure")
            settle_cache(coordinator, failed, settings.investigation_cache_ttl_seconds)
        raise
    except Exception as exc:
        # Something outside the runner's own handling failed: building the runner, the
        # database, a bug in this module. The investigation must still end in a terminal
        # state, so record it here. Only if even that fails is the error handed back to RQ.
        _LOG.exception("investigation job %s failed outside the runner", investigation_id)
        if not _settle_failure(store, coordinator, settings, investigation_id, exc):
            raise


def _settle_failure(store, coordinator, settings, investigation_id: str, exc: BaseException) -> bool:
    code, message, detail = _failure_for(exc)
    try:
        current = store.get(investigation_id)
        if current is not None and current.status not in _TERMINAL:
            failed = fail_investigation(store, investigation_id, code, message, detail=detail)
            settle_cache(coordinator, failed, settings.investigation_cache_ttl_seconds)
        return True
    except Exception:
        _LOG.exception("could not persist the failure of investigation %s", investigation_id)
        return False


def _failure_for(exc: BaseException | type[BaseException] | None) -> tuple[str, str, dict | None]:
    """Typed code, safe message and detail for an exception that escaped the runner."""
    kind = exc if isinstance(exc, type) else type(exc)
    if kind is not None and issubclass(kind, BaseTimeoutException):
        return JOB_TIMEOUT, JOB_TIMEOUT_MESSAGE, JOB_TIMEOUT_DETAIL
    if kind is not None and kind.__name__ == "AbandonedJobError":
        return WORKER_LOST, WORKER_LOST_MESSAGE, WORKER_LOST_DETAIL
    return "WORKER_FAILED", _GENERIC_MESSAGE, None


def on_investigation_failure(job, connection, exc_type, exc_value, traceback) -> None:
    """RQ ``on_failure`` callback: the last line of defence for a job RQ gave up on.

    RQ calls this for every failure, including an abandoned job (a worker that died
    mid-run) that never reached ``perform``'s own handling. While retries remain RQ will
    deliver the job again, so nothing is changed then. With none left, a non-terminal
    investigation is marked FAILED so PostgreSQL never keeps a job RQ has dropped.
    """
    if getattr(job, "retries_left", 0):
        return
    investigation_id = job.args[0] if job.args else None
    if not investigation_id:
        return
    try:
        from sourceroot.cache.redis_coord import RedisCoordinator
        from sourceroot.config import load_settings
        from sourceroot.persistence.postgres import PostgresInvestigationStore

        settings = load_settings()
        _settle_failure(
            PostgresInvestigationStore(settings.database_url),
            RedisCoordinator(settings.redis_url),
            settings,
            str(investigation_id),
            exc_type,
        )
    except Exception:
        _LOG.exception("failure callback for investigation %s could not run", investigation_id)
