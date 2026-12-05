"""Context compatibility: is a numerically matching passage about the SAME thing as the claim?

`scoring.py` answers "does the passage carry the number, and do some claim words sit near it".
That is not enough. "More than 500 people have died" shares nothing but generic words (people, died)
with "7000 people are waiting for a transplant; 430 people died on the waiting list", and the
comparator ("more than 500") is satisfied by 7000. This module is the second, independent gate:

    anchors     the claim's SPECIFIC words (phenomenon, population, geography, qualifiers) with the generic
                impact words ("people", "died", "killed", ...) and the attribution scaffolding ("according to
                posts circulating online") removed. Same vocabulary the query builder uses.
    context     the search context chosen with the claim (a place, an event, a population, a named entity).
                It is a retrieval / localization CONSTRAINT only. It is never added to the claim and never
                counts as quoted evidence.
    support     passage text + its section / caption + the document title (or first heading). Never other passages.

Rules (all deterministic, each one is a reason code on the passage):

    PHENOMENON_MISMATCH          the claim (or its context) names a topic and the passage shares none of it
    GEOGRAPHY_MISMATCH           an underspecified claim inherits a place and the passage never mentions it
    INSUFFICIENT_CONTEXT_SUPPORT an underspecified claim with context, and the passage matches no context signal
    CONTEXT_MISMATCH             the passage is plainly from another domain (clinical vs disaster, ...) and
                                 shares too little of the claim to excuse it
    NUMERIC_MATCH_ONLY           the figure matches and nothing else does (accompanies a rejection)
    POPULATION_MISMATCH          soft: the claim's population is absent and the passage names a different one.
                                 It demotes the passage, it does not hide it: a changed population is
                                 something the stance stage must see.

The first four reject. The domain clusters are deliberately tiny (a few distinctive words each); a veto
needs two distinct hits in the passage AND a weak anchor overlap, so legitimate cross-domain evidence
("air pollution ... patients admitted to hospital") is untouched while it still matches the claim's anchors.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from sourceroot.contracts import ClaimTarget
from sourceroot.pipeline.query import (
    claim_is_underspecified,
    content_terms,
    query_content_terms,
    specific_terms,
)

PHENOMENON_MISMATCH = "PHENOMENON_MISMATCH"
GEOGRAPHY_MISMATCH = "GEOGRAPHY_MISMATCH"
POPULATION_MISMATCH = "POPULATION_MISMATCH"
CONTEXT_MISMATCH = "CONTEXT_MISMATCH"
INSUFFICIENT_CONTEXT_SUPPORT = "INSUFFICIENT_CONTEXT_SUPPORT"
NUMERIC_MATCH_ONLY = "NUMERIC_MATCH_ONLY"

COMPAT_REASON_CODES = frozenset({
    PHENOMENON_MISMATCH, GEOGRAPHY_MISMATCH, POPULATION_MISMATCH,
    CONTEXT_MISMATCH, INSUFFICIENT_CONTEXT_SUPPORT, NUMERIC_MATCH_ONLY,
})
# Codes that reject the passage as evidence. POPULATION_MISMATCH only demotes.
BLOCKING_CODES = frozenset({
    PHENOMENON_MISMATCH, GEOGRAPHY_MISMATCH, CONTEXT_MISMATCH, INSUFFICIENT_CONTEXT_SUPPORT,
})

# A passage must share at least this fraction of the claim's anchors to survive a domain conflict.
DOMAIN_VETO_BELOW_ANCHOR_FRACTION = 0.5
# Distinct domain words needed in a passage before it counts as "from" that domain.
DOMAIN_MIN_HITS = 2
# Rank-total penalty for POPULATION_MISMATCH (a demotion, never a rejection).
POPULATION_PENALTY = 1.0
# A weak anchor overlap (at most this many anchors) plus this many distinct foreign-domain words is also a veto,
# for claims that are one or two words long ("protein intake").
DOMAIN_VETO_FOREIGN_HITS = 3
DOMAIN_VETO_MAX_ANCHORS = 1
# An underspecified claim that has context needs a context-topic hit, or at least this many of its own anchors.
UNDERSPECIFIED_MIN_OWN_ANCHORS = 2
# Context-supported threshold. The claim's own words are generic and often noisy ("posts circulating online"), so a
# passage that says "floods killed 520 people" scores low on them. A COMPATIBLE passage earns a bounded bonus for the
# context it actually matched, but only if it also shares something of the claim's own words near the figure.
W_CONTEXT_TOPIC = 1.0
W_CONTEXT_PLACE = 0.5
SUPPORT_MIN_BASE_SCORE = 0.5


def stem(token: str) -> str:
    """Conservative suffix folding so flood / floods / flooded / flooding and earthquake(s) agree.
    Short words are never cut ("died" stays "died")."""
    t = token.lower()
    for suffix in ("ing", "ed", "es", "s"):
        if t.endswith(suffix) and len(t) - len(suffix) >= 4:
            t = t[: -len(suffix)]
            break
    if t.endswith("e") and len(t) > 4:
        t = t[:-1]
    return t


def _stems(text: str | None) -> frozenset[str]:
    if not text:
        return frozenset()
    out: set[str] = set()
    for raw in _split(text.lower()):
        out.add(stem(raw))
        if "-" in raw:
            out.update(stem(part) for part in raw.split("-") if part)
    return frozenset(out)


def _split(text: str) -> list[str]:
    word: list[str] = []
    words: list[str] = []
    for ch in text:
        if ch.isalnum() or (ch == "-" and word):
            word.append(ch)
        elif word:
            words.append("".join(word).strip("-"))
            word = []
    if word:
        words.append("".join(word).strip("-"))
    return [w for w in words if w]


def _term_present(term: str, support: frozenset[str]) -> bool:
    parts = [p for p in term.split("-") if p] or [term]
    return all(stem(p) in support for p in parts)


def _group_present(group: Sequence[str], support: frozenset[str]) -> bool:
    """A multi-word context value (a place, an event) is present when all (<=2 words) or all but one of
    its words are."""
    if not group:
        return False
    hits = sum(1 for term in group if _term_present(term, support))
    need = len(group) if len(group) <= 2 else len(group) - 1
    return hits >= need


# --- tiny domain clusters ------------------------------------------------------------------------
# Distinctive vocabulary only. Words that live in several domains ("died", "protein", "model") are left out,
# so a cluster hit says something. Extend by test, not by intuition.
_DOMAINS: dict[str, frozenset[str]] = {
    name: frozenset(stem(w) for w in words.split())
    for name, words in {
        "clinical": "patient tumour tumor cancer surgery surgical clinical transplant organ diagnosis "
                    "chemotherapy hospital donor recipient oncology",
        "disaster": "flood flooding earthquake cyclone hurricane landslide wildfire disaster rescue evacuation "
                    "rainfall monsoon tsunami drought storm",
        "climate": "emission greenhouse carbon methane climate warming livestock deforestation fossil pollution "
                   "renewable",
        "computing": "network software server algorithm protocol bandwidth database router packet encryption "
                     "computer",
        "nutrition": "protein calorie diet nutrient vitamin carbohydrate meal intake",
        "economy": "gdp inflation unemployment wage tax revenue recession tariff",
    }.items()
}

_POPULATIONS: frozenset[str] = frozenset(stem(w) for w in """
    children child adults adult elderly women woman men man infants infant adolescents teenagers students student
    patients patient workers worker farmers farmer teachers teacher doctors doctor residents resident voters
    seniors girls boys pregnant veterans refugees
