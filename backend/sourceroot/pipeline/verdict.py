"""Deterministic claim verdict. The model does not choose this label.

Inputs are the structures earlier phases already produced:

    AtomicClaim
    StanceAnalysisResult
    SourceIntelligenceSummary
    ClaimEvidenceComparison

Precedence, first match wins:

1. Missing input object → processing status ``insufficient_input``. No verdict.
2. Stance rows for a different claim → processing status ``failed``. No verdict.
3. Context distortion on the grounded passages, and no clean independent
   support origin → ``CONTEXT_CHANGED``.
4. At least one independent support origin and one independent contradict
   origin → ``INSUFFICIENT_EVIDENCE``. This is not a vote.
5. An independent origin's central figure does not match → ``FIGURE_MISMATCH``.
   ``numbers.py`` is the comparison. A legal transform such as "one in five"
   versus 20% is not a mismatch.
6. An independent origin contradicts the claim without a figure mismatch
   → ``CONTRADICTED``.
7. Only repeats, with no recovered underlying origin → ``INSUFFICIENT_EVIDENCE``.
8. Support or contradiction was labelled, but no origin is independent
   → ``INSUFFICIENT_EVIDENCE``. Unknown is not counted as independent.
9. The central figure matches and another number in the claim does not
   → ``PARTIALLY_SUPPORTED``.
10. One or more independent support origins, no contradiction, no distortion
    → ``SUPPORTED``.
11. Only contextual or neutral passages, or nothing grounded
    → ``INSUFFICIENT_EVIDENCE``.

A quotation whose exact words are absent is not ``SUPPORTED``.

The frozen ``contracts.Verdict`` outcomes (``figure_confirmed``,
``figure_mismatch``, ``could_not_verify``) are not produced here.
``FIGURE_MISMATCH`` is the new label for a central-figure conflict.
``INSUFFICIENT_EVIDENCE`` covers what the frozen model called
``could_not_verify``, plus repeats-only and unresolved conflict.
``SUPPORTED`` is not ``figure_confirmed``: it also requires an independent
origin and no material context change.

No credibility score is assigned. No report sentence is written.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.claims import AtomicClaim
from sourceroot.numbers import extract_numeric_facts, match_numbers
from sourceroot.pipeline.compare import ClaimEvidenceComparison
from sourceroot.pipeline.intelligence import SourceIntelligenceSummary
from sourceroot.pipeline.stance import (
    EvidenceStance,
    StanceAnalysisResult,
    exact_quote_present,
    numeric_relationship,
)

VerdictLabel = Literal[
    "SUPPORTED",
    "CONTRADICTED",
    "PARTIALLY_SUPPORTED",
    "CONTEXT_CHANGED",
    "FIGURE_MISMATCH",
    "INSUFFICIENT_EVIDENCE",
]
VerdictStatus = Literal["success", "insufficient_input", "failed"]

_COMPATIBLE = frozenset({
    "exact", "rounded", "within_tolerance", "range_match", "transformed", "comparator_satisfied",
})
_CAUSE = re.compile(r"\bcauses?\b", re.IGNORECASE)
_ASSOC = re.compile(r"\bassociated with\b", re.IGNORECASE)
_TEEN = re.compile(r"\b(?:teenagers?|teens)\b", re.IGNORECASE)
_STUDENTS = re.compile(r"\b(?:undergraduates?|college students)\b", re.IGNORECASE)
_ADDICT = re.compile(r"\baddict", re.IGNORECASE)
_CHECK = re.compile(r"\b(?:checked|checking|waking)\b", re.IGNORECASE)

_EVIDENCE_STANCES = frozenset({"supports", "contradicts", "repeats", "contextual"})


class ClaimVerdict(BaseModel):
    """One claim's structured verdict. ``status`` is processing, not truth."""

    claim_id: str
    verdict: VerdictLabel | None = None
    status: VerdictStatus
    reason_codes: list[str] = Field(default_factory=list)
    supporting_origin_count: int = 0
    contradicting_origin_count: int = 0
    repeating_source_count: int = 0
    contextual_source_count: int = 0
    evidence_source_count: int = 0
    evidence_origin_count: int = 0
    decisive_source_ids: list[str] = Field(default_factory=list)
    decisive_passage_ids: list[str] = Field(default_factory=list)
    decisive_cluster_ids: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    rule_trace: list[str] = Field(default_factory=list)


def _rows(stances: StanceAnalysisResult) -> list[EvidenceStance]:
    return list(stances.classifications)


def _context_flags(claim: AtomicClaim, passage: str) -> list[str]:
    """Deterministic scope checks. Omission of a field is not a change."""
    flags: list[str] = []
    claim_text = f"{claim.normalized_text or claim.source_text} {claim.population or ''}"
    if _CAUSE.search(claim_text) and _ASSOC.search(passage) and not _CAUSE.search(passage):
        flags.append("CAUSALITY_OVERSTATED")
    if _TEEN.search(claim_text) and _STUDENTS.search(passage) and not _TEEN.search(passage):
        flags.append("POPULATION_CHANGED")
    if _ADDICT.search(claim.normalized_text or claim.source_text) and _CHECK.search(passage) and not _ADDICT.search(passage):
        flags.append("METRIC_CHANGED")
    return flags


