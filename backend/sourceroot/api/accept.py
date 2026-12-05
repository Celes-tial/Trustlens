"""Decide whether a submission starts a job or reuses one already stored.

PostgreSQL is the source of truth. Redis only coordinates locks and pointers.
A cache failure continues without reuse. A queue failure does not.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sourceroot.api.submit import queue_submission
from sourceroot.cache.fingerprint import (
    idempotency_digest, investigation_fingerprint, owner_fingerprint, owner_idempotency_key,
)
from sourceroot.cache.policy import reusable_result
from sourceroot.config import Settings
from sourceroot.inputs.models import InputArtifact
from sourceroot.investigation.models import InvestigationResult, InvestigationStatus
from sourceroot.pipeline.timing import log_timing
from sourceroot.worker.jobs import fail_investigation
from sourceroot.worker.recovery import recover_if_stale

_ACTIVE = frozenset({InvestigationStatus.QUEUED, InvestigationStatus.RUNNING})


class QueueSubmitError(Exception):
    """The job could not be enqueued. The investigation is already marked failed."""


def accept_submission(
    artifact: InputArtifact,
    *,
    store,
    queue,
    coordinator,
    settings: Settings,
    idempotency_key: str | None,
    force_refresh: bool,
    owner_id: str,
) -> tuple[InvestigationResult, bool]:
    """Return the investigation and whether this call created a new job.

    Idempotency is checked first and is not bypassed by force_refresh.
    force_refresh skips completed-result reuse and the active-job lock.
    It does not skip validation or SSRF checks; those already ran.

    Everything that could hand back an existing investigation is scoped to ``owner_id``:
    the idempotency key, the result-reuse fingerprint and the active-job lock all have the
    owner mixed in. Two users never share a key, a cached result or a running job, so this
    function can only return an investigation the caller owns. Rows written before
    authentication carry an unscoped fingerprint and never match.
    """
    if not owner_id:
        raise ValueError("an investigation needs an owner")
    now = datetime.now(timezone.utc)
    fingerprint = owner_fingerprint(owner_id, investigation_fingerprint(artifact, settings.cache_pipeline_version))
    investigation_id = str(uuid4())
    if idempotency_key:
        idempotency_key = owner_idempotency_key(owner_id, idempotency_key)

    if idempotency_key:
        replay = _replay(store, coordinator, idempotency_key)
        if replay is not None:
            return replay, False

    if not force_refresh:
        cached = _cached(store, coordinator, fingerprint, settings, now)
        if cached is not None:
            _bind(coordinator, idempotency_key, cached.investigation_id, settings)
            log_timing("investigation_reused", cache_hit=True, investigation_id=cached.investigation_id)
            return cached.model_copy(update={"cache_hit": True}), False

    if idempotency_key:
        owner = _claim_key(coordinator, idempotency_key, investigation_id, settings)
        if owner is not None and owner != investigation_id:
            current = store.get(owner)
            if current is not None:
                return current, False
            investigation_id = owner

    if not force_refresh:
        active = _active(store, coordinator, fingerprint, investigation_id, settings, now)
        if isinstance(active, InvestigationResult):
            _bind(coordinator, idempotency_key, active.investigation_id, settings)
            return active, False

    queued = queue_submission(artifact, investigation_id)
    queued.fingerprint = fingerprint
    queued.pipeline_version = settings.cache_pipeline_version
    queued.idempotency_key = idempotency_digest(idempotency_key) if idempotency_key else None
    queued.cache_hit = False
    # Insert only. A concurrent submission with the same idempotency key can arrive here with
    # the same id; only the one that inserts the row may enqueue it.
    already = store.put_new(queued, owner_id=owner_id)
    if already is not None:
        return already, False
    try:
        queue.enqueue(investigation_id)
    except Exception:
        fail_investigation(store, investigation_id, "QUEUE_UNAVAILABLE", "job queue is unavailable")
        _release(coordinator, fingerprint)
        raise QueueSubmitError from None
    return queued, True


def _replay(store, coordinator, key: str) -> InvestigationResult | None:
    found = store.find_by_idempotency(idempotency_digest(key))
    if found is not None:
        return found
    try:
        owner = coordinator.get_idempotency(key)
    except Exception:
        return None
    if not owner:
        return None
    return store.get(owner)


def _claim_key(coordinator, key: str, investigation_id: str, settings: Settings) -> str | None:
    try:
        return coordinator.claim_idempotency(key, investigation_id, settings.investigation_cache_ttl_seconds)
    except Exception:
        return None


def _bind(coordinator, key: str | None, investigation_id: str, settings: Settings) -> None:
    if not key:
        return
    _claim_key(coordinator, key, investigation_id, settings)


def _cached(store, coordinator, fingerprint: str, settings: Settings, now: datetime) -> InvestigationResult | None:
    pointed = None
    try:
        cached_id = coordinator.get_completed(fingerprint)
        if cached_id:
            pointed = store.get(cached_id)
    except Exception:
        pointed = None
    if pointed is not None and reusable_result(
        pointed, fingerprint=fingerprint, pipeline_version=settings.cache_pipeline_version,
        ttl_seconds=settings.investigation_cache_ttl_seconds, now=now,
    ):
        return pointed
    try:
        return store.find_fresh_completed(
            fingerprint, pipeline_version=settings.cache_pipeline_version,
            ttl_seconds=settings.investigation_cache_ttl_seconds, now=now,
        )
    except Exception:
        return None


def _active(store, coordinator, fingerprint: str, investigation_id: str, settings: Settings, now: datetime):
    try:
        owner = coordinator.claim_active(fingerprint, investigation_id, settings.investigation_lock_ttl_seconds)
    except Exception:
        return None
    if owner is None or owner == investigation_id:
        return None
    holder = store.get(owner)
    if holder is None:
        return None
    # A holder whose worker vanished would otherwise be returned as "still running" until the
    # lock expires. Fail it first. The lock is left alone here (no coordinator): the takeover
    # below hands it to this submission, which must not run unlocked.
    holder = recover_if_stale(store, None, holder, settings, now=now)
    if holder.status in _ACTIVE:
        return holder
    if reusable_result(
        holder, fingerprint=fingerprint, pipeline_version=settings.cache_pipeline_version,
        ttl_seconds=settings.investigation_cache_ttl_seconds, now=now,
    ):
        return holder.model_copy(update={"cache_hit": True})
    try:
        coordinator.takeover_active(fingerprint, investigation_id, owner, settings.investigation_lock_ttl_seconds)
    except Exception:
        return None
    return None


def _release(coordinator, fingerprint: str) -> None:
    try:
        coordinator.release_active(fingerprint)
    except Exception:
        return
