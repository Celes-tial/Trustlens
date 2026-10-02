"""Deterministic claim verdict. Offline. The model does not pick the label."""

from __future__ import annotations

from uuid import uuid4

from sourceroot.claims import AtomicClaim
from sourceroot.numbers import normalize_number
from sourceroot.pipeline.compare import ClaimEvidenceComparison
from sourceroot.pipeline.intelligence import (
    SourceIntelligence,
    SourceIntelligenceSummary,
    analyze_source_independence,
)
from sourceroot.pipeline.stance import EvidenceStance, StanceAnalysisResult
from sourceroot.pipeline.verdict import decide_verdict
from tests.comparison.test_source_intelligence import _candidate, _graph
from tests.retrieval.test_federated import livestock_claim

FAO = (
    "Livestock supply chains emit greenhouse gas emissions representing 14.5 percent "
    "of all anthropogenic GHG emissions."
)
REPEAT = "According to the FAO, livestock accounts for 14.5% of human-caused greenhouse gas emissions."
OWN = "This study measured a 14.5 percent share of greenhouse gas emissions in the surveyed herd."


def _claim(text: str, *, number: str | None = None, claim_type: str = "statistical",
           phenomenon: str | None = None, population: str | None = None) -> AtomicClaim:
    return AtomicClaim(
        artifact_id=uuid4(),
        claim_type=claim_type,  # type: ignore[arg-type]
        source_text=text,
        char_start=0,
        char_end=len(text),
        normalized_text=text,
        number=normalize_number(number) if number else None,
        phenomenon=phenomenon,
        population=population,
    )


def _row(claim: AtomicClaim, source_id: str, label: str, text: str, passage_id: str = "p") -> EvidenceStance:
    return EvidenceStance(
        stance_id=f"{claim.artifact_id}|{source_id}|{passage_id}",
        claim_id=str(claim.artifact_id),
        source_id=source_id,
        passage_id=passage_id,
        passage_text=text,
        stance=label,  # type: ignore[arg-type]
        confidence=0.9,
        rationale="fixture",
        grounded_facts=[text[:24]],
    )


def _stances(claim: AtomicClaim, rows: list[EvidenceStance]) -> StanceAnalysisResult:
    return StanceAnalysisResult(claim_id=str(claim.artifact_id), classifications=rows, status="success")


def _intel(sources: list[SourceIntelligence], *, support: int = 0, contradict: int = 0,
           repeats: int = 0, origins: int = 0) -> SourceIntelligenceSummary:
    return SourceIntelligenceSummary(
        total_sources=len(sources),
        classified_sources=len(sources),
        independent_support_origins=support,
        independent_contradict_origins=contradict,
        repeating_sources=repeats,
        evidence_origin_count=origins,
        origin_cluster_count=len({source.origin_cluster_id for source in sources}) or 0,
        sources=sources,
    )


def _source(source_id: str, status: str, role: str, labels: list[str], cluster: str) -> SourceIntelligence:
    return SourceIntelligence(
        source_id=source_id,
        origin_cluster_id=cluster,
        independence_status=status,  # type: ignore[arg-type]
        evidence_role=role,  # type: ignore[arg-type]
        stances=labels,
    )


def _comparison(claim: AtomicClaim) -> ClaimEvidenceComparison:
    return ClaimEvidenceComparison(
        claim_type=claim.claim_type,
        claim_text=claim.normalized_text,
        has_claim_target=claim.number is not None,
        sources_available=0,
        sources_selected=0,
    )


def _decide(claim, rows, sources, **counts):
    return decide_verdict(claim, _stances(claim, rows), _intel(sources, **counts), _comparison(claim))


