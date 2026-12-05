"""Deterministic SearchRouter for the providers TrustLens already has.

The router chooses OpenAlex, Crossref, and SearXNG. It does not speak HTTP,
does not build provider query parameters, and does not score candidates.
Query text comes from pipeline.query. Merging and order come from
pipeline.retrieve (dedupe, prescreen, rank).

News, historical, image, and video search are routing signals only. They are
not providers in this phase.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal

from pydantic import BaseModel, Field

from sourceroot.claims import AtomicClaim
from sourceroot.contracts import ClaimTarget, RetrievalCandidate
from sourceroot.pipeline.query import (
    FIGURE_FREE_PURPOSES,
    NEUTRAL_PURPOSES,
    Query,
    build_neutral_queries,
    merge_two_sided,
    queries_for_route,
)
from sourceroot.pipeline.retrieve import (
    DEFAULT_MAX_QUERIES,
    DEFAULT_MAX_RESULTS,
    DEFAULT_PER_QUERY_LIMIT,
    QueryOutcome,
    QueryTrace,
    dedupe_candidates,
    prescreen,
    provider_run_from,
    rank_candidates,
    search_one,
)
from sourceroot.pipeline.search_exec import FIRST_ROUND_QUERIES, assess_sufficiency, bounded_map, rank_pool
from sourceroot.pipeline.timing import SearchTiming, stopwatch
from sourceroot.services.search import SearchError, SearchProvider

SearchStatus = Literal["success", "partial", "no_results", "failed"]
ExecutionStatus = Literal["success", "unavailable"]

# Route ids. SearXNG's client name remains "web_search"; the plan says "searxng".
CORE_ROUTES: tuple[str, ...] = ("openalex", "crossref", "searxng")
_FUTURE_ROUTES: tuple[str, ...] = ("news", "historical", "image_search", "video_search")
_ALL_ROUTES: tuple[str, ...] = CORE_ROUTES + _FUTURE_ROUTES

_QUOTE_TYPES = frozenset({"quotation", "attribution", "quote_attribution"})
_KNOWN_TYPES = frozenset({
    "statistical", "factual", "event", "causal", "comparative", "other_checkable",
}) | _QUOTE_TYPES

# Own tokenizer. content_terms() drops "study" and "research" as stopwords,
# and those words are exactly the scholarly signal.
_WORD = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_RESEARCH_TOKENS = frozenset({
    "study", "studies", "research", "journal", "doi", "paper", "papers",
    "trial", "meta-analysis", "peer-reviewed", "scholarly", "publication",
    "hypothesis", "experiment",
})
_HISTORY_TOKENS = frozenset({"historical", "history", "archive", "archives"})
_NEWS_TOKENS = frozenset({"breaking", "headline", "headlines", "news"})

_SKIP_REASON = {
    "openalex": "no scholarly signal for this claim",
    "crossref": "no scholarly signal for this claim",
    "searxng": "web evidence was not requested",
}
_FUTURE_WARNING = {
    "news": "news search was signaled but no provider is registered",
    "historical": "historical search was signaled but no provider is registered",
    "image_search": "image search was signaled but no provider is registered",
    "video_search": "video search was signaled but no provider is registered",
}


class SearchContext(BaseModel):
    """Routing inputs only. Flags are filled by build_search_context."""

    input_type: str = "text"
    claim_type: str
    claim_text: str = ""
    entities: list[str] = Field(default_factory=list)
    has_numbers: bool = False
    has_attribution: bool = False
    source_url_present: bool = False
    requires_scholarly: bool = False
    requires_web: bool = True
    requires_news: bool = False
    requires_history: bool = False
    requires_image_search: bool = False
    requires_video_search: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProviderChoice(BaseModel):
    provider: str
    selected: bool
    reason: str


class SearchPlan(BaseModel):
    """Who to call, who was skipped, and why. Execution must not rewrite this."""

    selected: list[ProviderChoice] = Field(default_factory=list)
    skipped: list[ProviderChoice] = Field(default_factory=list)
    signals: SearchContext
    warnings: list[str] = Field(default_factory=list)


class ProviderExecution(BaseModel):
    provider: str
    status: ExecutionStatus
    reason: str
    query_count: int = 0
    queries: list[str] = Field(default_factory=list)
    raw_count: int = 0
    normalized_count: int = 0
    failure_code: str | None = None
    failure: str | None = None
    elapsed_ms: float | None = None


class SearchRun(BaseModel):
    """One routed search. `merged_count` is unique sources, not provider hits."""

    status: SearchStatus
    plan: SearchPlan
    executions: list[ProviderExecution] = Field(default_factory=list)
    candidates: list[RetrievalCandidate] = Field(default_factory=list)
    raw_count: int = 0
    merged_count: int = 0
    ranked_count: int = 0
    timing: SearchTiming | None = Field(default=None, exclude=True)   # internal; excluded from every dump
    # Candidates found ONLY by a neutral / challenge query. Internal (never dumped): the comparison reserves a place for one.
    challenge_keys: list[str] = Field(default_factory=list, exclude=True)


class ProviderRegistry:
    """Route name → SearchProvider. Not a plugin loader.

    The SearXNG route id is ``searxng``. The client it holds still reports
    ``name == "web_search"``, which is the existing provider label.
    """

    def __init__(self, providers: Mapping[str, SearchProvider] | None = None):
        self._providers: dict[str, SearchProvider] = dict(providers or {})

    def get(self, name: str) -> SearchProvider | None:
        return self._providers.get(name)

    def __contains__(self, name: object) -> bool:
        return name in self._providers


def _tokens(*parts: str) -> set[str]:
    return {tok for part in parts if part for tok in _WORD.findall(part.lower())}


def _research(text: str, entities: list[str], has_numbers: bool) -> bool:
    if has_numbers:
        return True
    return bool(_tokens(text, " ".join(entities)) & _RESEARCH_TOKENS)


def _scholarly(kind: str, research: bool) -> bool:
    if kind == "statistical":
        return True
    if kind in {"event", "other_checkable"}:
        return False
    if kind in {"causal", "factual", "comparative"} or kind in _QUOTE_TYPES:
        return research
    return False


def _origin(input_type: str) -> str:
    value = input_type.value if hasattr(input_type, "value") else str(input_type)
    return value.strip().lower() or "text"


def build_search_context(
    claim: AtomicClaim | None = None,
    *,
    input_type: str = "text",
    claim_type: str | None = None,
    claim_text: str | None = None,
    entities: list[str] | None = None,
    has_numbers: bool | None = None,
    has_attribution: bool | None = None,
    source_url: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> SearchContext:
    """Copy a claim into routing flags. This is the only place rules are applied."""
    if claim is not None:
        claim_type = claim.claim_type if claim_type is None else claim_type
        claim_text = claim.normalized_text if claim_text is None else claim_text
        entities = list(claim.entities) if entities is None else list(entities)
        if has_numbers is None:
            has_numbers = claim.number is not None
        if has_attribution is None:
            has_attribution = bool(claim.attribution and claim.attribution.strip())
    else:
        if not claim_type or claim_text is None:
            raise ValueError("claim_type and claim_text are required when no claim is given")
        entities = list(entities or [])
        has_numbers = bool(has_numbers)
        has_attribution = bool(has_attribution)

    kind = claim_type.strip().lower()
    text = claim_text or ""
    names = list(entities or [])
    origin = _origin(input_type)
    research = _research(text, names, bool(has_numbers))
    tokens = _tokens(text, " ".join(names))
    return SearchContext(
        input_type=origin,
        claim_type=kind,
        claim_text=text,
        entities=names,
        has_numbers=bool(has_numbers),
        has_attribution=bool(has_attribution),
        source_url_present=bool(source_url and source_url.strip()) or origin == "url",
        requires_scholarly=_scholarly(kind, research),
        requires_web=True,
        requires_news=kind == "event" or bool(tokens & _NEWS_TOKENS),
        requires_history=bool(tokens & _HISTORY_TOKENS),
        requires_image_search=origin == "image",
        requires_video_search=origin == "video",
        metadata=dict(metadata or {}),
    )


def _select_reason(name: str, ctx: SearchContext) -> str:
    if name == "openalex" and ctx.claim_type == "statistical":
        return "scholarly evidence for a statistical claim"
    if name == "openalex":
        return "scholarly evidence for a research-backed claim"
    if name == "crossref":
        return "publication metadata and DOI resolution"
    if name == "searxng" and ctx.requires_scholarly:
        return "broader web evidence"
    if name == "searxng":
        return "general web evidence"
    return "registered provider matched a routing signal"


def _signal_on(ctx: SearchContext, route: str) -> bool:
    return {
        "openalex": ctx.requires_scholarly,
        "crossref": ctx.requires_scholarly,
        "searxng": ctx.requires_web,
        "news": ctx.requires_news,
        "historical": ctx.requires_history,
        "image_search": ctx.requires_image_search,
        "video_search": ctx.requires_video_search,
    }[route]


def build_plan(context: SearchContext, *, registered: set[str] | None = None) -> SearchPlan:
    """Select providers from context flags. Does not call them and does not look at the network."""
    registered = registered or set()
    selected: list[ProviderChoice] = []
    skipped: list[ProviderChoice] = []
    warnings: list[str] = []
    if context.claim_type not in _KNOWN_TYPES:
        warnings.append(
            f"unrecognized claim type {context.claim_type!r}; using web search only"
        )
    for route in _ALL_ROUTES:
        if not _signal_on(context, route):
            if route in CORE_ROUTES:
                skipped.append(ProviderChoice(
                    provider=route, selected=False, reason=_SKIP_REASON[route],
                ))
            continue
        if route in CORE_ROUTES or route in registered:
            selected.append(ProviderChoice(
                provider=route, selected=True, reason=_select_reason(route, context),
            ))
            continue
        skipped.append(ProviderChoice(
            provider=route,
            selected=False,
            reason=_FUTURE_WARNING[route],
        ))
        warnings.append(_FUTURE_WARNING[route])
    return SearchPlan(selected=selected, skipped=skipped, signals=context, warnings=warnings)


def claim_target_for(claim: AtomicClaim) -> ClaimTarget | None:
    """The existing ClaimTarget, when this claim has one, so query building and ranking stay shared."""
    if claim.statistical_claim is not None:
        return claim.statistical_claim.target
    if claim.number is None:
        return None
    phenomenon = (claim.phenomenon or claim.normalized_text or claim.source_text).strip()
    if not phenomenon:
        return None
    qualifier = [claim.qualifier.strip()] if claim.qualifier and claim.qualifier.strip() else []
    return ClaimTarget(
        number=claim.number,
        phenomenon=phenomenon,
        population=claim.population,
        geography=claim.geography,
        time_period=claim.timeframe,
        qualifier_terms=qualifier,
    )


def _query_text(context: SearchContext) -> str:
    extra = " ".join(context.entities)
    return f"{context.claim_text} {extra}".strip()


def _overall(executions: list[ProviderExecution], merged_count: int) -> SearchStatus:
    if not executions or all(item.status != "success" for item in executions):
        return "failed"
    if any(item.status != "success" for item in executions):
        return "partial"
    if merged_count == 0:
        return "no_results"
    return "success"


class SearchRouter:
    """Plan, then execute. A failure does not remove a provider from the plan."""

    def __init__(
        self,
        providers: Mapping[str, SearchProvider] | None = None,
        *,
        per_query_limit: int = DEFAULT_PER_QUERY_LIMIT,
        max_queries: int = DEFAULT_MAX_QUERIES,
        max_results: int = DEFAULT_MAX_RESULTS,
        provider_concurrency: int = 1,
        query_concurrency: int = 1,
        adaptive: bool = False,
        neutral_queries: int = 0,
    ):
        """``provider_concurrency`` / ``query_concurrency`` of 1 and ``adaptive=False`` give the original
        strictly sequential, run-everything behaviour; the application passes its settings."""
        self.registry = ProviderRegistry(providers)
        self.per_query_limit = per_query_limit
        self.max_queries = max_queries
        self.max_results = max_results
        self.provider_concurrency = max(1, int(provider_concurrency))
        self.query_concurrency = max(1, int(query_concurrency))
        self.adaptive = bool(adaptive)
        self.neutral_queries = max(0, int(neutral_queries))

    def plan(self, context: SearchContext) -> SearchPlan:
        return build_plan(context, registered=set(self.registry._providers))

    def execute(
        self,
        context: SearchContext,
        *,
        claim: AtomicClaim | None = None,
        target: ClaimTarget | None = None,
        truncate: bool = True,
        context_terms: Iterable[str] = (),
        context_strong: Iterable[str] = (),
    ) -> SearchRun:
        """`context_terms` only add words to the queries (and a tiny ranking bonus); claim and target are
        untouched. Providers run concurrently up to ``provider_concurrency``; results are always merged
        in plan order (openalex, crossref, searxng) and query order, so the output does not depend on
        which call finished first.

        With ``adaptive`` and a scholarly route, the first ``FIRST_ROUND_QUERIES`` queries of each
        scholarly provider run first. When those already contain enough strong, readable evidence
        (``assess_sufficiency``) the remaining queries and the general web are not run. Otherwise the
        rest, and the web, run together. A web/news/history route is never skipped."""
        started = time.perf_counter()
        context_terms = list(context_terms)
        context_strong = list(context_strong)
        plan = self.plan(context)
        resolved = target if target is not None else (claim_target_for(claim) if claim is not None else None)
        text = _query_text(context)
        timing = SearchTiming(
            provider_concurrency=self.provider_concurrency,
            query_concurrency=self.query_concurrency,
            adaptive=self.adaptive,
        )
        jobs = [self._job(choice, resolved, text, context_terms, context_strong) for choice in plan.selected]
        timing.query_count_planned = sum(len(job.queries) for job in jobs)

        scholarly = [j for j in jobs if j.choice.provider in SCHOLARLY_ROUTES and j.provider is not None]
        others = [j for j in jobs if j not in scholarly and j.provider is not None]
        web_skippable = bool(
            self.adaptive and resolved is not None and scholarly
            and not context.requires_news and not context.requires_history
            and all(j.choice.provider == "searxng" for j in others)
        )
        progressive = bool(self.adaptive and resolved is not None and scholarly)

        if not progressive:
            self._run_parts([(j, j.take(None)) for j in jobs if j.provider is not None])
        else:
            first = [(j, j.take(FIRST_ROUND_QUERIES)) for j in scholarly]
            if not web_skippable:
                first += [(j, j.take(None)) for j in others]
            self._run_parts(first)
            with stopwatch() as rank_time:
                verdict = assess_sufficiency(rank_pool(
                    self._pool(jobs), resolved, context_terms=context_terms,
                ), resolved)
            timing.ranking_ms += rank_time[0]
            if verdict.sufficient:
                timing.early_stop_reason = verdict.reason
                if web_skippable:
                    timing.searxng_skip_reason = f"scholarly_sufficient:{verdict.reason}"
            else:
                more = [(j, j.take(None)) for j in scholarly]
                if web_skippable:
                    more += [(j, j.take(None)) for j in others]
                self._run_parts(more)

        executions: list[ProviderExecution] = []
        pool: list[RetrievalCandidate] = []
        raw_count = 0
        for job in jobs:
            if job.skipped_by_sufficiency(timing.searxng_skip_reason):
                continue            # not run on purpose: not an outage, so not an execution either
            execution, candidates = job.execution()
            executions.append(execution)
            raw_count += execution.raw_count
            pool.extend(candidates)
            timing.provider_request_count += job.requests_sent
            timing.fanout_rounds[job.choice.provider] = job.rounds
            setattr_ms(timing, job.choice.provider, execution.elapsed_ms)
        timing.query_count = timing.provider_request_count
        timing.searxng_planned = any(c.provider == "searxng" for c in plan.selected)
        timing.searxng_used = any(j.choice.provider == "searxng" and j.requests_sent > 0 for j in jobs)

        with stopwatch() as rank_time:
            merged = dedupe_candidates(pool)
            challenge_keys = self._challenge_keys(jobs, merged) if self.neutral_queries else []
            if resolved is not None:
                merged = [prescreen(candidate, resolved, context_terms=context_terms) for candidate in merged]
            ranked = rank_candidates(merged)
        timing.ranking_ms += rank_time[0]
        timing.candidate_count = len(merged)
        if truncate:
            ranked = ranked[: self.max_results]
        timing.router_ms = (time.perf_counter() - started) * 1000.0
        return SearchRun(
            status=_overall(executions, len(merged)),
            plan=plan,
            executions=executions,
            candidates=ranked,
            raw_count=raw_count,
            merged_count=len(merged),
            ranked_count=len(ranked),
            timing=timing,
            challenge_keys=challenge_keys,
        )

    # -- execution helpers ------------------------------------------------------------------------

    @staticmethod
    def _challenge_keys(jobs: list["_Job"], merged: list[RetrievalCandidate]) -> list[str]:
        """Canonical keys of merged candidates that only a figure-free query returned (the claim's figure was not in
        any query that found them). Empty unless a neutral query actually ran."""
        from sourceroot.pipeline.retrieve import _keys

        if not any(
            o.error is None and o.trace.query.purpose in NEUTRAL_PURPOSES for j in jobs for o in j.outcomes
        ):
            return []
        specific = {k for j in jobs for c in j.candidates_for(False) for k in _keys(c)}
        neutral = {k for j in jobs for c in j.candidates_for(True) for k in _keys(c)}
        return [
            c.document.canonical_key for c in merged
            if set(_keys(c)) & neutral and not set(_keys(c)) & specific
        ]

    @staticmethod
    def _pool(jobs: list["_Job"]) -> list[RetrievalCandidate]:
        """Candidates found so far, in plan order then query order (the order dedupe depends on)."""
        pool: list[RetrievalCandidate] = []
        for job in jobs:
            pool.extend(job.candidates_so_far())
        return pool

    def _run_parts(self, parts: list[tuple["_Job", list[Query]]]) -> None:
        """Run each job's slice of queries; jobs concurrently, a job's own queries in ordered chunks."""
        parts = [(job, queries) for job, queries in parts if queries]
        if not parts:
            return
        bounded_map(
            lambda part: part[0].run(part[1], per_query_limit=self.per_query_limit,
                                     workers=self.query_concurrency if part[0].choice.provider in SCHOLARLY_ROUTES else 1),
            parts,
            max_workers=self.provider_concurrency,
        )

    def _job(
        self,
        choice: ProviderChoice,
        target: ClaimTarget | None,
        text: str,
        context_terms: list[str],
        context_strong: list[str],
    ) -> "_Job":
        queries = queries_for_route(
            choice.provider, target=target, text=text, max_queries=self.max_queries,
            context_terms=context_terms, context_strong=context_strong,
        )
        if self.neutral_queries and target is not None and choice.provider in CORE_ROUTES:
            queries = merge_two_sided(
                queries, build_neutral_queries(target, count=self.neutral_queries, context_terms=context_terms),
            )
        return _Job(choice=choice, provider=self.registry.get(choice.provider), queries=queries)

    def search(
        self,
        claim: AtomicClaim,
        *,
        input_type: str = "text",
        source_url: str | None = None,
    ) -> SearchRun:
        context = build_search_context(claim, input_type=input_type, source_url=source_url)
        return self.execute(context, claim=claim)



SCHOLARLY_ROUTES: tuple[str, ...] = ("openalex", "crossref")
_BREAKER_FAILURES = 2                 # unreachable/timed-out queries, with no success, before a provider is given up on
_BREAKER_LABELS = frozenset({"unavailable", "timeout"})


def setattr_ms(timing: SearchTiming, provider: str, elapsed_ms: float | None) -> None:
    field_name = {"openalex": "openalex_ms", "crossref": "crossref_ms", "searxng": "searxng_ms"}.get(provider)
    if field_name and elapsed_ms is not None:
        setattr(timing, field_name, round(elapsed_ms, 1))


@dataclass
class _Job:
    """One selected provider for one search: its planned queries and everything it has returned so far.

    A job is only ever touched by one thread at a time (the router hands a job's slice of queries to one
    worker, then waits), so it needs no lock."""

    choice: ProviderChoice
    provider: SearchProvider | None
    queries: list[Query]
    outcomes: list[QueryOutcome] = field(default_factory=list)
    cursor: int = 0                   # queries handed out so far, in order
    elapsed_ms: float = 0.0
    rounds: int = 0
    requests_sent: int = 0
    crashed: Exception | None = None
    tripped: SearchError | None = None

    def take(self, count: int | None) -> list[Query]:
        end = len(self.queries) if count is None else min(self.cursor + count, len(self.queries))
        part = self.queries[self.cursor:end]
        self.cursor = end
        return part

    def candidates_for(self, neutral: bool) -> list[RetrievalCandidate]:
        if self.crashed is not None:
            return []
        return [
            c for o in self.outcomes if o.error is None
            and (o.trace.query.purpose in FIGURE_FREE_PURPOSES) == neutral for c in o.candidates
        ]

    def candidates_so_far(self) -> list[RetrievalCandidate]:
        if self.crashed is not None:
            return []
        return [c for o in self.outcomes if o.error is None for c in o.candidates]

    def run(self, queries: list[Query], *, per_query_limit: int, workers: int) -> None:
        """Search ``queries`` in order, ``workers`` at a time. A chunk always finishes before the next
        starts, so what gets skipped after an outage never depends on timing."""
        assert self.provider is not None
        started = time.perf_counter()
        self.rounds += 1
        provider = self.provider
        index = 0
        while index < len(queries) and self.crashed is None and self.tripped is None:
            chunk = queries[index:index + workers]
            index += len(chunk)
            results = bounded_map(
                lambda q: search_one(q, provider, per_query_limit=per_query_limit), chunk, max_workers=workers,
            )
            for result in results:
                if isinstance(result, Exception):
                    self.crashed = result
                    continue
                self.outcomes.append(result)
                self.requests_sent += 1
            self._check_breaker()
        for query in queries[index:]:        # not sent: the provider is down or failed outright
            error = self.tripped
            self.outcomes.append(QueryOutcome(
                candidates=[],
                trace=QueryTrace(query=query, provider=provider.name,
                                 error="skipped: provider unreachable earlier in this search"),
                error=error,
            ))
        self.elapsed_ms += (time.perf_counter() - started) * 1000.0

    def _check_breaker(self) -> None:
        """Stop sending to a provider that has only failed (twice) since this search began: a dead
        host costs a full connect timeout per query, and a fifth identical failure tells us nothing."""
        if any(o.error is None for o in self.outcomes):
            return
        bad = [o.error for o in self.outcomes if o.error is not None and o.error.label in _BREAKER_LABELS]
        if len(bad) >= _BREAKER_FAILURES:
            self.tripped = bad[-1]

    def skipped_by_sufficiency(self, reason: str | None) -> bool:
        return bool(reason) and self.provider is not None and self.choice.provider == "searxng" and self.cursor == 0

    def execution(self) -> tuple[ProviderExecution, list[RetrievalCandidate]]:
        choice = self.choice
        if self.provider is None:
            return ProviderExecution(
                provider=choice.provider,
                status="unavailable",
                reason=choice.reason,
                query_count=len(self.queries),
                queries=[q.text for q in self.queries],
                failure_code="unavailable",
                failure="unavailable: provider is not registered",
            ), []
        done = self.queries[:self.cursor]
        query_text = [q.text for q in done]
        if self.crashed is not None:
            code = self.crashed.label if isinstance(self.crashed, SearchError) else "error"
            return ProviderExecution(
                provider=choice.provider,
                status="unavailable",
                reason=choice.reason,
                query_count=len(done),
                queries=query_text,
                failure_code=code,
                failure=f"{code}: {self.crashed}"[:200],
                elapsed_ms=self.elapsed_ms,
            ), []
        run = provider_run_from(done, self.outcomes)
        failed = run.failed
        return ProviderExecution(
            provider=choice.provider,
            status="unavailable" if failed else "success",
            reason=choice.reason,
            query_count=len(done),
            queries=query_text,
            raw_count=sum(trace.raw_count for trace in run.query_traces),
            normalized_count=len(run.candidates),
            failure_code=failed.label if failed else None,
            failure=f"{failed.label}: {failed}"[:200] if failed else None,
            elapsed_ms=self.elapsed_ms,
        ), ([] if failed else list(run.candidates))
