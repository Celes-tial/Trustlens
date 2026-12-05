"""Search-provider interface, typed retrieval errors, shared HTTP-JSON transport,
and the provider-neutral candidate-kind hint.

Deliberately tiny. A provider turns ONE query string into SourceRoot
`RetrievalCandidate`s; everything provider-specific (HTTP, auth, response
shapes) lives inside the provider module. Implementations: OpenAlex and
Crossref (scholarly) and SearXNG (general web). Each implements `SearchProvider`;
no plugin machinery. Crossref is not invoked by the combined source pipeline.

Infrastructure problems raise `SearchError` subclasses. They are never
converted into fabricated or empty "successful" results by the provider itself;
the pipeline decides how to record them (see pipeline/retrieve.py).
"""

from __future__ import annotations

import atexit
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from sourceroot.contracts import Provider, RetrievalCandidate
from sourceroot.services.urlsafe import is_pdf_url_path, url_domain

# --- errors ------------------------------------------------------------------


class SearchError(RuntimeError):
    """Base class for search-provider infrastructure errors."""

    #: Short, stable, machine-readable label for traces ("timeout", "http_error", …).
    label: str = "error"


class SearchUnavailableError(SearchError):
    """Connection failure: DNS, refused, TLS, no network."""

    label = "unavailable"


class SearchTimeoutError(SearchError):
    """The request exceeded the configured timeout."""

    label = "timeout"


