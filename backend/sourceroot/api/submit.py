"""Build the queued investigation record. This does not run the pipeline."""

from __future__ import annotations

from sourceroot.inputs.models import InputArtifact
from sourceroot.investigation.models import (
    InputSummary,
    Investigation,
    InvestigationResult,
    InvestigationStage,
    InvestigationStatus,
    StageEvent,
)


def queue_submission(artifact: InputArtifact, investigation_id: str) -> InvestigationResult:
    received = StageEvent(
        stage=InvestigationStage.RECEIVED,
        status="completed",
        code="RECEIVED",
        message="submission accepted",
        sequence=1,
    )
    investigation = Investigation(
        investigation_id=investigation_id,
        input_artifact=artifact,
        status=InvestigationStatus.QUEUED,
        current_stage=InvestigationStage.RECEIVED,
        progress=[received],
    )
    return InvestigationResult(
        investigation_id=investigation_id,
        status=InvestigationStatus.QUEUED,
        input_summary=InputSummary(
            artifact_id=str(artifact.artifact_id),
            input_type=artifact.input_type.value,
            text=artifact.original_text or "",
            filename=artifact.filename,
            source_url=artifact.source_url,
        ),
        stage_events=[received],
        investigation=investigation,
    )
