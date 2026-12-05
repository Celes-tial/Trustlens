"""Adaptive evidence analysis: read the best evidence first, stop when it is enough.

This replaces "fetch every selected source, then send every surviving passage to the model" with one loop that
keeps the same gates (quality guardrail, context compatibility, the stance gate, quote verification, the scope
comparison, the verdict) and changes only the ORDER and the STOPPING:

    selected sources -> priority order (strongest likely source first; role and accessibility are weak inputs)
        -> fetch in that order, overlapped with reading (queued fetches are cancelled once the evidence suffices)
        -> for each source: rank its passages (deterministic, ``ranking.py``) and send the best one to the model;
           the next passage of the SAME source only while it has produced nothing usable (``adaptive_passages_per_source``),
           plus every passage whose figure disagrees on the same metric (that is the contradiction)
        -> after each stance: enough evidence? (``sufficiency.py``, rules A / B / C) -> stop, or go on to the next
        -> scope: read by the model only where plain checks find a group / place / period difference to settle
        -> every stance and scope read goes through the public artifact cache first (a hit is verified again)

Nothing is dropped silently. Every passage that was not sent to the model is recorded as skipped with a reason
(``not_needed:<rule>``, ``source_already_resolved``, ``per_source_limit`` or ``LLM_CALL_BUDGET_REACHED``), and a
source that was never fetched because the evidence was already sufficient is recorded the same way. Budgets are
per claim and count raw model requests; reaching one never turns into a stance, and the runner keeps the verdict
conservative.

The model labels one passage at a time and cannot decide independence or truth: independence comes from the
provenance graph, sufficiency from plain rules, and the verdict from ``verdict.decide_verdict``.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from sourceroot.cache.artifacts import (
    CONTENT_TTL_S,
    SCOPE_CACHE_VERSION,
    STANCE_CACHE_VERSION,
    ArtifactCache,
    code_fingerprint,
    stable_key,
)
from sourceroot.claims import AtomicClaim
from sourceroot.localization.compat import LocalizationContext
from sourceroot.pipeline.claim_signature import claim_signature
from sourceroot.pipeline.compare import (
    ClaimEvidenceComparison,
    SourceComparison,
    _compare_one,
    claim_target_for,
    select_candidates,
)
from sourceroot.pipeline.federated import FederatedSearchResult
from sourceroot.pipeline.ranking import PlannedSource, RankedEvidence, order_sources, rank_passages
from sourceroot.pipeline.scope import ScopeFacts, ScopeStatus, _problem, compare_scope, extract_scope
from sourceroot.pipeline.scope_gate import decide_scope_read
from sourceroot.pipeline.source_role import RoleAssessment, classify_source_role
from sourceroot.pipeline.stance import (
    _CIRCUIT_AFTER,
    _SCOPED_LABELS,
    _SKIP_SOURCE,
    LLM_STANCE_SCHEMA,
    AnalysisMetrics,
    EvidenceStance,
    LLMMetrics,
    LLMStanceOutput,
    SkippedPassage,
    StanceAnalysisResult,
    StanceFailure,
    _case_prompt,
    _classify_one,
    _guard,
    _has_claim_scope,
    _provenance_notes,
    _skip_reason,
    _status,
)
from sourceroot.pipeline.sufficiency import assess_stop
from sourceroot.services.llm import LLMError, LLMModelMissingError, LLMTimeoutError, LLMUnavailableError

BUDGET_REACHED = "LLM_CALL_BUDGET_REACHED"
_WS = re.compile(r"\s+")


class LLMBudgetReached(LLMError):
    """Raised by the budget guard instead of making a model request. Never a stance, never a verdict input."""


# --- versions ---------------------------------------------------------------------------------------

def stance_prompt_version() -> str:
    """Changes whenever the stance prompt, schema or its validation code changes."""
    from sourceroot.services.prompts import STANCE_REPAIR_TEMPLATE, STANCE_SYSTEM_PROMPT, STANCE_USER_TEMPLATE

    text = "\x00".join([STANCE_SYSTEM_PROMPT, STANCE_USER_TEMPLATE, STANCE_REPAIR_TEMPLATE,
                        json.dumps(LLM_STANCE_SCHEMA, sort_keys=True)])
    return hashlib.sha256(text.encode()).hexdigest()[:12] + code_fingerprint("sourceroot.pipeline.stance")


def scope_prompt_version() -> str:
    return code_fingerprint("sourceroot.services.scope_prompts", "sourceroot.pipeline.scope")


def model_identity(client: Any) -> str | None:
    """A string naming the model, its digest and every sampling parameter, or None when the client cannot say.
    Without one nothing is cached: a result is never reused for a model that cannot be told apart."""
    getter = getattr(client, "cache_identity", None)
    if not callable(getter):
        return None
    try:
        identity = getter()
    except Exception:                                       # noqa: BLE001
        return None
    if not identity:
        return None
    return json.dumps(identity, sort_keys=True, default=str)


# --- budget guard -----------------------------------------------------------------------------------

class _Budget:
    def __init__(self, stance_limit: int, scope_limit: int) -> None:
        self.limits = {"stance": max(1, int(stance_limit)), "scope": max(0, int(scope_limit))}
        self.used = Counter()
        self._lock = threading.Lock()

    def take(self, kind: str) -> bool:
        with self._lock:
            if self.used[kind] >= self.limits[kind]:
                return False
            self.used[kind] += 1
            return True

    def remaining(self, kind: str) -> int:
        return self.limits[kind] - self.used[kind]


class _GuardedClient:
    """Counts one kind of raw request and refuses the one past its limit."""

    def __init__(self, inner: Any, budget: _Budget, kind: str) -> None:
        self._inner, self._budget, self._kind = inner, budget, kind
        self.refused = False

    def __getattr__(self, item: str) -> Any:
        return getattr(self._inner, item)

    def chat_json(self, system, user, json_schema, *, num_predict=None):
        if not self._budget.take(self._kind):
            self.refused = True
            raise LLMBudgetReached(f"{BUDGET_REACHED}: no {self._kind} requests left for this claim")
        return self._inner.chat_json(system, user, json_schema, num_predict=num_predict)


# --- cache helpers ----------------------------------------------------------------------------------

def _text_hash(text: str) -> str:
    return hashlib.sha256(_WS.sub(" ", text).strip().encode("utf-8", "replace")).hexdigest()


def _claim_identity(claim: AtomicClaim) -> str:
    """The canonical signature when it is complete; otherwise the claim's exact wording and fields (a stance is
    then shared only with the identical claim, never with a merely similar one)."""
    signature = claim_signature(claim)
    if signature.complete:
        return f"sig:{signature.digest}"
    exact = "|".join([claim.claim_type, claim.normalized_text or claim.source_text, claim.phenomenon or "",
                      claim.population or "", claim.geography or "", claim.timeframe or "",
                      claim.attribution or "", claim.qualifier or ""])
    return f"text:{_text_hash(exact)}"


_STANCE_FIELDS = ("stance", "confidence", "rationale", "grounded_facts", "evidence_quote", "attributed_to",
                  "review_flags", "numeric_relationship", "warnings", "classifier", "model")


class AdaptiveAnalyzer:
    def __init__(
        self,
        claim: AtomicClaim,
        result: FederatedSearchResult,
        fetcher: Any,
        client: Any,
        *,
        graph: Any = None,
        settings: Any = None,
        cache: ArtifactCache | None = None,
        max_sources: int = 3,
        isolate: bool | None = None,
        fetch_workers: int = 1,
        search_context: object | None = None,
        top_k: int = 5,
    ) -> None:
        self.claim, self.result, self.fetcher, self.client = claim, result, fetcher, client
        self.graph, self.settings = graph, settings
        self.cache = cache if cache is not None and cache.enabled else None
        self.max_sources, self.isolate, self.fetch_workers = max_sources, isolate, max(1, int(fetch_workers))
        self.search_context, self.top_k = search_context, top_k
        s = settings
        self.per_source = max(1, int(getattr(s, "adaptive_passages_per_source", 2)))
        # Same switch as the plain stance path: claims with no number get their top shared-word passages read.
        self.text_passages = int(getattr(s, "stance_text_passages", 2)) if getattr(s, "stance_text_evidence", False) else 0
        self.scope_on = bool(getattr(s, "llm_scope_enabled", False))
        self.scope_conditional = bool(getattr(s, "scope_conditional_enabled", True))
        self.neutral = int(getattr(s, "search_neutral_queries", 0)) > 0
        self.max_attempts = int(getattr(getattr(client, "settings", None), "llm_max_attempts", 2))
        self.budget = _Budget(getattr(s, "llm_max_stance_calls_per_claim", 8), getattr(s, "llm_max_scope_calls_per_claim", 4))
        self.stance_client = _GuardedClient(client, self.budget, "stance")
        self.scope_client = _GuardedClient(client, self.budget, "scope")
        identity = model_identity(client) if self.cache is not None else None
        self._stance_ns = stable_key(STANCE_CACHE_VERSION, identity, stance_prompt_version()) if identity else None
        self._scope_ns = stable_key(SCOPE_CACHE_VERSION, identity, scope_prompt_version()) if identity else None
        self.claim_identity = _claim_identity(claim)
        self.metrics = LLMMetrics()
        self.perf = AnalysisMetrics()
        self.rows: list[EvidenceStance] = []
        self.skipped: list[SkippedPassage] = []
        self.failures: list[StanceFailure] = []
        self.roles: dict[str, RoleAssessment] = {}
        self.claim_scope: ScopeFacts | None = None
        self.claim_scope_status: ScopeStatus = "not_run"
        self._claim_scope_live = True
        self.consecutive_infra = 0
        self.opened_by: str | None = None
        self.classifiable = 0
        self.scope_live = self.scope_on
        self.stop_rule: str | None = None
        self.budget_hit = False
        self.scope_budget_hit = False

    # ------------------------------------------------------------------------------------------ run

    def run(self) -> tuple[ClaimEvidenceComparison, StanceAnalysisResult]:
        wall = time.perf_counter()
        claim, result = self.claim, self.result
        available = result.final_candidates
        chosen = select_candidates(result, max_sources=self.max_sources, challenge_slot=self.neutral)
        warnings: list[str] = []
        if not available:
            warnings.append("no ranked candidates to compare")
        elif len(chosen) < len({c.document.canonical_key for c in available}):
            warnings.append(f"compared {len(chosen)} of {len(available)} ranked candidates")
        planned = order_sources(chosen, graph=self.graph, cache=self.cache)
        for item in planned:
            self.roles[item.candidate.document.canonical_key] = item.role
        challenge = set(getattr(result, "challenge_keys", ()) or ())
        context = LocalizationContext.from_search_context(self.search_context)
        semantic = bool(getattr(self.settings, "semantic_localization_enabled", True))
        marks: list[dict[str, float]] = [{} for _ in planned]
        original_rank = {item.candidate.document.canonical_key: i + 1 for i, item in enumerate(
            sorted(planned, key=lambda p: p.original_rank))}
        compared: list[SourceComparison] = []

        pool = ThreadPoolExecutor(max_workers=self.fetch_workers, thread_name_prefix="trustlens-fetch") if planned else None
        futures: dict[int, Future] = {}

        def submit(index: int) -> None:
            item = planned[index]
            futures[index] = pool.submit(
                _compare_one, claim, item.candidate, self.fetcher,
                selection_rank=original_rank[item.candidate.document.canonical_key], isolate=self.isolate,
                top_k=self.top_k, marks=marks[index], context=context, cache=self.cache, semantic=semantic,
            )

        # Fetching runs a bounded window ahead of reading (the window is the fetch concurrency), so a fetch
        # overlaps the model reading the previous source, but a source far down the list is never fetched once the
        # evidence already suffices.
        window = self.fetch_workers
        try:
            for index in range(min(window, len(planned))):
                submit(index)
            for index, item in enumerate(planned):
                if self.stop_rule is not None or self.budget_hit:
                    break
                source = futures[index].result()            # an unexpected error fails the investigation, as before
                ahead = index + window
                if ahead < len(planned):
                    submit(ahead)
                compared.append(source)
                self._read_source(source, item, planned[index + 1:], challenge)
        finally:
            if pool is not None:
                for future in futures.values():
                    future.cancel()                         # a queued fetch that is no longer needed never starts
                pool.shutdown(wait=False, cancel_futures=True)
        self.perf.sources_not_fetched_early_stop = len(planned) - len(futures)

        loaded = {s.canonical_key for s in compared}
        for item in planned:
            key = item.candidate.document.canonical_key
            if key not in loaded:      # selected but never read: recorded, not silently dropped
                self.skipped.append(SkippedPassage(
                    source_id=key,
                    reason=f"not_needed:{self.stop_rule}" if self.stop_rule else BUDGET_REACHED,
                ))
        compared.sort(key=lambda s: s.selection_rank)
        target = claim_target_for(claim)
        for done in compared:
            if done.status in _SKIP_SOURCE and not done.passages:
                self.skipped.append(SkippedPassage(source_id=done.canonical_key, reason=done.status))
            elif not done.passages:
                self.skipped.append(SkippedPassage(source_id=done.canonical_key, reason=done.status or "no_passage"))

        counts: dict[str, int] = {}
        for row in self.rows:
            counts[row.stance] = counts.get(row.stance, 0) + 1
        metrics = self.metrics
        metrics.stance_counts = dict(counts)
        metrics.evidence_items_analyzed = len(self.rows)
        perf = self.perf
        perf.early_stop_reason = self.stop_rule or (BUDGET_REACHED if self.budget_hit else None)
        perf.budget_reached = self.budget_hit or self.scope_budget_hit
        perf.stance_calls = self.budget.used["stance"]
        perf.scope_calls = self.budget.used["scope"]
        perf.sources_selected = len(planned)
        perf.sources_fetched = sum(1 for m in marks if m.get("fetched"))
        perf.fetch_ms = sum(m.get("fetch_ms", 0.0) for m in marks)
        perf.parse_ms = sum(m.get("parse_ms", 0.0) for m in marks)
        perf.localization_ms = sum(m.get("localize_ms", 0.0) for m in marks)
        perf.llm_scope_ms = metrics.scope_total_ms
        perf.llm_stance_ms = max(0.0, metrics.llm_total_ms - metrics.scope_total_ms)
        perf.total_ms = (time.perf_counter() - wall) * 1000.0
        comparison = ClaimEvidenceComparison(
            claim_type=claim.claim_type,
            claim_text=claim.normalized_text or claim.source_text,
            has_claim_target=target is not None,
            sources_available=len(available),
            sources_selected=len(chosen),
            sources=compared,
            warnings=warnings,
        )
        stance = StanceAnalysisResult(
            claim_id=str(claim.artifact_id),
            classifications=self.rows,
            skipped_passages=self.skipped,
            failures=self.failures,
            warnings=list(warnings),
            status=_status(self.rows, self.failures, self.classifiable),
            stance_counts=counts,
            claim_scope=self.claim_scope,
            claim_scope_status=self.claim_scope_status,
            metrics=metrics,
            perf=perf,
        )
        return comparison, stance

    # ------------------------------------------------------------------------------- one source

    def _read_source(
        self, source: SourceComparison, item: PlannedSource, later: list[PlannedSource], challenge: set[str],
    ) -> None:
        claim = self.claim
        key = source.canonical_key
        if source.status in _SKIP_SOURCE and not source.passages:
            return
        seen = frozenset(s.source_id for s in self.rows)
        ranked = rank_passages(
            claim, source, role=item.role, access=item.access, candidate=item.candidate, graph=self.graph,
            seen_origins=seen, freshness=getattr(self.cache, "freshness", "standard"), text_passages=self.text_passages,
        )
        eligible = {r.passage.passage_id for r in ranked}
        for passage in source.passages:
            if passage.passage_id in eligible:
                continue
            reason = _skip_reason(source, passage, claim, text_passages=self.text_passages)
            self.skipped.append(SkippedPassage(source_id=key, passage_id=passage.passage_id, reason=reason or "not_ranked"))
        self.perf.evidence_passages_considered += len(ranked)
        analyzed, usable = 0, False
        for position, entry in enumerate(ranked):
            if self.stop_rule is not None or self.budget_hit:
                self._skip_rest(key, ranked[position:])
                return
            if not entry.contradiction_signal and (usable or analyzed >= self.per_source):
                self.skipped.append(SkippedPassage(
                    source_id=key, passage_id=entry.passage.passage_id,
                    reason="source_already_resolved" if usable else "per_source_limit",
                ))
                self.perf.stance_calls_saved += 1
                continue
            outcome = self._analyze(source, item, entry)
            if outcome == "budget":
                self._skip_rest(key, ranked[position + 1:], reason=BUDGET_REACHED)
                return
            if outcome == "circuit":
                self._skip_rest(key, ranked[position + 1:], reason="model_unavailable")
                return
            analyzed += 1
            if isinstance(outcome, EvidenceStance) and outcome.stance in ("supports", "contradicts", "repeats", "contextual"):
                usable = True
            pending_signals = sum(1 for later_entry in ranked[position + 1:] if later_entry.contradiction_signal)
            decision = assess_stop(
                self.rows, graph=self.graph, roles=self.roles,
                pending_primary=sum(1 for p in later if p.role.primary_class),
                pending_challenge=sum(1 for p in later if p.candidate.document.canonical_key in challenge),
                pending_contradiction_signals=pending_signals,
            )
            if decision.sufficient:
                self.stop_rule = decision.rule
                self._skip_rest(key, ranked[position + 1:])
                return

    def _skip_rest(self, key: str, rest: list[RankedEvidence], reason: str | None = None) -> None:
        label = reason or (f"not_needed:{self.stop_rule}" if self.stop_rule else BUDGET_REACHED)
        for entry in rest:
            self.skipped.append(SkippedPassage(source_id=key, passage_id=entry.passage.passage_id, reason=label))
            self.perf.stance_calls_saved += 1

    # ------------------------------------------------------------------------------ one passage

    def _analyze(self, source: SourceComparison, item: PlannedSource, entry: RankedEvidence):
        """The stance for one passage: from the cache, or from the model. Returns the EvidenceStance, a
        StanceFailure, or the strings "budget" / "circuit"."""
        claim, passage = self.claim, entry.passage
        # the role of a source can depend on what its evidence passage says ("according to ...")
        self.roles[source.canonical_key] = classify_source_role(
            item.candidate, graph=self.graph, passage_text=passage.text,
        )
        self.classifiable += 1
        if self.opened_by is not None:
            self.failures.append(StanceFailure(
                source_id=source.canonical_key, passage_id=passage.passage_id,
                error=f"{self.opened_by}: not attempted; the model already failed for this claim",
            ))
            return "circuit"
        cached = self._stance_from_cache(source, passage)
        if cached is not None:
            self.perf.stance_calls_saved += 1
            self.rows.append(cached)
            self.consecutive_infra = 0
            self._scope_step(cached)
            return cached
        if self.budget.remaining("stance") < 1:
            self._budget_stop()
            return "budget"
        self.perf.evidence_passages_sent_to_llm += 1
        outcome = _classify_one(
            claim, source, passage, self.stance_client, self.graph, max_attempts=self.max_attempts,
            metrics=self.metrics,
        )
        if isinstance(outcome, StanceFailure):
            if outcome.error.startswith("LLMBudgetReached"):
                # the guard refused it, so it was not a request (a refusal can only be a repair attempt)
                self.metrics.llm_call_count = max(0, self.metrics.llm_call_count - 1)
                self.metrics.llm_retry_count = max(0, self.metrics.llm_retry_count - 1)
                self.perf.evidence_passages_sent_to_llm -= 1
                self._budget_stop()
                return "budget"
            self.failures.append(outcome)
            kind = outcome.error.split(":", 1)[0]
            if kind == "LLMTimeoutError":
                self.consecutive_infra += 1
                if self.consecutive_infra >= _CIRCUIT_AFTER:
                    self.opened_by = kind
                    self.metrics.circuit_open = True
            else:
                self.consecutive_infra = 0
            return outcome
        self.consecutive_infra = 0
        self.rows.append(outcome)
        self._stance_to_cache(source, passage, outcome)
        self._scope_step(outcome)
        return outcome

    def _budget_stop(self) -> None:
        self.budget_hit = True

    # ----------------------------------------------------------------------------- stance cache

    def _stance_key(self, source: SourceComparison, passage) -> str | None:
        if self._stance_ns is None:
            return None
        return stable_key(
            self._stance_ns, self.claim_identity, _text_hash(passage.text),
            _text_hash(_provenance_notes(self.graph, source.canonical_key)),
        )

    def _stance_from_cache(self, source: SourceComparison, passage) -> EvidenceStance | None:
        key = self._stance_key(source, passage)
        if key is None or self.cache is None:
            return None
        hit = self.cache.get("stance", key)
        if not isinstance(hit, dict):
            return None
        try:
            claim = self.claim
            output = LLMStanceOutput(
                evidence_quote=hit.get("evidence_quote"), attributed_to=hit.get("attributed_to"),
                stance=hit["stance"], confidence=hit["confidence"], rationale=hit["rationale"],
                grounded_facts=list(hit.get("grounded_facts", [])),
            )
            _case, relation, quote = _case_prompt(claim, source, passage, self.graph)
            if _guard(output, claim, passage.text, relation, quote) is not None:
                return None                                  # quote verification is repeated on every hit
            claim_id = str(claim.artifact_id)
            data = {name: hit.get(name) for name in _STANCE_FIELDS if name in hit}
            data["warnings"] = list(data.get("warnings") or [])
            data["review_flags"] = list(data.get("review_flags") or [])
            data["grounded_facts"] = list(data.get("grounded_facts") or [])
            return EvidenceStance(
                stance_id=f"{claim_id}|{source.canonical_key}|{passage.passage_id}",
                claim_id=claim_id, source_id=source.canonical_key, passage_id=passage.passage_id,
                passage_text=passage.text, **data,
            )
        except Exception:                                    # noqa: BLE001 - an unreadable entry is a miss
            return None

    def _stance_to_cache(self, source: SourceComparison, passage, row: EvidenceStance) -> None:
        key = self._stance_key(source, passage)
        if key is None or self.cache is None:
            return
        self.cache.put("stance", key, {name: getattr(row, name) for name in _STANCE_FIELDS}, ttl_s=CONTENT_TTL_S)

    # ---------------------------------------------------------------------------------- scope

    def _count_scope_skip(self, reason: str) -> None:
        self.perf.scope_skip_reasons[reason] = self.perf.scope_skip_reasons.get(reason, 0) + 1

    def _scope_step(self, row: EvidenceStance) -> None:
        claim = self.claim
        if row.stance not in _SCOPED_LABELS:
            return
        if not self.scope_on:
            row.scope_skipped_reason = "scope_disabled"
        else:
            decision = decide_scope_read(claim, row.passage_text, row.evidence_quote) if self.scope_conditional else None
            if decision is not None and not decision.call:
                row.scope_skipped_reason = decision.skipped_reason
                self.perf.scope_calls_saved += 1
                self._count_scope_skip(decision.skipped_reason or "skipped")
            elif not self.scope_live:
                row.scope_skipped_reason = "scope_model_unavailable"
            else:
                self._read_scope(row)
        row.scope_changes = compare_scope(
            claim, row.passage_text, evidence_quote=row.evidence_quote,
            claim_scope=self.claim_scope, passage_scope=row.evidence_scope, wording=bool(row.evidence_quote),
        )

    def _scope_attempt(self, info: dict[str, Any]) -> None:
        exc = info.get("exception")
        if exc is not None:
            if isinstance(exc, LLMBudgetReached):
                return
            self.metrics.llm_call_count += 1
            self.metrics.scope_call_count += 1
            if isinstance(exc, LLMTimeoutError):
                self.metrics.llm_timeout_count += 1
            elif isinstance(exc, (LLMUnavailableError, LLMModelMissingError)):
                self.metrics.llm_unavailable_count += 1
            return
        self.metrics.record(info["attempt"], info.get("error"), info.get("latency_ms", 0.0), scope=True)

    def _scope_cached(self, text: str, kind: str) -> ScopeFacts | None:
        if self._scope_ns is None or self.cache is None:
            return None
        hit = self.cache.get("scope", stable_key(self._scope_ns, kind, _text_hash(text)))
        if not isinstance(hit, dict):
            return None
        try:
            facts = ScopeFacts.model_validate(hit)
        except Exception:                                    # noqa: BLE001
            return None
        return facts if _problem(facts, text) is None else None      # verbatim check, repeated on every hit

    def _scope_store(self, text: str, kind: str, facts: ScopeFacts) -> None:
        if self._scope_ns is not None and self.cache is not None:
            self.cache.put("scope", stable_key(self._scope_ns, kind, _text_hash(text)), facts.model_dump(),
                           ttl_s=CONTENT_TTL_S)

    def _extract(self, text: str, kind: str):
        """(facts | None, infrastructure failed, budget refused, from cache)"""
        cached = self._scope_cached(text, kind)
        if cached is not None:
            self.perf.scope_calls_saved += 1
            return cached, False, False, True
        if self.budget.remaining("scope") < 1:
            return None, False, True, False
        result = extract_scope(text, kind, self.scope_client, max_attempts=self.max_attempts,
                               on_attempt=self._scope_attempt)
        if result.facts is not None:
            self._scope_store(text, kind, result.facts)
            return result.facts, False, False, False
        refused = self.scope_client.refused
        return None, result.infrastructure and not refused, refused, False

    def _read_scope(self, row: EvidenceStance) -> None:
        claim = self.claim
        if self.claim_scope_status == "not_run":
            facts, infra, refused, _hit = self._extract(claim.normalized_text or claim.source_text, "claim")
            if refused:
                row.scope_skipped_reason = BUDGET_REACHED
                self.scope_budget_hit = True
                self._count_scope_skip(BUDGET_REACHED)
                return
            if facts is not None:
                self.claim_scope, self.claim_scope_status = facts, "ok"
            else:
                self.claim_scope_status = "failed"
                self.metrics.scope_failure_count += 1
                if infra:
                    self.scope_live = False
        if not self.scope_live or not _has_claim_scope(claim, self.claim_scope):
            row.scope_skipped_reason = "scope_model_unavailable" if not self.scope_live else "no_claim_scope"
            return
        facts, infra, refused, _hit = self._extract(row.passage_text, "passage")
        if refused:
            row.scope_skipped_reason = BUDGET_REACHED
            self.scope_budget_hit = True
            self._count_scope_skip(BUDGET_REACHED)
            return
        if facts is not None:
            row.evidence_scope, row.scope_status = facts, "ok"
        else:
            row.scope_status = "failed"
            self.metrics.scope_failure_count += 1
            if infra:
                self.scope_live = False


def analyze_claim(
    claim: AtomicClaim,
    result: FederatedSearchResult,
    fetcher: Any,
    client: Any,
    **kwargs: Any,
) -> tuple[ClaimEvidenceComparison, StanceAnalysisResult]:
    """Compare and classify one claim adaptively. See the module docstring."""
    return AdaptiveAnalyzer(claim, result, fetcher, client, **kwargs).run()
