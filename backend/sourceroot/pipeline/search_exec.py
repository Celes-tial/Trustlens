"""Bounded concurrency, and the deterministic "is this already good enough?" rules for retrieval.

Two small, separately testable things live here so the router stays about routing:

* ``bounded_map``: run independent, network-bound calls on a bounded thread pool and return the
  results IN INPUT ORDER. Order never depends on which call finished first, so every merge and
  every ranking downstream is as deterministic as it was when the calls were sequential.
* ``assess_sufficiency``: after a first batch of queries, decide from the prescreened candidates
  alone whether more traffic (more query variants, or the general web) can still change the
  outcome. No model, no network, no randomness.

"Strong" means what the existing prescreen already means by it: the claim's figure appears in
the title or abstract AND the candidate shows the claim's context (at least half of the
phenomenon terms), and there is a place to read it (a DOI, an open-access URL, or a PDF).
The rule is deliberately hard to satisfy; when in doubt it asks for more search, never less.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Sequence, TypeVar

from sourceroot.contracts import ClaimTarget, RetrievalCandidate
from sourceroot.pipeline.query import claim_is_underspecified
from sourceroot.pipeline.retrieve import (
    CONTEXT_MIN_FRACTION,
    W_PHENOMENON,
    W_TITLE,
    dedupe_candidates,
    prescreen,
    rank_candidates,
)
from sourceroot.services.search import is_pdf_url

T = TypeVar("T")
R = TypeVar("R")

# --- thresholds (each one pinned by a test) ----------------------------------------------------------
STRONG_PHENOMENON = W_PHENOMENON * CONTEXT_MIN_FRACTION     # half of the phenomenon terms present
SUFFICIENT_STRONG_SOURCES = 2                               # two independent strong sources are enough
SINGLE_SOURCE_MIN_TITLE = 0.5 * W_TITLE                     # ...or one direct source whose title is on topic
FIRST_ROUND_QUERIES = 2                                     # queries per provider before the first check


def bounded_map(fn: Callable[[T], R], items: Sequence[T], *, max_workers: int) -> list[R | Exception]:
    """``[fn(x) for x in items]`` on at most ``max_workers`` threads, results in input order.

    An exception from one call is returned in its slot; it never cancels the others and never
    escapes (the caller decides). ``max_workers <= 1`` or a single item runs inline with no thread
    at all. The pool is joined before returning, so nothing outlives the call.
    """
    if not items:
        return []

    def call(item: T) -> R | Exception:
        try:
            return fn(item)
        except Exception as exc:  # noqa: BLE001 - isolation is the point
            return exc

    workers = max(1, min(int(max_workers), len(items)))
    if workers == 1:
        return [call(item) for item in items]
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="trustlens-io") as pool:
        futures = [pool.submit(call, item) for item in items]
        return [future.result() for future in futures]


# --- sufficiency ---------------------------------------------------------------------------------------

def is_strong(candidate: RetrievalCandidate) -> bool:
    """Prescreened candidate whose title/abstract carries the claim's figure in the claim's context."""
    terms = candidate.score_terms or {}
    return terms.get("numeric_match", 0.0) > 0.0 and terms.get("phenomenon_overlap", 0.0) >= STRONG_PHENOMENON


def is_fetchable(candidate: RetrievalCandidate) -> bool:
    doc = candidate.document
    return bool(doc.doi or doc.oa_url or is_pdf_url(doc.url))


def is_direct(candidate: RetrievalCandidate) -> bool:
    doc = candidate.document
    return bool(doc.oa_url or is_pdf_url(doc.url) or is_pdf_url(doc.oa_url))


@dataclass(frozen=True)
class Sufficiency:
    sufficient: bool
    reason: str
    strong: int = 0


def assess_sufficiency(ranked: Sequence[RetrievalCandidate], target: ClaimTarget | None = None) -> Sufficiency:
    """Is a ranked, prescreened candidate list already enough to stop searching?

    * an underspecified claim (when ``target`` is given)           -> never sufficient: its overlap
                                                                      with generic words proves nothing
    * two or more strong, readable candidates                      -> sufficient
    * one strong, directly readable candidate (open access / PDF)
      whose title is itself on topic                               -> sufficient
    * anything else                                                -> not sufficient
    """
    if target is not None and claim_is_underspecified(target):
        return Sufficiency(False, "underspecified_claim", 0)
    strong = [c for c in ranked if is_strong(c) and is_fetchable(c)]
    if len(strong) >= SUFFICIENT_STRONG_SOURCES:
        return Sufficiency(True, "two_strong_sources", len(strong))
    if strong and is_direct(strong[0]) and (strong[0].score_terms or {}).get("title_overlap", 0.0) >= SINGLE_SOURCE_MIN_TITLE:
        return Sufficiency(True, "one_strong_direct_source", len(strong))
    return Sufficiency(False, f"strong_sources={len(strong)}", len(strong))


def rank_pool(
    pool: Sequence[RetrievalCandidate], target: ClaimTarget, *, context_terms: Sequence[str] = (),
) -> list[RetrievalCandidate]:
    """Dedupe, prescreen and rank exactly as the final merge does."""
    merged = dedupe_candidates(list(pool))
    return rank_candidates([prescreen(c, target, context_terms=context_terms) for c in merged])