""".split())


def _domain_hits(support: frozenset[str]) -> dict[str, int]:
    """Distinct domain words per cluster, only for clusters the text actually touches twice or more."""
    hits = {name: len(words & support) for name, words in _DOMAINS.items()}
    return {name: n for name, n in hits.items() if n >= DOMAIN_MIN_HITS}


# --- the context -----------------------------------------------------------------------------------

Group = tuple[str, ...]


@dataclass(frozen=True)
class LocalizationContext:
    """Search context reduced to matchable term groups. Built from ``ClaimSearchContext``; nothing here is
    ever merged into the claim."""

    topic: tuple[Group, ...] = ()      # phenomenon / population / named entities
    place: tuple[Group, ...] = ()      # geography
    time: tuple[Group, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.topic or self.place or self.time)

    @classmethod
    def from_search_context(cls, ctx: Any) -> "LocalizationContext | None":
        """Duck-typed on ``ClaimSearchContext`` (geography / phenomenon / population / time / entities
        lists of values with ``.value``). Attribution is never a constraint. None when there is nothing."""
        if ctx is None:
            return None

        def groups(items: Iterable[Any]) -> tuple[Group, ...]:
            seen: set[Group] = set()
            out: list[Group] = []
            for item in items or ():
                value = getattr(item, "value", item)
                terms = tuple(content_terms(str(value)))
                if terms and terms not in seen:
                    seen.add(terms)
                    out.append(terms)
            return tuple(out)

        built = cls(
            topic=groups([*getattr(ctx, "phenomenon", ()), *getattr(ctx, "population", ()),
                          *getattr(ctx, "entities", ())]),
            place=groups(getattr(ctx, "geography", ())),
            time=groups(getattr(ctx, "time", ())),
        )
        return None if built.empty else built


@dataclass(frozen=True)
class Anchors:
    terms: tuple[str, ...]
    population: tuple[str, ...]
    underspecified: bool
    has_geography: bool
    domains: frozenset[str]


def claim_anchors(target: ClaimTarget, context: LocalizationContext | None = None) -> Anchors:
    """The claim's specific words. Computed once per localization, not per passage."""
    phen = query_content_terms(target.phenomenon) or content_terms(target.phenomenon)
    pop = [t for t in query_content_terms(target.population) if t not in phen]
    geography = content_terms(" ".join([target.geography or "", *target.qualifier_terms]))
    terms = specific_terms(phen, pop, geography)
    population = tuple(t for t in specific_terms(pop) if t not in phen)
    domain_words: set[str] = {stem(t) for t in [*phen, *pop, *geography]}
    if context is not None:
        for group in context.topic:
            domain_words.update(stem(t) for t in group)
    claim_domains = frozenset(name for name, words in _DOMAINS.items() if words & domain_words)
    return Anchors(
        terms=tuple(terms), population=population, underspecified=claim_is_underspecified(target),
        has_geography=bool(target.geography), domains=claim_domains,
    )


