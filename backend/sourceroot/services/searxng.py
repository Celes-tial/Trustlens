"""SearXNG client — the single place SourceRoot speaks HTTP to a general web search.

SearXNG is a self-hostable metasearch engine: no paid API, fits the local/demo
architecture. The instance must enable JSON output (`search.formats: [html, json]`).

Responsibilities, and nothing more:
  * build GET /search?q=…&format=json (base URL, timeout);
  * translate transport failures into typed SearchError subclasses;
  * normalize SearXNG's result shape into SourceRoot `RetrievalCandidate`s,
    dropping results whose URL fails SSRF validation (recorded, not silently lost).

Nothing outside this module may reference SearXNG JSON fields. Metadata is
never invented: no DOI unless the URL is a doi.org link, no year unless the
engine provided `publishedDate`, no authors unless provided.
"""

from __future__ import annotations

import hashlib
import re
import time
from datetime import date, datetime
from typing import Any

from sourceroot.config import Settings, load_settings
from sourceroot.contracts import Document, Provider, RetrievalCandidate
from sourceroot.services.openalex import normalize_doi
from sourceroot.services.search import (
    SearchResponseError,
    SearchResult,
    SearchTransport,
    httpx_get_json,
)
from sourceroot.services.urlsafe import UnsafeURLError, canonical_url, is_pdf_url_path, url_domain, validate_url

PROVIDER: Provider = "web_search"

_DOI_IN_URL = re.compile(r"(?:dx\.)?doi\.org/(10\.\d{4,9}/[^\s?#]+)", re.IGNORECASE)
_SNIPPET_MAX = 600


def httpx_transport(
    url: str, params: dict[str, str], headers: dict[str, str], timeout_s: float
) -> Any:
    return httpx_get_json(url, params, headers, timeout_s, provider="SearXNG")


# --- normalization (SearXNG-specific; private) -------------------------------


def _str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _date(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _authors(value: Any) -> list[str]:
    if isinstance(value, list):
        return [a.strip() for a in value if isinstance(a, str) and a.strip()][:10]
    if isinstance(value, str) and value.strip():
        return [a.strip() for a in value.split(",") if a.strip()][:10]
    return []


def doi_from_url(url: str) -> str | None:
    """Only an explicit doi.org URL yields a DOI. Publisher URLs never do."""
    m = _DOI_IN_URL.search(url)
    return normalize_doi(m.group(1)) if m else None


def normalize_result(result: Any, rank_in_provider: int) -> RetrievalCandidate | None:
    """One SearXNG result -> RetrievalCandidate. None for unusable records
    (not a dict, no URL). Raises UnsafeURLError for URLs we must not contact.

    Document.type is "web_page" for HTML-looking URLs and stays "unknown" for
    PDFs: we do not know whether a PDF is a report or a paper until it is read.
    """
    if not isinstance(result, dict):
        return None
    raw_url = _str(result.get("url"))
    if not raw_url:
        return None
    url = validate_url(raw_url, resolve=False)     # string-level policy; DNS happens at fetch time

    doi = doi_from_url(url)
    canon = canonical_url(url) or url
    canonical_key = f"doi:{doi}" if doi else f"url:{hashlib.sha256(canon.encode('utf-8')).hexdigest()}"
    is_pdf = is_pdf_url_path(url)
    published = _date(result.get("publishedDate"))

    document = Document(
        canonical_key=canonical_key,
        doi=doi,
        url=url,
        landing_url=None if is_pdf else url,
        oa_url=url if is_pdf else None,
        type="unknown" if is_pdf else "web_page",
        title=_str(result.get("title")),
        publisher=None,                       # a domain is not a publisher name; see source_name
        published_date=published,
        version="unknown",
        fetch_status="not_fetched",
    )
    snippet = _str(result.get("content"))
    return RetrievalCandidate(
        document=document,
        provider=PROVIDER,
        rank_in_provider=rank_in_provider,
        external_id=None,                     # SearXNG has no stable result id
        authors=_authors(result.get("authors")),
        publication_year=published.year if published else None,
        abstract=snippet[:_SNIPPET_MAX] if snippet else None,
        source_name=url_domain(url),
    )


# --- client ------------------------------------------------------------------


class SearXNGClient:
    """Thin wrapper over GET /search?format=json. Implements services.search.SearchProvider."""

    name: Provider = PROVIDER

    def __init__(self, settings: Settings | None = None, transport: SearchTransport | None = None):
        self.settings = settings or load_settings()
        self._transport: SearchTransport = transport or httpx_transport

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": "SourceRoot/0.1 (claim provenance)", "Accept": "application/json"}

    def _params(self, query: str) -> dict[str, str]:
        return {
            "q": query,
            "format": "json",
            "language": "en",
            "safesearch": "0",
            "categories": "general",
        }

    def search(self, query: str, *, limit: int) -> SearchResult:
        """Web results for `query`, normalized and SSRF-filtered. Raises SearchError subclasses."""
        query = " ".join(query.split())
        if not query:
            return SearchResult(provider=self.name, query=query)
        if not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")

        url = f"{self.settings.searxng_base_url}/search"
        started = time.perf_counter()
        body = self._transport(url, self._params(query), self._headers(),
                               self.settings.web_search_timeout_s)
        latency_ms = (time.perf_counter() - started) * 1000.0

        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise SearchResponseError(
                f"SearXNG response lacks a `results` list (got {type(body).__name__}); "
                "is JSON output enabled on the instance (search.formats)?"
            )
        results: list[Any] = body["results"]
        candidates: list[RetrievalCandidate] = []
        blocked: list[str] = []
        for result in results:
            if len(candidates) >= limit:
                break
            try:
                cand = normalize_result(result, rank_in_provider=len(candidates) + 1)
            except UnsafeURLError as exc:
                blocked.append(exc.url)
                continue
            if cand is not None:
                candidates.append(cand)
        return SearchResult(
            provider=self.name,
            query=query,
            candidates=candidates,
            latency_ms=latency_ms,
            raw_count=len(results),
            blocked_urls=blocked,
        )
