"""Recover investigations whose worker is gone.

A RUNNING investigation is *stale* only when nothing has been written to it for
``Settings.stale_after_seconds`` (the worker's own timeout plus RQ's grace plus a
margin). A slow job that keeps reporting stage events keeps refreshing its
heartbeat and is never touched.

The recovery is deliberately the least risky one: a stale investigation is marked
FAILED (``WORKER_LOST``) and its active lock is released. It is **not** requeued,
because requeueing is the one choice that can execute the same investigation twice.
The user submits again and gets a fresh run.

Recovery runs lazily (when an investigation is read or a submission finds it as the
active job) and once when a worker starts. There is no background scheduler.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sourceroot.investigation.models import InvestigationResult, InvestigationStatus
from sourceroot.observe import log_event
from sourceroot.persistence.lease import WORKER_LOST, is_stale
from sourceroot.worker.jobs import settle_cache

_LOG = logging.getLogger("sourceroot.worker")


def recover_if_stale(
    store, coordinator, result: InvestigationResult | None, settings, *, now: datetime | None = None,
) -> InvestigationResult | None:
    """Return ``result`` unchanged, or its FAILED replacement if it was abandoned."""
    if result is None or result.status is not InvestigationStatus.RUNNING:
        return result
    moment = now or datetime.now(timezone.utc)
    stale_after = settings.stale_after_seconds
    if not is_stale(result, stale_after_seconds=stale_after, now=moment):
        return result
    try:
        recovered = store.fail_if_stale(result.investigation_id, stale_after_seconds=stale_after, now=moment)
    except Exception:
        _LOG.exception("could not recover stale investigation %s", result.investigation_id)
        return result
    if recovered is None:
        # Someone else finished or refreshed it first. Report what is true now.
        return store.get(result.investigation_id) or result
    settle_cache(coordinator, recovered, settings.investigation_cache_ttl_seconds)
    log_event(
        "investigation_recovered",
        investigation_id=recovered.investigation_id,
        status=recovered.status.value,
        failure_code=WORKER_LOST,
    )
    return recovered


def recover_stale_running(store, coordinator, settings, *, now: datetime | None = None) -> list[str]:
    """Fail every abandoned RUNNING investigation. Returns the ids that were recovered."""
    recovered: list[str] = []
    for investigation_id in store.find_running_ids():
        current = store.get(investigation_id)
        outcome = recover_if_stale(store, coordinator, current, settings, now=now)
        if (
            outcome is not None
            and current is not None
            and current.status is InvestigationStatus.RUNNING
            and outcome.status is InvestigationStatus.FAILED
        ):
            recovered.append(investigation_id)
    return recovered