def _row_flags(claim: AtomicClaim, row: EvidenceStance) -> list[str]:
    """Context flags for one stance row: the fixed wording checks plus the typed scope changes.

    ``row.scope_changes`` were computed by ``pipeline/scope.py`` from model-copied scope phrases that were
    verified against the passage, compared with plain code. The model's rationale is never read here."""
    flags = _context_flags(claim, row.passage_text)
    for change in row.scope_changes:
        if change.kind not in flags:
            flags.append(change.kind)
    return flags


def _cluster_id(summary: SourceIntelligenceSummary, source_id: str) -> str | None:
    for source in summary.sources:
        if source.source_id == source_id:
            return source.origin_cluster_id
    return None


def _ids(rows: list[EvidenceStance], summary: SourceIntelligenceSummary) -> tuple[list[str], list[str], list[str]]:
    sources = sorted({row.source_id for row in rows})
    passages = sorted({row.passage_id for row in rows})
    clusters = sorted({cid for source_id in sources if (cid := _cluster_id(summary, source_id))})
    return sources, passages, clusters


def _numeric_name(relations: list[str | None]) -> str:
    present = [item for item in relations if item]
    if any(item == "no_match" for item in present):
        return "NO_MATCH"
    for kind in ("exact", "rounded", "within_tolerance", "transformed", "range_match", "comparator_satisfied"):
        if kind in present:
            return kind.upper()
    return "NONE"


def _extra_number_unresolved(claim: AtomicClaim, passages: list[str]) -> bool:
    """True when the claim states a second figure the evidence does not match."""
    if claim.number is None:
        return False
    facts = extract_numeric_facts(claim.normalized_text or claim.source_text)
    extras = [fact for fact in facts if match_numbers(claim.number, fact.number).kind == "no_match"]
    if not extras:
        return False
    for extra in extras:
        if not any(
            match_numbers(extra.number, found.number).kind in _COMPATIBLE
            for passage in passages
            for found in extract_numeric_facts(passage)
        ):
            return True
    return False


def _pack(
    claim: AtomicClaim,
    summary: SourceIntelligenceSummary,
    *,
    verdict: VerdictLabel | None,
    status: VerdictStatus,
    reasons: list[str],
    trace: list[str],
    decisive: list[EvidenceStance],
    warnings: list[str] | None = None,
) -> ClaimVerdict:
    sources, passages, clusters = _ids(decisive, summary)
    contextual = sum(1 for source in summary.sources if "contextual" in source.stances)
    evidence_sources = sum(1 for source in summary.sources if _EVIDENCE_STANCES.intersection(source.stances))
    return ClaimVerdict(
        claim_id=str(claim.artifact_id),
        verdict=verdict,
        status=status,
        reason_codes=reasons,
        supporting_origin_count=summary.independent_support_origins,
        contradicting_origin_count=summary.independent_contradict_origins,
        repeating_source_count=summary.repeating_sources,
        contextual_source_count=contextual,
        evidence_source_count=evidence_sources,
        evidence_origin_count=summary.evidence_origin_count,
        decisive_source_ids=sources,
        decisive_passage_ids=passages,
        decisive_cluster_ids=clusters,
        warnings=list(warnings or []),
        rule_trace=trace,
    )


