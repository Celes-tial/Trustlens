"""TrustLens claim extraction: ExtractedContent -> 0..N atomic checkable claims.

A segmenter proposes spans and language fields. This module checks that each
span was copied from the content, and it parses numbers only through numbers.py.
It does not search, and it does not change the single-statistic extract_claim()
path. Uncheckable or ungrounded proposals are dropped, not turned into claims.
"""

from __future__ import annotations

import re
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, Field

from sourceroot.contracts import Claim, ClaimTarget, NumericValue
from sourceroot.inputs.models import ExtractedContent
from sourceroot.numbers import extract_numeric_facts, normalize_number
from sourceroot.services.extraction import infer_direction

ClaimKind = Literal[
    "statistical",
    "factual",
    "quotation",
    "attribution",
    "event",
    "causal",
]


class ClaimCandidate(BaseModel):
    """Language proposal. No numeric value is accepted from the segmenter."""

    text: str
    claim_type: ClaimKind
    checkable: bool = True
    phenomenon: str | None = None
    population: str | None = None
    geography: str | None = None
    timeframe: str | None = None
    qualifier: str | None = None
    attribution: str | None = None
    entities: list[str] = Field(default_factory=list)
    statistic_text: str | None = None
    origin: Literal["llm", "deterministic"] = "deterministic"
    model: str | None = None


class AtomicClaim(BaseModel):
    """One checkable claim tied back to a span of ExtractedContent.text."""

    artifact_id: UUID
    claim_type: ClaimKind
    source_text: str
    char_start: int
    char_end: int
    normalized_text: str
    entities: list[str] = Field(default_factory=list)
    number: NumericValue | None = None
    phenomenon: str | None = None
    population: str | None = None
    geography: str | None = None
    timeframe: str | None = None
    qualifier: str | None = None
    attribution: str | None = None
    statistical_claim: Claim | None = None


class RejectedCandidate(BaseModel):
    text: str
    reason: str


class ClaimExtraction(BaseModel):
    """`claims` is the 0..N list the next stage may search. Nothing here was fetched."""

    claims: list[AtomicClaim] = Field(default_factory=list)
    rejected: list[RejectedCandidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ClaimSegmentationUnavailable(RuntimeError):
    """No segmenter is configured. This is not an empty document and not a claim."""


class ClaimSegmenter(Protocol):
    def segment(self, text: str) -> list[ClaimCandidate]: ...


class UnavailableClaimSegmenter:
    def segment(self, text: str) -> list[ClaimCandidate]:
        raise ClaimSegmentationUnavailable("Claim segmentation is not configured")


_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"“])")


class DeterministicClaimSegmenter:
    """Split sentences and mark a single number as statistical.

    Numbers come from ``numbers.py``. This segmenter does not call a model
    and does not decide whether a claim is true.
    """

    def segment(self, text: str) -> list[ClaimCandidate]:
        found: list[ClaimCandidate] = []
        for piece in _SENTENCE_BREAK.split(text or ""):
            sentence = " ".join(piece.split())
            if len(sentence) < 12 or sentence.endswith("?"):
                continue
            facts = extract_numeric_facts(sentence)
            if len(facts) == 1:
                fact = facts[0]
                found.append(ClaimCandidate(
                    text=sentence,
                    claim_type="statistical",
                    statistic_text=sentence[fact.char_start:fact.char_end],
                    origin="deterministic",
                ))
                continue
            lowered = f" {sentence.lower()} "
            if '"' in sentence or "“" in sentence or "”" in sentence:
                kind = "quotation"
            elif " because " in lowered or " causes " in lowered or " caused " in lowered:
                kind = "causal"
            else:
                kind = "factual"
            found.append(ClaimCandidate(text=sentence, claim_type=kind, origin="deterministic"))
        return found


def _locate(fragment: str, text: str) -> tuple[int, int] | None:
    if not fragment or fragment not in text:
        return None
    start = text.find(fragment)
    return start, start + len(fragment)


