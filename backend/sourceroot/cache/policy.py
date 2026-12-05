"""Which stored investigations may be reused. A hit is not new evidence."""

from __future__ import annotations

from datetime import datetime, timezone

from sourceroot.authenticity.errors import is_transient
from sourceroot.investigation.models import InvestigationResult, InvestigationStatus
from sourceroot.security.models import SecurityStatus
from sourceroot.social.models import PARTIALLY_RECOVERED

_REUSABLE = frozenset({InvestigationStatus.COMPLETE, InvestigationStatus.PARTIAL})


def capability_degraded(result: InvestigationResult) -> bool:
    """True if a runtime capability (OCR, transcription, ffmpeg, the LLM) was missing.

    Such a PARTIAL says something about this machine at that moment, not about the
    input. Serving it for days after the capability appears would be wrong, so it is
    never reused. Other PARTIALs (a source that would not load, say) still are.
    """
    failures = list(result.failures)
    for run in result.claims:
        failures.extend(run.failures)
    if any(failure.detail.get("capability") for failure in failures):
        return True
    # Media authenticity that could not be checked (quota, rate limit, timeout, outage, missing key) says
    # something about this deployment at that moment, not about the media: serving it for days would hide a
    # check that may succeed on the next run. (An unsupported file is permanent and is reused.)
    authenticity = getattr(result.investigation, "media_authenticity", None)
    if authenticity is not None and is_transient(authenticity.status, authenticity.reason):
        return True
    # A shared post whose text was only partly or loosely reconstructed (indexed copies, a paraphrase, low
    # confidence) says something about what the search engines held at that moment. A retry may do better.
    social = getattr(result.investigation, "social_source", None)
    if social is not None and social.status == PARTIALLY_RECOVERED:
        return True
    # A security analysis that could not run, or an evidence search that failed, is the same kind of gap: it says
    # something about this deployment at that moment, and the next run may do better.
    security = getattr(result.investigation, "security", None)
    if security is not None:
        if security.status == SecurityStatus.UNAVAILABLE or security.evidence_search.status == "failed":
            return True
    return False


# A shared post can be edited or deleted, so a stored result for one is reused for hours, not days.
SOCIAL_RESULT_TTL_S = 21_600
# Scam campaigns and what authorities say about them move faster than a week: a stored result that carries a security
# finding (a warning, or authoritative evidence) is reused for hours, so a stale reputation does not live forever.
SECURITY_RESULT_TTL_S = 21_600


def reusable_result(
    result: InvestigationResult,
    *,
    fingerprint: str,
    pipeline_version: str,
    ttl_seconds: int,
    now: datetime,
) -> bool:
    """A completed or partial investigation with a report, inside the TTL.

    Not reusable when it was produced with a runtime capability missing.
    """
    if result.fingerprint != fingerprint or result.pipeline_version != pipeline_version:
        return False
    if result.status not in _REUSABLE or not result.reports:
        return False
    if capability_degraded(result):
        return False
    if result.completed_at is None:
        return False
    completed = result.completed_at
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=timezone.utc)
    age = (now - completed).total_seconds()
    if getattr(result.investigation, "social_source", None) is not None:
        ttl_seconds = min(ttl_seconds, SOCIAL_RESULT_TTL_S)
    security = getattr(result.investigation, "security", None)
    if security is not None and (security.evidence or security.status in (SecurityStatus.REVIEW_RECOMMENDED, SecurityStatus.LIKELY_SCAM)):
        ttl_seconds = min(ttl_seconds, SECURITY_RESULT_TTL_S)
    return 0 <= age <= ttl_seconds
