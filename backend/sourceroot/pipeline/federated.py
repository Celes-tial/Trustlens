"""Federated search: SearchRouter, then the existing depth-1 expansion.

Provider choice stays in the router. This module does not call OpenAlex,
Crossref, or SearXNG itself. After the router dedupes and ranks, the same
``expand_candidates`` path used by ``retrieve_sources`` inspects a bounded set
of parents once (OpenAlex referenced works, or bounded HTML links) and stops.
Children are merged with ``dedupe_with_index`` and re-ranked with ``prescreen``.
"""

from __future__ import annotations

import time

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
) -> FederatedSearchResult:
    """Run the router's plan, then one hop of the existing expansion.

    ``retrieve_sources`` and ``retrieve_candidates`` are not used and are not changed.
    A provider outage stays on the plan. An expansion error does not drop parents
    or rewrite that status into ``failed``.
    """
    if context is None:
        if claim is None:
            raise ValueError("federated_search requires a SearchContext or an AtomicClaim")
        context = build_search_context(claim, input_type=input_type, source_url=source_url)
    started = time.perf_counter()
    run = router.execute(context, claim=claim, target=target, truncate=False)
    resolved = target if target is not None else (claim_target_for(claim) if claim is not None else None)
    ranked = list(run.candidates)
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
    if expand:
        expansion_result = expand_candidates(
            ranked,
            resolved,
            reference_provider=reference_provider,
            link_discoverer=link_discoverer,
            max_parents=expansion_max_parents,
            max_depth=expansion_max_depth,
        )
        expansion = expansion_result.trace
        children = list(expansion_result.children)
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
                final = rank_candidates([
                    prescreen(c, resolved, provenance_parents=support.get(c.document.canonical_key, 0))
                    for c in combined
                ])
        else:
            children_deduped = 0
            final_unique = len(ranked)
            final = ranked

    final = final[:limit]
    keep = {c.document.canonical_key for c in final}
    provenance = [link for link in provenance if link.parent_key in keep or link.child_key in keep]
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return FederatedSearchResult(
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