def _number_for(candidate: ClaimCandidate, source: str) -> tuple[NumericValue | None, str | None, str]:
    """Return (number, statistic phrase, method). A failure reason instead of a number uses the reason string.

    The third value is the frozen Claim.extraction_method when a statistical Claim is built.
    """
    if candidate.statistic_text and candidate.statistic_text.strip():
        phrase = candidate.statistic_text.strip()
        if phrase not in source:
            return None, "statistic_text is not inside the claim span", "llm"
        number = normalize_number(phrase)
        if number is None:
            return None, "statistic_text is not a single number", "llm"
        method = "llm" if candidate.origin == "llm" else "regex_fallback"
        return number, None, method
    facts = extract_numeric_facts(source)
    if len(facts) == 1:
        return facts[0].number, None, "regex_fallback"
    if candidate.claim_type == "statistical":
        if not facts:
            return None, "statistical claim has no number", "regex_fallback"
        return None, "statistical claim has more than one number", "regex_fallback"
    return None, None, "regex_fallback"


def _statistical_claim(source: str, number: NumericValue, candidate: ClaimCandidate, method: str) -> Claim:
    return Claim(
        raw_text=source,
        normalized_text=source.strip(),
        target=ClaimTarget(
            number=number,
            phenomenon=(candidate.phenomenon or source).strip(),
            population=candidate.population,
            geography=candidate.geography,
            time_period=candidate.timeframe,
            qualifier_terms=[candidate.qualifier.strip()] if candidate.qualifier and candidate.qualifier.strip() else [],
            direction=infer_direction(source),
        ),
        extraction_method=method,  # type: ignore[arg-type]
        extraction_model=candidate.model,
    )


def extract_atomic_claims(
    content: ExtractedContent,
    segmenter: ClaimSegmenter | None = None,
) -> ClaimExtraction:
    """Turn normalized content into checkable claims. An empty list is a valid result."""
    text = content.text or ""
    if not text.strip():
        return ClaimExtraction()
    segmenter = segmenter or UnavailableClaimSegmenter()
    try:
        candidates = segmenter.segment(text)
    except ClaimSegmentationUnavailable as exc:
        return ClaimExtraction(warnings=[str(exc)])
    except Exception as exc:
        return ClaimExtraction(warnings=[f"claim segmentation failed: {exc}"])

    claims: list[AtomicClaim] = []
    rejected: list[RejectedCandidate] = []
    seen: set[tuple[int, int, str]] = set()
    for candidate in candidates:
        fragment = candidate.text or ""
        span = _locate(fragment, text)
        if span is None:
            rejected.append(RejectedCandidate(text=fragment, reason="not grounded in the content"))
            continue
        if not candidate.checkable:
            rejected.append(RejectedCandidate(text=fragment, reason="not checkable"))
            continue
        start, end = span
        if (start, end, candidate.claim_type) in seen:
            rejected.append(RejectedCandidate(text=fragment, reason="duplicate claim"))
            continue
        number, problem, method = _number_for(candidate, fragment)
        if problem is not None:
            rejected.append(RejectedCandidate(text=fragment, reason=problem))
            continue
        seen.add((start, end, candidate.claim_type))
        statistical = None
        if candidate.claim_type == "statistical" and number is not None:
            statistical = _statistical_claim(fragment, number, candidate, method)
        claims.append(AtomicClaim(
            artifact_id=content.artifact_id,
            claim_type=candidate.claim_type,
            source_text=fragment,
            char_start=start,
            char_end=end,
            normalized_text=fragment.strip(),
            entities=list(candidate.entities),
            number=number,
            phenomenon=candidate.phenomenon,
            population=candidate.population,
            geography=candidate.geography,
            timeframe=candidate.timeframe,
            qualifier=candidate.qualifier,
            attribution=candidate.attribution,
            statistical_claim=statistical,
        ))
    return ClaimExtraction(claims=claims, rejected=rejected)
