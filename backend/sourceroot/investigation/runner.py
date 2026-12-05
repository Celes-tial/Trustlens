"""Run one TrustLens investigation by calling the stages that already exist.

The runner does not search, fetch, classify, or decide a verdict itself.
Those functions stay in the pipeline. This module only orders them, keeps
their outputs, and isolates one claim's failure from the next claim.

Document acquisition, parsing, and evidence localization happen inside
``compare_claim``. They are not separate runner stages, because this module
cannot observe them as separate calls.
"""

from __future__ import annotations

import copy
import logging
import sys
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sourceroot.authenticity import errors as authenticity_errors
from sourceroot.authenticity.hook import start_authenticity
from sourceroot.claims import AtomicClaim, DeterministicClaimSegmenter, extract_atomic_claims
from sourceroot.inputs.adapters import extract_input
from sourceroot.inputs.capabilities import NO_USABLE_CONTENT, capability_gaps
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
from sourceroot.pipeline.claim_discover import AUTO_MAX_CLAIMS, DEFAULT_AUTO_MIN_SCORE, select_main_claims
from sourceroot.pipeline.media_fusion import DEFAULT_MAX_GAP_S, MEDIA_CLAIM_CONFLICT
from sourceroot.pipeline.claim_select import (
    DEFAULT_MAX_CLAIMS,
    DEFAULT_MIN_RELATIVE_SCORE,
    DEFAULT_MIN_SCORE,
    GENERIC_QUESTION_TERMS,
    NO_QUESTION_RELEVANT_CLAIMS,
    _claim_key,
    select_question_guided_claims,
)
from sourceroot.cache.artifacts import ArtifactCache
from sourceroot.pipeline.adaptive import BUDGET_REACHED, analyze_claim
from sourceroot.pipeline.claim_context import terms_used
from sourceroot.pipeline.claim_signature import freshness_class
from sourceroot.pipeline.compare import compare_claim
from sourceroot.pipeline.router import claim_target_for
from sourceroot.pipeline.source_role import classify_source_role
from sourceroot.pipeline.trace_back import trace_back
from sourceroot.pipeline.federated import federated_search
from sourceroot.pipeline.intelligence import analyze_source_independence
from sourceroot.pipeline.provenance import provenance_graph
from sourceroot.pipeline.report import ClaimOrigin, build_report
from sourceroot.services.answer_summary import summarize_answer
from sourceroot.pipeline.stance import classify_evidence
from sourceroot.pipeline.timing import log_timing
from sourceroot.pipeline.verdict import decide_verdict
from sourceroot.safe_text import safe_text
from sourceroot.security.assess import SecurityGateway
from sourceroot.social.exclusion import exclusions_for
from sourceroot.social.section import build_section, claim_text_source, is_incomplete, social_from_content

_LOG = logging.getLogger("sourceroot.runner")

# Stance failure text begins with the exception class. These mean the model could not be
# used at all, as opposed to "the model answered and the answer was rejected".
_LLM_INFRASTRUCTURE_ERRORS = (
    "LLMUnavailableError", "LLMTimeoutError", "LLMModelMissingError", "LLMHTTPError",
)

_EXTRACTION_FAILURE = (
    "Claim segmentation is not configured",
    "claim segmentation failed:",
)


