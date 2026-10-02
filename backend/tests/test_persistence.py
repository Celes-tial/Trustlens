"""Investigation persistence mapping. No database connection."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from sourceroot.api.store import InMemoryInvestigationStore
from sourceroot.claims import AtomicClaim
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.investigation.models import (
    ClaimInvestigation,
    ClaimRunStatus,
    InputSummary,
    Investigation,
    InvestigationFailure,
    InvestigationResult,
    InvestigationStage,
    InvestigationStatus,
    StageEvent,
)
from sourceroot.persistence.codec import (
    apply_event,
    apply_status,
    dump_result,
    graph_from_snapshot,
    load_result,
    tabular,
)
from sourceroot.pipeline.report import (
    ClaimInterpretation,
    EvidenceSummary,
    ReportEvidenceItem,
    ReportVerdict,
    TrustLensReport,
)
from sourceroot.pipeline.verdict import ClaimVerdict

ART = UUID("00000000-0000-4000-8000-000000000017")
PASSAGE = "Livestock supply chains emit greenhouse gas emissions representing 14.5 percent of all anthropogenic GHG emissions."


def _event(sequence: int, stage: InvestigationStage, claim_id: str | None = None) -> StageEvent:
    return StageEvent(
        stage=stage, claim_id=claim_id, status="completed", code=stage.value,
        message=stage.value.lower(), sequence=sequence,
    )


def _result() -> InvestigationResult:
    artifact = InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text="14.5% of emissions")
    claim = AtomicClaim(
        artifact_id=ART, claim_type="statistical", source_text="14.5% of emissions",
        char_start=0, char_end=18, normalized_text="14.5% of emissions",
    )
    verdict = ClaimVerdict(
        claim_id=str(ART), verdict="SUPPORTED", status="success",
        reason_codes=["INDEPENDENT_SUPPORT_FOUND"],
    )
    report = TrustLensReport(
        report_id=f"report:{ART}",
        claim_id=str(ART),
        processing_status="complete",
        original_claim=claim.source_text,
        normalized_claim=claim.normalized_text,
        claim_type="statistical",
        claim_span=(0, 18),
        interpretation=ClaimInterpretation(figure="14.5%"),
        evidence_summary=EvidenceSummary(support_passages=1),
        evidence_items=[ReportEvidenceItem(
            evidence_id="doi:10.0000/fao|p1",
            source_id="doi:10.0000/fao",
            passage_id="p1",
            exact_text=PASSAGE,
        )],
        verdict=ReportVerdict(label="SUPPORTED", status="success", reason_codes=["INDEPENDENT_SUPPORT_FOUND"]),
    )
    run = ClaimInvestigation(
        claim_run_id="run-1", claim_id=str(ART), claim=claim,
        status=ClaimRunStatus.COMPLETE, verdict=verdict, report=report,
        warnings=["kept"],
    )
    events = [_event(1, InvestigationStage.RECEIVED), _event(2, InvestigationStage.EXTRACTING_CLAIMS)]
    investigation = Investigation(
        investigation_id="inv-1",
        input_artifact=artifact,
        status=InvestigationStatus.COMPLETE,
        current_stage=InvestigationStage.COMPLETE,
        claim_runs=[run],
        progress=list(events),
        warnings=["noted"],
        failures=[InvestigationFailure(
            stage=InvestigationStage.SEARCHING_SOURCES, code="SEARCH_FAILED", message="provider down",
        )],
    )
    return InvestigationResult(
        investigation_id="inv-1",
        status=InvestigationStatus.COMPLETE,
        terminal_code=None,
        input_summary=InputSummary(artifact_id=str(ART), input_type="text", text=artifact.original_text or ""),
        claim_count=1,
        completed_claim_count=1,
        claims=[run],
        reports=[report],
        warnings=["noted"],
        failures=list(investigation.failures),
        stage_events=events,
        investigation=investigation,
    )


def test_snapshot_round_trip_keeps_verdict_evidence_and_event_order():
    original = _result()
    restored = load_result(dump_result(original))
    assert restored.status is InvestigationStatus.COMPLETE
    assert restored.investigation.current_stage is InvestigationStage.COMPLETE
    assert restored.claims[0].claim.source_text == "14.5% of emissions"
    assert restored.claims[0].verdict is not None
    assert restored.claims[0].verdict.verdict == "SUPPORTED"
    assert restored.claims[0].verdict.reason_codes == ["INDEPENDENT_SUPPORT_FOUND"]
    assert restored.reports[0].evidence_items[0].exact_text == PASSAGE
    assert restored.reports[0].evidence_items[0].source_id == "doi:10.0000/fao"
    assert restored.warnings == ["noted"]
    assert restored.failures[0].code == "SEARCH_FAILED"
    assert [event.sequence for event in restored.stage_events] == [1, 2]
    columns = tabular(restored)
    assert columns["status"] == "COMPLETE"
    assert columns["current_stage"] == "COMPLETE"
    assert columns["claims"][0]["reason_codes"] == ["INDEPENDENT_SUPPORT_FOUND"]
    assert columns["reports"][0]["body"]["evidence_items"][0]["exact_text"] == PASSAGE
    assert [event["sequence"] for event in columns["events"]] == [1, 2]


def test_graph_snapshot_keeps_the_canonical_source_id():
    graph = graph_from_snapshot({
        "nodes": [{
            "source_id": "doi:10.0000/fao",
            "canonical_key": "doi:10.0000/fao",
            "url": "https://example.org/fao",
            "title": "FAO livestock report",
            "doi": "10.0000/fao",
            "found_by": ["openalex"],
            "external_ids": ["https://openalex.org/W_FAO"],
            "authors": [],
        }],
        "edges": [],
    })
    assert graph.nodes[0].source_id == "doi:10.0000/fao"
    assert graph.nodes[0].found_by == ["openalex"]


def test_memory_store_appends_events_and_replaces_a_report():
    store = InMemoryInvestigationStore()
    result = _result()
    store.put(result)
    store.append_event("inv-1", _event(3, InvestigationStage.BUILDING_REPORT, "run-1"))
    store.update_status("inv-1", "PARTIAL", "BUILDING_REPORT")
    loaded = store.get("inv-1")
    assert loaded is not None
    assert loaded.status is InvestigationStatus.PARTIAL
    assert loaded.investigation.current_stage is InvestigationStage.BUILDING_REPORT
    assert [event.sequence for event in store.load_events("inv-1")] == [1, 2, 3]
    assert store.load_events("inv-1")[-1].claim_id == "run-1"
    replacement = result.reports[0].model_copy(update={"original_claim": "updated wording"})
    store.save_report("inv-1", replacement)
    assert store.load_reports("inv-1")[0].original_claim == "updated wording"
    again = apply_event(store.get("inv-1"), _event(3, InvestigationStage.BUILDING_REPORT))  # type: ignore[arg-type]
    assert [event.sequence for event in again.stage_events] == [1, 2, 3]


def test_status_update_does_not_drop_the_claim():
    updated = apply_status(_result(), status="FAILED", current_stage="FAILED")
    assert updated.status is InvestigationStatus.FAILED
    assert updated.claims[0].claim.source_text == "14.5% of emissions"
    assert updated.reports[0].evidence_items[0].exact_text == PASSAGE


def test_initial_migration_declares_jsonb_tables():
    text = (Path(__file__).resolve().parents[1] / "migrations" / "versions" / "20261002_0001_initial.py").read_text(encoding="utf-8")
    for name in ("investigations", "claim_investigations", "progress_events", "reports"):
        assert name in text
    assert "JSONB" in text
    assert "CREATE TABLE IF NOT EXISTS" not in text
