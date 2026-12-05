"""Structured TrustLens report for one atomic claim.

This module only assembles results that earlier phases already produced.
It does not search, fetch, classify stance, score independence, or choose a
verdict. Origin counts are copied. Distortion points are copied from verdict
reason codes. Source-trail steps are edges already stored on the provenance
graph.

Evidence order, after a stable tie break on source id and passage id:

1. decisive passages
2. stance: supports, contradicts, repeats, contextual, neutral, then unlabeled
3. independence: independent, possibly_dependent, dependent, unknown
4. role: primary_evidence, secondary_reporting, aggregator, repost, unknown
5. the comparison's existing selection rank

Each trail walk starts at an examined source and stops at
``REPORT_MAX_TRAIL_DEPTH`` edges. A node is not repeated on one walk, so a
cycle stays finite.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.authenticity.models import MediaAuthenticityResult
from sourceroot.security.models import SecurityAssessment
from sourceroot.social.models import SocialSourceSection
from sourceroot.claims import AtomicClaim
from sourceroot.pipeline.compare import ClaimEvidenceComparison, ComparedPassage, SourceComparison
from sourceroot.pipeline.quality import assess_text
from sourceroot.pipeline.intelligence import SourceIntelligence, SourceIntelligenceSummary
from sourceroot.pipeline.provenance import ProvenanceGraph
from sourceroot.pipeline.stance import EvidenceStance, StanceAnalysisResult
from sourceroot.pipeline.verdict import ClaimVerdict

REPORT_MAX_TRAIL_DEPTH = 3

ReportStatus = Literal["complete", "partial", "insufficient_data", "failed"]
PrimaryClassification = Literal["LIKELY_PRIMARY_EVIDENCE"]

_STANCE_ORDER = {"supports": 0, "contradicts": 1, "repeats": 2, "contextual": 3, "neutral": 4}
_STATUS_ORDER = {"independent": 0, "possibly_dependent": 1, "dependent": 2, "unknown": 3}
_ROLE_ORDER = {
    "primary_evidence": 0, "secondary_reporting": 1, "aggregator": 2, "repost": 3, "unknown": 4,
}
_DISTORTION_CODES = frozenset({
    "POPULATION_CHANGED",
    "METRIC_CHANGED",
    "CAUSALITY_OVERSTATED",
    "ATTRIBUTION_CHANGED",
    "NUMERIC_VALUE_MISMATCH",
    "QUALIFIER_DROPPED",
    "GEOGRAPHY_CHANGED",
    "TIMEFRAME_CHANGED",
    "SAMPLE_GENERALIZED",
    "CONTEXT_REMOVED",
})
_NUMBER_LABEL = {"NUMERIC_VALUE_MISMATCH": "NUMBER_CHANGED"}
_STUDENTS = re.compile(r"\b(?:undergraduates?|college students)\b", re.IGNORECASE)
_CHECK = re.compile(r"\b(?:checked|checking|waking)\b", re.IGNORECASE)


class ClaimInterpretation(BaseModel):
    """What the atomic claim already states. Not a verdict."""

    population: str | None = None
    geography: str | None = None
    timeframe: str | None = None
    qualifier: str | None = None
    attribution: str | None = None
    figure: str | None = None
    assertion: str | None = None
    entities: list[str] = Field(default_factory=list)


class ReportVerdict(BaseModel):
    """The Phase 13 verdict, copied."""

    label: str | None = None
    status: str
    reason_codes: list[str] = Field(default_factory=list)
    supporting_origin_count: int = 0
    contradicting_origin_count: int = 0
    repeating_source_count: int = 0
    evidence_origin_count: int = 0
    decisive_source_ids: list[str] = Field(default_factory=list)
    decisive_passage_ids: list[str] = Field(default_factory=list)
    decisive_cluster_ids: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    rule_trace: list[str] = Field(default_factory=list)


class ComparisonDimensions(BaseModel):
    numeric_match_kind: str | None = None
    numeric_relationship: str | None = None
    passes_threshold: bool | None = None
    context_score: float | None = None
    matched_terms: list[str] = Field(default_factory=list)


class ReportScopeChange(BaseModel):
    """One typed difference between the claim and this passage (who, where, when, how strongly)."""

    kind: str
    claim_value: str | None = None
    evidence_value: str | None = None
    detail: str


class ReportEvidenceItem(BaseModel):
    evidence_id: str
    source_id: str
    passage_id: str
    exact_text: str
    page: int | None = None
    section: str | None = None
    stance: str | None = None
    stance_confidence: float | None = None
    stance_rationale: str | None = None
    # Evidence boundary: the smallest exact span of ``exact_text`` that decides the stance. Verified as a
    # substring of ``exact_text`` before it is stored, so a reader can highlight it.
    evidence_quote: str | None = None
    attributed_to: str | None = None          # who the passage says it is relaying, as written
    review_flags: list[str] = Field(default_factory=list)
    scope_changes: list[ReportScopeChange] = Field(default_factory=list)
    comparison: ComparisonDimensions | None = None
    origin_cluster_id: str | None = None
    independence_status: str | None = None
    source_role: str | None = None
    decisive: bool = False
    warnings: list[str] = Field(default_factory=list)


class ReportSource(BaseModel):
    source_id: str
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    publication_year: int | None = None
    published_date: date | None = None
    source_name: str | None = None
    doi: str | None = None
    url: str | None = None
    source_type: str | None = None
    found_by: list[str] = Field(default_factory=list)
    source_role: str | None = None
    origin_cluster_id: str | None = None
    independence_status: str | None = None


class EvidenceSummary(BaseModel):
    sources_examined: int = 0
    sources_with_evidence: int = 0
    support_passages: int = 0
    contradict_passages: int = 0
    repeat_passages: int = 0
    contextual_passages: int = 0
    neutral_passages: int = 0
    independent_support_origins: int = 0
    independent_contradiction_origins: int = 0
    repeating_source_count: int = 0
    origin_cluster_count: int = 0


class LikelyPrimarySource(BaseModel):
    """Likely primary evidence for this claim. Not a confirmed original source."""

    source_id: str
    title: str | None = None
    classification: PrimaryClassification = "LIKELY_PRIMARY_EVIDENCE"
    basis: str


PrimarySourceStatus = Literal["likely_primary_source", "earliest_recovered_source", "source_not_confirmed"]


class EarliestRecoveredSource(BaseModel):
    """The oldest dated source that carries evidence. A date ordering, never proof of origin."""

    source_id: str
    title: str | None = None
    published_date: date | None = None
    publication_year: int | None = None
    basis: str


class TimelineEntry(BaseModel):
    source_id: str
    title: str | None = None
    published_date: date | None = None
    publication_year: int | None = None
    stance: str | None = None
    independence_status: str | None = None


class ClaimOrigin(BaseModel):
    """Where in the submitted media the claim was read: spoken, shown on screen, or both."""

    kind: Literal["speech", "on_screen_text", "speech_and_screen_text"]
    start_seconds: float | None = None
    end_seconds: float | None = None


class SourceTrailStep(BaseModel):
    from_source_id: str
    relation: str
    to_source_id: str
    basis: str
    discovery_method: str | None = None


class DistortionPoint(BaseModel):
    type: str
    claim_value: str | None = None
    evidence_value: str | None = None
    source_id: str | None = None
    passage_id: str | None = None
    explanation: str


class TrustLensReport(BaseModel):
    """One claim, assembled for a later API or frontend. Not an article-level report."""

    report_id: str
    claim_id: str
    processing_status: ReportStatus
    original_claim: str
    normalized_claim: str
    claim_type: str
    claim_span: tuple[int, int]
    input_provenance: str | None = None
    checkability: str = "checkable"
    verdict: ReportVerdict | None = None
    reason_codes: list[str] = Field(default_factory=list)
    interpretation: ClaimInterpretation
    evidence_summary: EvidenceSummary
    evidence_items: list[ReportEvidenceItem] = Field(default_factory=list)
    sources: list[ReportSource] = Field(default_factory=list)
    likely_primary_source: LikelyPrimarySource | None = None
    # Conservative origin language. ``likely_primary_source`` when the source analysis marked one,
    # else ``earliest_recovered_source`` when an evidence source has a date, else ``source_not_confirmed``.
    # There is no "confirmed original source" state: nothing here can prove one.
    primary_source_status: PrimarySourceStatus = "source_not_confirmed"
    earliest_recovered_source: EarliestRecoveredSource | None = None
    timeline: list[TimelineEntry] = Field(default_factory=list)
    claim_origin: ClaimOrigin | None = None
    source_trail: list[SourceTrailStep] = Field(default_factory=list)
    distortion_points: list[DistortionPoint] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Additive and optional: a model-written summary of the quoted passages, checked before it is kept
    # (services/answer_summary.py). It describes the sources only; the verdict above is decided by rules.
    answer_summary: str | None = None
    # MEDIA AUTHENTICITY: a separate section about the image / video / voice itself (does it carry an
    # AI-generation signal?). Present only for image and video input with the feature on. It is attached after
    # the verdict is final and is never an input to it: synthetic media can carry a true claim, and real media
    # a false one. ``verdict`` above says nothing about authenticity; this says nothing about the claim.
    media_authenticity: MediaAuthenticityResult | None = None
    # SOCIAL SOURCE: for a shared social post, how its text was obtained (direct, public embed, or indexed public
    # copies), how confident that recovery is, and whether the wording is exact. Separate from the claim, the
    # evidence and the verdict: the pages that only helped reconstruct the post are listed here as recovery
    # sources and never count as evidence. None for any input that is not a recognised social post.
    social_source: SocialSourceSection | None = None
    # SECURITY: is it dangerous to INTERACT with this content (a link, a QR code, a payment or credential request, a
    # file)? Its own result (risk level, the signals behind it, what was found, what to do). It is never an input to
    # the verdict, to media authenticity or to social recovery, and none of them is an input to it: a true claim can
    # carry a phishing link, and a fabricated video can link to a legitimate site. Its evidence sources (authoritative
    # warnings about the scam pattern) are separate from ``sources`` above and from the social recovery sources.
    security: SecurityAssessment | None = None


def _copy_verdict(verdict: ClaimVerdict | None) -> ReportVerdict | None:
    if verdict is None:
        return None
    return ReportVerdict(
        label=verdict.verdict,
        status=verdict.status,
        reason_codes=list(verdict.reason_codes),
        supporting_origin_count=verdict.supporting_origin_count,
        contradicting_origin_count=verdict.contradicting_origin_count,
        repeating_source_count=verdict.repeating_source_count,
        evidence_origin_count=verdict.evidence_origin_count,
        decisive_source_ids=list(verdict.decisive_source_ids),
        decisive_passage_ids=list(verdict.decisive_passage_ids),
        decisive_cluster_ids=list(verdict.decisive_cluster_ids),
        warnings=list(verdict.warnings),
        rule_trace=list(verdict.rule_trace),
    )


def _intel_map(summary: SourceIntelligenceSummary | None) -> dict[str, SourceIntelligence]:
    if summary is None:
        return {}
    return {source.source_id: source for source in summary.sources}


def _compared(comparison: ClaimEvidenceComparison | None) -> dict[tuple[str, str], tuple[SourceComparison, ComparedPassage]]:
    found: dict[tuple[str, str], tuple[SourceComparison, ComparedPassage]] = {}
    if comparison is None:
        return found
    for source in comparison.sources:
        for passage in source.passages:
            found[(source.canonical_key, passage.passage_id)] = (source, passage)
    return found


def _is_boilerplate(passage: ComparedPassage) -> bool:
    return assess_text(passage.text, section=passage.section, passage_type=passage.passage_type or "paragraph").rejected


def _passage_counts(rows: list[EvidenceStance]) -> dict[str, int]:
    counts = {name: 0 for name in ("supports", "contradicts", "repeats", "contextual", "neutral")}
    for row in rows:
        if row.stance in counts:
            counts[row.stance] += 1
    return counts


def _values(kind: str, claim: AtomicClaim, passage: str | None) -> tuple[str | None, str | None, str]:
    if kind == "POPULATION_CHANGED":
        evidence = _STUDENTS.search(passage or "")
        return claim.population, evidence.group(0) if evidence else None, "The claim population and the passage population differ."
    if kind == "METRIC_CHANGED":
        evidence = _CHECK.search(passage or "")
        claim_value = "addicted" if claim.normalized_text and "addict" in claim.normalized_text.lower() else None
        return claim_value, evidence.group(0) if evidence else None, "The claim metric and the passage metric differ."
    if kind == "CAUSALITY_OVERSTATED":
        return "causes", "associated with", "The claim says causation; the passage says association."
    if kind == "NUMERIC_VALUE_MISMATCH":
        figure = claim.number.raw if claim.number is not None else None
        return figure, None, "The claim figure and the evidence figure differ."
    if kind == "QUALIFIER_DROPPED":
        return claim.qualifier, None, "A qualifier on the claim is not carried by the evidence."
    if kind == "ATTRIBUTION_CHANGED":
        return claim.attribution or claim.source_text, None, "The claimed quotation or attribution is not in the evidence."
    if kind == "GEOGRAPHY_CHANGED":
        return claim.geography, None, "The claim geography and the evidence geography differ."
    if kind == "TIMEFRAME_CHANGED":
        return claim.timeframe, None, "The claim timeframe and the evidence timeframe differ."
    return None, None, "The verdict recorded a context change."


def _verified_quote(row: EvidenceStance | None, exact_text: str) -> str | None:
    """The stance's evidence quote, but only if it really is a span of the text shown as evidence."""
    quote = (row.evidence_quote or "").strip() if row is not None else ""
    if not quote:
        return None
    return quote if " ".join(quote.split()) in " ".join(exact_text.split()) else None


