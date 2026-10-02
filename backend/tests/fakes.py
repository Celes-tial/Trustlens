"""Offline test doubles for the Ollama transport. No network, no Ollama."""

from __future__ import annotations

import json
from typing import Any

from sourceroot.config import Settings
from sourceroot.services.llm import OllamaClient


def ollama_chat_response(content: str | dict[str, Any], model: str = "qwen3:8b") -> dict[str, Any]:
    """Shape of a non-streaming /api/chat reply. `content` may be a dict (dumped) or raw text."""
    text = json.dumps(content) if isinstance(content, dict) else content
    return {
        "model": model,
        "message": {"role": "assistant", "content": text},
        "done": True,
        "total_duration": 1_500_000_000,  # 1.5 s in ns
        "eval_count": 80,
    }


def ollama_tags_response(*names: str) -> dict[str, Any]:
    return {"models": [{"name": n} for n in names]}


class FakeTransport:
    """Returns queued replies in order; a queued Exception is raised instead."""

    def __init__(self, *responses: dict[str, Any] | Exception):
        self.queue = list(responses)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, method: str, url: str, payload: dict[str, Any] | None, timeout_s: float):
        self.calls.append({"method": method, "url": url, "payload": payload, "timeout_s": timeout_s})
        if not self.queue:
            raise AssertionError("FakeTransport: unexpected extra call")
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def fake_client(*responses: dict[str, Any] | Exception, model: str = "qwen3:8b") -> tuple[OllamaClient, FakeTransport]:
    transport = FakeTransport(*responses)
    client = OllamaClient(settings=Settings(ollama_model=model), transport=transport)
    return client, transport


# --- OpenAlex / retrieval doubles --------------------------------------------


def inverted_index(text: str) -> dict[str, list[int]]:
    """Encode plain text the way OpenAlex ships abstracts: {word: [positions]}."""
    index: dict[str, list[int]] = {}
    for i, word in enumerate(text.split()):
        index.setdefault(word, []).append(i)
    return index


def openalex_work(
    *,
    id: str = "https://openalex.org/W1",
    doi: str | None = "https://doi.org/10.1000/abc",
    title: str | None = "A title",
    year: int | None = 2013,
    publication_date: str | None = "2013-09-26",
    type: str = "article",
    authors: tuple[str, ...] = ("Ada Lovelace",),
    abstract: str | None = "An abstract.",
    landing_url: str | None = "https://publisher.example/abc",
    oa_pdf_url: str | None = "https://oa.example/abc.pdf",
    source_name: str | None = "Journal of Examples",
    version: str | None = "publishedVersion",
) -> dict[str, Any]:
    """One realistic OpenAlex work record, with knobs for every optional field."""
    work: dict[str, Any] = {
        "id": id,
        "doi": doi,
        "display_name": title,
        "publication_year": year,
        "publication_date": publication_date,
        "type": type,
        "authorships": [{"author": {"display_name": a}} for a in authors],
        "primary_location": {
            "landing_page_url": landing_url,
            "version": version,
            "source": {"display_name": source_name, "host_organization_name": "Example Press"}
            if source_name
            else None,
        },
        "best_oa_location": {"pdf_url": oa_pdf_url, "landing_page_url": None} if oa_pdf_url else None,
        "open_access": {"is_oa": bool(oa_pdf_url), "oa_url": oa_pdf_url},
        "abstract_inverted_index": inverted_index(abstract) if abstract else None,
    }
    return work


def openalex_response(*works: dict[str, Any]) -> dict[str, Any]:
    return {"meta": {"count": len(works), "per_page": 25}, "results": list(works)}


class FakeSearchTransport:
    """Queued GET responses for OpenAlexClient; a queued Exception is raised instead."""

    def __init__(self, *responses: Any):
        self.queue = list(responses)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, params: dict[str, str], headers: dict[str, str], timeout_s: float):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout_s": timeout_s})
        if not self.queue:
            raise AssertionError("FakeSearchTransport: unexpected extra call")
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def fake_openalex(*responses: Any, settings: Settings | None = None):
    from sourceroot.services.openalex import OpenAlexClient

    transport = FakeSearchTransport(*responses)
    return OpenAlexClient(settings=settings or Settings(), transport=transport), transport


class FakeSearchProvider:
    """SearchProvider double: maps query text -> candidates (or an Exception to raise).
    Unknown queries return no candidates. Records every call in order."""

    name = "openalex"

    def __init__(self, responses: dict[str, Any] | None = None, default: Any = None, name: str | None = None):
        self.responses = responses or {}
        self.default = default if default is not None else []
        self.calls: list[tuple[str, int]] = []
        if name is not None:
            self.name = name

    def search(self, query: str, *, limit: int):
        from sourceroot.services.search import SearchResult

        self.calls.append((query, limit))
        item = self.responses.get(query, self.default)
        if isinstance(item, Exception):
            raise item
        return SearchResult(
            provider=self.name, query=query, candidates=list(item), latency_ms=1.0, raw_count=len(item)
        )


# --- general web (SearXNG) ------------------------------------------------------


def searxng_result(
    *,
    url: str = "https://www.fao.org/news/story/en/item/197623/icode/",
    title: str | None = "Major cuts of greenhouse gas emissions from livestock within reach",
    content: str | None = "Livestock supply chains account for 14.5 percent of human-caused emissions.",
    published: str | None = None,
    engine: str = "duckduckgo",
    **extra: Any,
) -> dict[str, Any]:
    """One SearXNG JSON result. Optional fields are omitted when None (as SearXNG does)."""
    r: dict[str, Any] = {"url": url, "engine": engine, "engines": [engine], "category": "general",
                         "score": 1.0, "parsed_url": []}
    if title is not None:
        r["title"] = title
    if content is not None:
        r["content"] = content
    if published is not None:
        r["publishedDate"] = published
    r.update(extra)
    return r


