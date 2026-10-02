"""HTTP shapes for an investigation. These are not a second verdict model."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from sourceroot.investigation.models import InvestigationFailure, InvestigationResult, StageEvent


class TextSubmission(BaseModel):
    """JSON body for text and URL. Binary types are multipart, not this model."""

    input_type: Literal["text", "url"]
    text: str | None = None
    source_url: str | None = None
    force_refresh: bool = False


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


class ReportList(BaseModel):
    """Several claim reports. There is no combined truth verdict."""

    reports: list[dict[str, Any]]


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: Literal["trustlens"] = "trustlens"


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
            warnings=list(run.warnings),
            failures=list(run.failures),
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
        progress=list(result.stage_events),
        warnings=list(result.warnings),
        failures=list(result.failures),
    )
