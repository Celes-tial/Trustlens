"""Acquisition pipeline: RetrievalCandidate -> deterministic URL preference -> Fetcher -> FetchResult.

    select_urls(candidate)   which URLs we could try, in order, each with a stated reason
    acquire(candidate)       try them in order until one fetch succeeds; keep every attempt

A DOI is NOT a document: the resolver may land on a publisher page, a paywall, or
a PDF. We record what actually came back. "OpenAlex says open access" does not mean
the download succeeds; a failed attempt is recorded, never papered over.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.contracts import Document, RetrievalCandidate
from sourceroot.services.fetch import Fetcher, FetchResult
from sourceroot.services.urlsafe import canonical_url

UrlRole = Literal["open_access_url", "landing_url", "candidate_url", "doi_resolver"]
DOI_RESOLVER = "https://doi.org/"


class UrlChoice(BaseModel):
    url: str
    role: UrlRole
    why: str


def select_urls(candidate: RetrievalCandidate) -> list[UrlChoice]:
    """Deterministic preference: OA document URL -> landing URL -> the candidate's own URL
    -> DOI resolver. Only fields that actually exist are used; nothing is invented.
    Duplicates (by canonical form) keep their first, most-preferred role."""
    doc: Document = candidate.document
    ordered: list[UrlChoice] = []
    if doc.oa_url:
        ordered.append(UrlChoice(url=doc.oa_url, role="open_access_url",
                                 why="provider-reported open-access document location"))
    if doc.landing_url:
        ordered.append(UrlChoice(url=doc.landing_url, role="landing_url",
                                 why="provider landing page (may be HTML, a PDF, or a paywall)"))
    if doc.url:
        ordered.append(UrlChoice(url=doc.url, role="candidate_url", why="the candidate's primary URL"))
    if doc.doi:
        ordered.append(UrlChoice(url=DOI_RESOLVER + doc.doi, role="doi_resolver",
                                 why="DOI resolver; whatever it returns is recorded, not assumed"))

    seen: set[str] = set()
    out: list[UrlChoice] = []
    for choice in ordered:
        key = canonical_url(choice.url) or choice.url
        if key in seen:
            continue
        seen.add(key)
        out.append(choice)
    return out


class AcquisitionResult(BaseModel):
    canonical_key: str
    choices: list[UrlChoice]
    attempts: list[FetchResult] = Field(default_factory=list)
    selected: UrlChoice | None = None          # the choice whose fetch succeeded
    fetch: FetchResult | None = None           # the successful FetchResult
    document: Document                         # the candidate's Document with fetch fields filled in

    @property
    def ok(self) -> bool:
        return self.fetch is not None and self.fetch.ok

    @property
    def reason_code(self) -> str | None:
        """When every attempt failed: the reason of the LAST attempt (most specific URL tried)."""
        if self.ok or not self.attempts:
            return None
        return self.attempts[-1].reason_code


def acquire(candidate: RetrievalCandidate, fetcher: Fetcher, *, max_attempts: int = 4) -> AcquisitionResult:
    """Try each preferred URL in order until one fetch succeeds. Every attempt (and its
    reason code) is kept for the trace. Never raises for network/document problems."""
    doc = candidate.document
    choices = select_urls(candidate)[:max_attempts]
    attempts: list[FetchResult] = []
    for choice in choices:
        result = fetcher.fetch(choice.url)
        attempts.append(result)
        if result.ok:
            updated = doc.model_copy(update={
                "fetch_status": "ok", "fetch_error_code": None, "content_hash": result.sha256,
                "text_ref": result.blob_path,
            })
            return AcquisitionResult(canonical_key=doc.canonical_key, choices=choices, attempts=attempts,
                                     selected=choice, fetch=result, document=updated)
    code = attempts[-1].reason_code if attempts else "source_fetch_failed:http_error"
    updated = doc.model_copy(update={"fetch_status": "fetch_failed", "fetch_error_code": code})
    return AcquisitionResult(canonical_key=doc.canonical_key, choices=choices, attempts=attempts, document=updated)