def searxng_response(*results: dict[str, Any]) -> dict[str, Any]:
    return {
        "query": "q",
        "number_of_results": len(results),
        "results": list(results),
        "answers": [],
        "corrections": [],
        "infoboxes": [],
        "suggestions": [],
        "unresponsive_engines": [],
    }


def fake_searxng(*responses: Any, settings: Settings | None = None):
    from sourceroot.services.searxng import SearXNGClient

    transport = FakeSearchTransport(*responses)
    return SearXNGClient(settings=settings or Settings(), transport=transport), transport


# --- depth-1 expansion ---------------------------------------------------------------


class FakeReferenceProvider:
    """ReferenceProvider double: external_id -> referenced candidates (or Exception)."""

    name = "openalex"

    def __init__(self, references: dict[str, Any] | None = None):
        self.references = references or {}
        self.calls: list[str] = []

    def referenced_works(self, external_id: str, *, limit: int):
        self.calls.append(external_id)
        item = self.references.get(external_id, [])
        if isinstance(item, Exception):
            raise item
        return list(item)[:limit]


class FakePageFetcher:
    """PageFetcher double: url -> HTML string (or LinkDiscoveryError / UnsafeURLError to raise).
    Unknown URLs raise a 404-style LinkDiscoveryError. Records every fetched URL."""

    def __init__(self, pages: dict[str, Any] | None = None):
        self.pages = pages or {}
        self.calls: list[str] = []

    def __call__(self, url: str, *, timeout_s: float, max_bytes: int, resolver=None):
        from sourceroot.services.linkdiscovery import FetchedPage, LinkDiscoveryError

        self.calls.append(url)
        if url not in self.pages:
            raise LinkDiscoveryError("http_error", f"HTTP 404 for {url}")
        item = self.pages[url]
        if isinstance(item, Exception):
            raise item
        body = item.encode("utf-8")
        truncated = len(body) > max_bytes
        text = body[:max_bytes].decode("utf-8", "replace")
        return FetchedPage(url, "text/html", text, min(len(body), max_bytes), truncated)


def public_resolver(host: str) -> list[str]:
    """Resolver double: every hostname is public (93.184.216.34) unless it says 'internal'."""
    if "internal" in host or "intranet" in host:
        return ["10.0.0.5"]
    return ["93.184.216.34"]


def fake_link_discoverer(pages: dict[str, Any] | None = None, settings: Settings | None = None):
    from sourceroot.services.linkdiscovery import LinkDiscoverer

    fetcher = FakePageFetcher(pages)
    discoverer = LinkDiscoverer(settings=settings or Settings(), fetcher=fetcher, resolver=public_resolver)
    return discoverer, fetcher


# --- document acquisition doubles (services/fetch.py) -----------------------------------


class FakeResponse:
    """Scripted HTTP response for FakeStreamTransport. `body` may be bytes or a list of
    chunks; `error_after` raises a TransportError mid-stream after that many chunks."""

    def __init__(self, status: int = 200, body: bytes | list[bytes] = b"", headers: dict[str, str] | None = None,
                 error_after: int | None = None, error_label: str = "timeout"):
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._chunks = body if isinstance(body, list) else [body]
        self._error_after = error_after
        self._error_label = error_label

    def iter_bytes(self):
        from sourceroot.services.fetch import TransportError

        for i, chunk in enumerate(self._chunks):
            if self._error_after is not None and i >= self._error_after:
                raise TransportError(self._error_label, "simulated mid-stream failure")  # type: ignore[arg-type]
            yield chunk


class FakeStreamTransport:
    """StreamTransport double: url -> FakeResponse | TransportError | UnsafeURLError.
    Unknown URLs get a 404. Records every opened URL and the headers sent."""

    def __init__(self, routes: dict[str, Any] | None = None):
        self.routes = routes or {}
        self.calls: list[str] = []
        self.headers_sent: list[dict[str, str]] = []
        self.timeouts: list[tuple[float, float]] = []

    def open(self, url: str, headers: dict[str, str], *, connect_timeout_s: float, read_timeout_s: float):
        from contextlib import nullcontext

        self.calls.append(url)
        self.headers_sent.append(dict(headers))
        self.timeouts.append((connect_timeout_s, read_timeout_s))
        item = self.routes.get(url)
        if item is None:
            item = FakeResponse(404, b"not found", {"content-type": "text/plain"})
        if isinstance(item, Exception):
            raise item
        return nullcontext(item)


def pdf_response(body: bytes, **headers: str) -> FakeResponse:
    return FakeResponse(200, body, {"content-type": "application/pdf", **headers})


def html_response(body: bytes | str, **headers: str) -> FakeResponse:
    data = body.encode("utf-8") if isinstance(body, str) else body
    return FakeResponse(200, data, {"content-type": "text/html; charset=utf-8", **headers})


def redirect_response(location: str, status: int = 302) -> FakeResponse:
    return FakeResponse(status, b"", {"location": location})


def fake_fetcher(routes: dict[str, Any] | None = None, *, blob_dir, settings: Settings | None = None):
    """Fetcher wired to a FakeStreamTransport, a temp BlobStore and the public resolver."""
    from sourceroot.services.blobstore import BlobStore
    from sourceroot.services.fetch import Fetcher

    transport = FakeStreamTransport(routes)
    fetcher = Fetcher(settings or Settings(), transport=transport, store=BlobStore(blob_dir), resolver=public_resolver)
    return fetcher, transport
