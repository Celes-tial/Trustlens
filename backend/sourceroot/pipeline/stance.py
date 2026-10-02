"""Evidence stance for one exact passage. Not a verdict on the claim.

    AtomicClaim + ClaimEvidenceComparison + optional ProvenanceGraph
        -> one label per grounded passage

Labels:

* supports — the passage itself states or measures the claim
* contradicts — the passage addresses the same proposition and conflicts with it
* repeats — the passage relays another source's assertion
* contextual — the passage qualifies scope, population, metric, or causal strength
* neutral — the passage shares the topic and does not address the proposition

``confidence`` is the classifier's confidence in that label. It is not the
probability that the claim is true. No true/false verdict is produced.

Only passages the comparison accepted as evidence are sent to the model.
A passage whose number addresses the same metric but does not match is also
sent, because that conflict is the contradicts case. Term overlap, a failed
fetch, and a failed parse are skipped. ``numbers.py`` is authoritative: a
``no_match`` cannot be labelled supports. A quotation whose exact words are
absent cannot be labelled supports.

The existing ``OllamaClient.chat_json`` path is used, with the same bounded
repair count as extraction. One passage failure is recorded and the others
are kept. A provenance graph may be read and is never modified. Building a
stance does not fetch a URL.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, ValidationError

from sourceroot.claims import AtomicClaim
from sourceroot.contracts import Direction
from sourceroot.localization.terms import overlap, tokenize
from sourceroot.numbers import extract_numeric_facts, match_numbers
from sourceroot.pipeline.compare import ClaimEvidenceComparison, ComparedPassage, SourceComparison
from sourceroot.pipeline.provenance import ProvenanceGraph
from sourceroot.pipeline.query import content_terms
from sourceroot.services.llm import ChatResult, LLMError, OllamaClient
from sourceroot.services.prompts import (
    STANCE_REPAIR_TEMPLATE,
    STANCE_SYSTEM_PROMPT,
    STANCE_USER_TEMPLATE,
)

StanceLabel = Literal["supports", "contradicts", "repeats", "contextual", "neutral"]
StanceStatus = Literal["success", "partial", "no_classifiable_evidence", "failed"]

_QUOTED = re.compile(r"[\"“]([^\"”]{8,})[\"”]")
_CAUSE = re.compile(r"\bcauses?\b", re.IGNORECASE)
_ASSOC = re.compile(r"\bassociated with\b", re.IGNORECASE)
_WS = re.compile(r"\s+")
_RATIONALE_LIMIT = 400

_SKIP_SOURCE = frozenset({
    "fetch_failed",
    "parse_failed",
    "no_passages",
    "no_text_overlap",
    "no_numeric_candidates",
    "term_overlap",
})
_UNAVAILABLE = frozenset({"fetch_failed", "parse_failed", "no_text_overlap", "term_overlap"})


class _ChatClient(Protocol):
    def chat_json(self, system: str, user: str, json_schema: dict[str, Any]) -> ChatResult: ...


class LLMStanceOutput(BaseModel):
    """What the model may return. The passage text is not one of these fields."""

    stance: StanceLabel
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(min_length=1, max_length=_RATIONALE_LIMIT)
    grounded_facts: list[str] = Field(min_length=1)


LLM_STANCE_SCHEMA: dict[str, Any] = LLMStanceOutput.model_json_schema()


class EvidenceStance(BaseModel):
    """One passage's relationship to one claim. Not an overall truth label."""

    stance_id: str
    claim_id: str
    source_id: str
    passage_id: str
    passage_text: str
    stance: StanceLabel
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    grounded_facts: list[str] = Field(default_factory=list)
    numeric_relationship: str | None = None
    warnings: list[str] = Field(default_factory=list)
    classifier: str = "llm"
    model: str | None = None


class SkippedPassage(BaseModel):
    source_id: str
    passage_id: str | None = None
    reason: str


class StanceFailure(BaseModel):
    source_id: str
    passage_id: str
    error: str


class StanceAnalysisResult(BaseModel):
    """Per-passage labels. ``stance_counts`` is a tally, not a verdict."""

    claim_id: str
    classifications: list[EvidenceStance] = Field(default_factory=list)
    skipped_passages: list[SkippedPassage] = Field(default_factory=list)
    failures: list[StanceFailure] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    status: StanceStatus
    stance_counts: dict[str, int] = Field(default_factory=dict)


def _norm(text: str) -> str:
    return _WS.sub(" ", text).strip().lower()


