"""Which stored investigations may be reused. A hit is not new evidence."""

from __future__ import annotations

from datetime import datetime, timezone

from sourceroot.investigation.models import InvestigationResult, InvestigationStatus

_REUSABLE = frozenset({InvestigationStatus.COMPLETE, InvestigationStatus.PARTIAL})


def reusable_result(
    result: InvestigationResult,
    *,
    fingerprint: str,
    pipeline_version: str,
    ttl_seconds: int,
    now: datetime,
) -> bool:
    """A completed or partial investigation with a report, inside the TTL."""
    if result.fingerprint != fingerprint or result.pipeline_version != pipeline_version:
        return False
    if result.status not in _REUSABLE or not result.reports:
        return False
    if result.completed_at is None:
        return False
    completed = result.completed_at
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=timezone.utc)
    age = (now - completed).total_seconds()
    return 0 <= age <= ttl_seconds
