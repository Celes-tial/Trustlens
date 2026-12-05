"""Scholarly retrieval: queries -> provider -> dedupe -> prescreen -> ranked candidates.

    build_queries(target)
        -> provider.search(q) for each query      (injected; OpenAlex in v1)
        -> dedupe_candidates()                     DOI > external id > normalized title
        -> prescreen()                             cheap, deterministic, inspectable scores
        -> rank_candidates()                       stable sort

No LLM, no reranker, no embeddings, no fetching. Scores are a transparent
weighted sum whose components are kept on `RetrievalCandidate.score_terms`, so
"why is #1 above #2?" is always answerable from the data.

Weights (constants below). Relevance components:
    numeric_match        3.00  the claim's number appears in title/abstract (via numbers.match_numbers)
                               AND the candidate shows meaningful claim context (see gate below)
    numeric_coincidental 0.75  the number appears but there is no meaningful context: a "14.5" in a
                               poultry-hormone abstract is almost certainly a different statistic
    numeric_in_title     0.50  the number appears in the title specifically
    phenomenon_overlap   2.00  x fraction of phenomenon terms present
    population_overlap   1.00  x fraction of population terms present
    title_overlap        1.00  x fraction of all claim terms present in the title
Context gate (deterministic, from the same term overlaps — no second NLP system):
    meaningful context  <=>  phenomenon fraction >= 0.5  or  title fraction >= 0.5
                             or (phenomenon fraction > 0 and population fraction > 0)
Discovery hints (small; about availability/shape, NOT about provenance):
    open_access          0.25  an OA URL is known
    direct_pdf           0.25  the URL itself is a PDF
    report_signal        0.25  document type is "report" or the URL/title says report
    organization_signal  0.25  .gov/.edu/.org/.int-style host
    scholarly_metadata   0.15  a DOI is present
Provenance hints (retrieval signals only; never "this is the original source"):
    linked_from_parent   0.50  reached by an explicit reference/link from a ranked candidate
    provenance_support   0.50  x (distinct referencing parents - 1), capped at 2 -> max 1.00
Every hint, and the sum of all availability/shape hints (1.15), is smaller than
the phenomenon weight (2.0): a .gov PDF that never mentions the topic cannot
outrank a paper that does. A coincidental number plus every availability hint
(0.75 + 1.15 = 1.9) is also below phenomenon alone. None of these labels a candidate "primary".
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel, Field, field_validator

from sourceroot.contracts import ClaimTarget, Provider, RetrievalCandidate
from sourceroot.numbers import extract_numeric_facts, match_numbers
from sourceroot.pipeline.query import (
    DEFAULT_MAX_QUERIES,
    Query,
    build_queries,
    claim_is_underspecified,
    content_terms,
    query_content_terms,
)
from sourceroot.reason_codes import RETRIEVAL_NO_CANDIDATES, is_valid_reason_code
from sourceroot.services.search import (
    SearchError,
    SearchProvider,
    is_organization_domain,
    is_pdf_url,
)
from sourceroot.services.urlsafe import canonical_url

# --- scoring constants (documented in the module docstring) --------------------

W_NUMERIC_MATCH = 3.0
W_NUMERIC_COINCIDENTAL = 0.75
# Fraction of phenomenon terms (or claim terms in the title) needed before a
# numeric match counts as in-context.
CONTEXT_MIN_FRACTION = 0.5
W_NUMERIC_IN_TITLE = 0.5
W_PHENOMENON = 2.0
W_CONTEXT = 0.5                    # max; far below a numeric match (3.0) or a full phenomenon match (2.0)
W_CONTEXT_UNDERSPECIFIED = 1.0     # when the claim alone is generic; still half a full phenomenon match
W_POPULATION = 1.0
W_TITLE = 1.0
W_OPEN_ACCESS = 0.25
W_DIRECT_PDF = 0.25
W_REPORT_SIGNAL = 0.25
W_ORGANIZATION = 0.25
W_SCHOLARLY_METADATA = 0.15
W_LINKED_FROM_PARENT = 0.5
W_PROVENANCE_SUPPORT = 0.5        # per additional distinct referencing parent
PROVENANCE_SUPPORT_CAP = 2        # additional parents counted -> max 1.0

# Titles shorter than this many content tokens are too generic to be an identity
# ("Home", "Publications", "Report") — they never merge two candidates on their own.
MIN_TITLE_KEY_TOKENS = 3

_REPORT_WORD = re.compile(r"\breports?\b", re.IGNORECASE)

DEFAULT_PER_QUERY_LIMIT = 8
DEFAULT_MAX_RESULTS = 10

# --- trace -------------------------------------------------------------------


class QueryTrace(BaseModel):
    query: Query
    provider: Provider
    raw_count: int = 0
    normalized_count: int = 0
    latency_ms: float | None = None
    blocked_urls: list[str] = Field(default_factory=list)   # results dropped by URL safety
    error: str | None = None            # SearchError label + message, if the call failed


class RetrievalTrace(BaseModel):
    provider: Provider
    queries: list[Query]
    query_traces: list[QueryTrace]
    raw_candidate_count: int
    deduplicated_count: int
    ranked_count: int
    reason_code: str | None = None      # retrieval_no_candidates when nothing survived

    @field_validator("reason_code")
    @classmethod
    def _reason_code_known(cls, code: str | None) -> str | None:
        if code is not None and not is_valid_reason_code(code):
            raise ValueError(f"unknown reason code: {code!r}")
        return code


@dataclass(frozen=True)
class RetrievalRun:
    candidates: list[RetrievalCandidate]
    trace: RetrievalTrace


# --- deduplication -----------------------------------------------------------

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize_title(title: str | None) -> str | None:
    if not title:
        return None
    key = _NON_ALNUM.sub(" ", title.lower()).strip()
    return key or None


def _url_keys(c: RetrievalCandidate) -> list[str]:
    keys: list[str] = []
    for u in (c.document.url, c.document.landing_url, c.document.oa_url):
        canon = canonical_url(u) if u else None
        # A bare OpenAlex id URL or doi.org URL is an identity we already cover elsewhere.
        if canon and "openalex.org/" not in canon and "doi.org/" not in canon:
            key = f"url:{canon}"
            if key not in keys:
                keys.append(key)
    return keys


def _keys(c: RetrievalCandidate) -> list[str]:
    """Identity keys in priority order: DOI, canonical URL(s), provider id, normalized title.
    Titles with fewer than MIN_TITLE_KEY_TOKENS content tokens are not identities."""
    keys: list[str] = []
    if c.document.doi:
        keys.append(f"doi:{c.document.doi}")
    keys.extend(_url_keys(c))
    if c.external_id:
        keys.append(f"id:{c.provider}:{c.external_id}")
    t = normalize_title(c.document.title)
    if t and len(t.split()) >= MIN_TITLE_KEY_TOKENS:
        keys.append(f"title:{t}")
    return keys


def _doi_conflict(a: RetrievalCandidate, b: RetrievalCandidate) -> bool:
    """Two records with DIFFERENT DOIs are different documents whatever their titles/URLs say."""
    return bool(a.document.doi and b.document.doi and a.document.doi != b.document.doi)


def _merge(keep: RetrievalCandidate, other: RetrievalCandidate) -> RetrievalCandidate:
    """Fill gaps in `keep` from `other`; never overwrite present data. Best rank wins."""
    doc = keep.document.model_copy(
        update={
            k: getattr(other.document, k)
            for k in ("doi", "landing_url", "oa_url", "title", "publisher", "published_date")
            if getattr(keep.document, k) is None and getattr(other.document, k) is not None
        }
    )
    if doc.type == "unknown" and other.document.type != "unknown":
        doc = doc.model_copy(update={"type": other.document.type})
    if doc.version == "unknown" and other.document.version != "unknown":
        doc = doc.model_copy(update={"version": other.document.version})
    if doc.doi and not doc.canonical_key.startswith("doi:"):
        doc = doc.model_copy(update={"canonical_key": f"doi:{doc.doi}"})

    abstract = keep.abstract
    if other.abstract and (not abstract or len(other.abstract) > len(abstract)):
        abstract = other.abstract
    found_by: list[str] = []
    for name in (*(keep.found_by or [keep.provider]), *(other.found_by or [other.provider])):
        if name not in found_by:
            found_by.append(name)
    reference_count = keep.reference_count if keep.reference_count is not None else other.reference_count
    return keep.model_copy(
        update={
            "document": doc,
            "rank_in_provider": min(keep.rank_in_provider, other.rank_in_provider),
            "external_id": keep.external_id or other.external_id,
            "authors": keep.authors or other.authors,
            "publication_year": keep.publication_year or other.publication_year,
            "abstract": abstract,
            "source_name": keep.source_name or other.source_name,
            "linked_from_secondary": keep.linked_from_secondary or other.linked_from_secondary,
            "found_by": found_by,
            "reference_count": reference_count,
        }
    )


def dedupe_with_index(
    candidates: list[RetrievalCandidate],
) -> tuple[list[RetrievalCandidate], dict[str, int]]:
    """Merge records that share a DOI, a canonical URL, a provider id, or a
    (long enough) normalized title. First occurrence wins position; later
    duplicates only fill missing metadata. Records with different DOIs never merge.
    Also returns identity-key -> merged index, so callers can re-point references
    (e.g. provenance links) at the surviving record."""
    merged: list[RetrievalCandidate] = []
    index: dict[str, int] = {}
    for cand in candidates:
        keys = _keys(cand)
        hit = next((index[k] for k in keys if k in index), None)
        if hit is not None and _doi_conflict(merged[hit], cand):
            hit = None
        if hit is None:
            merged.append(cand)
            hit = len(merged) - 1
        else:
            merged[hit] = _merge(merged[hit], cand)
        for k in _keys(merged[hit]):
            index.setdefault(k, hit)
        # the original record's own keys must also resolve to the survivor
        for k in keys:
            index.setdefault(k, hit)
    return merged, index


def dedupe_candidates(candidates: list[RetrievalCandidate]) -> list[RetrievalCandidate]:
    return dedupe_with_index(candidates)[0]


# --- prescreen / scoring -----------------------------------------------------


def _term_present(term: str, tokens: set[str]) -> bool:
    """Exact token, trivial plural/singular, or every part of a hyphenated compound."""
    if term in tokens:
        return True
    if term.endswith("s") and term[:-1] in tokens:
        return True
    if term + "s" in tokens or term + "es" in tokens:
        return True
    if "-" in term:
        parts = term.split("-")
        return all(p in tokens for p in parts) or "".join(parts) in tokens
    return False


def _overlap(terms: list[str], tokens: set[str]) -> float:
    if not terms:
        return 0.0
    return sum(1 for t in terms if _term_present(t, tokens)) / len(terms)


def _number_present(target: ClaimTarget, text: str | None) -> bool:
    if not text:
        return False
    for fact in extract_numeric_facts(text):
        if match_numbers(target.number, fact.number, direction=target.direction).kind != "no_match":
            return True
    return False


def has_meaningful_context(phen_frac: float, pop_frac: float, title_frac: float) -> bool:
    """The deterministic gate that decides whether a numeric match is in-context.
    Half the phenomenon terms, half the claim terms in the title, or at least one
    phenomenon term together with one population term."""
    return (
        phen_frac >= CONTEXT_MIN_FRACTION
        or title_frac >= CONTEXT_MIN_FRACTION
        or (phen_frac > 0 and pop_frac > 0)
    )


def provenance_support_score(distinct_parents: int) -> float:
    """0 for a single parent (linked_from_parent already covers it); +0.5 per additional
    distinct parent, capped. Counting is the caller's job (see expand.provenance_parent_counts)."""
    extra = max(distinct_parents - 1, 0)
    return W_PROVENANCE_SUPPORT * min(extra, PROVENANCE_SUPPORT_CAP)


