"""Numeric-first evidence localization: ParsedDocument -> ranked evidence candidates.

    chunk(doc) -> Passage[]                                   (pipeline/chunk.py)
        -> passages with numeric facts                        (numbers.extract_numeric_facts, at chunk time)
        -> best_numeric_hit per passage                       (numbers.match_numbers)
        -> groups: strong | compatible | fallback (no compatible number)
        -> score_context on strong + compatible only          (cheap: the numeric scan shrinks the set)
        -> rank: strong/compatible first by total, then a small explicit fallback set
        -> threshold: top passage is evidence only if context_score >= MIN_CONTEXT_SCORE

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
from sourceroot.localization.terms import claim_terms
from sourceroot.parsing.models import ParsedDocument
from sourceroot.pipeline.chunk import ChunkTrace, Passage, chunk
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


def _rank_key(item: tuple[Passage, NumericHit | None, float, float]) -> tuple:
    """Numeric candidates (strong AND compatible, ordered by total — the numeric weight already
    favours strong kinds) always precede no-number fallback passages. Ties: document order."""
    passage, hit, total, _ = item
    return (0 if hit is not None else 1, -total, passage.index)


def localize(
    doc: ParsedDocument,
    target: ClaimTarget,
    *,
    passages: list[Passage] | None = None,
    chunk_trace: ChunkTrace | None = None,
    top_k: int = DEFAULT_TOP_K,
    min_context: float = MIN_CONTEXT_SCORE,
    fallback_limit: int = FALLBACK_LIMIT,
) -> LocalizationResult:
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
    terms = claim_terms(target)
    terms_dump = {k: v for k, v in (("phenomenon", terms.phenomenon), ("population", terms.population),
                                    ("qualifier", terms.qualifier), ("geography", terms.geography),
                                    ("time_period", terms.time_period)) if v}
    if not terms.phenomenon:
        warnings.append("claim has no phenomenon terms after normalization; context scoring is weak")

    def finish(outcome: Outcome, ranked: list[RankedPassage], candidate_count: int, strong: int, compatible: int,
               fallback_shown: int, candidate_ids: list[str]) -> LocalizationResult:
        top = ranked[0] if ranked and ranked[0].passes_threshold else None
        trace = LocalizationTrace(
            document_hash=doc.sha256, chunk=chunk_trace, passages_with_numeric_facts=chunk_trace.passages_with_numeric_facts,
            numeric_compatible_count=candidate_count, strong_count=strong, compatible_count=compatible,
            fallback_shown=fallback_shown, candidate_ids=candidate_ids, claim_terms=terms_dump,
            min_context_score=min_context, top_passage_id=top.passage.id if top else None, outcome=outcome,
            reason_code=None if top else TARGET_NOT_FOUND_IN_SOURCE,
            duration_ms=(time.perf_counter() - started) * 1000.0, warnings=list(warnings),
        )
        return LocalizationResult(target=target, outcome=outcome, ranked=ranked, candidate_count=candidate_count,
                                  top=top, trace=trace, warnings=list(warnings))

    if not passages:
        warnings.append("document produced no passages")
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
        scored.append((p, hit, round(hit.weight + ctx.total, 4), ctx.total))
    candidate_count = len(scored)

    # --- explicit fallback: only when the numeric filter found nothing --------------------
    # Scoring every remaining passage would walk thousands of blocks on a long report
    # (the FAO PDF is ~4,500). Fallback exists for lost formatting / nearby context, and
    # is recorded in the trace; it can never pass the evidence threshold.
    fallback: list[tuple[Passage, NumericHit | None, float, float]] = []
    if candidate_count == 0 and fallback_limit > 0:
        for p in passages:
            ctx = score_context(terms, p.text, _passage_context(p), None)
            if ctx.total > 0:
                contexts[p.id] = ctx
                fallback.append((p, None, ctx.total, ctx.total))
        fallback.sort(key=_rank_key)
        fallback = fallback[:fallback_limit]
        if fallback:
            warnings.append(f"{len(fallback)} topic-relevant passage(s) without a compatible number shown as fallback")
        else:
            warnings.append("no compatible number and no topic-relevant fallback passage")

    ordered = sorted(scored, key=_rank_key) + fallback
    ranked: list[RankedPassage] = []
    for rank, (p, hit, total, ctx_total) in enumerate(ordered[:top_k], start=1):
        ctx = contexts[p.id]
        ranked.append(RankedPassage(
            rank=rank, passage=p, group="strong" if hit and hit.strong else "compatible" if hit else "fallback",
            total=total, numeric_score=hit.weight if hit else 0.0, context_score=ctx_total,
            components={"numeric_match": hit.weight if hit else 0.0, **ctx.components},
            numeric_match_kind=hit.kind if hit else None, transform_applied=hit.transform if hit else None,
            numeric_flags=hit.flags if hit else [], matched_fact=hit.fact if hit else None,
            matched_text_terms=ctx.matched_text_terms, matched_context_terms=ctx.matched_context_terms,
            near_terms=ctx.near_terms, passes_threshold=passes_threshold(hit, ctx, min_context=min_context),
        ))
    candidate_ids = [p.id for p, _, _, _ in sorted(scored, key=_rank_key)]

    if candidate_count == 0:
        outcome: Outcome = "no_numeric_candidates"
    elif ranked and ranked[0].passes_threshold:
        outcome = "evidence_found"
    else:
        outcome = "no_relevant_passage"
        best = ranked[0]
        warnings.append(f"best numeric candidate {best.passage.id} has context score {best.context_score:g} "
                        f"< {min_context:g}: same number is not the same evidence")
    return finish(outcome, ranked, candidate_count, strong, compatible, len(fallback), candidate_ids)