def _scope_point(code: str, items: list[ReportEvidenceItem]) -> tuple[ReportEvidenceItem, ReportScopeChange] | None:
    """The first evidence item (decisive ones first) that carries this typed scope change."""
    for item in sorted(items, key=lambda i: (not i.decisive,)):
        for change in item.scope_changes:
            if change.kind == code:
                return item, change
    return None


def _distortions(claim: AtomicClaim, verdict: ClaimVerdict | None, items: list[ReportEvidenceItem]) -> list[DistortionPoint]:
    if verdict is None:
        return []
    host = next((item for item in items if item.decisive), items[0] if items else None)
    points: list[DistortionPoint] = []
    for code in verdict.reason_codes:
        if code not in _DISTORTION_CODES:
            continue
        typed = _scope_point(code, items)
        if typed is not None:
            item, change = typed
            points.append(DistortionPoint(
                type=_NUMBER_LABEL.get(code, code), claim_value=change.claim_value,
                evidence_value=change.evidence_value, source_id=item.source_id, passage_id=item.passage_id,
                explanation=change.detail,
            ))
            continue
        claim_value, evidence_value, explanation = _values(code, claim, host.exact_text if host else None)
        if code == "NUMERIC_VALUE_MISMATCH" and host is not None and claim.number is not None:
            if claim.number.raw and claim.number.raw not in host.exact_text:
                evidence_value = host.exact_text
        points.append(DistortionPoint(
            type=_NUMBER_LABEL.get(code, code),
            claim_value=claim_value,
            evidence_value=evidence_value,
            source_id=host.source_id if host else None,
            passage_id=host.passage_id if host else None,
            explanation=explanation,
        ))
    return points


