"""Serialize an investigation for JSONB and restore the domain object.

The provenance graph is not a Pydantic model. Its snapshot is stored as the
graph's own ``to_dict`` and rebuilt on load. Source ids stay the canonical keys.
"""

from __future__ import annotations

from typing import Any

from sourceroot.contracts import Document, RetrievalCandidate
from sourceroot.investigation.models import InvestigationResult, StageEvent
from sourceroot.pipeline.provenance import ProvenanceGraph
from sourceroot.pipeline.report import TrustLensReport

_PROVIDERS = frozenset({"openalex", "semantic_scholar", "web_search", "link_follow", "crossref"})


_FINISHED = frozenset({"COMPLETE", "PARTIAL", "FAILED"})


def dump_result(result: InvestigationResult) -> dict[str, Any]:
    body = result.model_dump(mode="json")
    if body.get("status") in _FINISHED:
        # The uploaded file's bytes are only needed while the job runs (a retry re-reads them). Once it has
        # finished they would sit in the database, and be rewritten on every save, for nothing.
        # shortcut: documents keep theirs, because InputArtifact refuses a DOCUMENT with no payload or blob_path; move them to the blob store to drop these too.
        artifact = (body.get("investigation") or {}).get("input_artifact")
        if isinstance(artifact, dict) and artifact.get("input_type") != "document":
            artifact["payload"] = None
    return body


def load_result(payload: dict[str, Any], *, graphs: bool = True) -> InvestigationResult:
    """Rebuild the saved result. ``graphs=False`` skips the provenance graphs (about nine tenths of the time) and leaves
    them None: only for read-only views. Never save a result loaded that way."""
    data = _detach_graphs(payload, graphs)
    result = InvestigationResult.model_validate(data["body"])
    for index, graph in data["claims"].items():
        result.claims[index].provenance_graph = graph
    for index, graph in data["runs"].items():
        result.investigation.claim_runs[index].provenance_graph = graph
    return result


def tabular(result: InvestigationResult) -> dict[str, Any]:
    """Columns and child rows copied from the domain object. Nested detail stays JSON."""
    investigation = result.investigation
    return {
        "investigation_id": result.investigation_id,
        "status": result.status.value,
        "current_stage": investigation.current_stage.value,
        "terminal_code": result.terminal_code,
        "input_type": result.input_summary.input_type,
        "warnings": list(result.warnings),
        "failures": [item.model_dump(mode="json") for item in result.failures],
        "claims": [
            {
                "claim_run_id": run.claim_run_id,
                "claim_id": run.claim_id,
                "status": run.status.value,
                "source_text": run.claim.source_text,
                "verdict_label": run.verdict.verdict if run.verdict is not None else None,
                "reason_codes": list(run.verdict.reason_codes) if run.verdict is not None else [],
                "warnings": list(run.warnings),
                "failures": [item.model_dump(mode="json") for item in run.failures],
            }
            for run in result.claims
        ],
        "events": [
            {
                "sequence": event.sequence,
                "claim_id": event.claim_id,
                "stage": event.stage.value,
                "status": event.status,
                "code": event.code,
                "message": event.message,
                "metadata": dict(event.metadata),
            }
            for event in sorted(result.stage_events, key=lambda item: item.sequence)
        ],
        "reports": [
            {
                "position": position,
                "report_id": report.report_id,
                "claim_id": report.claim_id,
                "body": report.model_dump(mode="json"),
            }
            for position, report in enumerate(result.reports)
        ],
    }


def apply_event(result: InvestigationResult, event: StageEvent) -> InvestigationResult:
    """Return a copy with this real stage event appended and current_stage updated."""
    updated = load_result(dump_result(result))
    if any(item.sequence == event.sequence for item in updated.stage_events):
        return updated
    updated.stage_events.append(event)
    updated.stage_events.sort(key=lambda item: item.sequence)
    updated.investigation.progress = list(updated.stage_events)
    updated.investigation.current_stage = event.stage
    return updated


