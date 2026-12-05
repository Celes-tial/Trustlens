"""Federated search: SearchRouter, then the existing depth-1 expansion.

Provider choice stays in the router. This module does not call OpenAlex,
Crossref, or SearXNG itself. After the router dedupes and ranks, the same
``expand_candidates`` path used by ``retrieve_sources`` inspects a bounded set
of parents once (OpenAlex referenced works, or bounded HTML links) and stops.
Children are merged with ``dedupe_with_index`` and re-ranked with ``prescreen``.
"""

from __future__ import annotations

import time
from typing import Callable, Iterable

from pydantic import BaseModel, Field

from sourceroot.claims import AtomicClaim
from sourceroot.contracts import ClaimTarget, RetrievalCandidate
from sourceroot.pipeline.expand import (
    ExpansionTrace,
    ProvenanceLink,
    ReferenceProvider,
    expand_candidates,
    provenance_parent_counts,
)
from sourceroot.pipeline.retrieve import dedupe_with_index, prescreen, rank_candidates
from sourceroot.pipeline.search_exec import assess_sufficiency
from sourceroot.pipeline.timing import SearchTiming, log_timing
from sourceroot.pipeline.retrieve import _keys as identity_keys
from sourceroot.pipeline.router import (
    ProviderExecution,
    SearchContext,
    SearchPlan,
    SearchRouter,
    SearchStatus,
    _overall,
    build_search_context,
    claim_target_for,
)
from sourceroot.services.linkdiscovery import LinkDiscoverer


class InspectedParent(BaseModel):
    """One ranked source that depth-1 expansion was allowed to inspect."""

    canonical_key: str
    provider: str
    found_by: list[str] = Field(default_factory=list)
    reason: str


class FederatedCounts(BaseModel):
    provider_raw_count: int = 0
    provider_merged_count: int = 0
    parents_selected: int = 0
    parents_inspected: int = 0
    children_discovered: int = 0
    children_deduped: int = 0
    final_unique_sources: int = 0
    provenance_links: int = 0
    blocked_links: int = 0
    expansion_errors: int = 0


class FederatedSearchResult(BaseModel):
    """Router outcome plus one hop of provenance. No provider JSON."""

    status: SearchStatus
    search_plan: SearchPlan
    provider_executions: list[ProviderExecution] = Field(default_factory=list)
    initial_candidates: list[RetrievalCandidate] = Field(default_factory=list)
    expanded_candidates: list[RetrievalCandidate] = Field(default_factory=list)
    final_candidates: list[RetrievalCandidate] = Field(default_factory=list)
    provenance_links: list[ProvenanceLink] = Field(default_factory=list)
    parents: list[InspectedParent] = Field(default_factory=list)
    counts: FederatedCounts = Field(default_factory=FederatedCounts)
    warnings: list[str] = Field(default_factory=list)
    expansion_errors: list[str] = Field(default_factory=list)
    blocked_links: list[str] = Field(default_factory=list)
    expansion: ExpansionTrace | None = None
    elapsed_ms: float = 0.0
    # Internal stage timing: logged (sourceroot.timing) and readable in-process, but excluded from every
    # dump, so a stored investigation stays byte-identical for identical inputs.
    timing: SearchTiming | None = Field(default=None, exclude=True)
    # Internal (never dumped): keys of candidates only a neutral / challenge query found.
    challenge_keys: list[str] = Field(default_factory=list, exclude=True)
    # Internal (never dumped): candidates an ``exclude`` guard removed, as {"url", "title", "reason"}. Used for
    # the report's "excluded as recovery sources" count; a stored investigation is unchanged.
    excluded_sources: list[dict[str, str]] = Field(default_factory=list, exclude=True)


def _apply_exclusion(
    candidates: list[RetrievalCandidate],
    exclude: Callable[[RetrievalCandidate], str | None],
    record: list[dict[str, str]],
) -> list[RetrievalCandidate]:
    kept: list[RetrievalCandidate] = []
    for candidate in candidates:
        reason = exclude(candidate)
        if reason is None:
            kept.append(candidate)
        else:
            record.append({
                "url": candidate.document.url or "", "title": candidate.document.title or "", "reason": reason,
            })
    return kept


def _survivor_key(
    original: RetrievalCandidate, index: dict[str, int], merged: list[RetrievalCandidate]
) -> str | None:
    for key in identity_keys(original):
        if key in index:
            return merged[index[key]].document.canonical_key
    return None


def _found_by(candidate: RetrievalCandidate) -> list[str]:
    return list(candidate.found_by) if candidate.found_by else [candidate.provider]


