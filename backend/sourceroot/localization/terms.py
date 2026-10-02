"""Deterministic lexical terms for localization.

Claim terms come from the structured ClaimTarget only (phenomenon, population,
qualifier_terms, geography, time_period) through the SAME `content_terms`
normalizer retrieval uses: lowercase, stopwords removed, hyphenated compounds
kept whole, bare numbers dropped. Matching uses the same rule as retrieval's
prescreen: exact token, trivial plural/singular, or every part of a hyphenated
compound. No stemming beyond that, no synonyms ("human-caused" does not match
"anthropogenic" here — see README; that decision is deliberate and documented).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sourceroot.contracts import ClaimTarget
from sourceroot.pipeline.query import content_terms

_TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class Token:
    text: str
    start: int
    end: int


def tokenize(text: str) -> list[Token]:
    """Lowercase word tokens with character offsets (hyphenated compounds kept whole)."""
    return [Token(m.group(0), m.start(), m.end()) for m in _TOKEN.finditer(text.lower())]


@dataclass(frozen=True)
class ClaimTerms:
    phenomenon: list[str] = field(default_factory=list)
    population: list[str] = field(default_factory=list)
    qualifier: list[str] = field(default_factory=list)
    geography: list[str] = field(default_factory=list)
    time_period: list[str] = field(default_factory=list)

    @property
    def topic(self) -> list[str]:
        """Distinct phenomenon + population terms, in order (the terms proximity looks at)."""
        seen: set[str] = set()
        out: list[str] = []
        for t in [*self.phenomenon, *self.population]:
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out


def claim_terms(target: ClaimTarget) -> ClaimTerms:
    """Only fields that exist on the frozen ClaimTarget; nothing is invented.

    Population terms already counted as phenomenon are dropped (same convention as
    retrieval prescreen) so a shared word like "emissions" is not scored twice.
    """
    phen = content_terms(target.phenomenon)
    pop = [t for t in content_terms(target.population) if t not in phen]
    return ClaimTerms(
        phenomenon=phen,
        population=pop,
        qualifier=content_terms(" ".join(target.qualifier_terms)) if target.qualifier_terms else [],
        geography=content_terms(target.geography),
        time_period=content_terms(target.time_period),
    )


def _matches(term: str, token: str) -> bool:
    if term == token:
        return True
    if term.endswith("s") and term[:-1] == token:
        return True
    if token in (term + "s", term + "es"):
        return True
    return False


def term_positions(term: str, tokens: list[Token]) -> list[Token]:
    """Tokens matching `term` under the retrieval rule. A hyphenated term also matches its
    parts appearing adjacently ("human caused") or fused ("humancaused")."""
    hits = [t for t in tokens if _matches(term, t.text)]
    if hits or "-" not in term:
        return hits
    parts = term.split("-")
    fused = "".join(parts)
    hits = [t for t in tokens if t.text == fused]
    for i in range(len(tokens) - len(parts) + 1):
        if all(_matches(p, tokens[i + j].text) for j, p in enumerate(parts)):
            hits.append(Token(term, tokens[i].start, tokens[i + len(parts) - 1].end))
    return hits


def overlap(terms: list[str], tokens: list[Token]) -> tuple[float, list[str]]:
    """(fraction of `terms` present, the matched terms). 0.0 / [] when there are no terms."""
    if not terms:
        return 0.0, []
    matched = [t for t in terms if term_positions(t, tokens)]
    return len(matched) / len(terms), matched
