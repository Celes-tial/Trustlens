"""In-memory TrustLens investigation state.

This is not the frozen ``contracts.Investigation`` job record. That model is one
statistical claim plus a queue lease. These models track one submitted artifact
through the existing pipeline and keep every stage output.

Nothing here opens a database, a queue, or a socket.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from sourceroot.authenticity.models import MediaAuthenticityResult
from sourceroot.security.models import SecurityAssessment
from sourceroot.social.models import SocialSourceSection
from sourceroot.claims import AtomicClaim
from sourceroot.inputs.models import ExtractedContent, InputArtifact
from sourceroot.pipeline.provenance import ProvenanceGraph
from sourceroot.pipeline.claim_context import ClaimSearchContext
from sourceroot.pipeline.claim_select import ClaimSelectionTrace
from sourceroot.pipeline.compare import ClaimEvidenceComparison
from sourceroot.pipeline.federated import FederatedSearchResult
from sourceroot.pipeline.intelligence import SourceIntelligenceSummary
from sourceroot.pipeline.report import TrustLensReport
from sourceroot.pipeline.stance import StanceAnalysisResult
from sourceroot.pipeline.verdict import ClaimVerdict


class InvestigationStage(str, Enum):
    """Real stage names. Fetch, parse, and localization run inside comparison."""

    RECEIVED = "RECEIVED"
    UNDERSTANDING_CONTENT = "UNDERSTANDING_CONTENT"
    EXTRACTING_CLAIMS = "EXTRACTING_CLAIMS"
    SEARCHING_SOURCES = "SEARCHING_SOURCES"
    TRACING_SOURCES = "TRACING_SOURCES"
    RETRIEVING_DOCUMENTS = "RETRIEVING_DOCUMENTS"
    READING_DOCUMENTS = "READING_DOCUMENTS"
    LOCATING_EVIDENCE = "LOCATING_EVIDENCE"
    COMPARING_EVIDENCE = "COMPARING_EVIDENCE"
    ANALYZING_STANCE = "ANALYZING_STANCE"
    ANALYZING_SOURCES = "ANALYZING_SOURCES"
    APPLYING_VERDICT = "APPLYING_VERDICT"
    BUILDING_REPORT = "BUILDING_REPORT"
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


class InvestigationStatus(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


class ClaimRunStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


EventStatus = Literal["completed", "failed", "skipped"]

# Stages the runner can actually enter. Document retrieval, reading, and
# localization are inside ``compare_claim`` and are not separate calls.
_GLOBAL: tuple[InvestigationStage, ...] = (
    InvestigationStage.RECEIVED,
    InvestigationStage.UNDERSTANDING_CONTENT,
    InvestigationStage.EXTRACTING_CLAIMS,
)
_CLAIM: tuple[InvestigationStage, ...] = (
    InvestigationStage.SEARCHING_SOURCES,
    InvestigationStage.TRACING_SOURCES,
    InvestigationStage.RETRIEVING_DOCUMENTS,
    InvestigationStage.READING_DOCUMENTS,
    InvestigationStage.LOCATING_EVIDENCE,
    InvestigationStage.COMPARING_EVIDENCE,
    InvestigationStage.ANALYZING_STANCE,
    InvestigationStage.ANALYZING_SOURCES,
    InvestigationStage.APPLYING_VERDICT,
    InvestigationStage.BUILDING_REPORT,
)
_TERMINAL = frozenset({
    InvestigationStage.COMPLETE,
    InvestigationStage.PARTIAL,
    InvestigationStage.FAILED,
})


class StageEvent(BaseModel):
    """One finished stage. Sequence follows real work, not a timer."""

    stage: InvestigationStage
    claim_id: str | None = None
    status: EventStatus
    code: str
    message: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    sequence: int


class InvestigationFailure(BaseModel):
    """A typed stage failure. ``code`` is stable; ``message`` is short."""

    stage: InvestigationStage
    claim_id: str | None = None
    code: str
    message: str
    detail: dict[str, Any] = Field(default_factory=dict)


class ClaimInvestigation(BaseModel):
    """One atomic claim. A failure here does not drop the other claims."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    claim_run_id: str
    claim_id: str
    claim: AtomicClaim
    # Internal: what the claim's source neighbourhood added to the SEARCH queries. The claim above
    # is never changed by it; comparison, stance, verdict and report read `claim`.
    search_context: ClaimSearchContext | None = None
    search_result: FederatedSearchResult | None = None
    provenance_graph: ProvenanceGraph | None = None
    comparison: ClaimEvidenceComparison | None = None
    stance: StanceAnalysisResult | None = None
    source_intelligence: SourceIntelligenceSummary | None = None
    verdict: ClaimVerdict | None = None
    report: TrustLensReport | None = None
    status: ClaimRunStatus = ClaimRunStatus.PENDING
    warnings: list[str] = Field(default_factory=list)
    failures: list[InvestigationFailure] = Field(default_factory=list)

    @field_serializer("provenance_graph")
    def _serialize_graph(self, graph: ProvenanceGraph | None) -> dict | None:
        if graph is None:
            return None
        return graph.to_dict()


