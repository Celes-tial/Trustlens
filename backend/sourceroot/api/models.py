"""HTTP shapes for an investigation. These are not a second verdict model."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from sourceroot.investigation.models import InvestigationFailure, InvestigationResult, StageEvent
from sourceroot.pipeline.report import TrustLensReport
from sourceroot.safe_text import safe_json, safe_text
from sourceroot.security.models import SecurityAssessment
from sourceroot.social.models import SocialSourceSection


QUESTION_MAX_CHARS = 1000


class TextSubmission(BaseModel):
    """JSON body for text and URL. Binary types are multipart, not this model."""

    input_type: Literal["text", "url"]
    text: str | None = None
    source_url: str | None = None
    force_refresh: bool = False
    question: str | None = Field(
        default=None,
        description="Optional. What you want checked about this input. When set, only the claims "
                    "that answer it (at most a few) are investigated.",
    )


class ClaimState(BaseModel):
    claim_run_id: str
    claim_id: str
    status: str
    source_text: str
    normalized_text: str
    claim_type: str
    verdict: str | None = None
    reason_codes: list[str] = Field(default_factory=list)
    report_available: bool = False
    warnings: list[str] = Field(default_factory=list)
    failures: list[InvestigationFailure] = Field(default_factory=list)


class InvestigationView(BaseModel):
    id: str
    investigation_id: str
    status: str
    current_stage: str
    terminal_code: str | None = None
    input_type: str
    claim_count: int
    completed_claim_count: int
    failed_claim_count: int
    partial_claim_count: int
    report_available: bool
    cache_hit: bool = False
    submitted_text: str = ""
    claims: list[ClaimState] = Field(default_factory=list)
    progress: list[StageEvent] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    failures: list[InvestigationFailure] = Field(default_factory=list)
    # For a shared social post URL: how its text was obtained. Present even when the run failed because the post
    # could not be recovered. null for any other input.
    social_source: SocialSourceSection | None = None
    # Is it dangerous to interact with this content (links, QR codes, payment or credential requests, files)?
    # Separate from every verdict. Present on a run blocked by the security policy too (terminal_code
    # SECURITY_BLOCKED). null when the security analysis is off.
    security: SecurityAssessment | None = None


class HistoryItem(BaseModel):
    """One of the caller's own investigations, summarised. Open it with ``GET /api/investigations/{id}``."""

    id: str
    status: str
    input_type: str
    terminal_code: str | None = None
    preview: str
    claim_count: int
    report_available: bool
    created_at: datetime
    completed_at: datetime | None = None


class HistoryPage(BaseModel):
    """Newest first. ``next_cursor`` is null on the last page; pass it back as ``?before=``."""

    items: list[HistoryItem]
    next_cursor: str | None = None


class ReportList(BaseModel):
    """Several claim reports. There is no combined truth verdict."""

    reports: list[TrustLensReport]


class ErrorBody(BaseModel):
    """Every non-2xx response from this API has exactly this body."""

    detail: str


class DeleteSummary(BaseModel):
    """What ``DELETE /api/investigations`` removed."""

    deleted: int
    still_running: int


class ReadyResponse(BaseModel):
    """200 has ``status`` and ``checks``; 503 has ``status`` and the failing dependency."""

    status: Literal["ok", "unavailable"]
    checks: dict[str, str] | None = None
    store: str | None = None
    redis: str | None = None


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: Literal["trustlens"] = "trustlens"


def _safe_failure(failure: InvestigationFailure) -> InvestigationFailure:
    """Typed code and stage stay; the free text is cleaned of paths, addresses and secrets."""
    return failure.model_copy(update={
        "message": safe_text(failure.message),
        "detail": safe_json(failure.detail),
    })


def _safe_event(event: StageEvent) -> StageEvent:
    return event.model_copy(update={
        "message": safe_text(event.message),
        "metadata": safe_json(event.metadata),
    })


def investigation_view(result: InvestigationResult) -> InvestigationView:
    claims: list[ClaimState] = []
    for run in result.claims:
        verdict = run.verdict
        claims.append(ClaimState(
            claim_run_id=run.claim_run_id,
            claim_id=run.claim_id,
            status=run.status.value,
            source_text=run.claim.source_text,
            normalized_text=run.claim.normalized_text,
            claim_type=run.claim.claim_type,
            verdict=verdict.verdict if verdict is not None else None,
            reason_codes=list(verdict.reason_codes) if verdict is not None else [],
            report_available=run.report is not None,
            warnings=[safe_text(item) for item in run.warnings],
            failures=[_safe_failure(item) for item in run.failures],
        ))
    return InvestigationView(
        id=result.investigation_id,
        investigation_id=result.investigation_id,
        status=result.status.value,
        current_stage=result.investigation.current_stage.value,
        terminal_code=result.terminal_code,
        input_type=result.input_summary.input_type,
        claim_count=result.claim_count,
        completed_claim_count=result.completed_claim_count,
        failed_claim_count=result.failed_claim_count,
        partial_claim_count=result.partial_claim_count,
        report_available=any(run.report is not None for run in result.claims) or bool(result.reports),
        cache_hit=result.cache_hit,
        submitted_text=result.input_summary.text or result.input_summary.source_url or "",
        claims=claims,
        progress=[_safe_event(item) for item in result.stage_events],
        warnings=[safe_text(item) for item in result.warnings],
        failures=[_safe_failure(item) for item in result.failures],
        social_source=result.investigation.social_source if result.investigation is not None else None,
        security=result.investigation.security if result.investigation is not None else None,
    )