def document_scope(title: str | None, headings: Iterable[str] = ()) -> frozenset[str]:
    """Stems for what the whole document is about. Only the document title (or, with no title, its first
    heading). Never other passages: a neighbouring paragraph about Nepal must not vouch for an unrelated
    figure elsewhere on the page."""
    if title and title.strip():
        return _stems(title)
    for heading in headings:
        return _stems(heading)
    return frozenset()


@dataclass
class Compat:
    ok: bool = True
    reasons: list[str] = field(default_factory=list)       # every code that applies, blocking first
    signals: dict[str, list[str]] = field(default_factory=dict)
    penalty: float = 0.0
    support_bonus: float = 0.0       # context-supported score; only for a compatible underspecified-claim passage

    @property
    def blocking(self) -> list[str]:
        return [r for r in self.reasons if r in BLOCKING_CODES]


def assess(
    anchors: Anchors,
    context: LocalizationContext | None,
    *,
    text: str,
    scope: str | None,
    doc_scope: frozenset[str],
    has_numeric_hit: bool,
) -> Compat:
    """Compatibility of one passage with the claim (and, for an underspecified claim, its context)."""
    passage_stems = _stems(text)
    support = passage_stems | _stems(scope) | doc_scope

    matched_anchors = [t for t in anchors.terms if _term_present(t, support)]
    applies = context is not None and anchors.underspecified
    topic_hits = [" ".join(g) for g in (context.topic if applies else ()) if _group_present(g, support)]
    place_hits = [" ".join(g) for g in (context.place if applies else ()) if _group_present(g, support)]
    signals = {k: v for k, v in (("anchors", matched_anchors), ("context_topic", topic_hits),
                                 ("context_place", place_hits)) if v}

    reasons: list[str] = []

    # R1 - the claim names something specific and the passage shares none of it.
    if anchors.terms and not matched_anchors and not topic_hits:
        reasons.append(PHENOMENON_MISMATCH)

    if applies:
        assert context is not None
        # R2 - an underspecified claim leans on its context: it must be supported by it. Its own one or two
        # specific words ("risk") are too weak to carry a match alone.
        topic_ok = bool(topic_hits) or len(matched_anchors) >= UNDERSPECIFIED_MIN_OWN_ANCHORS
        if context.topic and not topic_ok and PHENOMENON_MISMATCH not in reasons:
            reasons.append(PHENOMENON_MISMATCH)
        if context.place and not anchors.has_geography and not place_hits:
            reasons.append(GEOGRAPHY_MISMATCH if (topic_hits or matched_anchors) else INSUFFICIENT_CONTEXT_SUPPORT)
        if not signals and INSUFFICIENT_CONTEXT_SUPPORT not in reasons:
            reasons.append(INSUFFICIENT_CONTEXT_SUPPORT)

    # R3 - a plain domain conflict with too little overlap to excuse it.
    if anchors.domains:
        fraction = (len(matched_anchors) / len(anchors.terms)) if anchors.terms else (1.0 if topic_hits else 0.0)
        foreign = {n: hits for n, hits in _domain_hits(passage_stems | doc_scope).items() if n not in anchors.domains}
        if foreign and (anchors.terms or applies):
            weak = fraction < DOMAIN_VETO_BELOW_ANCHOR_FRACTION or (
                len(matched_anchors) <= DOMAIN_VETO_MAX_ANCHORS and max(foreign.values()) >= DOMAIN_VETO_FOREIGN_HITS
            )
            if weak:
                reasons.append(CONTEXT_MISMATCH)

    blocked = [r for r in reasons if r in BLOCKING_CODES]
    if blocked and has_numeric_hit and not signals:
        reasons.append(NUMERIC_MATCH_ONLY)

    penalty = 0.0
    if anchors.population and not any(_term_present(t, support) for t in anchors.population):
        foreign_pop = (passage_stems & _POPULATIONS) - {stem(t) for t in anchors.population}
        if foreign_pop:
            reasons.append(POPULATION_MISMATCH)
            penalty = POPULATION_PENALTY

    ordered = sorted(dict.fromkeys(reasons), key=lambda r: (r not in BLOCKING_CODES, reasons.index(r)))
    bonus = 0.0
    if not blocked and applies:
        bonus = (W_CONTEXT_TOPIC if topic_hits else 0.0) + (W_CONTEXT_PLACE if place_hits else 0.0)
    return Compat(ok=not blocked, reasons=ordered, signals=signals, penalty=penalty, support_bonus=bonus)


__all__ = [
    "Anchors", "BLOCKING_CODES", "COMPAT_REASON_CODES", "Compat", "LocalizationContext",
    "assess", "claim_anchors", "document_scope", "stem",
    "PHENOMENON_MISMATCH", "GEOGRAPHY_MISMATCH", "POPULATION_MISMATCH", "CONTEXT_MISMATCH",
    "INSUFFICIENT_CONTEXT_SUPPORT", "NUMERIC_MATCH_ONLY",
]