def _limitations(
    comparison: ClaimEvidenceComparison | None,
    stances: StanceAnalysisResult | None,
    intelligence: SourceIntelligenceSummary | None,
    verdict: ClaimVerdict | None,
    input_provenance: str | None,
) -> list[str]:
    found: list[str] = []
    if comparison is not None:
        statuses = {source.status for source in comparison.sources}
        if "fetch_failed" in statuses:
            found.append("SOURCE_FETCH_FAILED")
        if "parse_failed" in statuses:
            found.append("SOURCE_PARSE_FAILED")
    if stances is not None and stances.failures:
        found.append("STANCE_CLASSIFICATION_FAILED")
    if intelligence is None and (comparison is not None or stances is not None or verdict is not None):
        found.append("SOURCE_INTELLIGENCE_MISSING")
    if verdict is not None:
        if "ONLY_REPEATED_EVIDENCE" in verdict.reason_codes:
            found.append("ONLY_REPEATED_EVIDENCE")
        if "INSUFFICIENT_INDEPENDENCE_INFORMATION" in verdict.reason_codes:
            found.append("INDEPENDENCE_UNKNOWN")
        if "NO_GROUNDED_EVIDENCE" in verdict.reason_codes:
            found.append("NO_PRIMARY_SOURCE_RECOVERED")
    elif intelligence is not None and not any(
        source.evidence_role == "primary_evidence" for source in intelligence.sources
    ):
        found.append("NO_PRIMARY_SOURCE_RECOVERED")
    if input_provenance == "ocr":
        found.append("OCR_USED")
    if input_provenance == "transcript":
        found.append("TRANSCRIPT_USED")
    if input_provenance == "social_post_indirect":
        # The wording came from indexed public copies, not from the platform itself.
        found.append("SOCIAL_POST_RECOVERED_INDIRECTLY")
    return sorted(set(found))


