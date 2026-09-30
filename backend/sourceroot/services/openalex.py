"""OpenAlex client — the single place SourceRoot speaks HTTP to OpenAlex.

Responsibilities, and nothing more:
  * build the /works search request (base URL, timeout, optional key/mailto);
  * translate transport failures into typed SearchError subclasses;
  * normalize OpenAlex's response shape into SourceRoot `RetrievalCandidate`s.

Nothing outside this module may reference OpenAlex JSON fields
(`abstract_inverted_index`, `authorships`, `primary_location`, …). The rest of
the pipeline sees `RetrievalCandidate.abstract: str | None`, not inverted indexes.

Synchronous, with an injectable `SearchTransport` so unit tests never touch the
network (same pattern as services/llm.py).
"""

from __future__ import annotations

import hashlib
import re
import time
from datetime import date
from typing import Any

from sourceroot.config import Settings, load_settings
from sourceroot.contracts import DocType, Document, DocVersion, Provider, RetrievalCandidate
from sourceroot.services.search import (
    SearchResponseError,
    SearchResult,
    SearchTransport,
    httpx_get_json,
)

PROVIDER: Provider = "openalex"

# Only the fields we normalize. Asking for less keeps responses small and fast.
_SELECT_FIELDS = ",".join(
    [
        "id",
        "doi",
        "display_name",
        "publication_year",
        "publication_date",
        "type",
        "authorships",
        "primary_location",
        "best_oa_location",
        "open_access",
        "abstract_inverted_index",
    ]
)

_MAX_AUTHORS = 10
_DOI_PREFIX = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)\s*", re.IGNORECASE)

_DOC_TYPES: dict[str, DocType] = {
    "article": "journal_article",
    "review": "journal_article",
    "preprint": "preprint",
    "report": "report",
}
_VERSIONS: dict[str, DocVersion] = {
    "publishedVersion": "published",
    "acceptedVersion": "accepted",
    "submittedVersion": "submitted",
}

# --- transport ---------------------------------------------------------------

# Referenced-works expansion: how many of a parent's references we look up (one
# batched request), and the OpenAlex per-page ceiling for that batch.
MAX_REFERENCES_PER_PARENT = 50


def httpx_transport(
    url: str, params: dict[str, str], headers: dict[str, str], timeout_s: float
) -> Any:
    """Default transport: the shared httpx JSON GET, labelled for error messages."""
    return httpx_get_json(url, params, headers, timeout_s, provider="OpenAlex")


# --- normalization helpers (OpenAlex-specific; private) ----------------------


def normalize_doi(raw: Any) -> str | None:
    """'https://doi.org/10.1000/ABC' | 'doi:10.1000/abc' | '10.1000/abc' -> '10.1000/abc'."""
    if not isinstance(raw, str):
        return None
    doi = _DOI_PREFIX.sub("", raw.strip()).strip().lower()
    return doi if doi.startswith("10.") else None


def abstract_from_inverted_index(index: Any) -> str | None:
    """OpenAlex stores abstracts as {word: [positions]}; rebuild ordinary text."""
    if not isinstance(index, dict) or not index:
        return None
    positions: list[tuple[int, str]] = []
    for word, spots in index.items():
        if not isinstance(word, str) or not isinstance(spots, list):
            continue
        for pos in spots:
            if isinstance(pos, int) and pos >= 0:
                positions.append((pos, word))
    if not positions:
        return None
    positions.sort()
    text = " ".join(word for _, word in positions).strip()
    return text or None


def _str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _authors(authorships: Any) -> list[str]:
    if not isinstance(authorships, list):
        return []
    names: list[str] = []
    for entry in authorships:
        if not isinstance(entry, dict):
            continue
        author = entry.get("author")
        name = _str(author.get("display_name")) if isinstance(author, dict) else None
        if name:
            names.append(name)
        if len(names) >= _MAX_AUTHORS:
            break
    return names


def _location(work: dict[str, Any], key: str) -> dict[str, Any]:
    loc = work.get(key)
    return loc if isinstance(loc, dict) else {}


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def normalize_work(work: Any, rank_in_provider: int) -> RetrievalCandidate | None:
    """One OpenAlex work -> RetrievalCandidate. Returns None for unusable records
    (not a dict, no id, no usable URL). Missing optional fields become None/[]."""
    if not isinstance(work, dict):
        return None
    external_id = _str(work.get("id"))
    if not external_id:
        return None

    doi = normalize_doi(work.get("doi"))
    primary = _location(work, "primary_location")
    best_oa = _location(work, "best_oa_location")
    open_access = work.get("open_access") if isinstance(work.get("open_access"), dict) else {}
    source = primary.get("source") if isinstance(primary.get("source"), dict) else {}

    landing_url = _str(primary.get("landing_page_url"))
    oa_url = (
        _str(best_oa.get("pdf_url"))
        or _str(best_oa.get("landing_page_url"))
        or _str(open_access.get("oa_url"))
    )
    url = landing_url or oa_url or (f"https://doi.org/{doi}" if doi else external_id)
    canonical_key = f"doi:{doi}" if doi else f"url:{_url_hash(url)}"

    document = Document(
        canonical_key=canonical_key,
        doi=doi,
        url=url,
        landing_url=landing_url,
        oa_url=oa_url,
        type=_DOC_TYPES.get(str(work.get("type")), "unknown"),
        title=_str(work.get("display_name")) or _str(work.get("title")),
        publisher=_str(source.get("host_organization_name")) or _str(source.get("display_name")),
        published_date=_date(work.get("publication_date")),
        version=_VERSIONS.get(str(primary.get("version")), "unknown"),
        fetch_status="not_fetched",
    )
    return RetrievalCandidate(
        document=document,
        provider=PROVIDER,
        rank_in_provider=rank_in_provider,
        external_id=external_id,
        authors=_authors(work.get("authorships")),
        publication_year=_int(work.get("publication_year")),
        abstract=abstract_from_inverted_index(work.get("abstract_inverted_index")),
        source_name=_str(source.get("display_name")),
    )


