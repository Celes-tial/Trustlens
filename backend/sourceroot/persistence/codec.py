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


def dump_result(result: InvestigationResult) -> dict[str, Any]:
    return result.model_dump(mode="json")


def load_result(payload: dict[str, Any]) -> InvestigationResult:
    data = _detach_graphs(payload)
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


def apply_report(result: InvestigationResult, report: TrustLensReport) -> InvestigationResult:
    updated = load_result(dump_result(result))
    kept = [item for item in updated.reports if item.report_id != report.report_id]
    kept.append(report)
    updated.reports = kept
    return updated


def _detach_graphs(payload: dict[str, Any]) -> dict[str, Any]:
    import copy

    body = copy.deepcopy(payload)
    claims: dict[int, ProvenanceGraph] = {}
    runs: dict[int, ProvenanceGraph] = {}
    for index, claim in enumerate(body.get("claims") or []):
        graph = _take_graph(claim)
        if graph is not None:
            claims[index] = graph
    investigation = body.get("investigation") or {}
    for index, claim in enumerate(investigation.get("claim_runs") or []):
        graph = _take_graph(claim)
        if graph is not None:
            runs[index] = graph
    return {"body": body, "claims": claims, "runs": runs}


def _take_graph(claim: dict[str, Any]) -> ProvenanceGraph | None:
    raw = claim.get("provenance_graph")
    if not isinstance(raw, dict):
        return None
    claim["provenance_graph"] = None
    return graph_from_snapshot(raw)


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