def apply_status(result: InvestigationResult, *, status: str, current_stage: str | None = None) -> InvestigationResult:
    from sourceroot.investigation.models import InvestigationStage, InvestigationStatus

    updated = load_result(dump_result(result))
    updated.status = InvestigationStatus(status)
    updated.investigation.status = updated.status
    if current_stage is not None:
        updated.investigation.current_stage = InvestigationStage(current_stage)
    return updated


def mark_failed(
    result: InvestigationResult,
    *,
    code: str,
    message: str,
    detail: dict[str, Any] | None = None,
) -> InvestigationResult:
    """Return a FAILED copy carrying one typed failure and one terminal event.

    ``message`` must already be safe to show. Both stores and the worker use
    this so a failed investigation always looks the same.
    """
    from sourceroot.investigation.models import InvestigationFailure, InvestigationStage, InvestigationStatus

    failed = apply_status(
        result, status=InvestigationStatus.FAILED.value, current_stage=InvestigationStage.FAILED.value,
    )
    failed.terminal_code = code
    failed.investigation.terminal_code = code
    failure = InvestigationFailure(
        stage=InvestigationStage.FAILED, code=code, message=message, detail=dict(detail or {}),
    )
    failed.failures.append(failure)
    failed.investigation.failures.append(failure)
    sequence = max((event.sequence for event in failed.stage_events), default=0) + 1
    return apply_event(failed, StageEvent(
        stage=InvestigationStage.FAILED,
        status="failed",
        code=code,
        message=message,
        sequence=sequence,
    ))


def apply_report(result: InvestigationResult, report: TrustLensReport) -> InvestigationResult:
    updated = load_result(dump_result(result))
    kept = [item for item in updated.reports if item.report_id != report.report_id]
    kept.append(report)
    updated.reports = kept
    return updated


def _detach_graphs(payload: dict[str, Any], graphs: bool = True) -> dict[str, Any]:
    import copy

    body = copy.deepcopy(payload)
    claims: dict[int, ProvenanceGraph] = {}
    runs: dict[int, ProvenanceGraph] = {}
    for index, claim in enumerate(body.get("claims") or []):
        graph = _take_graph(claim, graphs)
        if graph is not None:
            claims[index] = graph
    investigation = body.get("investigation") or {}
    for index, claim in enumerate(investigation.get("claim_runs") or []):
        graph = _take_graph(claim, graphs)
        if graph is not None:
            runs[index] = graph
    return {"body": body, "claims": claims, "runs": runs}


def _take_graph(claim: dict[str, Any], build: bool = True) -> ProvenanceGraph | None:
    raw = claim.get("provenance_graph")
    if not isinstance(raw, dict):
        return None
    claim["provenance_graph"] = None
    return graph_from_snapshot(raw) if build else None


def graph_from_snapshot(snapshot: dict[str, Any]) -> ProvenanceGraph:
    """Rebuild a graph from ``ProvenanceGraph.to_dict``. Identity is the canonical key."""
    graph = ProvenanceGraph()
    for node in snapshot.get("nodes") or []:
        provider = next((item for item in node.get("found_by") or [] if item in _PROVIDERS), "web_search")
        graph.add_node(RetrievalCandidate(
            document=Document(
                canonical_key=node["canonical_key"],
                url=node.get("url") or "https://example.invalid/source",
                doi=node.get("doi"),
                title=node.get("title"),
            ),
            provider=provider,  # type: ignore[arg-type]
            rank_in_provider=0,
            external_id=(node.get("external_ids") or [None])[0],
            authors=list(node.get("authors") or []),
            publication_year=node.get("publication_year"),
            source_name=node.get("source_name"),
            found_by=list(node.get("found_by") or []),
        ))
    for edge in snapshot.get("edges") or []:
        observations = edge.get("observations") or [{}]
        first = observations[0]
        graph.add_edge(
            edge["from_id"],
            edge["to_id"],
            edge["relation"],
            basis=edge.get("basis") or "observed",
            discovery_method=first.get("discovery_method") or "persisted",
            discovered_by=list(first.get("discovered_by") or []),
            supporting_url=first.get("supporting_url"),
            supporting_text=first.get("supporting_text"),
            original_relation=first.get("original_relation"),
        )
    return graph