class InputSummary(BaseModel):
    artifact_id: str
    input_type: str
    title: str | None = None
    filename: str | None = None
    source_url: str | None = None
    text: str = ""
    warnings: list[str] = Field(default_factory=list)


class Investigation(BaseModel):
    """One submission, in memory, with every stage output still attached."""

    investigation_id: str
    input_artifact: InputArtifact
    extracted_content: ExtractedContent | None = None
    claims: list[AtomicClaim] = Field(default_factory=list)
    # Internal trace of question-guided claim selection. None when no question was asked.
    # Persisted with the snapshot; not part of the HTTP view.
    claim_selection: ClaimSelectionTrace | None = None
    # Media authenticity of the submitted image/video/voice. Internal here (it reaches clients only through
    # ``TrustLensReport.media_authenticity``). None when the feature is off or the input is not media.
    media_authenticity: MediaAuthenticityResult | None = None
    # How a shared social post was obtained (sourceroot/social). Set for a recognised social post URL, including
    # one whose text could not be recovered (so a failed run still says why). Separate from every claim, evidence
    # and verdict; its recovery sources are not evidence. Reaches clients as ``InvestigationView.social_source``
    # and ``TrustLensReport.social_source``.
    social_source: SocialSourceSection | None = None
    # SECURITY: is it dangerous to interact with this content (links, QR codes, payment or credential requests,
    # files)? Its own result, separate from every claim, verdict, media check and social recovery; none of them
    # feeds it and it feeds none of them. Also set on a run that was BLOCKED by the security policy, so the failure
    # says why. Reaches clients as ``InvestigationView.security`` and ``TrustLensReport.security``.
    security: SecurityAssessment | None = None
    claim_runs: list[ClaimInvestigation] = Field(default_factory=list)
    status: InvestigationStatus = InvestigationStatus.RUNNING
    current_stage: InvestigationStage = InvestigationStage.RECEIVED
    progress: list[StageEvent] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    failures: list[InvestigationFailure] = Field(default_factory=list)
    created_at: datetime | None = None
    completed_at: datetime | None = None
    terminal_code: str | None = None


class InvestigationResult(BaseModel):
    """The finished investigation. Not an HTTP response."""

    investigation_id: str
    status: InvestigationStatus
    terminal_code: str | None = None
    input_summary: InputSummary
    claim_count: int = 0
    completed_claim_count: int = 0
    failed_claim_count: int = 0
    partial_claim_count: int = 0
    claims: list[ClaimInvestigation] = Field(default_factory=list)
    reports: list[TrustLensReport] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    failures: list[InvestigationFailure] = Field(default_factory=list)
    stage_events: list[StageEvent] = Field(default_factory=list)
    investigation: Investigation
    created_at: datetime | None = None
    completed_at: datetime | None = None
    fingerprint: str | None = None
    pipeline_version: str | None = None
    idempotency_key: str | None = None
    cache_hit: bool = False
    # Heartbeat. Stamped by the store on every write; None only for rows that
    # predate it. Stale-job recovery reads this, nothing else does.
    updated_at: datetime | None = None


def claim_run_id(investigation_id: str, index: int, claim: AtomicClaim) -> str:
    """Stable id. ``AtomicClaim.artifact_id`` is the input id and is shared."""
    return f"{investigation_id}:{index}:{claim.char_start}:{claim.char_end}"


def validate_transitions(events: list[StageEvent]) -> None:
    """Reject a trace that skips the prefix or moves backwards.

    A claim may jump forward when an earlier stage makes the rest unnecessary.
    A later claim starts again at search. Terminal states are only the last event.
    """
    if not events:
        raise ValueError("investigation recorded no stages")
    if events[0].stage is not InvestigationStage.RECEIVED:
        raise ValueError("investigation did not start at RECEIVED")
    if events[-1].stage not in _TERMINAL:
        raise ValueError("investigation did not reach a terminal stage")
    if any(event.stage in _TERMINAL for event in events[:-1]):
        raise ValueError("a terminal stage was recorded before the investigation finished")

    global_at = -1
    extracted = False
    claim_at: dict[str, int] = {}
    for event in events:
        stage = event.stage
        if stage in _GLOBAL:
            if event.claim_id is not None:
                raise ValueError(f"{stage.value} is not claim-specific")
            position = _GLOBAL.index(stage)
            if position < global_at:
                raise ValueError(f"{stage.value} goes backwards")
            global_at = position
            if stage is InvestigationStage.EXTRACTING_CLAIMS and event.status == "completed":
                extracted = True
            continue
        if stage in _CLAIM:
            if not extracted:
                raise ValueError(f"{stage.value} ran before claims were extracted")
            if not event.claim_id:
                raise ValueError(f"{stage.value} is missing claim_id")
            position = _CLAIM.index(stage)
            previous = claim_at.get(event.claim_id, -1)
            if position < previous:
                raise ValueError(f"{stage.value} goes backwards for {event.claim_id}")
            claim_at[event.claim_id] = position
            continue
        if stage in _TERMINAL:
            if event.claim_id is not None:
                raise ValueError("the terminal stage is investigation-wide")
            continue
        raise ValueError(f"unknown stage {stage}")
