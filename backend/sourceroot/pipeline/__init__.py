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

Localization (no network, no LLM):

    from sourceroot.pipeline import chunk, localize
    passages = chunk(parsed).passages
    result = localize(parsed, claim.target)               # -> LocalizationResult (ranked evidence, no verdict)
"""

from sourceroot.pipeline.acquire import AcquisitionResult, UrlChoice, acquire, select_urls
from sourceroot.pipeline.chunk import ChunkResult, ChunkTrace, Passage, chunk
from sourceroot.pipeline.federated import (
    FederatedCounts,
    FederatedSearchResult,
    InspectedParent,
    federated_search,
)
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
from sourceroot.pipeline.provenance import (
    ProvenanceEdge,
    ProvenanceGraph,
    SourceNode,
    build_provenance_graph,
    provenance_graph,
)
from sourceroot.pipeline.report import TrustLensReport, build_report
from sourceroot.pipeline.verdict import ClaimVerdict, decide_verdict
from sourceroot.pipeline.intelligence import (
    OriginCluster,
    SourceIntelligence,
    SourceIntelligenceSummary,
    analyze_source_independence,
)
from sourceroot.pipeline.stance import (
    EvidenceStance,
    StanceAnalysisResult,
    classify_evidence,
)
from sourceroot.pipeline.compare import (
    ClaimEvidenceComparison,
    SourceComparison,
    compare_claim,
    select_candidates,
)
from sourceroot.pipeline.localize import LocalizationResult, LocalizationTrace, RankedPassage, localize
from sourceroot.pipeline.query import (
    Query,
    QueryPurpose,
    build_queries,
    build_topic_queries,
    build_web_queries,
    content_terms,
    number_variants,
    queries_for_route,
)
from sourceroot.pipeline.router import (
    ProviderChoice,
    ProviderExecution,
    ProviderRegistry,
    SearchContext,
    SearchPlan,
    SearchRouter,
    SearchRun,
    build_plan,
    build_search_context,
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
    "ChunkResult",
    "ChunkTrace",
    "Passage",
    "chunk",
    "LocalizationResult",
    "LocalizationTrace",
    "RankedPassage",
    "localize",
    "AcquisitionResult",
    "UrlChoice",
    "acquire",
    "select_urls",
    "ExpansionResult",
    "ExpansionTrace",
    "ProvenanceLink",
    "ProviderTrace",
    "ProviderChoice",
    "ProviderExecution",
    "ProviderRegistry",
    "Query",
    "QueryPurpose",
    "QueryTrace",
    "ReferenceProvider",
    "RelationType",
    "RetrievalRun",
    "RetrievalTrace",
    "SourceRetrievalRun",
    "SourceRetrievalTrace",
    "build_plan",
    "build_queries",
    "build_search_context",
    "build_topic_queries",
    "build_web_queries",
    "content_terms",
    "dedupe_candidates",
    "dedupe_with_index",
    "expand_candidates",
    "federated_search",
    "FederatedCounts",
    "FederatedSearchResult",
    "InspectedParent",
    "number_variants",
    "prescreen",
    "ProvenanceEdge",
    "ProvenanceGraph",
    "provenance_graph",
    "build_provenance_graph",
    "SourceNode",
    "ClaimEvidenceComparison",
    "SourceComparison",
    "compare_claim",
    "EvidenceStance",
    "StanceAnalysisResult",
    "classify_evidence",
    "OriginCluster",
    "SourceIntelligence",
    "SourceIntelligenceSummary",
    "analyze_source_independence",
    "ClaimVerdict",
    "decide_verdict",
    "TrustLensReport",
    "build_report",
    "select_candidates",
    "provenance_parent_counts",
    "rank_candidates",
    "retrieve_candidates",
    "retrieve_candidates_with_trace",
    "queries_for_route",
    "retrieve_sources",
    "retrieve_sources_with_trace",
    "run_provider",
    "SearchContext",
    "SearchPlan",
    "SearchRouter",
    "SearchRun",
    "select_source_links",
]
