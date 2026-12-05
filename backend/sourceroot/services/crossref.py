"""Crossref client — the single place TrustLens speaks HTTP to Crossref.

Crossref complements OpenAlex. It does not replace it, and nothing in the
combined source pipeline calls this client. A later router can inject it
because it implements `SearchProvider`.

Responsibilities, and nothing more:
  * build the /works search or /works/{doi} request (base URL, timeout, mailto);
  * translate transport failures into typed SearchError subclasses;
  * normalize Crossref's work shape into `RetrievalCandidate`s.

Nothing outside this module may reference Crossref JSON fields (`container-title`,
`date-parts`, `reference-count`, …). DOI text is reduced with the same
`normalize_doi` OpenAlex uses, so both providers share one DOI identity.
"""

from __future__ import annotations

import hashlib
import re
import time
from datetime import date
from typing import Any
from urllib.parse import quote

from sourceroot.config import Settings, load_settings
from sourceroot.contracts import DocType, Document, Provider, RetrievalCandidate
from sourceroot.services.openalex import normalize_doi
from sourceroot.services.search import (
    SearchResponseError,
    SearchResult,
    SearchTransport,
    httpx_get_json,
)

PROVIDER: Provider = "crossref"

_SELECT_FIELDS = ",".join(
    [
        "DOI",
        "title",
        "author",
        "issued",
        "published-print",
        "published-online",
        "publisher",
        "container-title",
        "type",
        "URL",
        # `/works?select=` rejects the old `reference-count` name with HTTP 400
        # (select-not-available); the route's valid name is `references-count`.
        "references-count",
        "abstract",
    ]
)

_MAX_AUTHORS = 10
_ABSTRACT_MAX = 2000
_LIMIT_MAX = 100
_TAG = re.compile(r"<[^>]+>")

_DOC_TYPES: dict[str, DocType] = {
    "journal-article": "journal_article",
    "proceedings-article": "journal_article",
    "posted-content": "preprint",
    "report": "report",
    "report-component": "report",
}


def httpx_transport(
    url: str, params: dict[str, str], headers: dict[str, str], timeout_s: float
) -> Any:
    """Default transport: the shared httpx JSON GET, labelled for error messages."""
    return httpx_get_json(url, params, headers, timeout_s, provider="Crossref")


def _str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _first_str(value: Any) -> str | None:
    if isinstance(value, list):
        for item in value:
            text = _str(item)
            if text:
                return text
        return None
    return _str(value)


