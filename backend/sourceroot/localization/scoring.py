"""Deterministic passage scoring: numeric match (gate) + inspectable context components.

    numeric      numbers.match_numbers(target.number, fact.number, direction) per fact; the best
                 hit sets the numeric component (STRONG kinds > COMPATIBLE kinds). No hit -> 0.
    phenomenon   W_PHENOMENON * fraction of phenomenon terms present in the passage TEXT
    population   W_POPULATION * fraction of population terms present in the passage TEXT
    context      W_CONTEXT    * fraction of topic terms present in section / caption / column headers
                 (context is context: it never pretends those words are in the quoted text)
    qualifier / geography / time_period   W_* * fraction present in text
    proximity    W_PROXIMITY  * fraction of distinct topic terms whose nearest occurrence lies within
                 PROXIMITY_WINDOW_CHARS of the matched number (0 when there is no numeric hit)

    context_score = everything except numeric.  Evidence requires BOTH a numeric hit AND
    context_score >= MIN_CONTEXT_SCORE. "Feed contained 14.5 percent CP" has a perfect numeric
    hit and a context score of 0.0 -> not evidence.

Weights are module constants so a trace can be reproduced by hand.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sourceroot.contracts import ClaimTarget, NumericFact
from sourceroot.localization.terms import ClaimTerms, Token, overlap, term_positions, tokenize
from sourceroot.numbers import match_numbers

# --- numeric component ---------------------------------------------------------------------
STRONG_KINDS: tuple[str, ...] = ("exact", "rounded", "within_tolerance")
COMPATIBLE_KINDS: tuple[str, ...] = ("range_match", "transformed", "comparator_satisfied")
NUMERIC_WEIGHTS: dict[str, float] = {
    "exact": 4.0,
    "rounded": 4.0,
    "within_tolerance": 3.5,
    "range_match": 3.0,
    "transformed": 3.0,
    "comparator_satisfied": 3.0,
}
_KIND_RANK = {k: i for i, k in enumerate([*STRONG_KINDS, *COMPATIBLE_KINDS])}

# --- context components --------------------------------------------------------------------
W_PHENOMENON = 3.0
W_POPULATION = 1.5
W_CONTEXT = 2.0          # section heading / caption (context, never quoted)
W_QUALIFIER = 0.5
W_GEOGRAPHY = 0.5
W_TIME_PERIOD = 0.5
W_PROXIMITY = 1.0
PROXIMITY_WINDOW_CHARS = 300

# Minimum context score for a numerically matching passage to count as evidence.
# Reachable by: half the phenomenon terms in the text (1.5); or a heading/caption carrying
# >= 3/4 of the topic terms (>= 1.5); or one phenomenon term + one population term with
# the number nearby (e.g. 0.75 + 0.375 + 0.4). NOT reachable by a single shared word next
# to the number (0.75 + ~0.2), and never by a number alone (0.0).
MIN_CONTEXT_SCORE = 1.5


@dataclass(frozen=True)
class NumericHit:
    fact: NumericFact
    kind: str                       # NumericMatchKind other than no_match
    transform: str | None
    flags: list[str]
    weight: float

    @property
    def strong(self) -> bool:
        return self.kind in STRONG_KINDS


def best_numeric_hit(target: ClaimTarget, facts: list[NumericFact]) -> NumericHit | None:
    """The best-matching numeric fact under numbers.match_numbers (strong > compatible; ties
    broken by document order). None when no fact is compatible."""
    best: NumericHit | None = None
    for fact in facts:
        m = match_numbers(target.number, fact.number, direction=target.direction)
        if m.kind == "no_match":
            continue
        hit = NumericHit(fact=fact, kind=m.kind, transform=m.transform_applied, flags=list(m.flags),
                         weight=NUMERIC_WEIGHTS[m.kind])
        if best is None or _KIND_RANK[hit.kind] < _KIND_RANK[best.kind]:
            best = hit
    return best


@dataclass
class ContextScore:
    components: dict[str, float] = field(default_factory=dict)
    matched_text_terms: list[str] = field(default_factory=list)
    matched_context_terms: list[str] = field(default_factory=list)
    near_terms: list[str] = field(default_factory=list)

    @property
    def total(self) -> float:
        return round(sum(self.components.values()), 4)


def _proximity(topic: list[str], tokens: list[Token], hit: NumericHit | None) -> tuple[float, list[str]]:
    """Fraction of distinct topic terms with an occurrence within the window around the number."""
    if hit is None or not topic:
        return 0.0, []
    lo, hi = hit.fact.char_start, hit.fact.char_end
    near: list[str] = []
    for term in topic:
        positions = term_positions(term, tokens)
        if not positions:
            continue
        dist = min(max(lo - t.end, t.start - hi, 0) for t in positions)
        if dist <= PROXIMITY_WINDOW_CHARS:
            near.append(term)
    return len(near) / len(topic), near


def score_context(terms: ClaimTerms, text: str, context: str | None, hit: NumericHit | None) -> ContextScore:
    tokens = tokenize(text)
    ctx_tokens = tokenize(context) if context else []
    phen_frac, phen_hits = overlap(terms.phenomenon, tokens)
    pop_frac, pop_hits = overlap(terms.population, tokens)
    ctx_frac, ctx_hits = overlap(terms.topic, ctx_tokens)
    qual_frac, qual_hits = overlap(terms.qualifier, tokens)
    geo_frac, geo_hits = overlap(terms.geography, tokens)
    time_frac, time_hits = overlap(terms.time_period, tokens)
    prox_frac, near = _proximity(terms.topic, tokens, hit)

    components = {
        "phenomenon_overlap": round(W_PHENOMENON * phen_frac, 4),
        "population_overlap": round(W_POPULATION * pop_frac, 4),
        "context_overlap": round(W_CONTEXT * ctx_frac, 4),
        "qualifier_overlap": round(W_QUALIFIER * qual_frac, 4),
        "geography_overlap": round(W_GEOGRAPHY * geo_frac, 4),
        "time_period_overlap": round(W_TIME_PERIOD * time_frac, 4),
        "term_proximity": round(W_PROXIMITY * prox_frac, 4),
    }
    matched_text = sorted(set(phen_hits) | set(pop_hits) | set(qual_hits) | set(geo_hits) | set(time_hits))
    return ContextScore(components=components, matched_text_terms=matched_text, matched_context_terms=ctx_hits,
                        near_terms=near)


def passes_threshold(hit: NumericHit | None, context: ContextScore, *, min_context: float = MIN_CONTEXT_SCORE) -> bool:
    """The evidence gate: a compatible number AND enough surrounding claim context."""
    return hit is not None and context.total >= min_context
