"""Structured report assembly. Offline. No search, fetch, or model call."""

from __future__ import annotations

import ast
from pathlib import Path

from sourceroot.pipeline.compare import ClaimEvidenceComparison, ComparedPassage, SourceComparison
from sourceroot.pipeline.intelligence import analyze_source_independence
from sourceroot.pipeline.provenance import ProvenanceGraph
from sourceroot.pipeline.report import REPORT_MAX_TRAIL_DEPTH, build_report
from sourceroot.pipeline.verdict import ClaimVerdict, decide_verdict
from tests.comparison.test_source_intelligence import _candidate, _graph
from tests.comparison.test_verdict import (
    FAO,
    REPEAT,
    _claim,
    _comparison,
    _decide,
    _intel,
    _row,
    _source,
    _stances,
)
from tests.retrieval.test_federated import livestock_claim


def _located(claim, source_id: str, text: str, *, page: int = 4, section: str = "Results", passage_id: str = "p",
             status: str = "localized") -> ClaimEvidenceComparison:
    return ClaimEvidenceComparison(
        claim_type=claim.claim_type,
        claim_text=claim.normalized_text,
        has_claim_target=claim.number is not None,
        sources_available=1,
        sources_selected=1,
        sources=[SourceComparison(
            canonical_key=source_id,
            title="Recorded source",
            url=f"https://example.org/{source_id}",
            selection_rank=1,
            status=status,  # type: ignore[arg-type]
            passages=[ComparedPassage(
                passage_id=passage_id, text=text, page=page, section=section, rank=1,
                group="strong", passes_threshold=True,
            )],
        )],
    )


def test_supported_report_keeps_the_verdict_wording_and_exact_passage():
    claim = livestock_claim()
    report_id = "doi:10.0000/fao-2013"
    rows = [_row(claim, report_id, "supports", FAO, "fao")]
    sources = [_source(report_id, "independent", "primary_evidence", ["supports"], f"origin:{report_id}")]
    verdict = _decide(claim, rows, sources, support=1, origins=1)
    report = build_report(
        claim,
        comparison=_located(claim, report_id, FAO, passage_id="fao"),
        stances=_stances(claim, rows),
        intelligence=_intel(sources, support=1, origins=1),
        verdict=verdict,
        input_provenance="document",
    )
    assert report.processing_status == "complete"
    assert report.verdict is not None
    assert report.verdict.label == verdict.verdict == "SUPPORTED"
    assert report.reason_codes == verdict.reason_codes
    assert report.original_claim == claim.source_text
    assert report.normalized_claim == claim.normalized_text
    assert report.input_provenance == "document"
    assert report.interpretation.figure == "14.5%"
    assert report.interpretation.assertion == claim.phenomenon
    item = report.evidence_items[0]
    assert item.exact_text == FAO
    assert item.page == 4
    assert item.section == "Results"
    assert item.stance == "supports"
    assert item.decisive is True
    assert report.likely_primary_source is not None
    assert report.likely_primary_source.classification == "LIKELY_PRIMARY_EVIDENCE"
    assert report.likely_primary_source.source_id == report_id
    assert "CONFIRMED_ORIGINAL_SOURCE" not in str(report.model_dump())


def test_repeats_stay_separate_from_the_one_supporting_origin():
    claim = livestock_claim()
    report_id = "doi:10.0000/fao-2013"
    articles = ["doi:10.1000/a", "doi:10.1000/b"]
    rows = [_row(claim, report_id, "supports", FAO, "fao")]
    rows += [_row(claim, article, "repeats", REPEAT, article) for article in articles]
    sources = [_source(report_id, "independent", "primary_evidence", ["supports"], f"origin:{report_id}")]
    sources += [
        _source(article, "dependent", "secondary_reporting", ["repeats"], f"origin:{report_id}")
        for article in articles
    ]
    verdict = _decide(claim, rows, sources, support=1, repeats=2, origins=1)
    report = build_report(
        claim, stances=_stances(claim, rows), intelligence=_intel(sources, support=1, repeats=2, origins=1), verdict=verdict,
    )
    assert report.evidence_summary.sources_examined == 3
    assert report.evidence_summary.independent_support_origins == 1
    assert report.evidence_summary.repeating_source_count == 2
    assert report.evidence_summary.repeat_passages == 2
    assert report.evidence_summary.support_passages == 1
    assert report.evidence_items[0].decisive is True
    assert report.evidence_items[0].source_id == report_id


