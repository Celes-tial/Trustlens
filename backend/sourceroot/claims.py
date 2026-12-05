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
    "comparative",
    "other_checkable",
]


class ClaimCandidate(BaseModel):
    """Language proposal. No numeric value is accepted from the segmenter.

    ``text`` is the verbatim span the claim was read from. ``source_span`` and
    ``normalized_text`` are additive: a segmenter that splits a compound sentence sets
    ``source_span`` to the exact words it used and ``normalized_text`` to a standalone
    rewrite. The span is the audit trail and is never replaced by the rewrite.
    """

    text: str
    claim_type: ClaimKind
    checkable: bool = True
    source_span: str | None = None
    normalized_text: str | None = None
    comparison_target: str | None = None
    quoted_speaker: str | None = None
    not_checkable_reason: str | None = None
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
    comparison_target: str | None = None
    quoted_speaker: str | None = None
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


_STOPWORDS = frozenset(
    "that this with from have were been their about which would there after before also into over than "
    "they them said says will could more most some such when what who whom while where".split()
)
_WORD = re.compile(r"[a-z0-9]+")
MIN_NORMALIZED_GROUNDING = 0.7


_SUFFIXES = ("ing", "ed", "es", "ly", "s", "e")


def _stem(word: str) -> str:
    """Crude stem so "killing"/"killed" and "collapse"/"collapsed" compare equal. Grounding only; never shown."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    return word[:5]


def _content_words(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text.lower()) if len(w) > 3 and w not in _STOPWORDS}


def _number_keys(text: str) -> set[tuple[float, str]]:
    return {(round(f.number.value, 6), f.number.kind) for f in extract_numeric_facts(text)}


def _normalized_problem(span: str, normalized: str, content: str) -> str | None:
    """A rewrite may make a claim standalone. It may not add facts.

    Every number in the rewrite must already be in the source span, and at least 70% of its
    content words must appear somewhere in the content (a pronoun can be resolved from nearby
    text, but a new entity or figure cannot be invented).
    """
    if normalized.strip() == span.strip():
        return None
    if not 8 <= len(normalized.strip()) <= 600:
        return "normalized_text has an implausible length"
    if not _number_keys(normalized) <= _number_keys(span):
        return "normalized_text introduces a number that is not in the source span"
    words = _content_words(normalized)
    if words and len(words & _content_words(content)) / len(words) < MIN_NORMALIZED_GROUNDING:
        return "normalized_text adds wording that is not in the content"
    return None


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


def _statistical_claim(
    source: str, number: NumericValue, candidate: ClaimCandidate, method: str, normalized: str | None = None
) -> Claim:
    return Claim(
        raw_text=source,
        normalized_text=(normalized or source).strip(),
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
    notes: list[str] = []
    seen: set[tuple[int, int, str, str]] = set()
    for candidate in candidates:
        fragment = candidate.source_span or candidate.text or ""
        span = _locate(fragment, text)
        if span is None:
            rejected.append(RejectedCandidate(text=fragment, reason="not grounded in the content"))
            continue
        if not candidate.checkable:
            rejected.append(RejectedCandidate(text=fragment, reason="not checkable"))
            continue
        start, end = span
        normalized = (candidate.normalized_text or fragment).strip()
        rewrite_problem = _normalized_problem(fragment, normalized, text)
        if rewrite_problem is not None:
            # The rewrite added a fact, so it is thrown away; the claim keeps the exact words it was found in
            # (grounded by construction) instead of being lost. Only an unusable fragment is rejected.
            if _normalized_problem(fragment, fragment, text) is not None or not 8 <= len(fragment.strip()):
                rejected.append(RejectedCandidate(text=fragment, reason=rewrite_problem))
                continue
            notes.append(f"{rewrite_problem}; the claim keeps its original wording")
            normalized = fragment.strip()
        # one sentence may yield several atomic claims; only an identical one is a duplicate
        if (start, end, candidate.claim_type, normalized) in seen:
            rejected.append(RejectedCandidate(text=fragment, reason="duplicate claim"))
            continue
        number, problem, method = _number_for(candidate, fragment)
        if problem == "statistic_text is not a single number" and candidate.origin == "llm":
            # numbers.py cannot parse this figure (for example a spelled-out count with a unit). The claim
            # is still grounded, so keep it without a figure instead of losing it; a "statistical" claim
            # with no figure becomes a factual one.
            notes.append(f"figure {candidate.statistic_text!r} is not parsed by numbers.py; kept without a figure")
            kind = "factual" if candidate.claim_type == "statistical" else candidate.claim_type
            candidate = candidate.model_copy(update={"claim_type": kind, "statistic_text": None})
            number, problem, method = None, None, "regex_fallback"
        if problem is not None:
            rejected.append(RejectedCandidate(text=fragment, reason=problem))
            continue
        seen.add((start, end, candidate.claim_type, normalized))
        statistical = None
        if candidate.claim_type == "statistical" and number is not None:
            statistical = _statistical_claim(fragment, number, candidate, method, normalized)
        claims.append(AtomicClaim(
            artifact_id=content.artifact_id,
            claim_type=candidate.claim_type,
            source_text=fragment,
            char_start=start,
            char_end=end,
            normalized_text=normalized,
            entities=list(candidate.entities),
            number=number,
            phenomenon=candidate.phenomenon,
            population=candidate.population,
            geography=candidate.geography,
            timeframe=candidate.timeframe,
            qualifier=candidate.qualifier,
            attribution=candidate.attribution,
            comparison_target=candidate.comparison_target,
            quoted_speaker=candidate.quoted_speaker,
            statistical_claim=statistical,
        ))
    return ClaimExtraction(
        claims=claims, rejected=rejected,
        warnings=list(getattr(segmenter, "last_warnings", None) or []) + notes,
    )