class _SegmentMemo:
    """Wraps a claim segmenter so reading the same text twice in one investigation costs one model call."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._seen: dict[tuple[str, str], tuple[list, list[str]]] = {}
        self.last_warnings: list[str] = []
        if hasattr(inner, "segment_document"):
            # Only a segmenter that can read a whole page at once offers this; claim selection checks for it.
            self.segment_document = lambda text: self._memo("document", inner.segment_document, text)

    def segment(self, text: str) -> list:
        return self._memo("segment", self._inner.segment, text)

    def _memo(self, kind: str, call, text: str) -> list:
        key = (kind, text)
        if key not in self._seen:
            found = call(text)
            self._seen[key] = (list(found), list(getattr(self._inner, "last_warnings", None) or []))
        found, warnings = self._seen[key]
        self.last_warnings = list(warnings)
        return [copy.copy(item) for item in found]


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
        artifact_cache: ArtifactCache | None = None,
        authenticity: Any = None,
        social: Any = None,
        security: Any = None,
    ) -> None:
        # Security and scam intelligence (sourceroot/security): its preflight runs inside input extraction, BEFORE any
        # fetch or parse; its assessment runs right after extraction. It is its own result and never an input to claim
        # verification, media authenticity or social recovery (none of which is an input to it).
        self.security = security if security is not None else SecurityGateway(settings)
        # Shared social URL recovery (sourceroot/social), reached only through the input adapter: the runner knows
        # no platform. None leaves every URL on the ordinary web path.
        self.social = social
        # Media authenticity (sourceroot/authenticity), reached only through this service object. It is
        # independent of claim verification: it starts in `_investigate` and is joined in `_collect_authenticity`.
        self.authenticity = authenticity
        self._auth_job = None
        # The shared PUBLIC artifact cache. The runner only tells it each claim's freshness class and reads its
        # counters; the cached services (search provider, fetcher) and the stance/scope steps use it directly.
        self.artifact_cache = artifact_cache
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
            self._auth_job = None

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
        content, input_failure = self._understand(investigation, artifact)
        if content is None:
            return self._finish(investigation, InvestigationStatus.FAILED, input_failure or "INPUT_FAILED")
        # A media capability (OCR, transcription, ffmpeg) that should have supplied text but did not.
        # With no text at all, `_understand` already failed the run; with some text, the run goes on
        # and can never finish as COMPLETE.
        degraded = bool(capability_gaps(content))
        social_post = social_from_content(content)
        # Text that is only a partial or low-confidence reconstruction of a post: the run goes on but is PARTIAL.
        if social_post is not None and is_incomplete(social_post):
            degraded = True
        social_media = self.social.take_media(artifact.artifact_id) if self.social is not None else []

        extraction_failed = self._extract_claims(investigation, content)
        if extraction_failed:
            return self._finish(investigation, InvestigationStatus.FAILED, "CLAIM_EXTRACTION_FAILED")
        if not investigation.claims:
            investigation.warnings.append("NO_CHECKABLE_CLAIMS")
            self._remember_miss(investigation, content)
            return self._finish(
                investigation,
                InvestigationStatus.PARTIAL if degraded else InvestigationStatus.COMPLETE,
                "NO_CHECKABLE_CLAIMS",
            )

        # Media authenticity starts now (the selected claim's timestamp is known) and overlaps claim
        # verification. It is joined in `_finish`, after every verdict is final.
        self._auth_job = start_authenticity(self.authenticity, artifact, content, investigation.claim_selection)
        if self._auth_job is None and social_media:
            # A post's own image or video is checked like an uploaded one (the first one; the check is separate
            # from the claim and never changes a verdict).
            first = social_media[0]
            self._auth_job = start_authenticity(
                self.authenticity, first.artifact, first.content, investigation.claim_selection,
            )

        for index, claim in enumerate(investigation.claims):
            investigation.claim_runs.append(self._run_claim(investigation, content, claim, index))

        statuses = [run.status for run in investigation.claim_runs]
        if statuses and all(status is ClaimRunStatus.FAILED for status in statuses):
            return self._finish(investigation, InvestigationStatus.FAILED, "CLAIMS_FAILED")
        if degraded or any(status is not ClaimRunStatus.COMPLETE for status in statuses):
            return self._finish(investigation, InvestigationStatus.PARTIAL, None)
        return self._finish(investigation, InvestigationStatus.COMPLETE, None)

    def _understand(
        self,
        investigation: Investigation,
        artifact: InputArtifact,
    ) -> tuple[ExtractedContent | None, str | None]:
        """Content and no failure code, or None and the typed code that explains why not."""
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
                social=self.social,
                security=self.security,
            )
        except InputProcessingError as exc:
            code = exc.code or "INPUT_FAILED"
            # A shared post that could not be recovered still says how far recovery got.
            investigation.social_source = getattr(exc, "social", None)
            # A run blocked by the security policy still explains what was blocked and why (nothing was fetched).
            investigation.security = getattr(exc, "security", None)
            self._fail(
                investigation,
                InvestigationStage.UNDERSTANDING_CONTENT,
                code,
                str(exc)[:200],
                detail={"kind": exc.kind, "reason_code": exc.reason_code},
            )
            return None, code
        investigation.extracted_content = content
        recovered = social_from_content(content)
        if recovered is not None:
            investigation.social_source = build_section(recovered)
        # Security assessment of what was extracted (links, QR codes, files, scam wording). Never fails the run, never
        # opens a URL, and is not read by anything below: the verdict does not depend on it.
        investigation.security = self.security.assess(content, preflight=None) if self.security is not None else None
        investigation.warnings.extend(content.warnings)
        gaps = capability_gaps(content)
        has_text = bool(content.text.strip())
        if gaps and not has_text:
            # Nothing usable came out and a capability that should have supplied text did not run.
            # Say so with its own code. Hashes, metadata, and any QR URLs stay on extracted_content.
            first = gaps[0]
            self._fail(
                investigation,
                InvestigationStage.UNDERSTANDING_CONTENT,
                first.code,
                first.message,
                detail={**first.detail, "missing": [gap.code for gap in gaps]},
            )
            return None, first.code
        if gaps:
            # Some text exists, so the run continues. Each missing capability is recorded
            # as a failure (not an event), which keeps the investigation from finishing COMPLETE.
            for gap in gaps:
                investigation.failures.append(InvestigationFailure(
                    stage=InvestigationStage.UNDERSTANDING_CONTENT,
                    code=gap.code,
                    message=gap.message,
                    detail=dict(gap.detail),
                ))
        elif not has_text and content.input_type in {InputType.IMAGE, InputType.VIDEO}:
            investigation.warnings.append(NO_USABLE_CONTENT)
        metadata: dict[str, Any] = {
            "input_type": content.input_type.value,
            "warning_count": len(content.warnings),
        }
        if gaps:
            metadata["capability_gaps"] = [gap.code for gap in gaps]
        self._emit(
            investigation,
            InvestigationStage.UNDERSTANDING_CONTENT,
            "completed",
            "CONTENT_EXTRACTED",
            "content extracted" if not gaps else "content extracted with missing capabilities",
            metadata=metadata,
        )
        return content, None

    def _extract_claims(self, investigation: Investigation, content: ExtractedContent) -> bool:
        question = investigation.input_artifact.question
        if question:
            return self._extract_question_guided(investigation, content, question)
        if content.input_type is not InputType.TEXT:
            # A document, article, transcript or caption is content, not a claim: find its main
            # claim instead of investigating every sentence.
            return self._extract_main_claim(investigation, content)
        extraction = extract_atomic_claims(content, self.segmenter)
        if len(extraction.claims) > 1:
            # Long-form pasted text: read it block by block and keep its main claim. (Text that
            # yields no claim here is left alone, as before, so a segmenter is called once.)
            return self._extract_main_claim(investigation, content)
        # A direct text claim (at most one sentence) is the investigation target, exactly as before.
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
        return self._extraction_outcome(investigation, extraction.warnings, failed)

    def _remember_miss(self, investigation: Investigation, content: ExtractedContent) -> None:
        """Keep a local note of an investigation that found nothing to check, when LEARN_FROM_FAILURES is on.

        It stores the text that was read, the question and the near-miss sentences, so a person can review them later
        (``python -m sourceroot.learning review``). It never changes this run and never raises."""
        if not getattr(self.settings, "learn_from_failures", False):
            return
        try:
            from sourceroot.learning import record_failure

            trace = investigation.claim_selection
            near = [*getattr(trace, "alternatives", []), *getattr(trace, "below_threshold", [])] if trace is not None else []
            record_failure(
                kind="no_checkable_claims", input_type=content.input_type.value, text=content.text or "",
                question=investigation.input_artifact.question,
                near_misses=[{"text": item.text, "score": item.score} for item in near],
            )
        except Exception:  # noqa: BLE001 - learning must never break an investigation
            logging.getLogger(__name__).warning("could not record a missed claim", exc_info=True)

    def _extract_main_claim(self, investigation: Investigation, content: ExtractedContent) -> bool:
        """No question: scan the whole content, then keep its ONE strongest checkable claim (or none)."""
        selection = select_main_claims(
            content, self.segmenter,
            max_claims=getattr(self.settings, "auto_main_claim_max_claims", AUTO_MAX_CLAIMS),
            min_score=getattr(self.settings, "auto_main_claim_min_score", DEFAULT_AUTO_MIN_SCORE),
            max_gap_s=getattr(self.settings, "media_fusion_max_gap_s", DEFAULT_MAX_GAP_S),
        )
        if not selection.claims and hasattr(self.segmenter, "segment_document"):
            # The model skips headline-style lines ("BREAKING: X backed Y"), which on a screenshot are often the
            # claim itself. The sentence splitter reads the same text again with no model call.
            fallback = select_main_claims(
                content, DeterministicClaimSegmenter(),
                max_claims=getattr(self.settings, "auto_main_claim_max_claims", AUTO_MAX_CLAIMS),
                min_score=getattr(self.settings, "auto_main_claim_min_score", DEFAULT_AUTO_MIN_SCORE),
                max_gap_s=getattr(self.settings, "media_fusion_max_gap_s", DEFAULT_MAX_GAP_S),
            )
            if fallback.claims:
                selection = fallback
        trace = selection.trace
        investigation.claims = list(selection.claims)
        investigation.claim_selection = trace
        investigation.warnings.extend(selection.warnings)
        if MEDIA_CLAIM_CONFLICT in trace.warnings:
            investigation.warnings.append(
                "What is said in this video and what is shown on screen disagree on a figure, so no claim "
                "was chosen automatically. Ask a question about the claim you want checked."
            )
        self._log_video_claims(content, trace)
        failed = not selection.claims and any(
            warning.startswith(_EXTRACTION_FAILURE) for warning in selection.warnings
        )
        self._emit(
            investigation,
            InvestigationStage.EXTRACTING_CLAIMS,
            "failed" if failed else "completed",
            "CLAIM_EXTRACTION_FAILED" if failed else "CLAIMS_EXTRACTED",
            "claim extraction failed" if failed else "main claim extracted",
            # Counts only: the selected text is public as claims[], the rest stays internal.
            metadata={
                "claim_count": len(selection.claims),
                "rejected_count": trace.rejected_claim_count,
                "auto_main_claim": True,
                "candidate_claim_count": trace.candidate_claim_count,
                "deduplicated_claim_count": trace.deduplicated_claim_count,
                "ranked_claim_count": trace.ranked_claim_count,
                "selected_claim_count": trace.selected_claim_count,
            },
        )
        return self._extraction_outcome(investigation, selection.warnings, failed)

    def _extract_question_guided(
        self, investigation: Investigation, content: ExtractedContent, question: str,
    ) -> bool:
        """Scan the whole content, then keep only the few claims that answer the question."""
        limit = getattr(self.settings, "question_guided_max_claims", DEFAULT_MAX_CLAIMS)
        # Remember what the segmenter returns: if no sentence answers the question, the fallback below reads the same text again.
        segmenter = _SegmentMemo(self.segmenter) if self.segmenter is not None else None
        selection = select_question_guided_claims(
            content, question, segmenter,
            max_claims=limit,
            min_score=getattr(self.settings, "question_guided_min_score", DEFAULT_MIN_SCORE),
            min_relative_score=getattr(
                self.settings, "question_guided_min_relative_score", DEFAULT_MIN_RELATIVE_SCORE,
            ),
            max_gap_s=getattr(self.settings, "media_fusion_max_gap_s", DEFAULT_MAX_GAP_S),
        )
        terms = selection.trace.question_terms
        vague = not selection.trace.question_topical or all(term in GENERIC_QUESTION_TERMS for term in terms)
        if not selection.claims and vague and not any(w.startswith(_EXTRACTION_FAILURE) for w in selection.warnings):
            # A question with no topic words ("is this real?") cannot pick a claim, so nothing was chosen. The person still
            # asked about THIS content, so check its main claim. A question about a topic the content never mentions
            # ("what is the capital of France?" about a memory paper) still finds nothing, on purpose.
            fallback = select_main_claims(
                content, segmenter,
                max_claims=getattr(self.settings, "auto_main_claim_max_claims", AUTO_MAX_CLAIMS),
                min_score=getattr(self.settings, "auto_main_claim_min_score", DEFAULT_AUTO_MIN_SCORE),
                max_gap_s=getattr(self.settings, "media_fusion_max_gap_s", DEFAULT_MAX_GAP_S),
            )
            if fallback.claims:
                selection = fallback
                selection.warnings.append(
                    "No sentence clearly answered your question, so the main claim of the content was checked instead."
                )
        trace = selection.trace
        investigation.claims = list(selection.claims)
        investigation.claim_selection = trace
        investigation.warnings.extend(selection.warnings)
        self._log_video_claims(content, trace)
        failed = not selection.claims and any(
            warning.startswith(_EXTRACTION_FAILURE) for warning in selection.warnings
        )
        if not selection.claims and not failed:
            investigation.warnings.append(NO_QUESTION_RELEVANT_CLAIMS)
        self._emit(
            investigation,
            InvestigationStage.EXTRACTING_CLAIMS,
            "failed" if failed else "completed",
            "CLAIM_EXTRACTION_FAILED" if failed else "CLAIMS_EXTRACTED",
            "claim extraction failed" if failed else "claims extracted for the question",
            # Counts only. The selected text is already public as claims[], and the full trace
            # (rejections, scores) stays on the stored investigation.
            metadata={
                "claim_count": len(selection.claims),
                "rejected_count": trace.rejected_claim_count,
                "question_guided": True,
                "candidate_claim_count": trace.candidate_claim_count,
                "deduplicated_claim_count": trace.deduplicated_claim_count,
                "ranked_claim_count": trace.ranked_claim_count,
                "selected_claim_count": trace.selected_claim_count,
            },
        )
        return self._extraction_outcome(investigation, selection.warnings, failed)

    @staticmethod
    def _log_video_claims(content: ExtractedContent, trace) -> None:
        """Internal timing line for a video: what the speech engine was and how many claims survived."""
        if content.input_type is not InputType.VIDEO:
            return
        try:
            transcript = content.metadata.get("transcript") or {}
            details = transcript.get("details") or {}
            reliability = transcript.get("reliability") or {}
            log_timing(
                "video_claims",
                mode=trace.mode,
                model=details.get("model"),
                device=details.get("device"),
                compute_type=details.get("compute_type"),
                audio_s=details.get("audio_duration_s"),
                wall_ms=details.get("wall_ms"),
                realtime_factor=details.get("real_time_factor"),
                transcription_process_warm=details.get("process_warm"),
                model_load_ms=details.get("load_ms"),
                transcription_ms=details.get("transcribe_ms"),
                process_restart_count=details.get("process_restart_count"),
                language=transcript.get("language"),
                language_confidence=details.get("language_probability"),
                segment_count=details.get("segment_count"),
                reliable_segment_count=reliability.get("reliable_segment_count"),
                rejected_asr_segment_count=reliability.get("excluded_segment_count"),
                low_number_confidence_count=reliability.get("number_uncertain_count"),
                asr_rejected_claims=getattr(trace, "asr_rejected_count", 0),
                ocr_rejected_claims=getattr(trace, "ocr_rejected_count", 0),
                media_fused=getattr(trace, "media_fused_count", 0),
                media_conflicts=getattr(trace, "media_conflict_count", 0),
                candidate_claims=trace.candidate_claim_count,
                selected_claims=trace.selected_claim_count,
                **{
                    (key if key.startswith(("ocr_", "frames_")) else f"ocr_{key}"): value
                    for key, value in (content.metadata.get("ocr_summary") or {}).items()
                    if not isinstance(value, (dict, list))
                },
            )
        except Exception:                                   # a log line is never worth failing a run for
            return

    def _extraction_outcome(
        self, investigation: Investigation, warnings: list[str], failed: bool,
    ) -> bool:
        if failed:
            investigation.failures.append(InvestigationFailure(
                stage=InvestigationStage.EXTRACTING_CLAIMS,
                code="CLAIM_EXTRACTION_FAILED",
                message=warnings[0][:200] if warnings else "claim extraction failed",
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
            search_context=self._search_context(investigation, claim),
        )
        cache = self.artifact_cache
        cache_before: dict[str, int] = {}
        if cache is not None and cache.enabled:
            cache.freshness = freshness_class(claim)        # how long search / fetch artifacts may be reused
            cache_before = cache.snapshot()
        claim_started = time.perf_counter()
        if not self._search(investigation, run, content):
            run.status = ClaimRunStatus.FAILED
            return run
        self._trace(investigation, run)
        if self._adaptive():
            if not self._analyze_adaptive(investigation, run):
                run.status = ClaimRunStatus.FAILED
                return run
            self._trace_back(investigation, run)
            self._fill_perf(run, cache_before, claim_started)
        else:
            if not self._compare(investigation, run):
                run.status = ClaimRunStatus.FAILED
                return run
            self._stance(investigation, run)
        self._intelligence(investigation, run)
        self._verdict(investigation, run)
        self._report(investigation, run, content)
        run.status = _claim_status(run)
        return run

    @staticmethod
    def _search_context(investigation: Investigation, claim: AtomicClaim):
        """The neighbourhood context chosen with this claim, if the selector produced one."""
        trace = investigation.claim_selection
        if trace is None:
            return None
        key = _claim_key(claim)
        for item in trace.selected:
            if item.claim_key == key:
                return item.context
        return None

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
                # Search words only. `claim=run.claim` above stays the exact source sentence.
                context_terms=run.search_context.query_terms if run.search_context is not None else (),
                context_strong=run.search_context.strong_terms if run.search_context is not None else (),
                # Pages that only reconstruct a shared post (copies, aggregators, articles quoting it) are not
                # verification evidence. None for every input that is not a recovered social post.
                exclude=exclusions_for(content),
            )
        except Exception as exc:
            self._fail(
                investigation, InvestigationStage.SEARCHING_SOURCES, "SEARCH_FAILED",
                f"{type(exc).__name__}: {exc}"[:200], claim_id=run.claim_run_id,
            )
            run.failures.append(investigation.failures[-1])
            return False
        run.search_result = result
        if run.search_context is not None:
            used = terms_used(
                run.search_context, (q for item in result.provider_executions for q in item.queries),
            )
            run.search_context = run.search_context.model_copy(update={"terms_used_in_queries": used})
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
                fetch_workers=getattr(self.settings, "source_fetch_concurrency", 1),
                # A localization constraint, never part of the claim: an underspecified claim must be
                # supported by the same event / place / population, not just carry the same number.
                search_context=run.search_context,
                cache=self.artifact_cache,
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
                detail={"capability": "llm"},
            )
            run.failures.append(investigation.failures[-1])
            run.warnings.append("STANCE_CLIENT_MISSING")
            return
        try:
            stance = classify_evidence(
                run.claim, run.comparison, self.stance_client, graph=run.provenance_graph,
                scope=bool(getattr(self.settings, "llm_scope_enabled", False)),
            )
        except Exception as exc:
            self._fail(
                investigation, InvestigationStage.ANALYZING_STANCE, "STANCE_FAILED",
                f"{type(exc).__name__}: {exc}"[:200], claim_id=run.claim_run_id,
            )
            run.failures.append(investigation.failures[-1])
            return
        self._record_stance(investigation, run, stance)

    def _record_stance(self, investigation: Investigation, run: ClaimInvestigation, stance) -> None:
        run.stance = stance
        run.warnings.extend(stance.warnings)
        status = "failed" if stance.status == "failed" and not stance.classifications else "completed"
        if stance.failures:
            detail: dict[str, Any] = {"count": len(stance.failures)}
            if any(item.error.startswith(_LLM_INFRASTRUCTURE_ERRORS) for item in stance.failures):
                # The model was unreachable, missing, or erroring: a runtime capability, not a
                # judgement about the claim. A result like this must not be served from cache
                # after the model becomes available.
                detail["capability"] = "llm"
            run.failures.append(InvestigationFailure(
                stage=InvestigationStage.ANALYZING_STANCE,
                claim_id=run.claim_run_id,
                code="STANCE_CLASSIFICATION_FAILED",
                message=f"{len(stance.failures)} passage classification(s) failed",
                detail=detail,
            ))
            investigation.failures.append(run.failures[-1])
        self._emit(
            investigation, InvestigationStage.ANALYZING_STANCE, status, "STANCE_CLASSIFIED",
            "stance classified", claim_id=run.claim_run_id,
            metadata={"stance_status": stance.status, "failure_count": len(stance.failures)},
        )

    # -- adaptive analysis ------------------------------------------------------------------------

    def _adaptive(self) -> bool:
        """Adaptive analysis needs a model to ask; without one the original path reports the missing client."""
        return bool(getattr(self.settings, "adaptive_analysis_enabled", False)) and self.stance_client is not None

    def _analyze_adaptive(self, investigation: Investigation, run: ClaimInvestigation) -> bool:
        """Compare and classify in one best-first loop (``pipeline/adaptive.py``). The same two stage events as the
        original path are emitted, so progress and the stored stage history keep their shape."""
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
            comparison, stance = analyze_claim(
                run.claim, run.search_result, fetcher, self.stance_client,
                graph=run.provenance_graph, settings=self.settings, cache=self.artifact_cache,
                max_sources=self.max_sources, isolate=self.isolate,
                fetch_workers=getattr(self.settings, "source_fetch_concurrency", 1),
                search_context=run.search_context,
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
        self._record_stance(investigation, run, stance)
        return True

    def _trace_back(self, investigation: Investigation, run: ClaimInvestigation) -> None:
        """Trace the sources that carried the evidence further back, bounded. A failure here never fails a claim."""
        depth = int(getattr(self.settings, "provenance_trace_max_depth", 1))
        if depth <= 1 or run.stance is None or run.provenance_graph is None or run.search_result is None:
            return
        if self.reference_provider is None and self.link_discoverer is None:
            return
        try:
            by_key = {c.document.canonical_key: c for c in run.search_result.final_candidates}
            roots = []
            for row in run.stance.classifications:
                if row.stance not in ("supports", "contradicts", "repeats"):
                    continue
                candidate = by_key.get(row.source_id)
                if candidate is None or candidate in roots:
                    continue
                if classify_source_role(candidate, graph=run.provenance_graph, passage_text=row.passage_text).primary_class:
                    continue                      # already presents its own measurement: nothing further to find
                roots.append(candidate)
                if len(roots) >= 2:
                    break
            if not roots:
                return
            started = time.perf_counter()
            traced = trace_back(
                roots, claim_target_for(run.claim), run.provenance_graph,
                reference_provider=self.reference_provider, link_discoverer=self.link_discoverer,
                max_depth=depth, max_parents=int(getattr(self.settings, "provenance_trace_max_parents", 2)),
            )
            perf = run.stance.perf
            if perf is not None:
                perf.source_chains_examined = len(traced.chains)
                perf.provenance_depth_used = traced.depth_used
                perf.provenance_ms += (time.perf_counter() - started) * 1000.0
        except Exception:                                   # noqa: BLE001
            return

    def _fill_perf(self, run: ClaimInvestigation, cache_before: dict[str, int], started: float) -> None:
        """Timing and cache counters that only the runner can see (search happened before the analysis)."""
        perf = run.stance.perf if run.stance is not None else None
        if perf is None:
            return
        cache = self.artifact_cache
        if cache is not None and cache.enabled:
            after = cache.snapshot()
            for name in ("search", "fetch", "parse", "localization", "stance", "scope"):
                delta = after.get(f"{name}_hit", 0) - cache_before.get(f"{name}_hit", 0)
                setattr(perf, f"{name}_cache_hit", max(0, delta))
        timing = run.search_result.timing if run.search_result is not None else None
        if timing is not None:
            perf.search_ms = timing.search_total_ms
            perf.provenance_ms += timing.provenance_ms
        perf.total_ms = (time.perf_counter() - started) * 1000.0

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
        perf = run.stance.perf if run.stance is not None else None
        if perf is not None and perf.budget_reached and verdict.verdict in ("SUPPORTED", "PARTIALLY_SUPPORTED"):
            # A per-claim model-call budget ended the reading before the evidence was sufficient (rules A/B/C
            # were not met): a confirmation that rests on a partial reading is not made. Contradictions found
            # stay, because what was read does not become less true for what was not.
            verdict = verdict.model_copy(update={
                "verdict": "INSUFFICIENT_EVIDENCE",
                "reason_codes": [],
                "rule_trace": [*verdict.rule_trace, f"BUDGET_GUARD={BUDGET_REACHED}", "VERDICT=INSUFFICIENT_EVIDENCE"],
            })
        run.verdict = verdict
        run.warnings.extend(verdict.warnings)
        self._log_llm_metrics(investigation, run, verdict)
        self._emit(
            investigation, InvestigationStage.APPLYING_VERDICT, "completed", "VERDICT_APPLIED",
            "verdict applied", claim_id=run.claim_run_id,
            metadata={"verdict": verdict.verdict, "verdict_status": verdict.status},
        )

    @staticmethod
    def _log_llm_metrics(investigation: Investigation, run: ClaimInvestigation, verdict) -> None:
        """Fill the internal LLM metrics that need the later stages, and write one timing line.

        The metrics stay on the stored stance result; nothing here is part of the public view."""
        stance = run.stance
        if stance is None:
            return
        summary = run.source_intelligence
        metrics = stance.metrics
        try:
            metrics.repeat_count = summary.repeating_sources if summary is not None else 0
            metrics.independent_source_count = summary.independent_sources if summary is not None else 0
            metrics.final_verdict_reason = ",".join(verdict.reason_codes) or None
            log_timing(
                "claim_llm",
                investigation_id=investigation.investigation_id,
                verdict=verdict.verdict,
                **{key: value for key, value in metrics.model_dump().items() if not isinstance(value, dict)},
                **{f"stance_{name}": count for name, count in metrics.stance_counts.items()},
            )
            if stance.perf is not None:
                log_timing(
                    "claim_perf",
                    investigation_id=investigation.investigation_id,
                    verdict=verdict.verdict,
                    **{key: value for key, value in stance.perf.model_dump().items() if not isinstance(value, dict)},
                )
        except Exception:                                   # a log line is never worth failing a run for
            return

    @staticmethod
    def _claim_origin(investigation: Investigation, claim: AtomicClaim) -> ClaimOrigin | None:
        """Where in a video or image the selected claim was read (speech, screen text, or both)."""
        trace = investigation.claim_selection
        if trace is None:
            return None
        key = _claim_key(claim)
        for item in trace.selected:
            if item.claim_key != key:
                continue
            sources = list(item.media.sources) if getattr(item, "media", None) is not None else []
            if not sources and getattr(item, "media_source", None):
                sources = [item.media_source]
            if not sources:
                return None
            screen = any(name != "speech" for name in sources)
            spoken = "speech" in sources
            kind = "speech_and_screen_text" if screen and spoken else "on_screen_text" if screen else "speech"
            return ClaimOrigin(
                kind=kind, start_seconds=item.timestamp_start_s, end_seconds=item.timestamp_end_s,
            )
        return None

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
            claim_origin=self._claim_origin(investigation, run.claim),
        )
        report.answer_summary = summarize_answer(self.stance_client, investigation.input_artifact.question, report)
        report.social_source = self._social_section(investigation, run, content, report)
        report.security = investigation.security
        run.report = report
        self._emit(
            investigation, InvestigationStage.BUILDING_REPORT, "completed", "REPORT_BUILT",
            "report built", claim_id=run.claim_run_id,
            metadata={"processing_status": report.processing_status},
        )

    @staticmethod
    def _social_section(investigation: Investigation, run: ClaimInvestigation, content: ExtractedContent, report: Any):
        """The report's SOCIAL SOURCE section for this claim, or None when the input is not a recovered post.

        It lists which sources were verification sources (the ones the report weighs) and how many search results
        were excluded because they were copies of the post, so recovery sources can never read as confirmation."""
        recovered = social_from_content(content)
        if recovered is None:
            return None
        excluded = len(getattr(run.search_result, "excluded_sources", None) or [])
        return build_section(
            recovered,
            excluded=excluded,
            verification_source_ids=[source.source_id for source in report.sources],
            claim_text_source=claim_text_source(content, report.claim_span[0] if report.claim_span else None),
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
        # Exception text can hold local paths, internal addresses or credentials. Keep the raw
        # text (and traceback, when inside an except block) in the server log only.
        _LOG.warning(
            "stage_failure code=%s stage=%s raw=%s", code, stage.value, message,
            exc_info=sys.exc_info()[0] is not None,
        )
        message = safe_text(message)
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

    def _collect_authenticity(self, investigation: Investigation) -> None:
        """Attach the media authenticity result, if one was started. It only ever ADDS a section to the reports
        and a warning code; it cannot change a verdict, a claim status or the investigation's status."""
        job, self._auth_job = self._auth_job, None
        if job is None:
            return
        timeout = getattr(self.settings, "media_authenticity_timeout_s", 120.0)
        result = job.result(timeout)
        if result is None:
            return
        investigation.media_authenticity = result
        for run in investigation.claim_runs:
            if run.report is not None:
                run.report.media_authenticity = result
        if result.status in authenticity_errors.FAILURE_STATES:
            investigation.warnings.append(result.status)

    def _finish(
        self,
        investigation: Investigation,
        status: InvestigationStatus,
        terminal_code: str | None,
    ) -> InvestigationResult:
        self._collect_authenticity(investigation)
        investigation.status = status
        investigation.terminal_code = terminal_code
        investigation.completed_at = self.clock() if self.clock is not None else investigation.created_at
        for run in investigation.claim_runs:
            investigation.warnings.extend(run.warnings)
        for run in investigation.claim_runs:
            if run.report is not None and run.report.social_source is not None:
                investigation.social_source = run.report.social_source      # the one with the verification counts
                break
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
    social = social_from_content(content)
    if social is not None:
        return "social_post" if social.first_party else "social_post_indirect"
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
