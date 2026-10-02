"""Claim-to-evidence comparison: ranked sources to passages. No verdict.

    AtomicClaim
        -> FederatedSearchResult.final_candidates   (existing rank order)
        -> a bounded selection
        -> acquire, then parse, then localize

A statistical claim uses the existing numeric-first localizer. A claim with no
number is matched by shared terms only. Those passages stay below the evidence
threshold. This module does not say a claim is supported, contradicted, or
confirmed, and it does not search or expand again.

Network access happens only inside the injected fetcher. One source that cannot
be fetched or parsed is recorded and the next selected source is still tried.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.claims import AtomicClaim
from sourceroot.contracts import RetrievalCandidate
from sourceroot.localization.terms import overlap, tokenize
from sourceroot.parsing import parse
from sourceroot.parsing.models import ParseFailure, ParsedDocument
from sourceroot.pipeline.acquire import acquire
from sourceroot.pipeline.chunk import chunk
from sourceroot.pipeline.federated import FederatedSearchResult
from sourceroot.pipeline.localize import DEFAULT_TOP_K, RankedPassage, localize
from sourceroot.pipeline.query import content_terms
from sourceroot.pipeline.router import claim_target_for
from sourceroot.services.fetch import Fetcher

DEFAULT_MAX_SOURCES = 3

ComparisonStatus = Literal[
    "localized",
    "no_relevant_passage",
    "no_numeric_candidates",
    "no_passages",
    "term_overlap",
    "no_text_overlap",
    "fetch_failed",
    "parse_failed",
]


class ComparedPassage(BaseModel):
    """One passage the existing localizer or the term overlap step returned."""

    passage_id: str
    text: str
    page: int | None = None
    section: str | None = None
    rank: int
    group: str
    numeric_match_kind: str | None = None
    context_score: float = 0.0
    passes_threshold: bool = False
    matched_terms: list[str] = Field(default_factory=list)


class SourceComparison(BaseModel):
    """What happened for one selected source. Status is a pipeline outcome, not a verdict."""

    canonical_key: str
    title: str | None = None
    url: str
    found_by: list[str] = Field(default_factory=list)
    selection_rank: int
    status: ComparisonStatus
    fetch_reason_code: str | None = None
    parse_reason_code: str | None = None
    localization_outcome: str | None = None
    content_hash: str | None = None
    passages: list[ComparedPassage] = Field(default_factory=list)


class ClaimEvidenceComparison(BaseModel):
    """Passages located for one claim. There is no verdict field."""

    claim_type: str
    claim_text: str
    has_claim_target: bool
    sources_available: int
    sources_selected: int
    sources: list[SourceComparison] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def select_candidates(
    result: FederatedSearchResult, *, max_sources: int = DEFAULT_MAX_SOURCES
) -> list[RetrievalCandidate]:
    """Ranked final candidates, already deduped by the search, capped and de-duplicated again by key."""
    if max_sources < 1:
        return []
    chosen: list[RetrievalCandidate] = []
    seen: set[str] = set()
    for candidate in result.final_candidates:
        key = candidate.document.canonical_key
        if key in seen:
            continue
        seen.add(key)
        chosen.append(candidate)
        if len(chosen) >= max_sources:
            break
    return chosen


def _found_by(candidate: RetrievalCandidate) -> list[str]:
    return list(candidate.found_by) if candidate.found_by else [candidate.provider]


def _from_ranked(item: RankedPassage) -> ComparedPassage:
    passage = item.passage
    return ComparedPassage(
        passage_id=passage.id,
        text=passage.text,
        page=passage.page,
        section=passage.section,
        rank=item.rank,
        group=item.group,
        numeric_match_kind=item.numeric_match_kind,
        context_score=item.context_score,
        passes_threshold=item.passes_threshold,
        matched_terms=list(item.matched_text_terms),
    )


def _term_passages(doc: ParsedDocument, claim: AtomicClaim, *, top_k: int) -> list[ComparedPassage]:
    """Shared-term passages for a claim that has no number. None of them pass the evidence threshold."""
    terms = content_terms(claim.phenomenon) or content_terms(claim.normalized_text or claim.source_text)
    scored: list[tuple[float, int, ComparedPassage]] = []
    for passage in chunk(doc).passages:
        fraction, matched = overlap(terms, tokenize(passage.text))
        if not matched:
            continue
        scored.append((
            fraction,
            passage.index,
            ComparedPassage(
                passage_id=passage.id,
                text=passage.text,
                page=passage.page,
                section=passage.section,
                rank=0,
                group="term_overlap",
                context_score=fraction,
                passes_threshold=False,
                matched_terms=matched,
            ),
        ))
    scored.sort(key=lambda item: (-item[0], item[1]))
    out: list[ComparedPassage] = []
    for rank, (_, _, passage) in enumerate(scored[:top_k], start=1):
        out.append(passage.model_copy(update={"rank": rank}))
    return out


def _compare_one(
    claim: AtomicClaim,
    candidate: RetrievalCandidate,
    fetcher: Fetcher,
    *,
    selection_rank: int,
    isolate: bool | None,
    top_k: int,
) -> SourceComparison:
    found = _found_by(candidate)
    base = dict(
        canonical_key=candidate.document.canonical_key,
        title=candidate.document.title,
        url=candidate.document.url,
        found_by=found,
        selection_rank=selection_rank,
    )
    acquired = acquire(candidate, fetcher)
    if not acquired.ok or acquired.fetch is None:
        return SourceComparison(
            **base,
            status="fetch_failed",
            fetch_reason_code=acquired.reason_code,
        )
    fetched_url = acquired.selected.url if acquired.selected is not None else candidate.document.url
    base["url"] = fetched_url
    content_hash = acquired.fetch.sha256
    parsed = parse(acquired.fetch, isolate=isolate)
    if isinstance(parsed, ParseFailure):
        return SourceComparison(
            **base,
            status="parse_failed",
            parse_reason_code=parsed.reason_code,
            content_hash=content_hash,
        )
    target = claim_target_for(claim)
    if target is None:
        passages = _term_passages(parsed, claim, top_k=top_k)
        return SourceComparison(
            **base,
            status="term_overlap" if passages else "no_text_overlap",
            content_hash=content_hash,
            passages=passages,
        )
    located = localize(parsed, target, top_k=top_k)
    status: ComparisonStatus = located.outcome if located.outcome != "evidence_found" else "localized"
    return SourceComparison(
        **base,
        status=status,
        localization_outcome=located.outcome,
        content_hash=content_hash,
        passages=[_from_ranked(item) for item in located.ranked],
    )


def compare_claim(
    claim: AtomicClaim,
    result: FederatedSearchResult,
    fetcher: Fetcher,
    *,
    max_sources: int = DEFAULT_MAX_SOURCES,
    isolate: bool | None = None,
    top_k: int = DEFAULT_TOP_K,
) -> ClaimEvidenceComparison:
    """Locate passages for ``claim`` in a bounded slice of ``result.final_candidates``.

    Does not re-rank, expand, or decide whether the claim is true.
    """
    available = result.final_candidates
    chosen = select_candidates(result, max_sources=max_sources)
    warnings: list[str] = []
    if not available:
        warnings.append("no ranked candidates to compare")
    elif len(chosen) < len({c.document.canonical_key for c in available}):
        warnings.append(f"compared {len(chosen)} of {len(available)} ranked candidates")
    sources = [
        _compare_one(claim, candidate, fetcher, selection_rank=i, isolate=isolate, top_k=top_k)
        for i, candidate in enumerate(chosen, start=1)
    ]
    target = claim_target_for(claim)
    return ClaimEvidenceComparison(
        claim_type=claim.claim_type,
        claim_text=claim.normalized_text or claim.source_text,
        has_claim_target=target is not None,
        sources_available=len(available),
        sources_selected=len(chosen),
        sources=sources,
        warnings=warnings,
    )
