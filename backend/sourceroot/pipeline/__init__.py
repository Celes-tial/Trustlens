"""SourceRoot pipeline stages: pure functions over the frozen contracts.

Retrieval entry points (no LLM, no network inside this package — providers are
injected):

    from sourceroot.pipeline import build_queries, retrieve_candidates, retrieve_sources_with_trace
    ranked = retrieve_candidates(claim.target, provider=OpenAlexClient())            # scholarly only
    run = retrieve_sources_with_trace(claim.target, scholarly=OpenAlexClient(),       # scholarly + web
                                      web=SearXNGClient(), reference_provider=OpenAlexClient(),
                                      link_discoverer=LinkDiscoverer())               # + depth-1 provenance

Acquisition (network, SSRF-safe, via an injected Fetcher):

    from sourceroot.pipeline import acquire
    acquired = acquire(candidate, fetcher=Fetcher())      # -> AcquisitionResult (.fetch is a FetchResult)
    parsed = sourceroot.parsing.parse(acquired.fetch)     # -> ParsedDocument | ParseFailure
"""

from sourceroot.pipeline.acquire import AcquisitionResult, UrlChoice, acquire, select_urls
from sourceroot.pipeline.expand import (
    ExpansionResult,
    ExpansionTrace,
    ProvenanceLink,
    ReferenceProvider,
    RelationType,
    expand_candidates,
    provenance_parent_counts,
    select_source_links,
)
from sourceroot.pipeline.query import (
    Query,
    QueryPurpose,
    build_queries,
    build_web_queries,
    content_terms,
    number_variants,
)
from sourceroot.pipeline.retrieve import (
    QueryTrace,
    RetrievalRun,
    RetrievalTrace,
    dedupe_candidates,
    dedupe_with_index,
    prescreen,
    rank_candidates,
    retrieve_candidates,
    retrieve_candidates_with_trace,
    run_provider,
)
from sourceroot.pipeline.sources import (
    ProviderTrace,
    SourceRetrievalRun,
    SourceRetrievalTrace,
    retrieve_sources,
    retrieve_sources_with_trace,
)

__all__ = [
    "AcquisitionResult",
    "UrlChoice",
    "acquire",
    "select_urls",
    "ExpansionResult",
    "ExpansionTrace",
    "ProvenanceLink",
    "ProviderTrace",
    "Query",
    "QueryPurpose",
    "QueryTrace",
    "ReferenceProvider",
    "RelationType",
    "RetrievalRun",
    "RetrievalTrace",
    "SourceRetrievalRun",
    "SourceRetrievalTrace",
    "build_queries",
    "build_web_queries",
    "content_terms",
    "dedupe_candidates",
    "dedupe_with_index",
    "expand_candidates",
    "number_variants",
    "prescreen",
    "provenance_parent_counts",
    "rank_candidates",
    "retrieve_candidates",
    "retrieve_candidates_with_trace",
    "retrieve_sources",
    "retrieve_sources_with_trace",
    "run_provider",
    "select_source_links",
]
