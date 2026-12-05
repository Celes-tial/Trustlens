"""Numeric-first evidence localization: ParsedDocument -> ranked evidence candidates.

    chunk(doc) -> Passage[]                                   (pipeline/chunk.py)
        -> passages with numeric facts                        (numbers.extract_numeric_facts, at chunk time)
        -> best_numeric_hit per passage                       (numbers.match_numbers)
        -> groups: strong | compatible | fallback (no compatible number)
        -> score_context on strong + compatible only          (cheap: the numeric scan shrinks the set)
        -> context compatibility (localization/compat.py)      same SUBJECT as the claim, not just the same number
        -> rank: strong/compatible first by total, then a small explicit fallback set
        -> threshold: top passage is evidence only if context_score >= MIN_CONTEXT_SCORE
           AND it is context-compatible. An incompatible fallback passage is not shown at all.

Outcomes (never exceptions for normal no-evidence cases):
    evidence_found          top-ranked passage has a compatible number AND enough context
    no_relevant_passage     numeric candidates exist but none clears the context threshold
    no_numeric_candidates   passages exist, none has a compatible number
    no_passages             nothing to search

No verdict is produced here. `figure_confirmed` / `figure_mismatch` belong to the next stage.
"""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.contracts import ClaimTarget, NumericFact
from sourceroot.localization.scoring import (
    MIN_CONTEXT_SCORE,
    NumericHit,
    best_numeric_hit,
    passes_threshold,
    score_context,
)
from sourceroot.localization.compat import (
    SUPPORT_MIN_BASE_SCORE,
    Compat,
    LocalizationContext,
    assess,
    claim_anchors,
    document_scope,
)
from sourceroot.localization.terms import claim_terms
from sourceroot.parsing.models import ParsedDocument
from sourceroot.pipeline.chunk import ChunkTrace, Passage, chunk
from sourceroot.pipeline.quality import (
    PassageQualityResult,
    QualityExclusion,
    apply_quality_gate,
)
from sourceroot.reason_codes import TARGET_NOT_FOUND_IN_SOURCE

Group = Literal["strong", "compatible", "fallback"]
Outcome = Literal["evidence_found", "no_relevant_passage", "no_numeric_candidates", "no_passages"]

DEFAULT_TOP_K = 5
# How many no-number passages may appear (flagged) after the numeric candidates, and
# only when the numeric filter found nothing. They can never be evidence.
FALLBACK_LIMIT = 3


def _passage_context(passage: Passage) -> str | None:
    """Section / caption / column headers — context for scoring, never the quoted evidence.

    Table column headers also appear inside `passage.text` so `numbers.py` can read the
    statistic next to its label; they are repeated here so context_overlap still fires
    if a later caller quotes the raw row without headers.
    """
    bits = [passage.context]
    if passage.column_headers:
        bits.append(" | ".join(h for h in passage.column_headers if h))
    joined = " — ".join(b for b in bits if b)
    return joined or None


class RankedPassage(BaseModel):
    rank: int
    passage: Passage
    group: Group
    total: float
    numeric_score: float
    context_score: float
    components: dict[str, float]
    numeric_match_kind: str | None = None
    transform_applied: str | None = None
    numeric_flags: list[str] = Field(default_factory=list)
    matched_fact: NumericFact | None = None
    matched_text_terms: list[str] = Field(default_factory=list)
    matched_context_terms: list[str] = Field(default_factory=list)
    near_terms: list[str] = Field(default_factory=list)
    passes_threshold: bool
    quality_score: float = 1.0                  # 1.0 = no concern; lower = down-ranked by the guardrail
    quality_reason_codes: list[str] = Field(default_factory=list)
    # Context compatibility (localization/compat.py): is this passage about the claim's own subject?
    context_compatible: bool = True
    compat_reason_codes: list[str] = Field(default_factory=list)
    context_signals: dict[str, list[str]] = Field(default_factory=dict)


