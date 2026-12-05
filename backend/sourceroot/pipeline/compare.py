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

import time
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.cache.artifacts import (
    CONTENT_TTL_S,
    LOCALIZATION_CACHE_VERSION,
    PARSE_CACHE_VERSION,
    ArtifactCache,
    code_fingerprint,
    stable_key,
)
from sourceroot.claims import AtomicClaim
from sourceroot.contracts import RetrievalCandidate
from sourceroot.localization.compat import LocalizationContext
from sourceroot.localization.terms import overlap, tokenize
from sourceroot.parsing import parse
from sourceroot.parsing.models import ParseFailure, ParsedDocument
from sourceroot.pipeline.acquire import acquire
from sourceroot.pipeline.chunk import chunk
from sourceroot.pipeline.federated import FederatedSearchResult
from sourceroot.pipeline.localize import DEFAULT_TOP_K, RankedPassage, localize
from sourceroot.pipeline.quality import QualityExclusion, apply_quality_gate
from sourceroot.pipeline.query import content_terms
from sourceroot.pipeline.router import claim_target_for
from sourceroot.pipeline.search_exec import bounded_map
from sourceroot.pipeline.timing import ComparisonTiming, log_timing, stopwatch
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
    passage_type: str | None = None             # lets the stance gate re-check quality the same way
    quality_score: float | None = None          # evidence-quality guardrail; None = not assessed
    quality_reason_codes: list[str] = Field(default_factory=list)
    # Context compatibility (localization/compat.py). None = not assessed (older runs, term-overlap passages).
    context_compatible: bool | None = None
    compat_reason_codes: list[str] = Field(default_factory=list)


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
    quality_excluded: list[QualityExclusion] = Field(default_factory=list)   # boilerplate removed before ranking


class ClaimEvidenceComparison(BaseModel):
    """Passages located for one claim. There is no verdict field."""

    claim_type: str
    claim_text: str
    has_claim_target: bool
    sources_available: int
    sources_selected: int
    sources: list[SourceComparison] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Internal stage timing: logged and readable in-process, excluded from every dump (see federated).
    timing: ComparisonTiming | None = Field(default=None, exclude=True)


# How many further ranked sources may be tried when some of the first ones cannot be fetched.
BACKFILL_MAX = 5


def _LOCALIZATION_CODE() -> str:
    return code_fingerprint(
        "sourceroot.pipeline.localize", "sourceroot.pipeline.compare", "sourceroot.pipeline.chunk",
        "sourceroot.pipeline.quality", "sourceroot.localization.compat", "sourceroot.localization.scoring",
        "sourceroot.localization.terms", "sourceroot.numbers", "sourceroot.pipeline.query",
    )


def _PARSE_CODE() -> str:
    return code_fingerprint(
        "sourceroot.parsing", "sourceroot.parsing.html", "sourceroot.parsing.pdf", "sourceroot.parsing.tables",
        "sourceroot.parsing.models", "sourceroot.parsing.subprocess_runner",
    )


def select_candidates(
    result: FederatedSearchResult, *, max_sources: int = DEFAULT_MAX_SOURCES,
    challenge_slot: bool = False,
) -> list[RetrievalCandidate]:
    """Ranked final candidates, already deduped by the search, capped and de-duplicated again by key.

    ``challenge_slot`` reserves the last place for the best-ranked candidate that a neutral / challenge query
    found, when the plain top ranks contain none: ranking rewards a source that already carries the claim's
    figure, so without a reserved place the sources most likely to disagree would never be read."""
    if max_sources < 1:
        return []
    chosen: list[RetrievalCandidate] = []
    seen: set[str] = set()
    ranked: list[RetrievalCandidate] = []
    for candidate in result.final_candidates:
        key = candidate.document.canonical_key
        if key in seen:
            continue
        seen.add(key)
        ranked.append(candidate)
    chosen = ranked[:max_sources]
    challenge = set(getattr(result, "challenge_keys", ()) or ())
    if challenge_slot and challenge and len(ranked) > max_sources and max_sources >= 2:
        if not any(c.document.canonical_key in challenge for c in chosen):
            extra = next((c for c in ranked[max_sources:] if c.document.canonical_key in challenge), None)
            if extra is not None:
                chosen = [*chosen[:-1], extra]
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
        passage_type=passage.passage_type,
        quality_score=item.quality_score,
        quality_reason_codes=list(item.quality_reason_codes),
        context_compatible=item.context_compatible,
        compat_reason_codes=list(item.compat_reason_codes),
    )


