"""Deterministic evidence ranking, before any model is asked anything.

``order_sources`` decides which already-selected source to read first; ``rank_passages`` orders one source's
classifiable passages. Both are plain arithmetic over objective features, so the strongest evidence reaches the
model first and a weak or redundant passage may never need to.

A passage's score is a weighted sum of fifteen components in [0, 1]. No single one can carry it: an exact figure
in a passage about the wrong place, group or event loses to a close figure in the right one (the figure's weight
is 0.12 of 1.0). A passage whose figure DISAGREES on the same metric still scores a floor on the numeric
component (it may be the contradiction), so contradicting evidence is never ranked out of sight.

Source role and accessibility are inputs but weak ones: a role says what a document appears to be, accessibility
says how readable it is. Neither says it is right. Ranking decides ORDER only; it never removes a passage the
quality gate and stance gate would have kept.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sourceroot.attribution import has_attribution
from sourceroot.claims import AtomicClaim
from sourceroot.contracts import RetrievalCandidate
from sourceroot.localization.terms import overlap, tokenize
from sourceroot.pipeline.compare import ComparedPassage, SourceComparison, semantic_terms
from sourceroot.pipeline.query import content_terms
from sourceroot.pipeline.scope import _YEAR, _geo_terms, _population_terms
from sourceroot.pipeline.source_role import (
    PRIMARY_CLASS,
    AccessAssessment,
    RoleAssessment,
    assess_accessibility,
    classify_source_role,
)
from sourceroot.pipeline.stance import _same_metric, _skip_reason, numeric_relationship

# Weights sum to 1.0 (pinned by a test).
WEIGHTS: dict[str, float] = {
    "claim_overlap": 0.12, "numeric": 0.12, "unit": 0.04, "geography": 0.07, "population": 0.07,
    "phenomenon": 0.12, "timeframe": 0.05, "attribution": 0.06, "role": 0.09, "accessibility": 0.03,
    "primary_proximity": 0.05, "independence": 0.04, "freshness": 0.02, "quality": 0.06, "localization": 0.06,
}
_ROLE_WEIGHT = {
    "PRIMARY": 1.0, "OFFICIAL": 1.0, "ORIGINAL_RESEARCH": 1.0, "DATASET": 1.0,
    "SECONDARY_REPORT": 0.6, "NEWS_REPORT": 0.6, "UNKNOWN": 0.4, "BLOG": 0.3, "MIRROR": 0.1, "REPOST": 0.1,
}
_LINEAGE = frozenset({"reposts", "syndicated_from", "derived_from", "historical_copy_of", "quotes", "attributes_to"})
NUMERIC_DISAGREEMENT_FLOOR = 0.45


@dataclass(frozen=True)
class RankedEvidence:
    source: SourceComparison
    passage: ComparedPassage
    score: float
    components: dict[str, float] = field(default_factory=dict)
    contradiction_signal: bool = False      # same metric, different figure: must be read before stopping


@dataclass(frozen=True)
class PlannedSource:
    candidate: RetrievalCandidate
    role: RoleAssessment
    access: AccessAssessment
    priority: float
    original_rank: int


def order_sources(
    candidates: list[RetrievalCandidate], *, graph=None, cache=None,
) -> list[PlannedSource]:
    """Selected candidates in the order they should be fetched and read: strongest likely source first.

    ``priority = 0.45 * relevance rank + 0.35 * role + 0.20 * accessibility``. Ties keep the retrieval
    order. Every selected candidate is kept; only the order changes."""
    planned: list[PlannedSource] = []
    for index, candidate in enumerate(candidates):
        role = classify_source_role(candidate, graph=graph)
        access = assess_accessibility(candidate, cache=cache)
        priority = 0.45 * (1.0 / (1 + index)) + 0.35 * _ROLE_WEIGHT[role.role] + 0.20 * access.score
        planned.append(PlannedSource(candidate, role, access, round(priority, 6), index))
    return sorted(planned, key=lambda item: (-item.priority, item.original_rank))


def _fraction(terms: list[str], text: str) -> float:
    if not terms:
        return 0.5
    return overlap(terms, tokenize(text))[0]


def _same_lineage(graph, source_id: str, seen: frozenset[str]) -> bool:
    if graph is None or not seen:
        return False
    resolved = graph.resolve(source_id)
    if resolved is None:
        return False
    for edge in [*graph.outgoing_edges(resolved), *graph.incoming_edges(resolved)]:
        if edge.relation in _LINEAGE and (edge.from_id in seen or edge.to_id in seen):
            return True
    return False


def passage_components(
    claim: AtomicClaim,
    source: SourceComparison,
    passage: ComparedPassage,
    *,
    role: RoleAssessment,
    access: AccessAssessment,
    candidate: RetrievalCandidate | None = None,
    graph=None,
    seen_origins: frozenset[str] = frozenset(),
    freshness: str = "standard",
    today: date | None = None,
) -> tuple[dict[str, float], bool]:
    text = passage.text
    lower = text.lower()
    relation = numeric_relationship(claim, text)
    contradiction = relation == "no_match" and _same_metric(claim, text)
    if claim.number is None:
        numeric = 0.5
    elif relation is None:
        numeric = 0.3
    elif relation == "no_match":
        numeric = NUMERIC_DISAGREEMENT_FLOOR if contradiction else 0.1
    else:
        numeric = 1.0 if relation == "exact" else 0.85

    unit = (claim.number.unit or "").strip().lower() if claim.number is not None else ""
    unit_score = 0.5 if not unit else (1.0 if unit in lower else 0.6)

    geo_terms = sorted(_geo_terms(claim.geography)) if claim.geography else []
    geography = 0.5 if not geo_terms else sum(1 for t in geo_terms if t in lower) / len(geo_terms)
    pop_terms = sorted(_population_terms(claim.population)) if claim.population else []
    population = 0.5 if not pop_terms else sum(1 for t in pop_terms if t in lower) / len(pop_terms)

    claim_years = _YEAR.findall(claim.timeframe or "")
    timeframe = 0.5 if not claim_years else (1.0 if all(y in text for y in claim_years) else 0.3)

    phen_terms = content_terms(claim.phenomenon) or content_terms(claim.normalized_text or claim.source_text)
    sentence_terms, _entities = semantic_terms(claim)

    source_id = source.canonical_key
    proximity = 0.5
    if graph is not None:
        resolved = graph.resolve(source_id)
        if resolved is not None:
            outgoing = graph.outgoing_edges(resolved)
            incoming = graph.incoming_edges(resolved)
            if any(e.relation in _LINEAGE for e in outgoing):
                proximity = 0.2
            elif incoming and not outgoing:
                proximity = 1.0

    year = candidate.publication_year if candidate is not None else None
    this_year = (today or date.today()).year
    if freshness == "dynamic":
        freshness_score = 0.5 if year is None else (1.0 if year >= this_year - 1 else 0.2)
    else:
        freshness_score = 0.5

    quality = passage.quality_score if passage.quality_score is not None else 1.0
    localization = min(1.0, passage.context_score) if passage.passes_threshold else 0.4 * min(1.0, passage.context_score)

    components = {
        "claim_overlap": _fraction(sentence_terms, text),
        "numeric": numeric,
        "unit": unit_score,
        "geography": geography,
        "population": population,
        "phenomenon": _fraction(phen_terms, text),
        "timeframe": timeframe,
        "attribution": 0.3 if has_attribution(text) else 1.0,
        "role": _ROLE_WEIGHT[role.role],
        "accessibility": access.score,
        "primary_proximity": proximity,
        "independence": 0.3 if _same_lineage(graph, source_id, seen_origins) else 1.0,
        "freshness": freshness_score,
        "quality": max(0.0, min(1.0, quality)),
        "localization": max(0.0, min(1.0, localization)),
    }
    return components, contradiction


def rank_passages(
    claim: AtomicClaim,
    source: SourceComparison,
    *,
    role: RoleAssessment,
    access: AccessAssessment,
    candidate: RetrievalCandidate | None = None,
    graph=None,
    seen_origins: frozenset[str] = frozenset(),
    freshness: str = "standard",
    today: date | None = None,
    text_passages: int = 0,
) -> list[RankedEvidence]:
    """The source's passages the stance gate would send to the model, best first.

    Passages the gate skips (boilerplate, a different subject, below the evidence threshold, an unreadable
    source) are not ranked here; the stance stage records them as skipped with the same reason as before."""
    ranked: list[RankedEvidence] = []
    for passage in source.passages:
        if _skip_reason(source, passage, claim, text_passages=text_passages) is not None:
            continue
        components, contradiction = passage_components(
            claim, source, passage, role=role, access=access, candidate=candidate, graph=graph,
            seen_origins=seen_origins, freshness=freshness, today=today,
        )
        score = sum(WEIGHTS[name] * value for name, value in components.items())
        ranked.append(RankedEvidence(source, passage, round(score, 6), components, contradiction))
    return sorted(ranked, key=lambda item: (-item.score, item.passage.rank, item.passage.passage_id))


__all__ = [
    "PRIMARY_CLASS", "WEIGHTS", "PlannedSource", "RankedEvidence", "order_sources", "passage_components",
    "rank_passages",
]
