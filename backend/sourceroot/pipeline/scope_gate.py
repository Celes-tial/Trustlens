"""Does this passage need a model to read its scope? Plain checks first.

The scope model call reads WHO / WHERE / WHEN a passage is about so plain code can compare it with the claim.
Most passages never need it: the claim states no group, place or period, or the evidence words already agree
with it. ``decide_scope_read`` looks for a deterministic population, geography or time-frame difference (or an
unresolved one) and asks for the call only then. Wording differences (causal, hedged, upper bound,
estimate, attribution) need no model at all: ``scope.compare_scope`` already finds them with plain code on the
claim and the verified evidence quote, and they are listed here only as signals.

Conservative by construction: when the passage does not state something the claim does, that is an
UNRESOLVED difference and the call is made. It is skipped only when the claim states nothing to compare or
the evidence demonstrably agrees.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sourceroot.claims import AtomicClaim
from sourceroot.pipeline.scope import (
    _SAMPLE_WORDS,
    _SYNONYMS,
    _YEAR,
    _age_tokens,
    _geo_terms,
    _is_global,
    _population_terms,
    _time_change,
    _tokens,
    _wording_changes,
    quote_in,
)

_GENERIC_GROUP = frozenset({"people", "person", "persons", "individuals", "individual"})


@dataclass(frozen=True)
class ScopeGateDecision:
    call: bool
    signals: tuple[str, ...] = field(default_factory=tuple)      # why a model read is wanted
    wording: tuple[str, ...] = field(default_factory=tuple)      # deterministic wording differences found
    skipped_reason: str | None = None                            # why it is not: stored as scope_skipped_reason


def _group_terms(text: str) -> set[str]:
    """Group words a text actually names (children, women, students, an age band), canonicalised."""
    found = {_SYNONYMS[t] for t in _tokens(text) if t in _SYNONYMS}
    return found | _age_tokens(text)


def _span(passage_text: str, evidence_quote: str | None) -> str:
    quote = (evidence_quote or "").strip()
    return quote if quote and quote_in(quote, passage_text) else passage_text


def decide_scope_read(
    claim: AtomicClaim, passage_text: str, evidence_quote: str | None = None,
) -> ScopeGateDecision:
    claim_text = claim.normalized_text or claim.source_text or ""
    span = _span(passage_text, evidence_quote)
    wording = tuple(sorted({c.kind for c in _wording_changes(claim_text, span)}))

    claim_group = _population_terms(claim.population) if claim.population else _group_terms(claim_text)
    claim_group = {t for t in claim_group if t not in _GENERIC_GROUP}
    claim_geo = _geo_terms(claim.geography) if claim.geography else set()
    claim_years = _YEAR.findall(claim.timeframe or "") or ([] if claim.timeframe else _YEAR.findall(claim_text))
    claim_period = claim.timeframe or " ".join(claim_years)

    signals: list[str] = []

    # who
    span_group = {t for t in _group_terms(span) if t not in _GENERIC_GROUP}
    if claim_group:
        if span_group - claim_group:
            signals.append("population_differs")
        elif not claim_group <= (span_group | set(_tokens(span))):
            signals.append("population_unstated")
    elif span_group:
        signals.append("evidence_names_a_group")
    if _SAMPLE_WORDS.search(span) and not _SAMPLE_WORDS.search(claim_text):
        signals.append("evidence_describes_a_sample")

    # where
    if claim_geo or (claim.geography and _is_global(claim.geography)):
        if bool(claim.geography) and _is_global(claim.geography) != _is_global(span):
            signals.append("geography_breadth_differs")
        elif claim_geo and not claim_geo <= set(_tokens(passage_text)):
            signals.append("geography_unstated")

    # when
    if claim_years or claim.timeframe:
        span_years = _YEAR.findall(span)
        if span_years:
            if _time_change(claim_period, span) is not None:
                signals.append("timeframe_differs")
        elif claim_years and not set(claim_years) <= set(_YEAR.findall(passage_text)):
            signals.append("timeframe_unstated")

    if signals:
        return ScopeGateDecision(True, tuple(signals), wording)
    if not (claim_group or claim_geo or claim_period or (claim.geography and _is_global(claim.geography))):
        return ScopeGateDecision(False, (), wording, skipped_reason="no_claim_scope")
    return ScopeGateDecision(False, (), wording, skipped_reason="scope_consistent")
