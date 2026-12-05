"""Read a stored investigation into plain facts. Everything the assistant says about a report starts here.

The facts are copied from what the pipeline stored: the verdict label and its reason codes, the evidence passages and
their stance, the source trail, the security result, the media authenticity result, the typed limitations. Nothing is
recomputed, re-judged or filled in. A section the investigation does not have (no media, no security result) is
``None``, and every consumer must say "not available" rather than guess.

Free text from outside (a source title, a quoted passage) is cleaned with ``safe_text`` and clipped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sourceroot.chat.models import (
    EvidenceCounts, EvidenceLine, MediaBrief, SecurityBrief, SocialBrief, SourceBrief, TrailLine, VerdictInfo,
)
from sourceroot.investigation.models import InvestigationResult, InvestigationStatus
from sourceroot.persistence.history import make_preview
from sourceroot.pipeline.report import ReportSource, TrustLensReport
from sourceroot.safe_text import safe_text

MAX_EVIDENCE_LINES = 6
MAX_TRAIL_LINES = 8
MAX_CLAIMS = 3
QUOTE_CHARS = 280
TITLE_CHARS = 160
ACTIVE_STATUSES = frozenset({InvestigationStatus.QUEUED, InvestigationStatus.RUNNING})


@dataclass
class ClaimFacts:
    claim: str
    verdict: VerdictInfo | None
    processing_status: str | None
    counts: EvidenceCounts
    evidence: list[EvidenceLine]
    trail: list[TrailLine]
    earliest: SourceBrief | None
    primary_source_status: str | None
    likely_primary_title: str | None
    distortions: list[str]
    limitations: list[str]
    warnings: list[str]
    timeline: list[SourceBrief] = field(default_factory=list)


@dataclass
class InvestigationFacts:
    investigation_id: str
    status: str
    terminal_code: str | None
    failure_codes: list[str]
    title: str
    input_type: str
    created_at: datetime | None
    completed_at: datetime | None
    claims: list[ClaimFacts]
    claim_count: int
    security: Any | None            # SecurityAssessment | None, as stored
    media: Any | None               # MediaAuthenticityResult | None, as stored
    social: Any | None              # SocialSourceSection | None, as stored
    warnings: list[str]
    cache_hit: bool

    @property
    def active(self) -> bool:
        return self.status in {"QUEUED", "RUNNING"}

    @property
    def has_report(self) -> bool:
        return bool(self.claims)


def _clip(text: object, limit: int) -> str:
    clean = safe_text(text, limit=limit + 1)
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "\u2026"


def _http(url: str | None) -> str | None:
    clean = (url or "").strip()
    return clean if clean.lower().startswith(("http://", "https://")) and len(clean) <= 2000 else None


def _day(value: date | datetime | None) -> str | None:
    return value.isoformat()[:10] if value is not None else None


def security_of(result: InvestigationResult) -> Any | None:
    found = result.investigation.security if result.investigation is not None else None
    if found is None:
        found = next((r.security for r in result.reports if r.security is not None), None)
    return found


def media_of(result: InvestigationResult) -> Any | None:
    found = result.investigation.media_authenticity if result.investigation is not None else None
    if found is None:
        found = next((r.media_authenticity for r in result.reports if r.media_authenticity is not None), None)
    return found


def social_of(result: InvestigationResult) -> Any | None:
    found = result.investigation.social_source if result.investigation is not None else None
    if found is None:
        found = next((r.social_source for r in result.reports if r.social_source is not None), None)
    return found


def reports_of(result: InvestigationResult) -> list[TrustLensReport]:
    reports = [run.report for run in result.claims if run.report is not None]
    return reports or list(result.reports)


def title_of(result: InvestigationResult) -> str:
    reports = reports_of(result)
    if result.claims:
        return _clip(result.claims[0].claim.source_text, TITLE_CHARS)
    if reports:
        return _clip(reports[0].original_claim, TITLE_CHARS)
    summary = result.input_summary
    return make_preview(summary.title, summary.filename, summary.source_url, summary.text) or "Untitled investigation"


def _source_lookup(report: TrustLensReport) -> dict[str, ReportSource]:
    return {source.source_id: source for source in report.sources}


def _source_name(source: ReportSource | None) -> str | None:
    if source is None:
        return None
    return _clip(source.title or source.source_name or source.url or "", 120) or None


def _stance_rank(stance: str | None) -> int:
    return {"supports": 0, "contradicts": 0, "contextual": 1, "repeats": 2, "neutral": 3}.get(stance or "", 4)


def claim_facts(report: TrustLensReport) -> ClaimFacts:
    sources = _source_lookup(report)
    verdict = None
    if report.verdict is not None:
        verdict = VerdictInfo(
            label=report.verdict.label, status=report.verdict.status,
            reason_codes=list(report.verdict.reason_codes),
        )
    summary = report.evidence_summary
    items = sorted(report.evidence_items, key=lambda item: (not item.decisive, _stance_rank(item.stance)))
    evidence = []
    for item in items[:MAX_EVIDENCE_LINES]:
        source = sources.get(item.source_id)
        quote = item.evidence_quote or item.exact_text
        evidence.append(EvidenceLine(
            source_title=_source_name(source), source_url=_http(source.url if source else None),
            stance=item.stance, quote=_clip(quote, QUOTE_CHARS) if quote else None,
            source_role=item.source_role, independence=item.independence_status, decisive=item.decisive,
        ))
    trail = [
        TrailLine(
            from_source=_source_name(sources.get(step.from_source_id)) or step.from_source_id[:40],
            relation=step.relation, to_source=_source_name(sources.get(step.to_source_id)) or step.to_source_id[:40],
            basis=_clip(step.basis, 160),
        )
        for step in report.source_trail[:MAX_TRAIL_LINES]
    ]
    earliest = None
    if report.earliest_recovered_source is not None:
        found = report.earliest_recovered_source
        earliest = SourceBrief(
            title=_clip(found.title or sources.get(found.source_id, ReportSource(source_id="")).title or "", 120) or None,
            published_date=_day(found.published_date) or (str(found.publication_year) if found.publication_year else None),
            status=report.primary_source_status,
        )
    timeline = [
        SourceBrief(
            title=_clip(entry.title or "", 120) or None,
            published_date=_day(entry.published_date) or (str(entry.publication_year) if entry.publication_year else None),
            status=entry.stance,
        )
        for entry in report.timeline[:8]
    ]
    return ClaimFacts(
        claim=_clip(report.original_claim, 300),
        verdict=verdict,
        processing_status=report.processing_status,
        counts=EvidenceCounts(
            sources_examined=summary.sources_examined, sources_with_evidence=summary.sources_with_evidence,
            support_passages=summary.support_passages, contradict_passages=summary.contradict_passages,
            independent_support_origins=summary.independent_support_origins,
            independent_contradiction_origins=summary.independent_contradiction_origins,
        ),
        evidence=evidence,
        trail=trail,
        earliest=earliest,
        primary_source_status=report.primary_source_status,
        likely_primary_title=_source_name(sources.get(report.likely_primary_source.source_id))
        if report.likely_primary_source is not None else None,
        distortions=[_clip(point.explanation, 200) for point in report.distortion_points[:4]],
        limitations=list(report.limitations),
        warnings=[_clip(item, 120) for item in report.warnings[:6]],
        timeline=timeline,
    )


def investigation_facts(result: InvestigationResult) -> InvestigationFacts:
    reports = reports_of(result)
    failure_codes: list[str] = []
    for failure in [*result.failures, *(f for run in result.claims for f in run.failures)]:
        if failure.code not in failure_codes:
            failure_codes.append(failure.code)
    return InvestigationFacts(
        investigation_id=result.investigation_id,
        status=result.status.value,
        terminal_code=result.terminal_code,
        failure_codes=failure_codes,
        title=title_of(result),
        input_type=result.input_summary.input_type,
        created_at=result.created_at,
        completed_at=result.completed_at,
        claims=[claim_facts(report) for report in reports[:MAX_CLAIMS]],
        claim_count=max(result.claim_count, len(reports)),
        security=security_of(result),
        media=media_of(result),
        social=social_of(result),
        warnings=[_clip(item, 120) for item in result.warnings[:6]],
        cache_hit=result.cache_hit,
    )


def security_brief(security: Any | None) -> SecurityBrief | None:
    if security is None:
        return None
    return SecurityBrief(
        status=str(getattr(security.status, "value", security.status)),
        risk_level=str(getattr(security.risk_level, "value", security.risk_level)),
        headline=_clip(security.headline or "", 160), blocked=bool(security.blocked),
    )


def media_brief(media: Any | None) -> MediaBrief | None:
    if media is None:
        return None
    return MediaBrief(status=media.status, assessment=media.assessment, media_kind=media.media_kind)


def social_brief(social: Any | None) -> SocialBrief | None:
    if social is None:
        return None
    return SocialBrief(
        platform=social.platform, author_handle=social.author_handle, status=social.status,
        wording_status=social.wording_status, recovery_confidence=social.recovery_confidence,
    )