class SearchHTTPError(SearchError):
    """The provider answered with an HTTP error status."""

    label = "http_error"

    def __init__(self, provider: str, status: int, body: str):
        super().__init__(f"{provider} HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class SearchResponseError(SearchError):
    """The provider answered 2xx but the body is not what we expect
    (invalid JSON, missing `results`, wrong types)."""

    label = "bad_response"


# --- shared transport --------------------------------------------------------


class SearchTransport(Protocol):
    """Performs one HTTP GET and returns the parsed JSON body.

    Implementations must translate their own exceptions into SearchError
    subclasses: connection problems -> SearchUnavailableError, timeouts ->
    SearchTimeoutError, HTTP >= 400 -> SearchHTTPError, non-JSON -> SearchResponseError.
    """

    def __call__(
        self, url: str, params: dict[str, str], headers: dict[str, str], timeout_s: float
    ) -> Any: ...


_CLIENT_LOCK = threading.Lock()
_CLIENT: Any = None
_CLIENT_PID: int | None = None
# Bounded pool: enough for the provider and query concurrency limits, small enough not to hold sockets.
_POOL_MAX_CONNECTIONS = 16
_POOL_MAX_KEEPALIVE = 8
_POOL_KEEPALIVE_EXPIRY_S = 30.0


def shared_http_client():
    """The process-wide httpx client for JSON search APIs (thread-safe, created on first use).

    A forked child (an RQ work horse) never reuses its parent's sockets: the pid is checked and a new
    client is built. ``close_shared_http_client`` closes it; it also runs at interpreter exit.
    """
    global _CLIENT, _CLIENT_PID
    import httpx

    with _CLIENT_LOCK:
        # The class check keeps a swapped-in httpx.Client (tests, instrumentation) in effect.
        if (
            _CLIENT is None
            or _CLIENT_PID != os.getpid()
            or type(_CLIENT) is not httpx.Client
            or getattr(_CLIENT, "is_closed", False)
        ):
            _CLIENT = httpx.Client(
                follow_redirects=True,
                timeout=httpx.Timeout(20.0),
                limits=httpx.Limits(
                    max_connections=_POOL_MAX_CONNECTIONS,
                    max_keepalive_connections=_POOL_MAX_KEEPALIVE,
                    keepalive_expiry=_POOL_KEEPALIVE_EXPIRY_S,
                ),
            )
            _CLIENT_PID = os.getpid()
        return _CLIENT


def close_shared_http_client() -> None:
    """Close the pooled client (idempotent). The next request builds a fresh one."""
    global _CLIENT, _CLIENT_PID
    with _CLIENT_LOCK:
        client, _CLIENT, _CLIENT_PID = _CLIENT, None, None
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001 - closing must never raise at shutdown
            pass


atexit.register(close_shared_http_client)


def httpx_get_json(
    url: str,
    params: dict[str, str],
    headers: dict[str, str],
    timeout_s: float,
    *,
    provider: str = "provider",
) -> Any:
    """Default transport for JSON search APIs (httpx imported lazily: tests never need it)."""
    import httpx

    try:
        # One pooled client for the process: keep-alive connections to api.openalex.org and
        # api.crossref.org are reused instead of paying a TCP + TLS handshake per query. The timeout
        # is still per request, exactly as configured for each provider.
        response = shared_http_client().get(url, params=params, headers=headers, timeout=timeout_s)
    except httpx.TimeoutException as exc:
        raise SearchTimeoutError(f"{provider} request to {url} timed out after {timeout_s}s") from exc
    except httpx.HTTPError as exc:
        raise SearchUnavailableError(f"Cannot reach {provider} at {url}: {exc}") from exc
    if response.status_code >= 400:
        raise SearchHTTPError(provider, response.status_code, response.text)
    try:
        return response.json()
    except ValueError as exc:
        raise SearchResponseError(f"{provider} returned non-JSON body from {url}") from exc


# --- results -----------------------------------------------------------------


@dataclass(frozen=True)
class SearchResult:
    """Everything one provider call produced, for the pipeline and the trace."""

    provider: Provider
    query: str
    candidates: list[RetrievalCandidate] = field(default_factory=list)
    latency_ms: float | None = None      # wall clock, client-side, if measured
    raw_count: int = 0                   # records the provider returned before normalization
    blocked_urls: list[str] = field(default_factory=list)   # results dropped by URL safety


# --- provider interface ------------------------------------------------------


@runtime_checkable
class SearchProvider(Protocol):
    """One query in, normalized candidates out. Implementations own all I/O."""

    name: Provider

    def search(self, query: str, *, limit: int) -> SearchResult: ...


# --- candidate kind (retrieval HINT, never provenance) -----------------------

CandidateKind = Literal["scholarly", "report", "article", "pdf", "organization_page", "unknown"]

# Second-level labels that mark public-sector / academic / institutional hosts.
_ORG_TLDS: frozenset[str] = frozenset({"gov", "edu", "org", "int", "mil", "ac", "gouv"})
# Infrastructure hosts that happen to end in .org but are resolvers/indexes, not publishers.
_NOT_ORGANIZATIONS: frozenset[str] = frozenset({"doi.org", "dx.doi.org", "openalex.org", "wikipedia.org", "archive.org"})


def is_organization_domain(url: str | None) -> bool:
    """True for .gov/.edu/.org/.int-style hosts, including ccTLD forms (gov.uk, ac.uk, edu.au).
    A discovery hint only: it never establishes that a document is primary."""
    host = url_domain(url or "")
    if not host or host in _NOT_ORGANIZATIONS or any(host.endswith("." + h) for h in _NOT_ORGANIZATIONS):
        return False
    labels = host.split(".")
    if len(labels) < 2:
        return False
    return labels[-1] in _ORG_TLDS or (len(labels) >= 3 and labels[-2] in _ORG_TLDS)


is_pdf_url = is_pdf_url_path


def classify_candidate(candidate: RetrievalCandidate) -> CandidateKind:
    """Derived from normalized metadata only. Order matters; first match wins.
    "scholarly" means 'has a DOI or came from a scholarly index', not 'is the study'."""
    doc = candidate.document
    if doc.doi or candidate.provider in ("openalex", "semantic_scholar", "crossref"):
        return "scholarly"
    if is_pdf_url(doc.url) or is_pdf_url(doc.oa_url):
        return "pdf"
    if doc.type == "report":
        return "report"
    if doc.type == "web_page":
        return "organization_page" if is_organization_domain(doc.url) else "article"
    return "unknown"
