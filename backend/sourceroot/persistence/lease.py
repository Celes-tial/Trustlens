"""Who may run an investigation, and when a RUNNING one is abandoned.

``updated_at`` is the heartbeat: every write of an investigation (each stage
event included) refreshes it. A RUNNING row is *stale* only when nothing has
been written for ``stale_after_seconds``, which is longer than the worker's own
timeout plus RQ's grace. A slow job that keeps reporting progress is never stale.

The decision is pure so both stores apply the same rule.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sourceroot.investigation.models import InvestigationResult, InvestigationStatus
from sourceroot.reason_codes import DEADLINE_EXCEEDED, STALE_WORKER

# Typed failure codes. ``detail["reason_code"]`` links each to the frozen registry.
JOB_TIMEOUT = "JOB_TIMEOUT"
WORKER_LOST = "WORKER_LOST"
JOB_TIMEOUT_MESSAGE = "the investigation exceeded its time limit and was stopped"
WORKER_LOST_MESSAGE = "the worker stopped responding; submit the investigation again"
JOB_TIMEOUT_DETAIL = {"reason_code": DEADLINE_EXCEEDED}
WORKER_LOST_DETAIL = {"reason_code": STALE_WORKER}

# Outcomes of a claim attempt.
CLAIMED = "claimed"      # QUEUED -> RUNNING; the caller now owns the run
HELD = "held"            # RUNNING and still fresh; another worker owns it
STALE = "stale"          # RUNNING and abandoned; the caller must not run it
TERMINAL = "terminal"    # already finished; nothing to run
MISSING = "missing"

_TERMINAL = frozenset({
    InvestigationStatus.COMPLETE,
    InvestigationStatus.PARTIAL,
    InvestigationStatus.FAILED,
})


def age_seconds(result: InvestigationResult, now: datetime) -> float | None:
    stamp = result.updated_at
    if stamp is None:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (now - stamp).total_seconds()


def is_stale(result: InvestigationResult, *, stale_after_seconds: float, now: datetime) -> bool:
    """RUNNING with a known heartbeat older than the threshold. Unknown age is not stale."""
    if result.status is not InvestigationStatus.RUNNING:
        return False
    age = age_seconds(result, now)
    return age is not None and age > stale_after_seconds


def decide_claim(result: InvestigationResult, *, stale_after_seconds: float, now: datetime) -> str:
    if result.status in _TERMINAL:
        return TERMINAL
    if result.status is InvestigationStatus.QUEUED:
        return CLAIMED
    if is_stale(result, stale_after_seconds=stale_after_seconds, now=now):
        return STALE
    return HELD