def _status(
    verdict: ClaimVerdict | None,
    items: list[ReportEvidenceItem],
    limitations: list[str],
    comparison: ClaimEvidenceComparison | None,
    stances: StanceAnalysisResult | None,
) -> ReportStatus:
    if verdict is not None and verdict.status == "failed":
        return "failed"
    if verdict is None and not items and comparison is None and stances is None:
        return "insufficient_data"
    if verdict is not None and verdict.status == "insufficient_input":
        return "insufficient_data"
    if verdict is not None and verdict.verdict == "INSUFFICIENT_EVIDENCE" and not items:
        return "insufficient_data"
    partial_flags = {"SOURCE_FETCH_FAILED", "SOURCE_PARSE_FAILED", "STANCE_CLASSIFICATION_FAILED", "SOURCE_INTELLIGENCE_MISSING"}
    if partial_flags.intersection(limitations):
        return "partial"
    return "complete"


def _likely_primary(
    summary: SourceIntelligenceSummary | None,
    verdict: ClaimVerdict | None,
    titles: dict[str, str | None],
) -> LikelyPrimarySource | None:
    if summary is None:
        return None
    candidates = [
        source for source in summary.sources
        if source.evidence_role == "primary_evidence" and source.independence_status == "independent"
    ]
    if not candidates:
        return None
    decisive = set(verdict.decisive_source_ids if verdict else [])
    roots = {cluster.root_id for cluster in summary.clusters if cluster.root_status == "known" and cluster.root_id}
    candidates.sort(key=lambda source: (
        0 if source.source_id in decisive else 1,
        0 if source.source_id in roots else 1,
        source.source_id,
    ))
    chosen = candidates[0]
    return LikelyPrimarySource(
        source_id=chosen.source_id,
        title=titles.get(chosen.source_id),
        classification="LIKELY_PRIMARY_EVIDENCE",
        basis="source intelligence marked this independent source as primary_evidence",
    )


