"""SourceRoot services: the only layer allowed to talk to external processes.

Public entry point for claim extraction:

    from sourceroot.services import extract_claim
    result = extract_claim("70% of teenagers ...")   # -> Claim | ExtractionFailure
"""

from sourceroot.services.blobstore import BlobStore, StoredBlob
from sourceroot.services.extraction import (
    ExtractionTrace,
    LLMClaimExtraction,
    extract_claim,
    extract_claim_with_trace,
)
from sourceroot.services.llm import (
    LLMError,
    LLMHTTPError,
    LLMModelMissingError,
    LLMTimeoutError,
    LLMUnavailableError,
    OllamaClient,
)
from sourceroot.services.fetch import Fetcher, FetchResult, StreamTransport, TransportError, sniff_type
from sourceroot.services.linkdiscovery import LinkDiscoverer, LinkDiscoveryResult
from sourceroot.services.crossref import CrossrefClient
from sourceroot.services.openalex import OpenAlexClient
from sourceroot.services.search import (
    CandidateKind,
    SearchError,
    SearchHTTPError,
    SearchProvider,
    SearchResponseError,
    SearchResult,
    SearchTimeoutError,
    SearchUnavailableError,
    classify_candidate,
)
from sourceroot.services.searxng import SearXNGClient
from sourceroot.services.urlsafe import UnsafeURLError, canonical_url, is_safe_url, validate_url

__all__ = [
    "BlobStore",
    "CandidateKind",
    "ExtractionTrace",
    "Fetcher",
    "FetchResult",
    "StoredBlob",
    "StreamTransport",
    "TransportError",
    "sniff_type",
    "LinkDiscoverer",
    "LinkDiscoveryResult",
    "LLMClaimExtraction",
    "SearXNGClient",
    "UnsafeURLError",
    "canonical_url",
    "classify_candidate",
    "is_safe_url",
    "validate_url",
    "LLMError",
    "LLMHTTPError",
    "LLMModelMissingError",
    "LLMTimeoutError",
    "LLMUnavailableError",
    "OllamaClient",
    "CrossrefClient",
    "OpenAlexClient",
    "SearchError",
    "SearchHTTPError",
    "SearchProvider",
    "SearchResponseError",
    "SearchResult",
    "SearchTimeoutError",
    "SearchUnavailableError",
    "extract_claim",
    "extract_claim_with_trace",
]