def _claim_direction(claim: AtomicClaim) -> Direction:
    if claim.statistical_claim is not None:
        return claim.statistical_claim.target.direction
    return "none"


def numeric_relationship(claim: AtomicClaim, passage_text: str) -> str | None:
    """Best ``numbers.match_numbers`` kind for the claim against this passage.

    A compatible figure wins over a non-match in the same passage. ``no_match``
    means every extracted figure failed, including legal transforms.
    """
    if claim.number is None:
        return None
    facts = extract_numeric_facts(passage_text)
    if not facts:
        return None
    direction = _claim_direction(claim)
    best: str | None = None
    for fact in facts:
        kind = match_numbers(claim.number, fact.number, direction=direction).kind
        if kind != "no_match":
            return kind
        best = "no_match"
    return best


def _same_metric(claim: AtomicClaim, passage_text: str) -> bool:
    terms = content_terms(claim.phenomenon) or content_terms(claim.normalized_text or claim.source_text)
    _fraction, matched = overlap(terms, tokenize(passage_text))
    return bool(matched)


def _quoted_spans(claim: AtomicClaim) -> list[str]:
    if claim.claim_type != "quotation":
        return []
    return [span.strip() for span in _QUOTED.findall(claim.source_text) if span.strip()]


def exact_quote_present(claim: AtomicClaim, passage_text: str) -> bool | None:
    """True/False for a quotation claim. None when the claim is not a quotation."""
    spans = _quoted_spans(claim)
    if claim.claim_type != "quotation":
        return None
    if not spans:
        return False
    folded = _norm(passage_text)
    return any(_norm(span) in folded for span in spans)


def _skip_reason(source: SourceComparison, passage: ComparedPassage, claim: AtomicClaim) -> str | None:
    if source.status in _UNAVAILABLE:
        return source.status
    if passage.group == "term_overlap":
        return "not_evidence"
    if passage.passes_threshold:
        return None
    relation = numeric_relationship(claim, passage.text)
    if relation == "no_match" and _same_metric(claim, passage.text):
        return None
    if source.status == "no_numeric_candidates":
        return "no_numeric_candidates"
    return "below_evidence_threshold"


def _provenance_notes(graph: ProvenanceGraph | None, source_id: str) -> str:
    if graph is None:
        return "none"
    lines: list[str] = []
    for edge in graph.outgoing_edges(source_id):
        node = graph.get_node(edge.to_id)
        title = node.title if node is not None and node.title else edge.to_id
        lines.append(f"{edge.relation} -> {title}")
    return "; ".join(lines) if lines else "none"


def _case_prompt(
    claim: AtomicClaim,
    source: SourceComparison,
    passage: ComparedPassage,
    graph: ProvenanceGraph | None,
) -> tuple[str, str | None, bool | None]:
    relation = numeric_relationship(claim, passage.text)
    quote = exact_quote_present(claim, passage.text)
    user = STANCE_USER_TEMPLATE.format(
        claim_type=claim.claim_type,
        claim_text=claim.normalized_text or claim.source_text,
        phenomenon=claim.phenomenon or "",
        population=claim.population or "",
        geography=claim.geography or "",
        timeframe=claim.timeframe or "",
        attribution=claim.attribution or "",
        passage_id=passage.passage_id,
        passage_text=passage.text,
        numeric_relationship=relation or "none",
        exact_quote_present="n/a" if quote is None else str(quote).lower(),
        provenance_notes=_provenance_notes(graph, source.canonical_key),
    )
    return user, relation, quote


def _fact_in(fact: str, *texts: str) -> bool:
    folded = _norm(fact)
    if not folded:
        return False
    return any(folded in _norm(text) for text in texts if text)


def _guard(
    out: LLMStanceOutput,
    claim: AtomicClaim,
    passage_text: str,
    relation: str | None,
    quote: bool | None,
) -> str | None:
    if not any(_fact_in(fact, passage_text) for fact in out.grounded_facts):
        return "grounded_facts must quote the passage"
    if out.stance == "supports" and relation == "no_match" and _same_metric(claim, passage_text):
        return "numeric_relationship is no_match for the same metric; supports is not allowed"
    if out.stance == "supports" and quote is False:
        return "exact quotation is absent from the passage; supports is not allowed"
    claim_text = claim.normalized_text or claim.source_text
    if (
        out.stance == "supports"
        and _CAUSE.search(claim_text)
        and _ASSOC.search(passage_text)
        and not _CAUSE.search(passage_text)
    ):
        return "the passage states an association, not the claimed cause; supports is not allowed"
    return None