def test_one_independent_origin_is_supported_and_repeats_are_not_counted():
    claim = livestock_claim()
    report = "doi:10.0000/fao-2013"
    articles = ["doi:10.1000/a", "doi:10.1000/b", "doi:10.1000/c"]
    rows = [_row(claim, report, "supports", FAO, "fao")]
    rows += [_row(claim, article, "repeats", REPEAT, article) for article in articles]
    sources = [_source(report, "independent", "primary_evidence", ["supports"], f"origin:{report}")]
    sources += [
        _source(article, "dependent", "secondary_reporting", ["repeats"], f"origin:{report}")
        for article in articles
    ]
    verdict = _decide(claim, rows, sources, support=1, repeats=3, origins=1)
    assert verdict.status == "success"
    assert verdict.verdict == "SUPPORTED"
    assert verdict.supporting_origin_count == 1
    assert verdict.repeating_source_count == 3
    assert verdict.decisive_source_ids == [report]
    assert verdict.decisive_passage_ids == ["fao"]
    assert "INDEPENDENT_SUPPORT_FOUND" in verdict.reason_codes
    assert "credibility" not in verdict.model_dump()


def test_repeats_alone_are_insufficient():
    claim = livestock_claim()
    articles = ["doi:10.1000/a", "doi:10.1000/b", "doi:10.1000/c"]
    rows = [_row(claim, article, "repeats", REPEAT, article) for article in articles]
    sources = [
        _source(article, "possibly_dependent", "secondary_reporting", ["repeats"], f"cluster:{article}")
        for article in articles
    ]
    verdict = _decide(claim, rows, sources, repeats=3)
    assert verdict.verdict == "INSUFFICIENT_EVIDENCE"
    assert verdict.reason_codes == ["ONLY_REPEATED_EVIDENCE"]
    assert verdict.supporting_origin_count == 0
    assert verdict.decisive_source_ids == []


def test_figure_mismatch_uses_the_numeric_engine():
    claim = _claim("The survey response rate was 70%.", number="70%", phenomenon="survey response rate")
    report = "doi:10.1000/rate"
    text = "The measured survey response rate was 17%."
    verdict = _decide(
        claim,
        [_row(claim, report, "contradicts", text)],
        [_source(report, "independent", "primary_evidence", ["contradicts"], f"origin:{report}")],
        contradict=1,
        origins=1,
    )
    assert verdict.verdict == "FIGURE_MISMATCH"
    assert verdict.reason_codes == ["NUMERIC_VALUE_MISMATCH"]
    assert verdict.decisive_source_ids == [report]
    assert "NUMERIC=NO_MATCH" in verdict.rule_trace


def test_one_in_five_is_not_a_figure_mismatch():
    claim = _claim("The share was 20%.", number="20%", phenomenon="participants reported")
    study = "doi:10.1000/trial"
    text = "One in five participants reported persistent symptoms at follow-up."
    verdict = _decide(
        claim,
        [_row(claim, study, "supports", text)],
        [_source(study, "independent", "primary_evidence", ["supports"], f"origin:{study}")],
        support=1,
        origins=1,
    )
    assert verdict.verdict == "SUPPORTED"
    assert "NUMERIC=TRANSFORMED" in verdict.rule_trace


def test_population_and_metric_change_block_a_matching_percentage():
    claim = _claim(
        "70% of teenagers are addicted to social media.",
        number="70%",
        phenomenon="social media addiction",
        population="teenagers",
    )
    survey = "doi:10.1000/survey"
    text = (
        "The survey involved 428 undergraduate students, and 70% reported checking "
        "social media within 15 minutes of waking."
    )
    verdict = _decide(
        claim,
        [_row(claim, survey, "contextual", text)],
        [_source(survey, "independent", "primary_evidence", ["contextual"], f"origin:{survey}")],
        origins=1,
    )
    assert verdict.verdict == "CONTEXT_CHANGED"
    assert verdict.verdict != "SUPPORTED"
    assert "POPULATION_CHANGED" in verdict.reason_codes
    assert "METRIC_CHANGED" in verdict.reason_codes
    assert verdict.decisive_passage_ids == ["p"]


def test_association_is_not_supported_as_causation():
    claim = _claim("Screen time causes lower sleep.", claim_type="causal", phenomenon="screen time sleep")
    cohort = "doi:10.1000/cohort"
    text = "Screen time was associated with lower sleep in the observed cohort."
    verdict = _decide(
        claim,
        [_row(claim, cohort, "contextual", text)],
        [_source(cohort, "independent", "primary_evidence", ["contextual"], f"origin:{cohort}")],
        origins=1,
    )
    assert verdict.verdict == "CONTEXT_CHANGED"
    assert verdict.reason_codes == ["CAUSALITY_OVERSTATED"]