def _term_candidates(
    doc: ParsedDocument, claim: AtomicClaim, *, top_k: int, quality_gate: bool = True
) -> tuple[list[ComparedPassage], list[QualityExclusion]]:
    """Shared-term passages for a claim that has no number. None of them pass the evidence threshold.

    The same evidence-quality guardrail as the numeric path runs first, so a citation line or a
    keyword list cannot win on term overlap alone. Soft concerns scale the overlap fraction.
    """
    terms = content_terms(claim.phenomenon) or content_terms(claim.normalized_text or claim.source_text)
    passages = chunk(doc).passages
    gate = apply_quality_gate(passages) if quality_gate else None
    quality = gate.results if gate is not None else {}
    scored: list[tuple[float, int, ComparedPassage]] = []
    for passage in (gate.kept if gate is not None else passages):
        fraction, matched = overlap(terms, tokenize(passage.text))
        if not matched:
            continue
        q = quality.get(passage.id)
        weight = q.score if q is not None else 1.0
        scored.append((
            fraction * weight,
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
                passage_type=passage.passage_type,
                quality_score=q.score if q is not None else None,
                quality_reason_codes=list(q.reason_codes) if q is not None else [],
            ),
        ))
    scored.sort(key=lambda item: (-item[0], item[1]))
    out: list[ComparedPassage] = []
    for rank, (_, _, passage) in enumerate(scored[:top_k], start=1):
        out.append(passage.model_copy(update={"rank": rank}))
    return out, (gate.exclusions() if gate is not None else [])


def _term_passages(doc: ParsedDocument, claim: AtomicClaim, *, top_k: int) -> list[ComparedPassage]:
    return _term_candidates(doc, claim, top_k=top_k)[0]


# --- semantic localization for a claim with no number ------------------------------------------------

SEMANTIC_MIN_MATCHED = 3          # distinct claim terms a passage must carry
SEMANTIC_STRONG_FRACTION = 0.8    # ...or this share of them alone
SEMANTIC_MIN_FRACTION = 0.6       # the floor when the named entities also agree
SEMANTIC_ENTITY_FRACTION = 0.5


def semantic_terms(claim: AtomicClaim) -> tuple[list[str], list[str]]:
    """(claim terms, entity tokens) for a claim without a number: the whole claim sentence, not just the
    extractor's short ``phenomenon``, so a passage must be about the same event, not one shared word.
    Entity tokens are kept unfiltered: an acronym such as WHO is a stopword for retrieval but an anchor here."""
    terms = content_terms(claim.normalized_text or claim.source_text) or content_terms(claim.phenomenon)
    entities: list[str] = []
    for entity in claim.entities:
        for token in tokenize(entity):
            if token.text not in entities:
                entities.append(token.text)
    return terms, entities