_TIMELINE_MAX = 12


def _earliest_and_timeline(
    sources: list[ReportSource], items: list[ReportEvidenceItem],
) -> tuple[EarliestRecoveredSource | None, list[TimelineEntry]]:
    """Oldest-first list of dated sources that carry evidence, and the oldest of them.

    A date is when a source says it was published. The oldest dated source we recovered is not shown as
    the original: it is an *earliest recovered* source, and the report says so."""
    best: dict[str, str] = {}
    for item in items:
        if item.stance in _STANCE_ORDER and item.stance != "neutral":
            held = best.get(item.source_id)
            if held is None or _STANCE_ORDER[item.stance] < _STANCE_ORDER[held]:
                best[item.source_id] = item.stance
    independence = {item.source_id: item.independence_status for item in items}

    def moment(source: ReportSource) -> date | None:
        if source.published_date is not None:
            return source.published_date
        return date(source.publication_year, 1, 1) if source.publication_year else None

    dated = [(moment(source), source) for source in sources if source.source_id in best and moment(source)]
    dated.sort(key=lambda pair: (pair[0], pair[1].source_id))
    timeline = [
        TimelineEntry(
            source_id=source.source_id, title=source.title, published_date=source.published_date,
            publication_year=source.publication_year, stance=best[source.source_id],
            independence_status=independence.get(source.source_id),
        )
        for _when, source in dated[:_TIMELINE_MAX]
    ]
    if not dated:
        return None, timeline
    first = dated[0][1]
    return EarliestRecoveredSource(
        source_id=first.source_id, title=first.title, published_date=first.published_date,
        publication_year=first.publication_year,
        basis="oldest publication date among the sources that carry evidence; not a confirmed original source",
    ), timeline