def test_one_aligned_figure_and_one_missing_figure_is_partial():
    claim = _claim(
        "Livestock accounts for 14.5% of emissions and exports rose 30%.",
        number="14.5%",
        phenomenon="livestock emissions",
    )
    report = "doi:10.0000/fao-2013"
    verdict = _decide(
        claim,
        [_row(claim, report, "supports", FAO)],
        [_source(report, "independent", "primary_evidence", ["supports"], f"origin:{report}")],
        support=1,
        origins=1,
    )
    assert verdict.verdict == "PARTIALLY_SUPPORTED"
    assert "PARTIAL_COMPONENT_UNRESOLVED" in verdict.reason_codes
    assert "INDEPENDENT_SUPPORT_FOUND" in verdict.reason_codes


def test_direct_conflict_is_contradicted():
    claim = _claim("The treaty was ratified.", claim_type="factual", phenomenon="treaty ratification")
    report = "doi:10.1000/record"
    text = "The treaty was rejected and was not ratified."
    verdict = _decide(
        claim,
        [_row(claim, report, "contradicts", text)],
        [_source(report, "independent", "primary_evidence", ["contradicts"], f"origin:{report}")],
        contradict=1,
        origins=1,
    )
    assert verdict.verdict == "CONTRADICTED"
    assert verdict.reason_codes == ["INDEPENDENT_CONTRADICTION_FOUND"]


def test_support_and_contradiction_are_not_resolved_by_counting():
    claim = _claim("The treaty was ratified.", claim_type="factual", phenomenon="treaty ratification")
    yes = "doi:10.1000/yes"
    no = "doi:10.1000/no"
    verdict = _decide(
        claim,
        [
            _row(claim, yes, "supports", "The treaty was ratified by the required states.", "yes"),
            _row(claim, no, "contradicts", "The treaty was rejected and was not ratified.", "no"),
        ],
        [
            _source(yes, "independent", "primary_evidence", ["supports"], f"origin:{yes}"),
            _source(no, "independent", "primary_evidence", ["contradicts"], f"origin:{no}"),
        ],
        support=1,
        contradict=1,
        origins=2,
    )
    assert verdict.verdict == "INSUFFICIENT_EVIDENCE"
    assert verdict.reason_codes == ["CONFLICTING_INDEPENDENT_EVIDENCE"]
    assert verdict.supporting_origin_count == 1
    assert verdict.contradicting_origin_count == 1
    assert set(verdict.decisive_source_ids) == {yes, no}


def test_repeated_contradictions_count_as_one_origin():
    claim = _claim("The treaty was ratified.", claim_type="factual", phenomenon="treaty ratification")
    report = "doi:10.1000/record"
    echoes = ["doi:10.1000/e1", "doi:10.1000/e2", "doi:10.1000/e3"]
    rows = [_row(claim, report, "contradicts", "The treaty was rejected and was not ratified.", "report")]
    rows += [_row(claim, echo, "repeats", "According to the record, the treaty was rejected.", echo) for echo in echoes]
    sources = [_source(report, "independent", "primary_evidence", ["contradicts"], f"origin:{report}")]
    sources += [
        _source(echo, "dependent", "secondary_reporting", ["repeats"], f"origin:{report}") for echo in echoes
    ]
    verdict = _decide(claim, rows, sources, contradict=1, repeats=3, origins=1)
    assert verdict.verdict == "CONTRADICTED"
    assert verdict.contradicting_origin_count == 1
    assert verdict.repeating_source_count == 3
    assert verdict.decisive_source_ids == [report]


def test_unknown_independence_does_not_inflate_support():
    claim = livestock_claim()
    pages = ["doi:10.1000/p1", "doi:10.1000/p2", "doi:10.1000/p3"]
    rows = [_row(claim, page, "supports", OWN, page) for page in pages]
    sources = [_source(page, "unknown", "unknown", ["supports"], f"cluster:{page}") for page in pages]
    verdict = _decide(claim, rows, sources, origins=0)
    assert verdict.verdict == "INSUFFICIENT_EVIDENCE"
    assert verdict.reason_codes == ["INSUFFICIENT_INDEPENDENCE_INFORMATION"]
    assert verdict.supporting_origin_count == 0
    assert verdict.decisive_source_ids == []