def _semantic_candidates(
    doc: ParsedDocument, claim: AtomicClaim, *, top_k: int,
) -> tuple[list[ComparedPassage], list[QualityExclusion]]:
    """The no-number counterpart of numeric localization.

    Passages that name the same event, entities and qualifiers as the claim pass the evidence threshold and
    reach the stance model, which alone decides support or contradiction (and must quote the passage). Passages
    that share only a few words stay at ``term_overlap`` and never do. The same quality guardrail runs first.
    This stage cannot say a claim is true: it only decides which passages are worth reading.
    """
    terms, entities = semantic_terms(claim)
    passages = chunk(doc).passages
    gate = apply_quality_gate(passages)
    quality = gate.results
    scored: list[tuple[int, float, int, ComparedPassage]] = []
    for passage in gate.kept:
        tokens = tokenize(passage.text)
        fraction, matched = overlap(terms, tokens)
        if not matched:
            continue
        present = {t.text for t in tokens}
        entity_cover = (sum(1 for e in entities if e in present) / len(entities)) if entities else 1.0
        passes = len(matched) >= SEMANTIC_MIN_MATCHED and (
            fraction >= SEMANTIC_STRONG_FRACTION
            or (fraction >= SEMANTIC_MIN_FRACTION and entity_cover >= SEMANTIC_ENTITY_FRACTION)
        )
        q = quality.get(passage.id)
        weight = q.score if q is not None else 1.0
        scored.append((
            0 if passes else 1,
            -(fraction * 0.8 + entity_cover * 0.2) * weight,
            passage.index,
            ComparedPassage(
                passage_id=passage.id,
                text=passage.text,
                page=passage.page,
                section=passage.section,
                rank=0,
                group="semantic_match" if passes else "term_overlap",
                context_score=fraction,
                passes_threshold=passes,
                matched_terms=matched,
                passage_type=passage.passage_type,
                quality_score=q.score if q is not None else None,
                quality_reason_codes=list(q.reason_codes) if q is not None else [],
            ),
        ))
    scored.sort(key=lambda item: item[:3])
    out = [item[3].model_copy(update={"rank": rank}) for rank, item in enumerate(scored[:top_k], start=1)]
    return out, gate.exclusions()


def _compare_one(
    claim: AtomicClaim,
    candidate: RetrievalCandidate,
    fetcher: Fetcher,
    *,
    selection_rank: int,
    isolate: bool | None,
    top_k: int,
    marks: dict[str, float] | None = None,
    context: LocalizationContext | None = None,
    cache: ArtifactCache | None = None,
    semantic: bool = False,
) -> SourceComparison:
    """One source: acquire (its own URL fallbacks stay in order), parse, localize.
    ``marks`` (optional) receives the wall time of each stage in milliseconds.

    With a ``cache``, parsed text (keyed by the SHA-256 of the bytes) and the located passages (keyed by the
    claim's localization identity and the bytes) are reused; a hit is the value a fresh run would compute, since
    both are pure functions of their key. ``semantic`` adds the no-number localization path."""
    marks = marks if marks is not None else {}
    found = _found_by(candidate)
    base = dict(
        canonical_key=candidate.document.canonical_key,
        title=candidate.document.title,
        url=candidate.document.url,
        found_by=found,
        selection_rank=selection_rank,
    )
    with stopwatch() as fetch_time:
        acquired = acquire(candidate, fetcher)
    marks["fetch_ms"] = fetch_time[0]
    if not acquired.ok or acquired.fetch is None:
        return SourceComparison(
            **base,
            status="fetch_failed",
            fetch_reason_code=acquired.reason_code,
        )
    fetched_url = acquired.selected.url if acquired.selected is not None else candidate.document.url
    base["url"] = fetched_url
    content_hash = acquired.fetch.sha256
    marks["fetched"] = 1.0
    target = claim_target_for(claim)
    loc_key = _localization_key(claim, target, context, content_hash, top_k, semantic) if cache and content_hash else None
    if loc_key is not None:
        hit = cache.get("localization", loc_key)
        restored = _restore_localization(hit, base, content_hash)
        if restored is not None:
            marks["localization_cache_hit"] = 1.0
            return restored
    parsed = _parse_cached(acquired.fetch, isolate, cache, marks)
    if isinstance(parsed, ParseFailure):
        return SourceComparison(
            **base,
            status="parse_failed",
            parse_reason_code=parsed.reason_code,
            content_hash=content_hash,
        )
    with stopwatch() as locate_time:
        if target is None:
            if semantic:
                passages, excluded = _semantic_candidates(parsed, claim, top_k=top_k)
                found = any(p.passes_threshold for p in passages)
                status: ComparisonStatus = "localized" if found else ("term_overlap" if passages else "no_text_overlap")
                outcome = "semantic_match" if found else None
            else:
                passages, excluded = _term_candidates(parsed, claim, top_k=top_k)
                status = "term_overlap" if passages else "no_text_overlap"
                outcome = None
            result = SourceComparison(
                **base, status=status, localization_outcome=outcome, content_hash=content_hash,
                passages=passages, quality_excluded=excluded,
            )
        else:
            located = localize(parsed, target, top_k=top_k, context=context)
            status = located.outcome if located.outcome != "evidence_found" else "localized"
            result = SourceComparison(
                **base,
                status=status,
                localization_outcome=located.outcome,
                content_hash=content_hash,
                passages=[_from_ranked(item) for item in located.ranked],
                quality_excluded=list(located.trace.quality_exclusions),
            )
    marks["localize_ms"] = locate_time[0]
    if loc_key is not None:
        cache.put("localization", loc_key, _localization_payload(result), ttl_s=CONTENT_TTL_S)
    return result