class LocalizationTrace(BaseModel):
    document_hash: str | None = None
    chunk: ChunkTrace
    passages_with_numeric_facts: int
    numeric_compatible_count: int
    strong_count: int
    compatible_count: int
    fallback_shown: int
    candidate_ids: list[str] = Field(default_factory=list)
    claim_terms: dict[str, list[str]] = Field(default_factory=dict)
    min_context_score: float
    top_passage_id: str | None = None
    outcome: Outcome
    reason_code: str | None = None
    duration_ms: float
    warnings: list[str] = Field(default_factory=list)
    quality_rejected: int = 0                   # passages removed by the evidence-quality guardrail
    quality_downranked: int = 0
    quality_exclusions: list[QualityExclusion] = Field(default_factory=list)
    compat_context_applied: bool = False        # the claim was underspecified and carried search context
    compat_rejected: int = 0                    # passages rejected for not being about the claim's subject
    compat_reason_counts: dict[str, int] = Field(default_factory=dict)
    compat_dropped_fallback: int = 0            # wrong-subject fallback passages never shown


class LocalizationResult(BaseModel):
    target: ClaimTarget
    outcome: Outcome
    ranked: list[RankedPassage]                 # top-k, numeric candidates first
    candidate_count: int                        # passages with a compatible number
    top: RankedPassage | None = None            # rank 1 ONLY if it passes the threshold
    trace: LocalizationTrace
    warnings: list[str] = Field(default_factory=list)

    @property
    def evidence_found(self) -> bool:
        return self.top is not None


def _rank_key(item: tuple[Passage, NumericHit | None, float, float], rejected: frozenset[str] = frozenset()) -> tuple:
    """Numeric candidates (strong AND compatible, ordered by total — the numeric weight already
    favours strong kinds) always precede no-number fallback passages. A passage rejected for context
    incompatibility sorts after every compatible one, so it can never sit at rank 1 and hide a real
    match. Ties: document order."""
    passage, hit, total, _ = item
    return (0 if hit is not None else 1, 1 if passage.id in rejected else 0, -total, passage.index)