def test_distortion_points_keep_population_metric_and_the_exact_passage():
    claim = _claim(
        "70% of teenagers are addicted to social media.",
        number="70%", phenomenon="social media addiction", population="teenagers",
    )
    survey = "doi:10.1000/survey"
    text = (
        "The survey involved 428 undergraduate students, and 70% reported checking "
        "social media within 15 minutes of waking."
    )
    rows = [_row(claim, survey, "contextual", text)]
    sources = [_source(survey, "independent", "primary_evidence", ["contextual"], f"origin:{survey}")]
    verdict = _decide(claim, rows, sources, origins=1)
    report = build_report(
        claim,
        comparison=_located(claim, survey, text),
        stances=_stances(claim, rows),
        intelligence=_intel(sources, origins=1),
        verdict=verdict,
    )
    assert report.verdict is not None and report.verdict.label == "CONTEXT_CHANGED"
    kinds = {point.type for point in report.distortion_points}
    assert kinds == {"POPULATION_CHANGED", "METRIC_CHANGED"}
    population = next(point for point in report.distortion_points if point.type == "POPULATION_CHANGED")
    assert population.claim_value == "teenagers"
    assert population.evidence_value == "undergraduate"
    assert report.evidence_items[0].exact_text == text
    assert "false" not in report.model_dump(mode="json")["verdict"]["label"].lower()


def test_figure_mismatch_and_causal_overstatement_are_structured():
    mismatch_claim = _claim("The survey response rate was 70%.", number="70%", phenomenon="survey response rate")
    report_id = "doi:10.1000/rate"
    text = "The measured survey response rate was 17%."
    rows = [_row(mismatch_claim, report_id, "contradicts", text)]
    sources = [_source(report_id, "independent", "primary_evidence", ["contradicts"], f"origin:{report_id}")]
    verdict = _decide(mismatch_claim, rows, sources, contradict=1, origins=1)
    report = build_report(
        mismatch_claim, stances=_stances(mismatch_claim, rows), intelligence=_intel(sources, contradict=1, origins=1), verdict=verdict,
    )
    assert report.verdict is not None and report.verdict.label == "FIGURE_MISMATCH"
    assert report.distortion_points[0].type == "NUMBER_CHANGED"
    assert report.distortion_points[0].claim_value == "70%"
    assert report.evidence_items[0].exact_text == text

    causal = _claim("Screen time causes lower sleep.", claim_type="causal", phenomenon="screen time sleep")
    cohort = "doi:10.1000/cohort"
    associated = "Screen time was associated with lower sleep in the observed cohort."
    causal_rows = [_row(causal, cohort, "contextual", associated)]
    causal_sources = [_source(cohort, "independent", "primary_evidence", ["contextual"], f"origin:{cohort}")]
    causal_verdict = _decide(causal, causal_rows, causal_sources, origins=1)
    causal_report = build_report(
        causal, stances=_stances(causal, causal_rows), intelligence=_intel(causal_sources, origins=1), verdict=causal_verdict,
    )
    assert causal_report.distortion_points[0].type == "CAUSALITY_OVERSTATED"
    assert causal_report.distortion_points[0].claim_value == "causes"
    assert causal_report.distortion_points[0].evidence_value == "associated with"


def test_qualifier_removal_is_reported_only_from_the_verdict_code():
    claim = _claim("Up to 70% of clinics responded.", number="70%", phenomenon="clinics responded")
    claim = claim.model_copy(update={"qualifier": "up to"})
    verdict = ClaimVerdict(
        claim_id=str(claim.artifact_id), verdict="CONTEXT_CHANGED", status="success",
        reason_codes=["QUALIFIER_DROPPED"], rule_trace=["VERDICT=CONTEXT_CHANGED"],
    )
    report = build_report(claim, verdict=verdict, comparison=_comparison(claim), stances=_stances(claim, []))
    assert [point.type for point in report.distortion_points] == ["QUALIFIER_DROPPED"]
    assert report.distortion_points[0].claim_value == "up to"