def _localization_key(
    claim: AtomicClaim, target, context: LocalizationContext | None, content_hash: str, top_k: int, semantic: bool,
) -> str:
    if target is not None:
        identity = f"target:{target.model_dump_json()}"
    elif semantic:
        terms, entities = semantic_terms(claim)
        identity = f"semantic:{sorted(terms)}|{sorted(entities)}"
    else:
        identity = f"terms:{sorted(content_terms(claim.phenomenon) or content_terms(claim.normalized_text))}"
    return stable_key(
        LOCALIZATION_CACHE_VERSION, _LOCALIZATION_CODE(), identity, repr(context), top_k, content_hash,
    )


def _localization_payload(result: SourceComparison) -> dict:
    return {
        "status": result.status,
        "localization_outcome": result.localization_outcome,
        "passages": [p.model_dump() for p in result.passages],
        "quality_excluded": [q.model_dump() for q in result.quality_excluded],
    }


def _restore_localization(hit: object, base: dict, content_hash: str) -> SourceComparison | None:
    if not isinstance(hit, dict):
        return None
    try:
        return SourceComparison(
            **base,
            status=hit["status"],
            localization_outcome=hit.get("localization_outcome"),
            content_hash=content_hash,
            passages=[ComparedPassage.model_validate(p) for p in hit.get("passages", [])],
            quality_excluded=[QualityExclusion.model_validate(q) for q in hit.get("quality_excluded", [])],
        )
    except Exception:                                       # noqa: BLE001 - an unreadable entry is a miss
        return None


def _parse_cached(fetch, isolate: bool | None, cache: ArtifactCache | None, marks: dict[str, float]):
    """``parse`` with a cache keyed by the document's SHA-256: the parser subprocess is skipped for bytes
    already parsed, and still isolated for bytes that were not."""
    key = None
    if cache is not None and fetch.sha256:
        key = stable_key(PARSE_CACHE_VERSION, _PARSE_CODE(), fetch.detected_type, fetch.sha256)
        hit = cache.get("parse", key)
        if isinstance(hit, dict):
            try:
                parsed = ParsedDocument.model_validate(hit)
                marks["parse_cache_hit"] = 1.0
                marks["parse_ms"] = 0.0
                return parsed.model_copy(update={"source_url": fetch.source_url, "final_url": fetch.final_url})
            except Exception:                               # noqa: BLE001
                pass
    with stopwatch() as parse_time:
        parsed = parse(fetch, isolate=isolate)
    marks["parse_ms"] = parse_time[0]
    if key is not None and isinstance(parsed, ParsedDocument):
        cache.put("parse", key, parsed.model_dump(mode="json"), ttl_s=CONTENT_TTL_S)
    return parsed