# --- client ------------------------------------------------------------------


class OpenAlexClient:
    """Thin wrapper over GET /works?search=… . Implements services.search.SearchProvider."""

    name: Provider = PROVIDER

    def __init__(self, settings: Settings | None = None, transport: SearchTransport | None = None):
        self.settings = settings or load_settings()
        self._transport: SearchTransport = transport or httpx_transport

    def _headers(self) -> dict[str, str]:
        ua = "SourceRoot/0.1 (claim provenance; https://github.com/sourceroot)"
        if self.settings.openalex_mailto:
            ua += f" mailto:{self.settings.openalex_mailto}"
        return {"User-Agent": ua, "Accept": "application/json"}

    def _params(self, query: str, limit: int) -> dict[str, str]:
        params = {
            "search": query,
            "per-page": str(limit),
            "select": _SELECT_FIELDS,
        }
        if self.settings.openalex_mailto:
            params["mailto"] = self.settings.openalex_mailto
        if self.settings.openalex_api_key:
            params["api_key"] = self.settings.openalex_api_key
        return params

    def search_works(self, query: str, *, limit: int) -> SearchResult:
        """Relevance-ranked works for `query`, normalized. Raises SearchError subclasses."""
        query = " ".join(query.split())
        if not query:
            return SearchResult(provider=self.name, query=query)
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200 (OpenAlex per-page bounds)")

        url = f"{self.settings.openalex_base_url}/works"
        started = time.perf_counter()
        body = self._transport(url, self._params(query, limit), self._headers(),
                               self.settings.openalex_timeout_s)
        latency_ms = (time.perf_counter() - started) * 1000.0

        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise SearchResponseError(
                f"OpenAlex response lacks a `results` list (got {type(body).__name__})"
            )
        results: list[Any] = body["results"]
        candidates: list[RetrievalCandidate] = []
        for i, work in enumerate(results, start=1):
            cand = normalize_work(work, rank_in_provider=i)
            if cand is not None:
                candidates.append(cand)
        return SearchResult(
            provider=self.name,
            query=query,
            candidates=candidates,
            latency_ms=latency_ms,
            raw_count=len(results),
        )

    # SearchProvider protocol
    def search(self, query: str, *, limit: int) -> SearchResult:
        return self.search_works(query, limit=limit)

    # -- depth-1 structured references (ReferenceProvider protocol) -----------

    @staticmethod
    def short_id(external_id: str) -> str:
        """'https://openalex.org/W123' -> 'W123' (already-short ids pass through)."""
        return external_id.rstrip("/").rsplit("/", 1)[-1]

    def referenced_work_ids(self, external_id: str) -> list[str]:
        """Ids of the works `external_id` cites, from OpenAlex's structured
        `referenced_works` relation (never scraped). Order is OpenAlex's."""
        wid = self.short_id(external_id)
        if not wid:
            return []
        url = f"{self.settings.openalex_base_url}/works/{wid}"
        body = self._transport(url, self._single_params("id,referenced_works"), self._headers(),
                               self.settings.openalex_timeout_s)
        if not isinstance(body, dict):
            raise SearchResponseError("OpenAlex single-work response is not an object")
        refs = body.get("referenced_works")
        if refs is None:
            return []
        if not isinstance(refs, list):
            raise SearchResponseError("OpenAlex `referenced_works` is not a list")
        return [r for r in refs if isinstance(r, str) and r]

    def works_by_ids(self, ids: list[str]) -> list[RetrievalCandidate]:
        """Batch-fetch works by OpenAlex id (one request). rank_in_provider follows
        the order of `ids`, not OpenAlex's response order."""
        wanted = [self.short_id(i) for i in ids if i]
        if not wanted:
            return []
        if len(wanted) > MAX_REFERENCES_PER_PARENT:
            raise ValueError(f"at most {MAX_REFERENCES_PER_PARENT} ids per batch")
        params = self._single_params(_SELECT_FIELDS)
        params["filter"] = "ids.openalex:" + "|".join(wanted)
        params["per-page"] = str(len(wanted))
        url = f"{self.settings.openalex_base_url}/works"
        body = self._transport(url, params, self._headers(), self.settings.openalex_timeout_s)
        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise SearchResponseError("OpenAlex batch response lacks a `results` list")
        by_id: dict[str, Any] = {}
        for work in body["results"]:
            if isinstance(work, dict) and isinstance(work.get("id"), str):
                by_id[self.short_id(work["id"])] = work
        out: list[RetrievalCandidate] = []
        for i, wid in enumerate(wanted, start=1):
            cand = normalize_work(by_id.get(wid), rank_in_provider=i)
            if cand is not None:
                out.append(cand)
        return out

    def referenced_works(
        self, external_id: str, *, limit: int = MAX_REFERENCES_PER_PARENT
    ) -> list[RetrievalCandidate]:
        """Depth-1 scholarly expansion: the first `limit` works this work references,
        normalized. Two requests. The results are NOT expanded further here or anywhere."""
        limit = max(1, min(limit, MAX_REFERENCES_PER_PARENT))
        ids = self.referenced_work_ids(external_id)[:limit]
        return self.works_by_ids(ids) if ids else []

    def _single_params(self, select: str) -> dict[str, str]:
        params = {"select": select}
        if self.settings.openalex_mailto:
            params["mailto"] = self.settings.openalex_mailto
        if self.settings.openalex_api_key:
            params["api_key"] = self.settings.openalex_api_key
        return params