def prescreen(
    candidate: RetrievalCandidate,
    target: ClaimTarget,
    *,
    provenance_parents: int = 0,
    context_terms: tuple[str, ...] | list[str] = (),
) -> RetrievalCandidate:
    """Cheap relevance signals from title + abstract + metadata only. Returns a copy
    with `score`, `score_terms`, and `abstract_contains_target` filled.
    `provenance_parents` is the number of DISTINCT ranked candidates that explicitly
    reference/link this one (0 when unknown or not expanded).

    `context_terms` are search-only words from the claim's neighbourhood. They can only add a small
    `context_overlap` bonus, and only to a candidate that already overlaps the claim's own terms, so a
    place or event name alone never lifts an unrelated document and never replaces the number or the
    phenomenon. Without them the score is exactly the claim-only score."""
    title = candidate.document.title or ""
    abstract = candidate.abstract
    title_tokens = set(content_terms(title))
    all_tokens = title_tokens | set(content_terms(abstract))

    # Attribution words ("posts circulating online") describe where the claim was seen, not what it
    # says; counting them as phenomenon terms would dilute the overlap of every genuine match.
    phen_terms = query_content_terms(target.phenomenon) or content_terms(target.phenomenon)
    pop_terms = [t for t in query_content_terms(target.population) if t not in phen_terms]
    claim_terms = phen_terms + pop_terms

    phen_frac = _overlap(phen_terms, all_tokens)
    pop_frac = _overlap(pop_terms, all_tokens)
    title_frac = _overlap(claim_terms, title_tokens)
    context_frac = 0.0
    context_weight = W_CONTEXT
    context_decides = False
    if context_terms:
        own = set(claim_terms)
        extra = [t for t in dict.fromkeys(t.lower() for t in context_terms) if t not in own]
        # The claim's own words ("500 people died") match everything; when the source supplied a place or
        # event, that is the only thing that tells a relevant document from a coincidence.
        context_decides = bool(extra) and claim_is_underspecified(target)
        if phen_frac > 0 or title_frac > 0:
            context_frac = _overlap(extra, all_tokens)
            if context_frac and context_decides:
                context_weight = W_CONTEXT_UNDERSPECIFIED

    in_title = _number_present(target, title)
    in_abstract = _number_present(target, abstract)
    numeric = in_title or in_abstract
    # Generic words alone cannot put an underspecified claim's number "in context": the document must
    # also share the context the source gave. (No context available: the claim-only rule applies.)
    in_context = (
        numeric
        and has_meaningful_context(phen_frac, pop_frac, title_frac)
        and not (context_decides and context_frac == 0.0)
    )

    doc = candidate.document
    direct_pdf = is_pdf_url(doc.url) or is_pdf_url(doc.oa_url)
    report_like = doc.type == "report" or bool(_REPORT_WORD.search(title)) or "/report" in (doc.url or "").lower()

    terms: dict[str, float] = {
        "numeric_match": W_NUMERIC_MATCH if in_context else 0.0,
        "numeric_coincidental": W_NUMERIC_COINCIDENTAL if (numeric and not in_context) else 0.0,
        "numeric_in_title": W_NUMERIC_IN_TITLE if in_title else 0.0,
        "phenomenon_overlap": round(W_PHENOMENON * phen_frac, 4),
        "population_overlap": round(W_POPULATION * pop_frac, 4),
        "title_overlap": round(W_TITLE * title_frac, 4),
        "open_access": W_OPEN_ACCESS if doc.oa_url else 0.0,
        "direct_pdf": W_DIRECT_PDF if direct_pdf else 0.0,
        "report_signal": W_REPORT_SIGNAL if report_like else 0.0,
        "organization_signal": W_ORGANIZATION if is_organization_domain(doc.url) else 0.0,
        "scholarly_metadata": W_SCHOLARLY_METADATA if doc.doi else 0.0,
        "linked_from_parent": W_LINKED_FROM_PARENT if candidate.linked_from_secondary else 0.0,
        "provenance_support": provenance_support_score(provenance_parents),
    }
    if context_frac:
        terms["context_overlap"] = round(context_weight * context_frac, 4)
    return candidate.model_copy(
        update={
            "score": round(sum(terms.values()), 4),
            "score_terms": terms,
            "abstract_contains_target": in_abstract if abstract else None,
        }
    )