def localize(
    doc: ParsedDocument,
    target: ClaimTarget,
    *,
    passages: list[Passage] | None = None,
    chunk_trace: ChunkTrace | None = None,
    top_k: int = DEFAULT_TOP_K,
    min_context: float = MIN_CONTEXT_SCORE,
    fallback_limit: int = FALLBACK_LIMIT,
    quality_gate: bool = True,
    context: LocalizationContext | None = None,
) -> LocalizationResult:
    """Rank passages for ``target``.

    ``context`` is the claim's search context reduced to term groups. It is a constraint only: an
    underspecified claim ("more than 500 people have died") must be supported by it, and is never
    rewritten by it. See ``localization/compat.py``.

    ``quality_gate`` runs the deterministic evidence-quality guardrail (pipeline/quality.py) over the
    passages first: boilerplate is removed before any numeric or context scoring, so a number or a claim
    term can never rescue it; soft concerns subtract a bounded penalty from the rank total only.
    ``quality_gate=False`` reproduces the pre-guardrail behaviour for before/after evaluation.
    """
    started = time.perf_counter()
    warnings: list[str] = []
    if passages is None:
        chunked = chunk(doc)
        passages, chunk_trace = chunked.passages, chunked.trace
    elif chunk_trace is None:
        from collections import Counter

        types = Counter(p.passage_type for p in passages)
        chunk_trace = ChunkTrace(
            document_hash=doc.sha256, block_count=len(doc.blocks), table_count=len(doc.tables),
            passage_count=len(passages), passage_types=dict(sorted(types.items())),
            passages_with_numeric_facts=sum(1 for p in passages if p.numeric_facts),
            numeric_fact_count=sum(len(p.numeric_facts) for p in passages), duration_ms=0.0,
        )
    gate = apply_quality_gate(passages) if quality_gate else None
    quality: dict[str, PassageQualityResult] = gate.results if gate is not None else {}
    raw_passage_count = len(passages)
    if gate is not None:
        passages = gate.kept
        summary = gate.summary()
        if summary:
            warnings.append(summary)

    def penalty(passage: Passage) -> float:
        result = quality.get(passage.id)
        return result.penalty if result is not None else 0.0

    terms = claim_terms(target)
    terms_dump = {k: v for k, v in (("phenomenon", terms.phenomenon), ("population", terms.population),
                                    ("qualifier", terms.qualifier), ("geography", terms.geography),
                                    ("time_period", terms.time_period)) if v}
    if not terms.phenomenon:
        warnings.append("claim has no phenomenon terms after normalization; context scoring is weak")

    anchors = claim_anchors(target, context)
    if context is not None and anchors.underspecified:
        context_applied = True
    else:
        context_applied = False
    compats: dict[str, Compat] = {}
    dropped = {"fallback": 0}
    doc_scope = document_scope(doc.title, (b.text for b in doc.blocks if b.kind == "heading"))

    def compat_for(p: Passage, hit: NumericHit | None) -> Compat:
        found = assess(anchors, context, text=p.text, scope=_passage_context(p), doc_scope=doc_scope,
                       has_numeric_hit=hit is not None)
        compats[p.id] = found
        return found

    def finish(outcome: Outcome, ranked: list[RankedPassage], candidate_count: int, strong: int, compatible: int,
               fallback_shown: int, candidate_ids: list[str]) -> LocalizationResult:
        top = ranked[0] if ranked and ranked[0].passes_threshold else None
        counts: dict[str, int] = {}
        for found in compats.values():
            for code in found.blocking:
                counts[code] = counts.get(code, 0) + 1
        trace = LocalizationTrace(
            document_hash=doc.sha256, chunk=chunk_trace, passages_with_numeric_facts=chunk_trace.passages_with_numeric_facts,
            numeric_compatible_count=candidate_count, strong_count=strong, compatible_count=compatible,
            fallback_shown=fallback_shown, candidate_ids=candidate_ids, claim_terms=terms_dump,
            min_context_score=min_context, top_passage_id=top.passage.id if top else None, outcome=outcome,
            reason_code=None if top else TARGET_NOT_FOUND_IN_SOURCE,
            duration_ms=(time.perf_counter() - started) * 1000.0, warnings=list(warnings),
            quality_rejected=len(gate.rejected) if gate is not None else 0,
            quality_downranked=gate.downranked if gate is not None else 0,
            quality_exclusions=gate.exclusions() if gate is not None else [],
            compat_context_applied=context_applied,
            compat_rejected=sum(1 for found in compats.values() if not found.ok),
            compat_reason_counts=dict(sorted(counts.items())),
            compat_dropped_fallback=dropped["fallback"],
        )
        return LocalizationResult(target=target, outcome=outcome, ranked=ranked, candidate_count=candidate_count,
                                  top=top, trace=trace, warnings=list(warnings))

    if not passages:
        warnings.append("document produced no passages" if raw_passage_count == 0
                        else "no usable passages remain after the evidence-quality guardrail")
        return finish("no_passages", [], 0, 0, 0, 0, [])

    # --- numeric-first filter: only passages with facts are matched ----------------------
    scored: list[tuple[Passage, NumericHit | None, float, float]] = []
    strong = compatible = 0
    hits: dict[str, NumericHit] = {}
    contexts = {}
    for p in passages:
        if not p.numeric_facts:
            continue
        hit = best_numeric_hit(target, p.numeric_facts)
        if hit is None:
            continue
        hits[p.id] = hit
        if hit.strong:
            strong += 1
        else:
            compatible += 1
        ctx = score_context(terms, p.text, _passage_context(p), hit)
        contexts[p.id] = ctx
        found = compat_for(p, hit)
        if found.support_bonus and ctx.total >= SUPPORT_MIN_BASE_SCORE:
            ctx.components["context_support"] = found.support_bonus
        scored.append((p, hit, round(hit.weight + ctx.total - penalty(p) - found.penalty, 4), ctx.total))
    candidate_count = len(scored)
    rejected_ids = frozenset(pid for pid, found in compats.items() if not found.ok)

    # --- explicit fallback: only when the numeric filter found nothing --------------------
    # Scoring every remaining passage would walk thousands of blocks on a long report
    # (the FAO PDF is ~4,500). Fallback exists for lost formatting / nearby context, and
    # is recorded in the trace; it can never pass the evidence threshold.
    fallback: list[tuple[Passage, NumericHit | None, float, float]] = []
    if candidate_count == 0 and fallback_limit > 0:
        for p in passages:
            ctx = score_context(terms, p.text, _passage_context(p), None)
            if ctx.total > 0:
                # No evidence is better than wrong evidence: a passage about another subject is not
                # shown as "nearby context" just because nothing better exists.
                found = compat_for(p, None)
                if not found.ok:
                    dropped["fallback"] += 1
                    continue
                contexts[p.id] = ctx
                fallback.append((p, None, round(ctx.total - penalty(p) - found.penalty, 4), ctx.total))
        fallback.sort(key=_rank_key)
        fallback = fallback[:fallback_limit]
        if fallback:
            warnings.append(f"{len(fallback)} topic-relevant passage(s) without a compatible number shown as fallback")
        else:
            warnings.append("no compatible number and no topic-relevant fallback passage")
        if dropped["fallback"]:
            warnings.append(f"{dropped['fallback']} fallback passage(s) about a different subject were not shown")

    def key(item: tuple[Passage, NumericHit | None, float, float]) -> tuple:
        return _rank_key(item, rejected_ids)

    ordered = sorted(scored, key=key) + fallback
    ranked: list[RankedPassage] = []
    for rank, (p, hit, total, ctx_total) in enumerate(ordered[:top_k], start=1):
        ctx = contexts[p.id]
        q = quality.get(p.id)
        found = compats[p.id]
        ranked.append(RankedPassage(
            rank=rank, passage=p, group="strong" if hit and hit.strong else "compatible" if hit else "fallback",
            total=total, numeric_score=hit.weight if hit else 0.0, context_score=ctx_total,
            components={"numeric_match": hit.weight if hit else 0.0, **ctx.components,
                        **({"quality_penalty": -penalty(p)} if penalty(p) else {})},
            numeric_match_kind=hit.kind if hit else None, transform_applied=hit.transform if hit else None,
            numeric_flags=hit.flags if hit else [], matched_fact=hit.fact if hit else None,
            matched_text_terms=ctx.matched_text_terms, matched_context_terms=ctx.matched_context_terms,
            near_terms=ctx.near_terms,
            passes_threshold=passes_threshold(hit, ctx, min_context=min_context) and found.ok,
            quality_score=q.score if q is not None else 1.0,
            quality_reason_codes=list(q.reason_codes) if q is not None else [],
            context_compatible=found.ok, compat_reason_codes=list(found.reasons),
            context_signals={k: list(v) for k, v in found.signals.items()},
        ))
    candidate_ids = [p.id for p, _, _, _ in sorted(scored, key=key)]

    if candidate_count == 0:
        outcome: Outcome = "no_numeric_candidates"
    elif ranked and ranked[0].passes_threshold:
        outcome = "evidence_found"
    else:
        outcome = "no_relevant_passage"
        best = ranked[0]
        if not best.context_compatible and best.context_score >= min_context:
            warnings.append(f"best numeric candidate {best.passage.id} matches the number but not the subject "
                            f"({', '.join(best.compat_reason_codes)}): same number is not the same evidence")
        else:
            warnings.append(f"best numeric candidate {best.passage.id} has context score {best.context_score:g} "
                            f"< {min_context:g}: same number is not the same evidence")
    return finish(outcome, ranked, candidate_count, strong, compatible, len(fallback), candidate_ids)
