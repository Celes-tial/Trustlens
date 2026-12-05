"""Combined source retrieval: scholarly + general web, merged, ranked, expanded once.

    ClaimTarget
      -> build_queries (scholarly) + build_web_queries (web)
      -> run_provider(OpenAlex) , run_provider(SearXNG)        either may fail alone
      -> dedupe (DOI > canonical URL > provider id > title) -> prescreen -> rank
      -> expand_candidates on the top parents (depth 1, once)
      -> merge children back, re-dedupe, re-rank -> candidates + provenance + trace

Failure policy: a provider whose every query failed is recorded in its
ProviderTrace and the run continues with the other provider. Only when EVERY
configured provider failed is the last SearchError raised — an outage must not be
reported as `retrieval_no_candidates`. Expansion problems never fail the run.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, Field, field_validator

from sourceroot.contracts import ClaimTarget, Provider, RetrievalCandidate
from sourceroot.pipeline.expand import (
    ExpansionTrace,
    ProvenanceLink,
    ReferenceProvider,
    expand_candidates,
    provenance_parent_counts,
)
from sourceroot.pipeline.query import DEFAULT_MAX_QUERIES, Query, build_queries, build_web_queries
from sourceroot.pipeline.retrieve import (
    DEFAULT_MAX_RESULTS,
    DEFAULT_PER_QUERY_LIMIT,
    QueryTrace,
    dedupe_with_index,
    prescreen,
    rank_candidates,
    run_provider,
)
from sourceroot.pipeline.retrieve import _keys as identity_keys
from sourceroot.reason_codes import RETRIEVAL_NO_CANDIDATES, is_valid_reason_code
from sourceroot.services.linkdiscovery import LinkDiscoverer
from sourceroot.services.search import SearchError, SearchProvider

# --- trace -------------------------------------------------------------------------


class ProviderTrace(BaseModel):
    provider: Provider
    queries: list[Query]
    query_traces: list[QueryTrace]
    raw_count: int = 0
    failed: str | None = None     # "<label>: message" when every query failed

    @property
    def blocked_urls(self) -> list[str]:
        return [u for t in self.query_traces for u in t.blocked_urls]


class SourceRetrievalTrace(BaseModel):
    scholarly: ProviderTrace | None = None
    web: ProviderTrace | None = None
    merged_count: int = 0             # after first dedupe, before expansion
    expansion: ExpansionTrace | None = None
    final_count: int = 0              # after re-dedupe with children and truncation
    provenance: list[ProvenanceLink] = Field(default_factory=list)
    reason_code: str | None = None

    @field_validator("reason_code")
    @classmethod
    def _reason_code_known(cls, code: str | None) -> str | None:
        if code is not None and not is_valid_reason_code(code):
            raise ValueError(f"unknown reason code: {code!r}")
        return code

    @property
    def blocked_urls(self) -> list[str]:
        out: list[str] = []
        for p in (self.scholarly, self.web):
            if p:
                out.extend(p.blocked_urls)
        if self.expansion:
            out.extend(self.expansion.blocked_urls)
        return out


@dataclass(frozen=True)
class SourceRetrievalRun:
    candidates: list[RetrievalCandidate]
    provenance: list[ProvenanceLink]
    trace: SourceRetrievalTrace


# --- helpers --------------------------------------------------------------------------


def _provider_trace(provider: SearchProvider, queries: list[Query], per_query_limit: int):
    run = run_provider(queries, provider, per_query_limit=per_query_limit)
    trace = ProviderTrace(
        provider=provider.name,
        queries=queries,
        query_traces=run.query_traces,
        raw_count=len(run.candidates),
        failed=f"{run.failed.label}: {run.failed}"[:200] if run.failed else None,
    )
    return run, trace


def _survivor_key(
    original: RetrievalCandidate, index: dict[str, int], merged: list[RetrievalCandidate]
) -> str | None:
    for k in identity_keys(original):
        if k in index:
            return merged[index[k]].document.canonical_key
    return None


# --- orchestration --------------------------------------------------------------------


def retrieve_sources_with_trace(
    target: ClaimTarget,
    *,
    scholarly: SearchProvider | None = None,
    web: SearchProvider | None = None,
    reference_provider: ReferenceProvider | None = None,
    link_discoverer: LinkDiscoverer | None = None,
    per_query_limit: int = DEFAULT_PER_QUERY_LIMIT,
    web_per_query_limit: int = DEFAULT_PER_QUERY_LIMIT,
    max_queries: int = DEFAULT_MAX_QUERIES,
    web_max_queries: int = DEFAULT_MAX_QUERIES,
    max_results: int = DEFAULT_MAX_RESULTS,
    expansion_max_depth: int = 1,
    expansion_max_parents: int = 3,
) -> SourceRetrievalRun:
    """Run combined retrieval for one target. At least one provider is required."""
    if scholarly is None and web is None:
        raise ValueError("at least one search provider is required")

    trace = SourceRetrievalTrace()
    pool: list[RetrievalCandidate] = []
    failures: list[SearchError] = []
    attempted = 0

    if scholarly is not None:
        attempted += 1
        run, trace.scholarly = _provider_trace(scholarly, build_queries(target, max_queries=max_queries), per_query_limit)
        pool.extend(run.candidates)
        if run.failed:
            failures.append(run.failed)
    if web is not None:
        attempted += 1
        run, trace.web = _provider_trace(web, build_web_queries(target, max_queries=web_max_queries), web_per_query_limit)
        pool.extend(run.candidates)
        if run.failed:
            failures.append(run.failed)

    if failures and len(failures) == attempted:
        raise failures[-1]

    merged, _ = dedupe_with_index(pool)
    ranked = rank_candidates([prescreen(c, target) for c in merged])
    trace.merged_count = len(ranked)

    provenance: list[ProvenanceLink] = []
    final = ranked
    if expansion_max_depth > 0 and ranked and (reference_provider is not None or link_discoverer is not None):
        expansion = expand_candidates(
            ranked,
            target,
            reference_provider=reference_provider,
            link_discoverer=link_discoverer,
            max_parents=expansion_max_parents,
            max_depth=expansion_max_depth,
        )
        trace.expansion = expansion.trace
        if expansion.children:
            # 1) merge children into the pool  2) re-point provenance at survivors
            # 3) count distinct referencing parents  4) FINAL ranking (children included).
            # Children were never inspected: expand_candidates only looked at `ranked`.
            combined, index = dedupe_with_index([*ranked, *expansion.children])
            originals = {c.document.canonical_key: c for c in [*ranked, *expansion.children]}
            for link in expansion.links:
                p = _survivor_key(originals[link.parent_key], index, combined)
                c = _survivor_key(originals[link.child_key], index, combined)
                if p and c and p != c:
                    provenance.append(link.model_copy(update={"parent_key": p, "child_key": c}))
            support = provenance_parent_counts(provenance)
            final = rank_candidates(
                [prescreen(c, target, provenance_parents=support.get(c.document.canonical_key, 0)) for c in combined]
            )

    final = final[:max_results]
    keep = {c.document.canonical_key for c in final}
    provenance = [l for l in provenance if l.parent_key in keep or l.child_key in keep]

    trace.final_count = len(final)
    trace.provenance = provenance
    trace.reason_code = None if final else RETRIEVAL_NO_CANDIDATES
    return SourceRetrievalRun(candidates=final, provenance=provenance, trace=trace)


def retrieve_sources(target: ClaimTarget, **kwargs) -> list[RetrievalCandidate]:
    return retrieve_sources_with_trace(target, **kwargs).candidates
