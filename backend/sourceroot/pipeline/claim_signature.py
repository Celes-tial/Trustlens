"""Conservative canonical claim signature, and the freshness class of a claim.

The signature answers one question: *is this the same proposition?* Two claims share a signature only when
every part that decides a stance agrees: the event or phenomenon, the figure (value, unit, comparator),
the geography, the population, the time frame, the attribution, the polarity and the hedging wording.

* "500 children died in the Nepal floods"  and  "In the Nepal floods, 500 children were killed"   -> same
* "500 children died ..."                   and  "500 people died ..."                            -> different
* "500 died in Nepal"                       and  "500 died in India"                              -> different
* "500 died in 2024"                        and  "500 died in 2019"                               -> different

When the signature cannot be trusted (no figure for a numeric claim, no topic terms) it is marked
``complete=False`` and the caller reuses nothing that depends on the claim's exact meaning. Equivalent
wording is matched; related-but-different claims are ``related`` and may share only lower-level artifacts
(search results, fetched documents, parsed text), never a stance.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from sourceroot.claims import AtomicClaim
from sourceroot.pipeline.query import content_terms
from sourceroot.pipeline.scope import (
    _AVERAGE, _BOUND_WORDS, _CAUSAL, _CONFIRMED, _ESTIMATED, _HEDGE, _HEDGE_CS, _UNIVERSAL,
)

SIGNATURE_VERSION = "1"

# People-words that decide who a figure is about. Present in the text even when the extractor left the
# population field empty, so "500 children died" can never collapse into "500 died".
_POPULATION_WORDS = frozenset({
    "children", "child", "kids", "infants", "babies", "adults", "women", "men", "girls", "boys", "people",
    "persons", "civilians", "soldiers", "workers", "students", "patients", "teachers", "migrants", "refugees",
    "residents", "voters", "elderly", "seniors", "adolescents", "teenagers", "youth", "farmers", "miners",
    "pupils", "employees", "citizens", "families", "households", "pregnant",
})
_NEGATION = re.compile(r"\b(?:not|no|never|none|without|neither|nor|cannot|can't|isn't|wasn't|didn't|doesn't|"
                       r"don't|hasn't|haven't|won't|failed to|denies|denied)\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d)\b")
_IRREGULAR = {"children": "child", "people": "person", "men": "man", "women": "woman", "died": "die",
              "dead": "die", "killed": "die", "deaths": "die", "death": "die", "dies": "die", "dying": "die"}


def _stem(term: str) -> str:
    if term in _IRREGULAR:
        return _IRREGULAR[term]
    if len(term) > 4 and term.endswith("ies"):
        return term[:-3] + "y"
    if len(term) > 3 and term.endswith("s") and not term.endswith("ss"):
        return term[:-1]
    return term


def _terms(text: str | None) -> tuple[str, ...]:
    return tuple(sorted({_stem(t) for t in content_terms(text)}))


def _number_tuple(claim: AtomicClaim) -> tuple | None:
    number = claim.number
    if number is None:
        return None
    return (
        round(number.value, 6), (number.unit or "").lower(), number.comparator, number.kind,
        None if number.range_low is None else round(number.range_low, 6),
        None if number.range_high is None else round(number.range_high, 6),
    )


def _wording(text: str) -> tuple[str, ...]:
    flags: list[str] = []
    if _CAUSAL.search(text):
        flags.append("causal")
    if _HEDGE_CS.search(text) or _HEDGE.search(text):
        flags.append("hedged")
    if _UNIVERSAL.search(text):
        flags.append("universal")
    if _AVERAGE.search(text):
        flags.append("average")
    if _BOUND_WORDS.search(text):
        flags.append("bound")
    if _CONFIRMED.search(text):
        flags.append("confirmed")
    if _ESTIMATED.search(text):
        flags.append("estimated")
    return tuple(flags)


@dataclass(frozen=True)
class ClaimSignature:
    claim_type: str
    topic: tuple[str, ...]
    figure: tuple | None
    geography: tuple[str, ...]
    population: tuple[str, ...]
    population_words: tuple[str, ...]
    timeframe: tuple[str, ...]
    years: tuple[str, ...]
    attribution: tuple[str, ...]
    qualifier: tuple[str, ...]
    entities: tuple[str, ...]
    polarity: Literal["affirmed", "negated"]
    wording: tuple[str, ...]
    quote: str | None
    complete: bool

    @property
    def digest(self) -> str:
        parts = repr((
            SIGNATURE_VERSION, self.claim_type, self.topic, self.figure, self.geography, self.population,
            self.population_words, self.timeframe, self.years, self.attribution, self.qualifier, self.entities,
            self.polarity, self.wording, self.quote,
        ))
        return hashlib.sha256(parts.encode("utf-8")).hexdigest()


def claim_signature(claim: AtomicClaim) -> ClaimSignature:
    text = claim.normalized_text or claim.source_text or ""
    figure = _number_tuple(claim)
    # The phenomenon the extractor named AND the words of the sentence itself: an extractor that wrote a vague
    # phenomenon must not make "floods in Nepal" and "floods in India" look like one claim.
    topic = _terms(" ".join(filter(None, [claim.phenomenon, text])))
    # Words that belong to another field are not part of the topic, so "died in Nepal" and "Nepal died" agree.
    other = set(_terms(claim.geography)) | set(_terms(claim.population)) | set(_terms(claim.timeframe))
    topic = tuple(t for t in topic if t not in other) or topic
    population_words = tuple(sorted({
        _stem(w) for w in re.findall(r"[a-z]+", text.lower()) if w in _POPULATION_WORDS
    }))
    years = tuple(sorted(set(_YEAR.findall(" ".join(filter(None, [claim.timeframe, text]))))))
    quote = None
    if claim.claim_type == "quotation":
        quote = re.sub(r"\s+", " ", claim.source_text).strip().lower()
    numeric = claim.number is not None or claim.statistical_claim is not None
    if numeric:
        complete = bool(topic) and figure is not None
    else:                       # no figure to anchor on: enough topic words, or the exact quotation
        complete = quote is not None or len(topic) >= 3
    return ClaimSignature(
        claim_type=claim.claim_type,
        topic=topic,
        figure=figure,
        geography=_terms(claim.geography),
        population=_terms(claim.population),
        population_words=population_words,
        timeframe=_terms(claim.timeframe),
        years=years,
        attribution=_terms(claim.attribution),
        qualifier=_terms(claim.qualifier),
        entities=tuple(sorted({e.strip().lower() for e in claim.entities if e.strip()})),
        polarity="negated" if _NEGATION.search(text) else "affirmed",
        wording=_wording(text),
        quote=quote,
        complete=complete,
    )


SignatureRelation = Literal["identical", "related", "different"]


def signature_relation(a: ClaimSignature, b: ClaimSignature) -> SignatureRelation:
    """``identical``: same proposition, a stance may be shared. ``related``: same topic, but a deciding
    field differs (or a signature is incomplete): share search/fetch/parse artifacts only. ``different``."""
    if a.complete and b.complete and a.digest == b.digest:
        return "identical"
    left, right = set(a.topic), set(b.topic)
    if left and right and len(left & right) / len(left | right) >= 0.5:
        return "related"
    return "different"


def localization_signature(claim: AtomicClaim, target_json: str, context_repr: str) -> str:
    """Key part for the localization cache: what localization actually reads (the target and the search
    context), not the claim's wording."""
    return hashlib.sha256(f"{SIGNATURE_VERSION}|{target_json}|{context_repr}".encode("utf-8")).hexdigest()