def federated_search(
    router: SearchRouter,
    context: SearchContext | None = None,
    *,
    claim: AtomicClaim | None = None,
    input_type: str = "text",
    source_url: str | None = None,
    target: ClaimTarget | None = None,
    reference_provider: ReferenceProvider | None = None,
    link_discoverer: LinkDiscoverer | None = None,
    expansion_max_depth: int = 1,
    expansion_max_parents: int = 3,
    max_results: int | None = None,
    context_terms: Iterable[str] = (),
    context_strong: Iterable[str] = (),
    exclude: Callable[[RetrievalCandidate], str | None] | None = None,
) -> FederatedSearchResult:
    """Run the router's plan, then one hop of the existing expansion.

    ``retrieve_sources`` and ``retrieve_candidates`` are not used and are not changed.
    A provider outage stays on the plan. An expansion error does not drop parents
    or rewrite that status into ``failed``.

    When the router is adaptive and the ranked candidates are already strong
    (``assess_sufficiency``), only the strongest parent is inspected; otherwise every allowed parent
    is, concurrently. The depth never exceeds ``expansion_max_depth``.

    ``exclude`` (optional) returns a reason for a candidate that must not be used as verification evidence, or
    None to keep it. It is applied to the ranked set before expansion and to expanded children. The only
    caller that passes one is a shared social post, whose own recovery sources must not count as confirmation.
    """
    context_terms = list(context_terms)
    if context is None:
        if claim is None:
            raise ValueError("federated_search requires a SearchContext or an AtomicClaim")
        context = build_search_context(claim, input_type=input_type, source_url=source_url)
    started = time.perf_counter()
    run = router.execute(context, claim=claim, target=target, truncate=False, context_terms=context_terms,
                         context_strong=context_strong)
    timing = run.timing.model_copy() if run.timing is not None else SearchTiming()
    resolved = target if target is not None else (claim_target_for(claim) if claim is not None else None)
    ranked = list(run.candidates)
    excluded: list[dict[str, str]] = []
    if exclude is not None:
        ranked = _apply_exclusion(ranked, exclude, excluded)
    limit = router.max_results if max_results is None else max_results
    children: list[RetrievalCandidate] = []
    provenance: list[ProvenanceLink] = []
    expansion: ExpansionTrace | None = None
    parents: list[InspectedParent] = []
    errors: list[str] = []
    blocked: list[str] = []
    children_deduped = 0
    final_unique = len(ranked)
    final = ranked

    expand = (
        expansion_max_depth > 0
        and bool(ranked)
        and (reference_provider is not None or link_discoverer is not None)
    )
    timing.provenance_parents_allowed = expansion_max_parents if expand else 0
    if expand:
        parents_now = expansion_max_parents
        if router.adaptive and resolved is not None and expansion_max_parents > 1:
            if assess_sufficiency(ranked, resolved).sufficient:
                parents_now = 1             # the strongest parent only; the rest could not change the outcome
        provenance_clock = time.perf_counter()
        expansion_result = expand_candidates(
            ranked,
            resolved,
            reference_provider=reference_provider,
            link_discoverer=link_discoverer,
            max_parents=parents_now,
            max_depth=expansion_max_depth,
            workers=router.provider_concurrency,
        )
        timing.provenance_ms = (time.perf_counter() - provenance_clock) * 1000.0
        timing.provenance_parents_inspected = len(expansion_result.trace.parents_inspected)
        expansion = expansion_result.trace
        children = list(expansion_result.children)
        if exclude is not None:
            children = _apply_exclusion(children, exclude, excluded)
        errors = list(expansion.errors)
        blocked = list(expansion.blocked_urls)
        by_key = {c.document.canonical_key: c for c in ranked}
        for position, key in enumerate(expansion.parents_inspected, start=1):
            parent = by_key.get(key)
            parents.append(InspectedParent(
                canonical_key=key,
                provider=parent.provider if parent is not None else "",
                found_by=_found_by(parent) if parent is not None else [],
                reason=f"ranked {position} before depth-1 expansion",
            ))
        if children:
            combined, index = dedupe_with_index([*ranked, *children])
            originals = {c.document.canonical_key: c for c in [*ranked, *children]}
            for link in expansion_result.links:
                parent = originals.get(link.parent_key)
                child = originals.get(link.child_key)
                if parent is None or child is None:
                    continue
                parent_key = _survivor_key(parent, index, combined)
                child_key = _survivor_key(child, index, combined)
                if parent_key and child_key and parent_key != child_key:
                    provenance.append(link.model_copy(
                        update={"parent_key": parent_key, "child_key": child_key},
                    ))
            survivors: set[str] = set()
            for child in children:
                key = _survivor_key(child, index, combined)
                if key:
                    survivors.add(key)
            children_deduped = len(survivors)
            final_unique = len(combined)
            if resolved is None:
                final = rank_candidates(combined)
            else:
                support = provenance_parent_counts(provenance)
                rank_clock = time.perf_counter()
                final = rank_candidates([
                    prescreen(c, resolved, provenance_parents=support.get(c.document.canonical_key, 0),
                              context_terms=context_terms)
                    for c in combined
                ])
                timing.ranking_ms += (time.perf_counter() - rank_clock) * 1000.0
        else:
            children_deduped = 0
            final_unique = len(ranked)
            final = ranked

    final = final[:limit]
    keep = {c.document.canonical_key for c in final}
    provenance = [link for link in provenance if link.parent_key in keep or link.child_key in keep]
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    timing.search_total_ms = elapsed_ms
    log_timing("search", **timing.model_dump())
    return FederatedSearchResult(
        timing=timing,
        challenge_keys=list(run.challenge_keys),
        excluded_sources=excluded,
        status=_overall(run.executions, final_unique),
        search_plan=run.plan,
        provider_executions=run.executions,
        initial_candidates=ranked,
        expanded_candidates=children,
        final_candidates=final,
        provenance_links=provenance,
        parents=parents,
        counts=FederatedCounts(
            provider_raw_count=run.raw_count,
            provider_merged_count=run.merged_count,
            parents_selected=len(parents),
            parents_inspected=len(expansion.parents_inspected) if expansion is not None else 0,
            children_discovered=len(children),
            children_deduped=children_deduped,
            final_unique_sources=final_unique,
            provenance_links=len(provenance),
            blocked_links=len(blocked),
            expansion_errors=len(errors),
        ),
        warnings=list(run.plan.warnings),
        expansion_errors=errors,
        blocked_links=blocked,
        expansion=expansion,
        elapsed_ms=elapsed_ms,
    )