def test_neutral_and_contextual_alone_are_insufficient():
    claim = livestock_claim()
    neutral = _decide(
        claim,
        [_row(claim, "doi:10.1000/n", "neutral", "Greenhouse gas policy was on the agenda.")],
        [_source("doi:10.1000/n", "unknown", "unknown", ["neutral"], "cluster:n")],
    )
    contextual = _decide(
        claim,
        [_row(claim, "doi:10.1000/c", "contextual", "The figure is discussed as a global livestock assessment.")],
        [_source("doi:10.1000/c", "unknown", "unknown", ["contextual"], "cluster:c")],
    )
    empty = _decide(claim, [], [])
    assert neutral.verdict == "INSUFFICIENT_EVIDENCE"
    assert neutral.reason_codes == ["NO_GROUNDED_EVIDENCE"]
    assert contextual.verdict == "INSUFFICIENT_EVIDENCE"
    assert contextual.reason_codes == ["CONTEXTUAL_ONLY"]
    assert empty.verdict == "INSUFFICIENT_EVIDENCE"
    assert empty.reason_codes == ["NO_GROUNDED_EVIDENCE"]


def test_missing_input_assigns_no_verdict_and_a_quote_gap_is_not_support():
    claim = _claim(
        'The minister said "emissions fell by half last year" during the hearing.',
        claim_type="quotation",
    )
    missing = decide_verdict(claim, None, _intel([]), _comparison(claim))
    assert missing.status == "insufficient_input"
    assert missing.verdict is None
    assert missing.reason_codes == ["MISSING_INPUT"]

    page = "doi:10.1000/hearing"
    quoted = _decide(
        claim,
        [_row(claim, page, "supports", "The hearing discussed the budget and did not repeat the minister.")],
        [_source(page, "independent", "primary_evidence", ["supports"], f"origin:{page}")],
        support=1,
        origins=1,
    )
    assert quoted.verdict == "INSUFFICIENT_EVIDENCE"
    assert quoted.reason_codes == ["ATTRIBUTION_CHANGED"]


def test_same_inputs_serialize_the_same_way():
    claim = livestock_claim()
    report = "doi:10.0000/fao-2013"
    rows = [_row(claim, report, "supports", FAO)]
    sources = [_source(report, "independent", "primary_evidence", ["supports"], f"origin:{report}")]
    first = _decide(claim, rows, sources, support=1, origins=1)
    second = _decide(claim, rows, sources, support=1, origins=1)
    assert first.model_dump() == second.model_dump()
    assert first.rule_trace[-1] == "VERDICT=SUPPORTED"


def test_livestock_lineage_is_one_supporting_origin():
    claim = livestock_claim()
    report = _candidate("10.0000/fao-2013", "openalex", title="Tackling climate change through livestock")
    paper_a = _candidate("10.0000/paper-a", "openalex", title="Climate change and livestock")
    paper_b = _candidate("10.0000/paper-b", "crossref", title="Livestock production review")
    graph = _graph(report, paper_a, paper_b)
    for paper in (paper_a, paper_b):
        graph.add_edge(
            paper.document.canonical_key, report.document.canonical_key, "references",
            basis="observed", discovery_method="openalex_referenced_works",
        )
    rows = [
        _row(claim, report.document.canonical_key, "supports", FAO, "fao"),
        _row(claim, paper_a.document.canonical_key, "contextual",
             "The FAO figure applies to a global livestock assessment.", "a"),
        _row(claim, paper_b.document.canonical_key, "repeats", REPEAT, "b"),
    ]
    summary = analyze_source_independence(graph, rows)
    verdict = decide_verdict(claim, _stances(claim, rows), summary, _comparison(claim))
    assert summary.independent_support_origins == 1
    assert verdict.verdict == "SUPPORTED"
    assert verdict.supporting_origin_count == 1
    assert verdict.decisive_source_ids == [report.document.canonical_key]
    assert paper_a.document.canonical_key not in verdict.decisive_source_ids
    assert paper_b.document.canonical_key not in verdict.decisive_source_ids