# --- freshness ---------------------------------------------------------------------------------

FreshnessClass = Literal["dynamic", "standard", "stable", "historical"]

_DYNAMIC = re.compile(
    r"\b(?:currently|current|now|today|tonight|this\s+(?:week|month|year|season)|so\s+far|as\s+of|latest|"
    r"recent(?:ly)?|breaking|ongoing|live|death\s+toll|casualt(?:y|ies)|injured|missing|evacuated|displaced|"
    r"has\s+(?:died|killed|risen|fallen|reached)|have\s+(?:died|been\s+killed|reached)|"
    r"is\s+the\s+(?:president|prime\s+minister|ceo|mayor|governor|chancellor|leader)|"
    r"leads?\s+(?:the\s+)?polls?|stock|share\s+price|exchange\s+rate|inflation\s+rate|unemployment\s+rate)\b",
    re.IGNORECASE,
)
_STABLE = re.compile(
    r"\b(?:study|studies|trial|randomi[sz]ed|meta-?analysis|cohort|journal|peer-reviewed|prevalence|"
    r"per\s*cent|percent|%|researchers|scientists|clinical|survey\s+of|boiling\s+point|speed\s+of\s+light)\b",
    re.IGNORECASE,
)

#: seconds an artifact may be reused before it is revalidated, by freshness class and namespace
TTL_BY_FRESHNESS: dict[str, dict[str, int]] = {
    "dynamic":    {"search": 1800,    "fetch": 1800},
    "standard":   {"search": 21_600,  "fetch": 21_600},
    "stable":     {"search": 604_800, "fetch": 604_800},
    "historical": {"search": 2_592_000, "fetch": 2_592_000},
}


def freshness_class(claim: AtomicClaim, *, today: date | None = None) -> FreshnessClass:
    """How quickly this claim's evidence can go stale.

    A breaking-news count or a current officeholder is ``dynamic`` (short reuse window). A claim tied only to
    old explicit years is ``historical`` (long). Research findings are ``stable`` (long). Anything else is
    ``standard``. The class changes only how long search and fetch artifacts are reused; a final conclusion is
    never taken from a cache.
    """
    today = today or date.today()
    text = " ".join(filter(None, [claim.normalized_text, claim.source_text, claim.timeframe]))
    years = [int(y) for y in _YEAR.findall(text)]
    dynamic = bool(_DYNAMIC.search(text))
    if years and max(years) <= today.year - 2:
        return "historical"
    if years and max(years) >= today.year - 1 and dynamic:
        return "dynamic"
    if dynamic:
        return "dynamic"
    if years and max(years) >= today.year - 1:
        return "standard"
    if _STABLE.search(text):
        return "stable"
    return "standard"


def ttl_for(namespace: str, freshness: str) -> int:
    """Reuse window in seconds for a TTL-bearing namespace; content-addressed ones use a fixed long window."""
    from sourceroot.cache.artifacts import CONTENT_TTL_S

    table = TTL_BY_FRESHNESS.get(freshness) or TTL_BY_FRESHNESS["standard"]
    return table.get(namespace, CONTENT_TTL_S)