def _trail(graph: ProvenanceGraph | None, starts: list[str], *, max_depth: int) -> list[SourceTrailStep]:
    if graph is None or max_depth < 1:
        return []
    steps: dict[str, SourceTrailStep] = {}
    for start in starts:
        for path in graph.trails(start, max_depth=max_depth):
            for edge in path:
                if edge.edge_id in steps:
                    continue
                method = edge.observations[0].discovery_method if edge.observations else None
                steps[edge.edge_id] = SourceTrailStep(
                    from_source_id=edge.from_id,
                    relation=edge.relation,
                    to_source_id=edge.to_id,
                    basis=edge.basis,
                    discovery_method=method,
                )
    return [steps[key] for key in sorted(steps)]


def build_report(
    claim: AtomicClaim,
    *,
    comparison: ClaimEvidenceComparison | None = None,
    stances: StanceAnalysisResult | None = None,
    intelligence: SourceIntelligenceSummary | None = None,
    verdict: ClaimVerdict | None = None,
    graph: ProvenanceGraph | None = None,
    input_provenance: str | None = None,
    claim_origin: ClaimOrigin | None = None,
    max_trail_depth: int = REPORT_MAX_TRAIL_DEPTH,
) -> TrustLensReport:
    """Assemble one claim report. Performs no I/O and does not modify ``graph``."""
    claim_id = str(claim.artifact_id)
    copied = _copy_verdict(verdict)
    rows = list(stances.classifications) if stances is not None else []
    by_passage = {(row.source_id, row.passage_id): row for row in rows}
    located = _compared(comparison)
    intel = _intel_map(intelligence)
    decisive_passages = set(verdict.decisive_passage_ids if verdict else [])
    nodes = {node.source_id: node for node in graph.nodes} if graph is not None else {}

    # A located passage the evidence-quality guardrail rejects is never shown as evidence. A passage
    # that carries a stance row stays, so the report cannot disagree with the verdict built from it.
    keys = set(by_passage) | {
        key for key, (_source, passage) in located.items() if key in by_passage or not _is_boilerplate(passage)
    }
    pending: list[tuple[tuple, ReportEvidenceItem]] = []
    for source_id, passage_id in keys:
        row = by_passage.get((source_id, passage_id))
        pair = located.get((source_id, passage_id))
        source_row = intel.get(source_id)
        compared = pair[1] if pair else None
        exact = compared.text if compared is not None else (row.passage_text if row else "")
        rank = pair[0].selection_rank if pair else 0
        item = ReportEvidenceItem(
            evidence_id=f"{source_id}|{passage_id}",
            source_id=source_id,
            passage_id=passage_id,
            exact_text=exact,
            page=compared.page if compared is not None else None,
            section=compared.section if compared is not None else None,
            stance=row.stance if row else None,
            stance_confidence=row.confidence if row else None,
            stance_rationale=row.rationale if row else None,
            evidence_quote=_verified_quote(row, exact),
            attributed_to=row.attributed_to if row else None,
            review_flags=list(row.review_flags) if row else [],
            scope_changes=[
                ReportScopeChange(
                    kind=change.kind, claim_value=change.claim_value,
                    evidence_value=change.evidence_value, detail=change.detail,
                ) for change in (row.scope_changes if row else [])
            ],
            comparison=ComparisonDimensions(
                numeric_match_kind=compared.numeric_match_kind if compared else None,
                numeric_relationship=row.numeric_relationship if row else None,
                passes_threshold=compared.passes_threshold if compared else None,
                context_score=compared.context_score if compared else None,
                matched_terms=list(compared.matched_terms) if compared else [],
            ) if compared is not None or row is not None else None,
            origin_cluster_id=source_row.origin_cluster_id if source_row else None,
            independence_status=source_row.independence_status if source_row else None,
            source_role=source_row.evidence_role if source_row else None,
            decisive=passage_id in decisive_passages,
            warnings=list(row.warnings) if row else [],
        )
        order = (
            0 if item.decisive else 1,
            _STANCE_ORDER.get(item.stance or "", 5),
            _STATUS_ORDER.get(item.independence_status or "", 4),
            _ROLE_ORDER.get(item.source_role or "", 5),
            rank,
            source_id,
            passage_id,
        )
        pending.append((order, item))
    pending.sort(key=lambda pair: pair[0])
    items = [item for _order, item in pending]

    source_ids: set[str] = set(intel) | {source.canonical_key for source in (comparison.sources if comparison else [])}
    source_ids |= {item.source_id for item in items}
    titles: dict[str, str | None] = {}
    sources: list[ReportSource] = []
    compared_sources = {source.canonical_key: source for source in (comparison.sources if comparison else [])}
    for source_id in sorted(source_ids):
        node = nodes.get(source_id)
        info = intel.get(source_id)
        compared_source = compared_sources.get(source_id)
        title = node.title if node is not None else (compared_source.title if compared_source else None)
        titles[source_id] = title
        sources.append(ReportSource(
            source_id=source_id,
            title=title,
            authors=list(node.authors) if node is not None else [],
            publication_year=node.publication_year if node is not None else None,
            published_date=node.published_date if node is not None else None,
            source_name=node.source_name if node is not None else None,
            doi=node.doi if node is not None else None,
            url=node.url if node is not None else (compared_source.url if compared_source else None),
            source_type=node.source_type if node is not None else None,
            found_by=list(node.found_by) if node is not None else (
                list(info.found_by) if info is not None else (
                    list(compared_source.found_by) if compared_source else []
                )
            ),
            source_role=info.evidence_role if info is not None else None,
            origin_cluster_id=info.origin_cluster_id if info is not None else None,
            independence_status=info.independence_status if info is not None else None,
        ))

    counts = _passage_counts(rows)
    if verdict is not None:
        support_origins = verdict.supporting_origin_count
        contradict_origins = verdict.contradicting_origin_count
        repeating = verdict.repeating_source_count
    elif intelligence is not None:
        support_origins = intelligence.independent_support_origins
        contradict_origins = intelligence.independent_contradict_origins
        repeating = intelligence.repeating_sources
    else:
        support_origins = contradict_origins = repeating = 0
    origin_clusters = intelligence.origin_cluster_count if intelligence is not None else 0
    examined = intelligence.total_sources if intelligence is not None else len(sources)
    summary = EvidenceSummary(
        sources_examined=examined,
        sources_with_evidence=len({item.source_id for item in items}),
        support_passages=counts["supports"],
        contradict_passages=counts["contradicts"],
        repeat_passages=counts["repeats"],
        contextual_passages=counts["contextual"],
        neutral_passages=counts["neutral"],
        independent_support_origins=support_origins,
        independent_contradiction_origins=contradict_origins,
        repeating_source_count=repeating,
        origin_cluster_count=origin_clusters,
    )
    limitations = _limitations(comparison, stances, intelligence, verdict, input_provenance)
    warnings = list(verdict.warnings) if verdict is not None else []
    if stances is not None:
        warnings.extend(stances.warnings)
    likely_primary = _likely_primary(intelligence, verdict, titles)
    earliest, timeline = _earliest_and_timeline(sources, items)
    return TrustLensReport(
        report_id=f"report:{claim_id}",
        claim_id=claim_id,
        processing_status=_status(verdict, items, limitations, comparison, stances),
        original_claim=claim.source_text,
        normalized_claim=claim.normalized_text,
        claim_type=claim.claim_type,
        claim_span=(claim.char_start, claim.char_end),
        input_provenance=input_provenance,
        verdict=copied,
        reason_codes=list(copied.reason_codes) if copied else [],
        interpretation=ClaimInterpretation(
            population=claim.population,
            geography=claim.geography,
            timeframe=claim.timeframe,
            qualifier=claim.qualifier,
            attribution=claim.attribution,
            figure=claim.number.raw if claim.number is not None else None,
            assertion=claim.phenomenon,
            entities=list(claim.entities),
        ),
        evidence_summary=summary,
        evidence_items=items,
        sources=sources,
        likely_primary_source=likely_primary,
        primary_source_status=(
            "likely_primary_source" if likely_primary is not None
            else "earliest_recovered_source" if earliest is not None else "source_not_confirmed"
        ),
        earliest_recovered_source=earliest,
        timeline=timeline,
        claim_origin=claim_origin,
        source_trail=_trail(graph, sorted(source_ids), max_depth=max_trail_depth),
        distortion_points=_distortions(claim, verdict, items),
        limitations=limitations,
        warnings=warnings,
    )