def _validate(
    raw: str,
    claim: AtomicClaim,
    passage_text: str,
    relation: str | None,
    quote: bool | None,
) -> tuple[LLMStanceOutput | None, str | None]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc.msg}"
    if not isinstance(data, dict):
        return None, "JSON must be an object"
    try:
        out = LLMStanceOutput.model_validate(data)
    except ValidationError as exc:
        errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:3])
        return None, f"schema violation: {errs}"
    guard = _guard(out, claim, passage_text, relation, quote)
    if guard:
        return out, guard
    return out, None


def _classify_one(
    claim: AtomicClaim,
    source: SourceComparison,
    passage: ComparedPassage,
    client: _ChatClient,
    graph: ProvenanceGraph | None,
    *,
    max_attempts: int,
) -> EvidenceStance | StanceFailure:
    case, relation, quote = _case_prompt(claim, source, passage, graph)
    last_error = "no attempt"
    previous = ""
    model: str | None = None
    attempts = max(1, max_attempts)
    for attempt in range(attempts):
        user = case if attempt == 0 else STANCE_REPAIR_TEMPLATE.format(
            error=last_error, previous=previous, case=case,
        )
        try:
            chat = client.chat_json(STANCE_SYSTEM_PROMPT, user, LLM_STANCE_SCHEMA)
        except LLMError as exc:
            return StanceFailure(
                source_id=source.canonical_key,
                passage_id=passage.passage_id,
                error=f"{type(exc).__name__}: {exc}",
            )
        model = chat.model
        _parsed, error = _validate(chat.content, claim, passage.text, relation, quote)
        if error is None and _parsed is not None:
            claim_id = str(claim.artifact_id)
            return EvidenceStance(
                stance_id=f"{claim_id}|{source.canonical_key}|{passage.passage_id}",
                claim_id=claim_id,
                source_id=source.canonical_key,
                passage_id=passage.passage_id,
                passage_text=passage.text,
                stance=_parsed.stance,
                confidence=_parsed.confidence,
                rationale=_parsed.rationale.strip(),
                grounded_facts=list(_parsed.grounded_facts),
                numeric_relationship=relation,
                classifier="llm",
                model=model,
            )
        last_error = error or "rejected"
        previous = chat.content
    return StanceFailure(
        source_id=source.canonical_key,
        passage_id=passage.passage_id,
        error=f"rejected after {attempts} attempt(s): {last_error}",
    )


def _status(classifications: list[EvidenceStance], failures: list[StanceFailure], classifiable: int) -> StanceStatus:
    if classifiable == 0:
        return "no_classifiable_evidence"
    if failures and classifications:
        return "partial"
    if failures:
        return "failed"
    return "success"


def classify_evidence(
    claim: AtomicClaim,
    comparison: ClaimEvidenceComparison,
    client: OllamaClient | None = None,
    *,
    graph: ProvenanceGraph | None = None,
) -> StanceAnalysisResult:
    """Classify each grounded passage. Does not search, fetch, or edit ``graph``."""
    llm: _ChatClient = client or OllamaClient()
    max_attempts = getattr(getattr(llm, "settings", None), "llm_max_attempts", 2)
    claim_id = str(claim.artifact_id)
    classifications: list[EvidenceStance] = []
    skipped: list[SkippedPassage] = []
    failures: list[StanceFailure] = []
    classifiable = 0

    for source in comparison.sources:
        if source.status in _SKIP_SOURCE and not source.passages:
            skipped.append(SkippedPassage(source_id=source.canonical_key, reason=source.status))
            continue
        if not source.passages and source.status not in _SKIP_SOURCE:
            skipped.append(SkippedPassage(source_id=source.canonical_key, reason=source.status or "no_passage"))
            continue
        for passage in source.passages:
            reason = _skip_reason(source, passage, claim)
            if reason is not None:
                skipped.append(SkippedPassage(
                    source_id=source.canonical_key, passage_id=passage.passage_id, reason=reason,
                ))
                continue
            classifiable += 1
            outcome = _classify_one(claim, source, passage, llm, graph, max_attempts=max_attempts)
            if isinstance(outcome, StanceFailure):
                failures.append(outcome)
            else:
                classifications.append(outcome)

    counts: dict[str, int] = {}
    for item in classifications:
        counts[item.stance] = counts.get(item.stance, 0) + 1
    return StanceAnalysisResult(
        claim_id=claim_id,
        classifications=classifications,
        skipped_passages=skipped,
        failures=failures,
        warnings=list(comparison.warnings),
        status=_status(classifications, failures, classifiable),
        stance_counts=counts,
    )