def compare_claim(
    claim: AtomicClaim,
    result: FederatedSearchResult,
    fetcher: Fetcher,
    *,
    max_sources: int = DEFAULT_MAX_SOURCES,
    isolate: bool | None = None,
    top_k: int = DEFAULT_TOP_K,
    fetch_workers: int = 1,
    search_context: object | None = None,
    cache: ArtifactCache | None = None,
    semantic: bool = False,
    challenge_slot: bool = False,
) -> ClaimEvidenceComparison:
    """Locate passages for ``claim`` in a bounded slice of ``result.final_candidates``.

    ``search_context`` (a ``ClaimSearchContext``) is a localization constraint for an underspecified claim:
    a passage must be about the same event / place / population, not just carry the same number. It is
    never merged into the claim.

    Does not re-rank, expand, or decide whether the claim is true. Up to ``fetch_workers`` DIFFERENT
    sources are fetched and parsed at the same time; one source's fallback URLs are still tried one
    after another, and ``sources`` keeps the ranked order whichever finished first.
    """
    wall = time.perf_counter()
    available = result.final_candidates
    chosen = select_candidates(result, max_sources=max_sources, challenge_slot=challenge_slot)
    # Backfill: the next-ranked sources, tried only when some of the chosen ones cannot be fetched.
    picked = {c.document.canonical_key for c in chosen}
    spare = [c for c in select_candidates(result, max_sources=max_sources + BACKFILL_MAX)
             if c.document.canonical_key not in picked][:BACKFILL_MAX]
    warnings: list[str] = []
    if not available:
        warnings.append("no ranked candidates to compare")
    all_marks: list[dict[str, float]] = [{} for _ in chosen]
    context = LocalizationContext.from_search_context(search_context)

    def wave(jobs: list[tuple[int, RetrievalCandidate]]) -> list:
        return bounded_map(
            lambda job: _compare_one(
                claim, job[1], fetcher, selection_rank=job[0] + 1, isolate=isolate, top_k=top_k,
                marks=all_marks[job[0]], context=context, cache=cache, semantic=semantic,
            ),
            jobs,
            max_workers=fetch_workers,
        )

    outcomes = wave(list(enumerate(chosen)))
    # A site that refuses automated readers (HTTP 403 or 429) must not leave the claim without evidence while other
    # ranked sources are untried: read the next ones, a few at a time, until enough could be fetched.
    while spare and sum(1 for m in all_marks if m.get("fetched")) < max_sources:
        missing = max_sources - sum(1 for m in all_marks if m.get("fetched"))
        batch, spare = spare[:missing], spare[missing:]
        start = len(chosen)
        chosen = [*chosen, *batch]
        all_marks.extend({} for _ in batch)
        outcomes = [*outcomes, *wave(list(enumerate(batch, start=start)))]
    if len(chosen) > max_sources:
        warnings.append(f"{len(chosen) - max_sources} more source(s) were tried because earlier ones could not be read")
    if available and len(chosen) < len({c.document.canonical_key for c in available}):
        warnings.append(f"compared {len(chosen)} of {len(available)} ranked candidates")
    for outcome in outcomes:
        if isinstance(outcome, Exception):
            raise outcome           # same as the sequential loop: an unexpected error fails the investigation
    sources = [o for o in outcomes if isinstance(o, SourceComparison)]
    timing = ComparisonTiming(
        wall_ms=(time.perf_counter() - wall) * 1000.0,
        fetch_total_ms=sum(m.get("fetch_ms", 0.0) for m in all_marks),
        parse_total_ms=sum(m.get("parse_ms", 0.0) for m in all_marks),
        localize_total_ms=sum(m.get("localize_ms", 0.0) for m in all_marks),
        sources_selected=len(chosen),
        sources_fetched=sum(1 for m in all_marks if m.get("fetched")),
        concurrency=max(1, int(fetch_workers)),
    )
    log_timing("compare", **timing.model_dump())
    target = claim_target_for(claim)
    return ClaimEvidenceComparison(
        timing=timing,
        claim_type=claim.claim_type,
        claim_text=claim.normalized_text or claim.source_text,
        has_claim_target=target is not None,
        sources_available=len(available),
        sources_selected=len(chosen),
        sources=sources,
        warnings=warnings,
    )