def rank_candidates(candidates: list[RetrievalCandidate]) -> list[RetrievalCandidate]:
    """Stable, reproducible order: score desc, then provider rank, then canonical key."""
    return sorted(
        candidates,
        key=lambda c: (-c.score, c.rank_in_provider, c.document.canonical_key),
    )


# --- orchestration -----------------------------------------------------------


@dataclass(frozen=True)
class ProviderRun:
    """Outcome of running a query list against one provider."""

    candidates: list[RetrievalCandidate]
    query_traces: list[QueryTrace]
    failed: SearchError | None        # set only when EVERY query failed (provider unusable)


@dataclass(frozen=True)
class QueryOutcome:
    """One query against one provider: its candidates, its trace, and the error if it failed."""

    candidates: list[RetrievalCandidate]
    trace: QueryTrace
    error: SearchError | None = None


def search_one(q: Query, provider: SearchProvider, *, per_query_limit: int) -> QueryOutcome:
    """Run ONE query. A SearchError is returned in the outcome, never raised, so a failing query
    cannot stop its siblings. Safe to call from several threads (providers hold no per-call state)."""
    try:
        result = provider.search(q.text, limit=per_query_limit)
    except SearchError as exc:
        trace = QueryTrace(query=q, provider=provider.name, error=f"{exc.label}: {exc}"[:200])
        return QueryOutcome(candidates=[], trace=trace, error=exc)
    trace = QueryTrace(
        query=q,
        provider=provider.name,
        raw_count=result.raw_count,
        normalized_count=len(result.candidates),
        latency_ms=result.latency_ms,
        blocked_urls=list(result.blocked_urls),
    )
    return QueryOutcome(candidates=list(result.candidates), trace=trace)


