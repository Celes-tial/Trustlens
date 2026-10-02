"""Run one TrustLens investigation by calling the stages that already exist.

The runner does not search, fetch, classify, or decide a verdict itself.
Those functions stay in the pipeline. This module only orders them, keeps
their outputs, and isolates one claim's failure from the next claim.

Document acquisition, parsing, and evidence localization happen inside
``compare_claim``. They are not separate runner stages, because this module
cannot observe them as separate calls.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from sourceroot.claims import AtomicClaim, extract_atomic_claims
from sourceroot.inputs.adapters import extract_input
from sourceroot.inputs.models import ExtractedContent, InputArtifact, InputProcessingError, InputType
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
    claim_run_id,
    validate_transitions,
)
from sourceroot.pipeline.compare import compare_claim
from sourceroot.pipeline.federated import federated_search
from sourceroot.pipeline.intelligence import analyze_source_independence
from sourceroot.pipeline.provenance import provenance_graph
from sourceroot.pipeline.report import build_report
from sourceroot.pipeline.stance import classify_evidence
from sourceroot.pipeline.verdict import decide_verdict

_EXTRACTION_FAILURE = (
    "Claim segmentation is not configured",
    "claim segmentation failed:",
)


class InvestigationRunner:
    """Synchronous coordinator. Callers inject every client; none is constructed here."""

    def __init__(
        self,
        *,
        segmenter: Any = None,
        router: Any = None,
        fetcher: Any = None,
        stance_client: Any = None,
        reference_provider: Any = None,
        link_discoverer: Any = None,
        isolate: bool | None = None,
        clock: Callable[[], datetime] | None = None,
        input_fetcher: Any = None,
        settings: Any = None,
        ocr: Any = None,
        qr: Any = None,
        media: Any = None,
        transcription: Any = None,
        max_sources: int = 3,
    ) -> None:
        self.segmenter = segmenter
        self.router = router
        self.fetcher = fetcher
        self.stance_client = stance_client
        self.reference_provider = reference_provider
        self.link_discoverer = link_discoverer
        self.isolate = isolate
        self.clock = clock
        self.input_fetcher = input_fetcher
        self.settings = settings
        self.ocr = ocr
        self.qr = qr
        self.media = media
        self.transcription = transcription
        self.max_sources = max_sources
        self._on_progress = None

    def run(
        self,
        artifact: InputArtifact,
        *,
        investigation_id: str | None = None,
        on_progress: Callable[[StageEvent], None] | None = None,
    ) -> InvestigationResult:
        """Run the existing pipeline. ``on_progress`` receives each real StageEvent as it is recorded."""
        self._on_progress = on_progress
        try:
            return self._investigate(artifact, investigation_id=investigation_id)
        finally:
            self._on_progress = None

    def _investigate(
        self,
        artifact: InputArtifact,
        *,
        investigation_id: str | None = None,
    ) -> InvestigationResult:
        started = self.clock() if self.clock is not None else None
        investigation = Investigation(
            investigation_id=investigation_id or f"investigation:{artifact.artifact_id}",
            input_artifact=artifact,
            created_at=started,
            current_stage=InvestigationStage.RECEIVED,
        )
        self._emit(
            investigation,
            InvestigationStage.RECEIVED,
            "completed",
            "RECEIVED",
            "submission accepted",
        )
        content = self._understand(investigation, artifact)
        if content is None:
            return self._finish(investigation, InvestigationStatus.FAILED, "INPUT_FAILED")

        extraction_failed = self._extract_claims(investigation, content)
        if extraction_failed:
            return self._finish(investigation, InvestigationStatus.FAILED, "CLAIM_EXTRACTION_FAILED")
        if not investigation.claims:
            investigation.warnings.append("NO_CHECKABLE_CLAIMS")
            return self._finish(investigation, InvestigationStatus.COMPLETE, "NO_CHECKABLE_CLAIMS")

        for index, claim in enumerate(investigation.claims):
            investigation.claim_runs.append(self._run_claim(investigation, content, claim, index))

        statuses = [run.status for run in investigation.claim_runs]
        if statuses and all(status is ClaimRunStatus.FAILED for status in statuses):
            return self._finish(investigation, InvestigationStatus.FAILED, "CLAIMS_FAILED")
        if any(status is not ClaimRunStatus.COMPLETE for status in statuses):
            return self._finish(investigation, InvestigationStatus.PARTIAL, None)
        return self._finish(investigation, InvestigationStatus.COMPLETE, None)

    def _understand(
        self,
        investigation: Investigation,
        artifact: InputArtifact,
    ) -> ExtractedContent | None:
        try:
            content = extract_input(
                artifact,
                fetcher=self.input_fetcher,
                settings=self.settings,
                isolate=self.isolate,
                ocr=self.ocr,
                qr=self.qr,
                media=self.media,
                transcription=self.transcription,
            )
        except InputProcessingError as exc:
            self._fail(
                investigation,
                InvestigationStage.UNDERSTANDING_CONTENT,
                "INPUT_FAILED",
                str(exc)[:200],
                detail={"kind": exc.kind, "reason_code": exc.reason_code},
            )
            return None
        investigation.extracted_content = content
        investigation.warnings.extend(content.warnings)
        self._emit(
            investigation,
            InvestigationStage.UNDERSTANDING_CONTENT,
            "completed",
            "CONTENT_EXTRACTED",
            "content extracted",
            metadata={"input_type": content.input_type.value, "warning_count": len(content.warnings)},
        )
        return content

    def _extract_claims(self, investigation: Investigation, content: ExtractedContent) -> bool:
        extraction = extract_atomic_claims(content, self.segmenter)
        investigation.claims = list(extraction.claims)
        investigation.warnings.extend(extraction.warnings)
        failed = not extraction.claims and any(
            warning.startswith(_EXTRACTION_FAILURE) for warning in extraction.warnings
        )
        self._emit(
            investigation,
            InvestigationStage.EXTRACTING_CLAIMS,
            "failed" if failed else "completed",
            "CLAIM_EXTRACTION_FAILED" if failed else "CLAIMS_EXTRACTED",
            "claim extraction failed" if failed else "claims extracted",
            metadata={
                "claim_count": len(extraction.claims),
                "rejected_count": len(extraction.rejected),
            },
        )
        if failed:
            investigation.failures.append(InvestigationFailure(
                stage=InvestigationStage.EXTRACTING_CLAIMS,
                code="CLAIM_EXTRACTION_FAILED",
                message=extraction.warnings[0][:200] if extraction.warnings else "claim extraction failed",
            ))
        return failed

    def _run_claim(
        self,
        investigation: Investigation,
        content: ExtractedContent,
        claim: AtomicClaim,
        index: int,
    ) -> ClaimInvestigation:
        run = ClaimInvestigation(
            claim_run_id=claim_run_id(investigation.investigation_id, index, claim),
            claim_id=str(claim.artifact_id),
            claim=claim,
            status=ClaimRunStatus.RUNNING,
        )
        if not self._search(investigation, run, content):
            run.status = ClaimRunStatus.FAILED
            return run
        self._trace(investigation, run)
        if not self._compare(investigation, run):
            run.status = ClaimRunStatus.FAILED
            return run
        self._stance(investigation, run)
        self._intelligence(investigation, run)
        self._verdict(investigation, run)
        self._report(investigation, run, content)
        run.status = _claim_status(run)
        return run

    def _search(
        self,
        investigation: Investigation,
        run: ClaimInvestigation,
        content: ExtractedContent,
    ) -> bool:
        if self.router is None:
            self._fail(
                investigation, InvestigationStage.SEARCHING_SOURCES, "SEARCH_NOT_CONFIGURED",
                "search router is not configured", claim_id=run.claim_run_id,
            )
            run.failures.append(investigation.failures[-1])
            return False
        try:
            result = federated_search(
                self.router,
                claim=run.claim,
                input_type=content.input_type.value,
                source_url=content.source_url,
                reference_provider=self.reference_provider,
                link_discoverer=self.link_discoverer,
            )
        except Exception as exc:
            self._fail(
                investigation, InvestigationStage.SEARCHING_SOURCES, "SEARCH_FAILED",
                f"{type(exc).__name__}: {exc}"[:200], claim_id=run.claim_run_id,
            )
            run.failures.append(investigation.failures[-1])
            return False
        run.search_result = result
        run.warnings.extend(result.warnings)
        if result.status == "failed":
            providers = [
                {"provider": item.provider, "code": item.failure_code, "failure": item.failure}
                for item in result.provider_executions
                if item.status != "success"
            ]
            self._fail(
                investigation, InvestigationStage.SEARCHING_SOURCES, "SEARCH_FAILED",
                "every selected provider failed", claim_id=run.claim_run_id,
                detail={"providers": providers},
            )
            run.failures.append(investigation.failures[-1])
            return False
        if result.status == "no_results":
            run.warnings.append("SEARCH_NO_RESULTS")
        self._emit(
            investigation, InvestigationStage.SEARCHING_SOURCES, "completed", "SOURCES_SEARCHED",
            "sources searched", claim_id=run.claim_run_id,
            metadata={"search_status": result.status, "source_count": len(result.final_candidates)},
        )
        return True

    def _trace(self, investigation: Investigation, run: ClaimInvestigation) -> None:
        assert run.search_result is not None
        run.provenance_graph = provenance_graph(run.search_result)
        self._emit(
            investigation, InvestigationStage.TRACING_SOURCES, "completed", "SOURCES_TRACED",
            "provenance traced", claim_id=run.claim_run_id,
            metadata={
                "node_count": len(run.provenance_graph.nodes),
                "edge_count": len(run.provenance_graph.edges),
            },
        )

    def _compare(self, investigation: Investigation, run: ClaimInvestigation) -> bool:
        assert run.search_result is not None
        fetcher = self.fetcher
        if fetcher is None:
            if run.search_result.final_candidates:
                self._fail(
                    investigation, InvestigationStage.COMPARING_EVIDENCE, "FETCHER_MISSING",
                    "document fetcher is not configured", claim_id=run.claim_run_id,
                )
                run.failures.append(investigation.failures[-1])
                return False
            fetcher = _UnusedFetcher()
        try:
            comparison = compare_claim(
                run.claim,
                run.search_result,
                fetcher,
                max_sources=self.max_sources,
                isolate=self.isolate,
            )
        except Exception as exc:
            self._fail(
                investigation, InvestigationStage.COMPARING_EVIDENCE, "COMPARE_FAILED",
                f"{type(exc).__name__}: {exc}"[:200], claim_id=run.claim_run_id,
            )
            run.failures.append(investigation.failures[-1])
            return False
        run.comparison = comparison
        run.warnings.extend(comparison.warnings)
        statuses = sorted({source.status for source in comparison.sources})
        self._emit(
            investigation, InvestigationStage.COMPARING_EVIDENCE, "completed", "EVIDENCE_COMPARED",
            "claim compared with retrieved documents", claim_id=run.claim_run_id,
            metadata={"source_statuses": statuses, "sources_selected": comparison.sources_selected},
        )
        return True

    def _stance(self, investigation: Investigation, run: ClaimInvestigation) -> None:
        assert run.comparison is not None
        if self.stance_client is None:
            self._fail(
                investigation, InvestigationStage.ANALYZING_STANCE, "STANCE_CLIENT_MISSING",
                "stance client is not configured", claim_id=run.claim_run_id,
            )
            run.failures.append(investigation.failures[-1])
            run.warnings.append("STANCE_CLIENT_MISSING")
            return
        try:
            stance = classify_evidence(
                run.claim, run.comparison, self.stance_client, graph=run.provenance_graph,
            )
        except Exception as exc:
            self._fail(
                investigation, InvestigationStage.ANALYZING_STANCE, "STANCE_FAILED",
                f"{type(exc).__name__}: {exc}"[:200], claim_id=run.claim_run_id,
            )
            run.failures.append(investigation.failures[-1])
            return
        run.stance = stance
        run.warnings.extend(stance.warnings)
        status = "failed" if stance.status == "failed" and not stance.classifications else "completed"
        if stance.failures:
            run.failures.append(InvestigationFailure(
                stage=InvestigationStage.ANALYZING_STANCE,
                claim_id=run.claim_run_id,
                code="STANCE_CLASSIFICATION_FAILED",
                message=f"{len(stance.failures)} passage classification(s) failed",
                detail={"count": len(stance.failures)},
            ))
            investigation.failures.append(run.failures[-1])
        self._emit(
            investigation, InvestigationStage.ANALYZING_STANCE, status, "STANCE_CLASSIFIED",
            "stance classified", claim_id=run.claim_run_id,
            metadata={"stance_status": stance.status, "failure_count": len(stance.failures)},
        )

    def _intelligence(self, investigation: Investigation, run: ClaimInvestigation) -> None:
        if run.provenance_graph is None:
            return
        try:
            summary = analyze_source_independence(run.provenance_graph, run.stance)
        except Exception as exc:
            self._fail(
                investigation, InvestigationStage.ANALYZING_SOURCES, "SOURCE_INTELLIGENCE_FAILED",
                f"{type(exc).__name__}: {exc}"[:200], claim_id=run.claim_run_id,
            )
            run.failures.append(investigation.failures[-1])
            return
        run.source_intelligence = summary
        run.warnings.extend(summary.warnings)
        self._emit(
            investigation, InvestigationStage.ANALYZING_SOURCES, "completed", "SOURCES_ANALYZED",
            "source independence analyzed", claim_id=run.claim_run_id,
            metadata={"origin_cluster_count": summary.origin_cluster_count},
        )

    def _verdict(self, investigation: Investigation, run: ClaimInvestigation) -> None:
        verdict = decide_verdict(run.claim, run.stance, run.source_intelligence, run.comparison)
        run.verdict = verdict
        run.warnings.extend(verdict.warnings)
        self._emit(
            investigation, InvestigationStage.APPLYING_VERDICT, "completed", "VERDICT_APPLIED",
            "verdict applied", claim_id=run.claim_run_id,
            metadata={"verdict": verdict.verdict, "verdict_status": verdict.status},
        )

    def _report(
        self,
        investigation: Investigation,
        run: ClaimInvestigation,
        content: ExtractedContent,
    ) -> None:
        report = build_report(
            run.claim,
            comparison=run.comparison,
            stances=run.stance,
            intelligence=run.source_intelligence,
            verdict=run.verdict,
            graph=run.provenance_graph,
            input_provenance=_input_provenance(content),
        )
        run.report = report
        self._emit(
            investigation, InvestigationStage.BUILDING_REPORT, "completed", "REPORT_BUILT",
            "report built", claim_id=run.claim_run_id,
            metadata={"processing_status": report.processing_status},
        )

    def _emit(
        self,
        investigation: Investigation,
        stage: InvestigationStage,
        status: str,
        code: str,
        message: str,
        *,
        claim_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        investigation.current_stage = stage
        event = StageEvent(
            stage=stage,
            claim_id=claim_id,
            status=status,  # type: ignore[arg-type]
            code=code,
            message=message,
            metadata=dict(metadata or {}),
            sequence=len(investigation.progress) + 1,
        )
        investigation.progress.append(event)
        if self._on_progress is not None:
            self._on_progress(event)

    def _fail(
        self,
        investigation: Investigation,
        stage: InvestigationStage,
        code: str,
        message: str,
        *,
        claim_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        investigation.failures.append(InvestigationFailure(
            stage=stage,
            claim_id=claim_id,
            code=code,
            message=message,
            detail=dict(detail or {}),
        ))
        self._emit(
            investigation, stage, "failed", code, message, claim_id=claim_id,
            metadata={"failure_code": code},
        )

    def _finish(
        self,
        investigation: Investigation,
        status: InvestigationStatus,
        terminal_code: str | None,
    ) -> InvestigationResult:
        investigation.status = status
        investigation.terminal_code = terminal_code
        investigation.completed_at = self.clock() if self.clock is not None else investigation.created_at
        for run in investigation.claim_runs:
            investigation.warnings.extend(run.warnings)
        stage = {
            InvestigationStatus.COMPLETE: InvestigationStage.COMPLETE,
            InvestigationStatus.PARTIAL: InvestigationStage.PARTIAL,
            InvestigationStatus.FAILED: InvestigationStage.FAILED,
        }[status]
        self._emit(
            investigation, stage, "completed" if status is not InvestigationStatus.FAILED else "failed",
            terminal_code or status.value, status.value.lower(),
        )
        investigation.warnings = _unique(investigation.warnings)
        validate_transitions(investigation.progress)
        content = investigation.extracted_content
        artifact = investigation.input_artifact
        summary = InputSummary(
            artifact_id=str(artifact.artifact_id),
            input_type=artifact.input_type.value,
            title=content.title if content is not None else None,
            filename=artifact.filename,
            source_url=artifact.source_url or (content.source_url if content is not None else None),
            text=content.text if content is not None else "",
            warnings=list(content.warnings) if content is not None else [],
        )
        reports = [run.report for run in investigation.claim_runs if run.report is not None]
        return InvestigationResult(
            investigation_id=investigation.investigation_id,
            status=status,
            terminal_code=terminal_code,
            input_summary=summary,
            claim_count=len(investigation.claims),
            completed_claim_count=sum(
                1 for run in investigation.claim_runs if run.status is ClaimRunStatus.COMPLETE
            ),
            failed_claim_count=sum(
                1 for run in investigation.claim_runs if run.status is ClaimRunStatus.FAILED
            ),
            partial_claim_count=sum(
                1 for run in investigation.claim_runs if run.status is ClaimRunStatus.PARTIAL
            ),
            claims=list(investigation.claim_runs),
            reports=reports,
            warnings=list(investigation.warnings),
            failures=list(investigation.failures),
            stage_events=list(investigation.progress),
            investigation=investigation,
            created_at=investigation.created_at,
            completed_at=investigation.completed_at,
        )


def run_investigation(
    artifact: InputArtifact,
    *,
    runner: InvestigationRunner | None = None,
    investigation_id: str | None = None,
    **kwargs: Any,
) -> InvestigationResult:
    """Run ``artifact`` to an ``InvestigationResult``. Extra keywords build the runner."""
    if runner is None:
        runner = InvestigationRunner(**kwargs)
    elif kwargs:
        raise TypeError("pass either a runner or runner keywords, not both")
    return runner.run(artifact, investigation_id=investigation_id)


class _UnusedFetcher:
    """Stand-in when search returned no documents. ``fetch`` must not be called."""

    def fetch(self, url: str):
        raise RuntimeError(f"fetcher is not configured; refused {url}")


def _claim_status(run: ClaimInvestigation) -> ClaimRunStatus:
    report = run.report
    if report is None or report.processing_status == "failed":
        return ClaimRunStatus.FAILED
    if report.processing_status == "partial" or run.failures:
        return ClaimRunStatus.PARTIAL
    return ClaimRunStatus.COMPLETE


def _input_provenance(content: ExtractedContent) -> str | None:
    if content.input_type is InputType.IMAGE:
        return "ocr"
    if content.input_type is InputType.VIDEO:
        return "transcript"
    return None


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        ordered.append(item)
    return ordered