def _authors(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    names: list[str] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = _str(entry.get("name"))
        if not name:
            parts = [_str(entry.get("given")), _str(entry.get("family"))]
            name = " ".join(part for part in parts if part) or None
        if name:
            names.append(name)
        if len(names) >= _MAX_AUTHORS:
            break
    return names


def _date_parts(node: Any) -> list[Any] | None:
    if not isinstance(node, dict):
        return None
    parts = node.get("date-parts")
    if not isinstance(parts, list) or not parts or not isinstance(parts[0], list) or not parts[0]:
        return None
    return parts[0]


def _year_and_date(item: dict[str, Any]) -> tuple[int | None, date | None]:
    for key in ("issued", "published-print", "published-online"):
        parts = _date_parts(item.get(key))
        if not parts or not isinstance(parts[0], int) or isinstance(parts[0], bool):
            continue
        year = parts[0]
        if not 1000 <= year <= 2100:
            continue
        published: date | None = None
        if len(parts) >= 3 and all(isinstance(part, int) and not isinstance(part, bool) for part in parts[:3]):
            try:
                published = date(parts[0], parts[1], parts[2])
            except ValueError:
                published = None
        return year, published
    return None, None


def _abstract(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(_TAG.sub(" ", value).split())
    return text[:_ABSTRACT_MAX] or None


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def normalize_item(item: Any, rank_in_provider: int) -> RetrievalCandidate | None:
    """One Crossref work -> RetrievalCandidate. None for unusable records
    (not a dict, no DOI and no URL). Missing optional fields become None/[]."""
    if not isinstance(item, dict):
        return None
    doi = normalize_doi(item.get("DOI"))
    url = _str(item.get("URL")) or (f"https://doi.org/{doi}" if doi else None)
    if not url:
        return None
    external_id = f"https://doi.org/{doi}" if doi else url
    year, published = _year_and_date(item)
    landing = url if doi and "doi.org/" not in url.lower() else None
    canonical_key = f"doi:{doi}" if doi else f"url:{_url_hash(url)}"
    document = Document(
        canonical_key=canonical_key,
        doi=doi,
        url=url,
        landing_url=landing,
        oa_url=None,
        type=_DOC_TYPES.get(str(item.get("type")), "unknown"),
        title=_first_str(item.get("title")),
        publisher=_str(item.get("publisher")),
        published_date=published,
        version="unknown",
        fetch_status="not_fetched",
    )
    return RetrievalCandidate(
        document=document,
        provider=PROVIDER,
        rank_in_provider=rank_in_provider,
        external_id=external_id,
        authors=_authors(item.get("author")),
        publication_year=year,
        abstract=_abstract(item.get("abstract")),
        source_name=_first_str(item.get("container-title")),
        found_by=[PROVIDER],
        # Search (`select=references-count`) returns the new key; `/works/{doi}` returns the old one.
        reference_count=_int(item.get("references-count", item.get("reference-count"))),
    )


class CrossrefClient:
    """GET /works search and GET /works/{doi}. Implements SearchProvider."""

    name: Provider = PROVIDER

    def __init__(self, settings: Settings | None = None, transport: SearchTransport | None = None):
        self.settings = settings or load_settings()
        self._transport: SearchTransport = transport or httpx_transport

    def _headers(self) -> dict[str, str]:
        contact = self.settings.crossref_contact_email
        ua = "TrustLens/0.1 (academic-capstone"
        ua += f"; mailto:{contact})" if contact else ")"
        return {"User-Agent": ua, "Accept": "application/json"}

    def _polite(self, params: dict[str, str]) -> dict[str, str]:
        if self.settings.crossref_contact_email:
            params["mailto"] = self.settings.crossref_contact_email
        return params

    def _bounded_limit(self, limit: int) -> int:
        if not 1 <= limit <= _LIMIT_MAX:
            raise ValueError(f"limit must be between 1 and {_LIMIT_MAX}")
        cap = self.settings.crossref_max_results
        if cap < 1:
            raise ValueError("crossref_max_results must be at least 1")
        return min(limit, cap)

    def _items(self, body: Any) -> list[Any]:
        if not isinstance(body, dict):
            raise SearchResponseError(
                f"Crossref response is not an object (got {type(body).__name__})"
            )
        message = body.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("items"), list):
            raise SearchResponseError("Crossref response lacks a `message.items` list")
        return message["items"]

    def search_works(self, query: str, *, limit: int, bibliographic: bool = False) -> SearchResult:
        """Works for `query`, normalized. Raises SearchError subclasses."""
        query = " ".join(query.split())
        if not query:
            return SearchResult(provider=self.name, query=query)
        rows = self._bounded_limit(limit)
        params = self._polite({"rows": str(rows), "select": _SELECT_FIELDS})
        if bibliographic:
            params["query.bibliographic"] = query
        else:
            params["query"] = query

        url = f"{self.settings.crossref_base_url}/works"
        started = time.perf_counter()
        body = self._transport(url, params, self._headers(), self.settings.crossref_timeout_s)
        latency_ms = (time.perf_counter() - started) * 1000.0

        items = self._items(body)
        candidates: list[RetrievalCandidate] = []
        for item in items:
            if len(candidates) >= rows:
                break
            cand = normalize_item(item, rank_in_provider=len(candidates) + 1)
            if cand is not None:
                candidates.append(cand)
        return SearchResult(
            provider=self.name,
            query=query,
            candidates=candidates,
            latency_ms=latency_ms,
            raw_count=len(items),
        )

    def search(self, query: str, *, limit: int) -> SearchResult:
        return self.search_works(query, limit=limit)

    def search_bibliographic(self, text: str, *, limit: int) -> SearchResult:
        """Citation-like text via Crossref `query.bibliographic`. Same candidate model."""
        return self.search_works(text, limit=limit, bibliographic=True)

    def lookup_doi(self, raw_doi: str) -> RetrievalCandidate | None:
        """One work for an exact DOI. Same normalizer as search. Raises SearchError
        on transport or body failure; returns None only when the work cannot be
        turned into a candidate. Does not invent a record for an unknown DOI."""
        doi = normalize_doi(raw_doi)
        if not doi:
            raise ValueError(f"not a DOI: {raw_doi!r}")
        # /works/{doi} rejects `select` (HTTP 400). Search is the route that supports it.
        params = self._polite({})
        url = f"{self.settings.crossref_base_url}/works/{quote(doi, safe='')}"
        body = self._transport(url, params, self._headers(), self.settings.crossref_timeout_s)
        if not isinstance(body, dict):
            raise SearchResponseError(
                f"Crossref DOI lookup is not an object (got {type(body).__name__})"
            )
        message = body.get("message")
        if not isinstance(message, dict) or isinstance(message.get("items"), list):
            raise SearchResponseError("Crossref DOI lookup did not return a work object")
        return normalize_item(message, rank_in_provider=1)