def provider_run_from(queries: list[Query], outcomes: list[QueryOutcome]) -> ProviderRun:
    """Fold per-query outcomes, in query order, into one ProviderRun (failed only if ALL failed)."""
    raw: list[RetrievalCandidate] = []
    traces: list[QueryTrace] = []
    last_error: SearchError | None = None
    for outcome in outcomes:
        traces.append(outcome.trace)
        if outcome.error is not None:
            last_error = outcome.error
            continue
        raw.extend(outcome.candidates)
    all_failed = bool(queries) and last_error is not None and all(t.error for t in traces)
    return ProviderRun(candidates=raw, query_traces=traces, failed=last_error if all_failed else None)


def run_provider(queries: list[Query], provider: SearchProvider, *, per_query_limit: int) -> ProviderRun:
    """Search every query, one after another; per-query failures are recorded and the rest still run.
    `failed` is set (not raised) when all queries failed so callers can decide."""
    outcomes = [search_one(q, provider, per_query_limit=per_query_limit) for q in queries]
    return provider_run_from(queries, outcomes)


def retrieve_candidates_with_trace(
    target: ClaimTarget,
    *,
    provider: SearchProvider,
    per_query_limit: int = DEFAULT_PER_QUERY_LIMIT,
    max_queries: int = DEFAULT_MAX_QUERIES,
    max_results: int = DEFAULT_MAX_RESULTS,
) -> RetrievalRun:
    """Run the whole retrieval stage for one target.

    Per-query provider failures are recorded in the trace and the remaining
    queries still run. If EVERY query fails, the last SearchError is re-raised:
    an infrastructure outage must not masquerade as "no candidates".
    """
    queries = build_queries(target, max_queries=max_queries)
    run = run_provider(queries, provider, per_query_limit=per_query_limit)
    if run.failed is not None:
        raise run.failed
    raw, query_traces = run.candidates, run.query_traces

    deduped = dedupe_candidates(raw)
    ranked = rank_candidates([prescreen(c, target) for c in deduped])[:max_results]

    trace = RetrievalTrace(
        provider=provider.name,
        queries=queries,
        query_traces=query_traces,
        raw_candidate_count=len(raw),
        deduplicated_count=len(deduped),
        ranked_count=len(ranked),
        reason_code=None if ranked else RETRIEVAL_NO_CANDIDATES,
    )
    return RetrievalRun(candidates=ranked, trace=trace)


def retrieve_candidates(
    target: ClaimTarget,
    *,
    provider: SearchProvider,
    per_query_limit: int = DEFAULT_PER_QUERY_LIMIT,
    max_queries: int = DEFAULT_MAX_QUERIES,
    max_results: int = DEFAULT_MAX_RESULTS,
) -> list[RetrievalCandidate]:
    """Ranked candidates only (see retrieve_candidates_with_trace for the trace)."""
    return retrieve_candidates_with_trace(
        target,
        provider=provider,
        per_query_limit=per_query_limit,
        max_queries=max_queries,
        max_results=max_results,
    ).candidates