def test_source_trail_keeps_direction_depth_and_cycles():
    claim = livestock_claim()
    fao = _candidate("10.0000/fao-2013", "openalex", title="Tackling climate change through livestock")
    paper = _candidate("10.0000/paper-a", "openalex", title="Climate change and livestock")
    graph = _graph(fao, paper)
    graph.add_edge(
        paper.document.canonical_key, fao.document.canonical_key, "references",
        basis="observed", discovery_method="openalex_referenced_works",
    )
    rows = [
        _row(claim, fao.document.canonical_key, "supports", FAO, "fao"),
        _row(claim, paper.document.canonical_key, "repeats", REPEAT, "paper"),
    ]
    summary = analyze_source_independence(graph, rows)
    verdict = decide_verdict(claim, _stances(claim, rows), summary, _comparison(claim))
    before = graph.to_dict()
    report = build_report(
        claim, stances=_stances(claim, rows), intelligence=summary, verdict=verdict, graph=graph,
    )
    assert graph.to_dict() == before
    assert report.verdict is not None and report.verdict.label == "SUPPORTED"
    assert report.evidence_summary.independent_support_origins == 1
    step = report.source_trail[0]
    assert step.from_source_id == paper.document.canonical_key
    assert step.relation == "references"
    assert step.to_source_id == fao.document.canonical_key
    assert step.basis == "observed"
    assert report.likely_primary_source is not None
    assert report.likely_primary_source.source_id == fao.document.canonical_key
    assert report.evidence_items[0].exact_text == FAO

    left = _candidate("10.1000/left", "web_search", title="Left")
    mid = _candidate("10.1000/mid", "web_search", title="Mid")
    right = _candidate("10.1000/right", "web_search", title="Right")
    chain = _graph(left, mid, right)
    chain.add_edge(left.document.canonical_key, mid.document.canonical_key, "links_to",
                   basis="observed", discovery_method="html_link_discovery")
    chain.add_edge(mid.document.canonical_key, right.document.canonical_key, "links_to",
                   basis="observed", discovery_method="html_link_discovery")
    shallow = build_report(
        claim,
        stances=_stances(claim, [_row(claim, left.document.canonical_key, "neutral", "A livestock agenda note.", "n")]),
        graph=chain,
        max_trail_depth=1,
    )
    assert [step.to_source_id for step in shallow.source_trail] == [mid.document.canonical_key]
    deep = build_report(
        claim,
        stances=_stances(claim, [_row(claim, left.document.canonical_key, "neutral", "A livestock agenda note.", "n")]),
        graph=chain,
        max_trail_depth=REPORT_MAX_TRAIL_DEPTH,
    )
    assert {step.to_source_id for step in deep.source_trail} == {
        mid.document.canonical_key, right.document.canonical_key,
    }

    cycle = ProvenanceGraph()
    cycle.add_node(left)
    cycle.add_node(right)
    cycle.add_edge(left.document.canonical_key, right.document.canonical_key, "reposts",
                   basis="observed", discovery_method="future_syndication_match")
    cycle.add_edge(right.document.canonical_key, left.document.canonical_key, "reposts",
                   basis="observed", discovery_method="future_syndication_match")
    cycled = build_report(
        claim,
        stances=_stances(claim, [
            _row(claim, left.document.canonical_key, "repeats", REPEAT, "l"),
            _row(claim, right.document.canonical_key, "repeats", REPEAT, "r"),
        ]),
        graph=cycle,
    )
    assert len(cycled.source_trail) == 2


def test_a_failed_source_and_missing_intelligence_do_not_drop_the_report():
    claim = livestock_claim()
    report_id = "doi:10.0000/fao-2013"
    rows = [_row(claim, report_id, "supports", FAO, "fao")]
    sources = [_source(report_id, "independent", "primary_evidence", ["supports"], f"origin:{report_id}")]
    verdict = _decide(claim, rows, sources, support=1, origins=1)
    failed = SourceComparison(
        canonical_key="doi:10.1000/missing", title="Missing", url="https://example.org/missing",
        selection_rank=2, status="fetch_failed",
    )
    good = _located(claim, report_id, FAO, passage_id="fao").sources[0]
    comparison = ClaimEvidenceComparison(
        claim_type=claim.claim_type, claim_text=claim.normalized_text, has_claim_target=True,
        sources_available=2, sources_selected=2, sources=[failed, good],
    )
    report = build_report(
        claim, comparison=comparison, stances=_stances(claim, rows),
        intelligence=_intel(sources, support=1, origins=1), verdict=verdict,
    )
    assert report.processing_status == "partial"
    assert "SOURCE_FETCH_FAILED" in report.limitations
    assert report.evidence_items[0].exact_text == FAO
    assert report.verdict is not None and report.verdict.label == "SUPPORTED"

    without = build_report(claim, stances=_stances(claim, rows), verdict=verdict, comparison=comparison)
    assert without.processing_status == "partial"
    assert "SOURCE_INTELLIGENCE_MISSING" in without.limitations
    assert without.likely_primary_source is None
    assert without.evidence_items[0].exact_text == FAO


def test_no_evidence_is_insufficient_and_serialization_is_stable():
    claim = livestock_claim()
    empty = build_report(claim)
    assert empty.processing_status == "insufficient_data"
    assert empty.verdict is None
    assert empty.evidence_items == []
    assert empty.likely_primary_source is None
    assert empty.distortion_points == []

    report_id = "doi:10.0000/fao-2013"
    rows = [_row(claim, report_id, "supports", FAO, "fao")]
    sources = [_source(report_id, "independent", "primary_evidence", ["supports"], f"origin:{report_id}")]
    verdict = _decide(claim, rows, sources, support=1, origins=1)
    kwargs = dict(
        comparison=_located(claim, report_id, FAO, passage_id="fao"),
        stances=_stances(claim, rows),
        intelligence=_intel(sources, support=1, origins=1),
        verdict=verdict,
    )
    assert build_report(claim, **kwargs).model_dump(mode="json") == build_report(claim, **kwargs).model_dump(mode="json")
    dumped = build_report(claim, **kwargs).model_dump(mode="json")
    assert "abstract_inverted_index" not in str(dumped)
    assert "chain_of_thought" not in str(dumped)

    source = Path(__file__).resolve().parents[2] / "sourceroot" / "pipeline" / "report.py"
    imported = {
        alias.name or alias.asname
        for node in ast.parse(source.read_text(encoding="utf-8")).body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert imported.isdisjoint({"httpx", "OllamaClient", "acquire", "federated_search", "chat_json"})
