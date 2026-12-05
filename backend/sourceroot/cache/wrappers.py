"""Cache decorators for the two network-bound services: search providers and the document fetcher.

Both wrap an existing object and expose the same interface, so the pipeline does not know a cache exists.
They sit around PUBLIC work only:

* ``CachedSearchProvider`` caches a provider's normalized candidates for one query.
* ``CachedFetcher`` caches the outcome of fetching one public URL for EVIDENCE acquisition. The runner's
  ``input_fetcher`` (the URL a user submitted) is never wrapped: what a user asks us to read is theirs.

A cache hit never skips a safety check that a fresh fetch would make on the way in: the URL is re-validated
(scheme, host literals, credentials) before a stored result is served, a stored result is only ever produced by a
fetch that passed the full per-hop SSRF validation, redirect limit and byte cap, and the bytes themselves stay in
the content-addressed BlobStore (a hit whose blob has gone is a miss). Freshness comes from the TTL the claim's
freshness class chooses; see ``pipeline/claim_signature.py``.
"""

from __future__ import annotations

import os
from typing import Any

from sourceroot.cache.artifacts import (
    FETCH_CACHE_VERSION,
    NEGATIVE_FETCH_TTL_S,
    SEARCH_CACHE_VERSION,
    ArtifactCache,
    stable_key,
)
from sourceroot.contracts import RetrievalCandidate
from sourceroot.pipeline.claim_signature import ttl_for
from sourceroot.services.fetch import FetchResult
from sourceroot.services.search import SearchResult
from sourceroot.services.urlsafe import UnsafeURLError, canonical_url, url_domain, validate_url

# Provider settings that change WHAT a query returns (never credentials or contact addresses).
_PROVIDER_SETTINGS = {
    "openalex": ("openalex_base_url",),
    "crossref": ("crossref_base_url", "crossref_max_results"),
    "web_search": ("searxng_base_url", "web_search_provider"),
}
_REFUSAL_STATUS = frozenset({401, 402, 403, 451})
_DETERMINISTIC_STATUS = frozenset({401, 402, 403, 404, 410, 451})
_DETERMINISTIC_SUFFIX = ("source_fetch_failed:bad_mime", "source_fetch_failed:too_large")


def _norm_query(query: str) -> str:
    return " ".join(query.lower().split())


class CachedSearchProvider:
    """A ``SearchProvider`` that answers repeated queries from the shared cache."""

    def __init__(self, inner: Any, cache: ArtifactCache) -> None:
        self._inner = inner
        self._cache = cache
        self.name = inner.name

    def __getattr__(self, item: str) -> Any:                # everything else is the real provider
        return getattr(self._inner, item)

    def _key(self, query: str, limit: int) -> str:
        settings = getattr(self._inner, "settings", None)
        fields = _PROVIDER_SETTINGS.get(str(self.name), ())
        values = [f"{f}={getattr(settings, f, None)}" for f in fields]
        return stable_key(SEARCH_CACHE_VERSION, self.name, _norm_query(query), limit, *values)

    def search(self, query: str, *, limit: int) -> SearchResult:
        cache = self._cache
        key = self._key(query, limit)
        hit = cache.get("search", key)
        if isinstance(hit, dict):
            try:
                candidates = [RetrievalCandidate.model_validate(c) for c in hit["candidates"]]
                return SearchResult(
                    provider=self.name, query=query, candidates=candidates, latency_ms=0.0,
                    raw_count=int(hit.get("raw_count", len(candidates))),
                    blocked_urls=list(hit.get("blocked_urls", [])),
                )
            except Exception:                               # noqa: BLE001 - an unreadable entry is a miss
                pass
        result = self._inner.search(query, limit=limit)      # SearchError propagates: failures are never cached
        ttl = ttl_for("search", cache.freshness)
        if not result.candidates:
            ttl = min(ttl, 1800)                             # an empty answer may be a quiet moment, not a fact
        cache.put("search", key, {
            "candidates": [c.model_dump(mode="json") for c in result.candidates],
            "raw_count": result.raw_count,
            "blocked_urls": list(result.blocked_urls),
        }, ttl_s=ttl)
        return result


class CachedFetcher:
    """A ``Fetcher`` that serves a URL fetched recently instead of downloading it again."""

    def __init__(self, inner: Any, cache: ArtifactCache) -> None:
        self._inner = inner
        self._cache = cache

    def __getattr__(self, item: str) -> Any:
        return getattr(self._inner, item)

    def fetch(self, url: str) -> FetchResult:
        cache = self._cache
        canonical = canonical_url(url)
        if canonical is None:
            return self._inner.fetch(url)
        key = stable_key(FETCH_CACHE_VERSION, canonical)
        hit = cache.get("fetch", key) if self._allowed(url) else None
        if isinstance(hit, dict):
            served = self._serve(hit, url)
            if served is not None:
                return served
        result = self._inner.fetch(url)
        domain = url_domain(url) or ""
        if result.ok and result.blob_path and result.sha256:
            cache.put("fetch", key, result.model_dump(mode="json"), ttl_s=ttl_for("fetch", cache.freshness))
        elif not result.ok:
            status = result.http_status
            if status in _REFUSAL_STATUS:
                cache.record_refusal(domain)
            if status in _DETERMINISTIC_STATUS or (result.reason_code or "") in _DETERMINISTIC_SUFFIX:
                cache.put("fetch", key, result.model_dump(mode="json"), ttl_s=NEGATIVE_FETCH_TTL_S)
        return result

    @staticmethod
    def _allowed(url: str) -> bool:
        """Cheap re-validation (no DNS): a stored answer is never served for a URL the validator refuses."""
        try:
            validate_url(url, resolve=False)
        except UnsafeURLError:
            return False
        except Exception:                                    # noqa: BLE001
            return False
        return True

    @staticmethod
    def _serve(hit: dict, url: str) -> FetchResult | None:
        try:
            stored = FetchResult.model_validate(hit)
        except Exception:                                    # noqa: BLE001
            return None
        if stored.ok:
            if not stored.blob_path or not os.path.exists(stored.blob_path):
                return None                                  # the bytes are gone: fetch again
            return stored.model_copy(update={"source_url": url, "blob_reused": True, "latency_ms": 0.0})
        return stored.model_copy(update={"source_url": url, "latency_ms": 0.0})