def decide_verdict(
    claim: AtomicClaim,
    stances: StanceAnalysisResult | None,
    intelligence: SourceIntelligenceSummary | None,
    comparison: ClaimEvidenceComparison | None,
) -> ClaimVerdict:
    """Apply the documented precedence. Does not call a model or the network."""
    claim_id = str(claim.artifact_id)
    if stances is None or intelligence is None or comparison is None:
        missing = [
            name for name, value in (
                ("stances", stances), ("source_intelligence", intelligence), ("comparison", comparison),
            ) if value is None
        ]
        return ClaimVerdict(
            claim_id=claim_id,
            verdict=None,
            status="insufficient_input",
            reason_codes=["MISSING_INPUT"],
            warnings=[f"missing {', '.join(missing)}"],
            rule_trace=["MISSING_INPUT", "VERDICT_NOT_ASSIGNED"],
        )

    rows = _rows(stances)
    if rows and any(row.claim_id != claim_id for row in rows):
        return ClaimVerdict(
            claim_id=claim_id,
            verdict=None,
            status="failed",
            reason_codes=["CLAIM_ID_MISMATCH"],
            rule_trace=["CLAIM_ID_MISMATCH", "VERDICT_NOT_ASSIGNED"],
        )

    independent = {
        source.source_id
        for source in intelligence.sources
        if source.independence_status == "independent"
    }
    support_rows = [row for row in rows if row.stance == "supports" and row.source_id in independent]
    contradict_rows = [row for row in rows if row.stance == "contradicts" and row.source_id in independent]
    grounded = [row for row in rows if row.stance in _EVIDENCE_STANCES]
    support_n = intelligence.independent_support_origins
    contradict_n = intelligence.independent_contradict_origins

    def relations(group: list[EvidenceStance]) -> list[str | None]:
        return [numeric_relationship(claim, row.passage_text) for row in group]

    support_relations = relations(support_rows)
    contradict_relations = relations(contradict_rows)
    evidence_relations = support_relations + contradict_relations
    numeric_label = _numeric_name(evidence_relations)

    flagged: list[tuple[EvidenceStance, list[str]]] = []
    for row in grounded:
        if row.stance == "repeats":
            continue
        flags = _row_flags(claim, row)
        if flags:
            flagged.append((row, flags))
    clean_support = [
        row for row in support_rows
        if not _row_flags(claim, row)
        and numeric_relationship(claim, row.passage_text) != "no_match"
    ]
    flag_codes = sorted({code for _row, codes in flagged for code in codes})

    quote_ok = exact_quote_present(claim, "\n".join(row.passage_text for row in grounded))
    quote_blocks_support = claim.claim_type == "quotation" and quote_ok is False

    trace = [
        "INPUTS_PRESENT",
        f"GROUNDED={'YES' if grounded else 'NO'}",
        f"SUPPORT_ORIGINS={support_n}",
        f"CONTRADICT_ORIGINS={contradict_n}",
        f"REPEAT_SOURCES={intelligence.repeating_sources}",
        f"NUMERIC={numeric_label}",
        f"CONTEXT={','.join(flag_codes) if flag_codes else 'NONE'}",
    ]

    def finish(verdict: VerdictLabel, reasons: list[str], decisive: list[EvidenceStance], rule: str) -> ClaimVerdict:
        return _pack(
            claim, intelligence,
            verdict=verdict, status="success", reasons=reasons, decisive=decisive,
            trace=[*trace, f"RULE={rule}", f"VERDICT={verdict}"],
            warnings=list(intelligence.warnings),
        )

    if flagged and not clean_support:
        return finish("CONTEXT_CHANGED", flag_codes, [row for row, _codes in flagged], "CONTEXT_DISTORTION")

    if support_n >= 1 and contradict_n >= 1:
        return finish(
            "INSUFFICIENT_EVIDENCE",
            ["CONFLICTING_INDEPENDENT_EVIDENCE"],
            support_rows + contradict_rows,
            "INDEPENDENT_CONFLICT",
        )

    if any(item == "no_match" for item in evidence_relations):
        decisive = [
            row for row in support_rows + contradict_rows
            if numeric_relationship(claim, row.passage_text) == "no_match"
        ]
        return finish("FIGURE_MISMATCH", ["NUMERIC_VALUE_MISMATCH"], decisive, "CENTRAL_FIGURE")

    if contradict_n >= 1 and support_n == 0:
        return finish(
            "CONTRADICTED",
            ["INDEPENDENT_CONTRADICTION_FOUND"],
            contradict_rows,
            "INDEPENDENT_CONTRADICTION",
        )

    if quote_blocks_support:
        return finish("INSUFFICIENT_EVIDENCE", ["ATTRIBUTION_CHANGED"], [], "QUOTE_ABSENT")

    only_repeats = (
        intelligence.repeating_sources > 0
        and support_n == 0
        and contradict_n == 0
        and not any(row.stance == "contextual" for row in grounded)
    )
    if only_repeats:
        return finish("INSUFFICIENT_EVIDENCE", ["ONLY_REPEATED_EVIDENCE"], [], "REPEATS_ONLY")

    labelled_support = any(row.stance == "supports" for row in rows)
    labelled_contradict = any(row.stance == "contradicts" for row in rows)
    if (labelled_support or labelled_contradict) and support_n == 0 and contradict_n == 0:
        return finish(
            "INSUFFICIENT_EVIDENCE",
            ["INSUFFICIENT_INDEPENDENCE_INFORMATION"],
            [],
            "INDEPENDENCE_UNKNOWN",
        )

    if support_n >= 1 and _extra_number_unresolved(claim, [row.passage_text for row in support_rows]):
        return finish(
            "PARTIALLY_SUPPORTED",
            ["INDEPENDENT_SUPPORT_FOUND", "PARTIAL_COMPONENT_UNRESOLVED"],
            clean_support or support_rows,
            "PARTIAL_COMPONENT",
        )

    if support_n >= 1:
        return finish(
            "SUPPORTED",
            ["INDEPENDENT_SUPPORT_FOUND"],
            clean_support or support_rows,
            "INDEPENDENT_SUPPORT",
        )

    if any(row.stance == "contextual" for row in grounded):
        return finish("INSUFFICIENT_EVIDENCE", ["CONTEXTUAL_ONLY"], [], "CONTEXTUAL_ONLY")

    if stances.failures and not rows:
        # Evidence was found but the semantic reading of it failed (model down, timed out, answer rejected
        # every time). That is a gap in the analysis, not a finding about the claim: never turned into FALSE.
        return finish("INSUFFICIENT_EVIDENCE", ["SEMANTIC_ANALYSIS_UNAVAILABLE"], [], "SEMANTIC_ANALYSIS_UNAVAILABLE")

    return finish("INSUFFICIENT_EVIDENCE", ["NO_GROUNDED_EVIDENCE"], [], "NO_GROUNDED_EVIDENCE")
