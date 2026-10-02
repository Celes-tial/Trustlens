"""Evidence stance. Offline fake LLM. No verdict."""

from __future__ import annotations

from uuid import uuid4

from sourceroot.claims import AtomicClaim
from sourceroot.numbers import normalize_number
from sourceroot.pipeline.compare import (
    ClaimEvidenceComparison,
    ComparedPassage,
    SourceComparison,
)
from sourceroot.pipeline.provenance import ProvenanceGraph
from sourceroot.pipeline.stance import classify_evidence, numeric_relationship
from sourceroot.services.llm import LLMUnavailableError
from tests.fakes import fake_client, ollama_chat_response
from tests.retrieval.test_federated import livestock_claim
from tests.retrieval.test_retrieve import FAO, cand

PRIMARY = (
    "Livestock supply chains emit greenhouse gas emissions representing 14.5 percent "
    "of all anthropogenic GHG emissions."
)
ARTICLE = "According to the FAO, livestock accounts for 14.5% of human-caused greenhouse gas emissions."
RATE_17 = "The measured survey response rate was 17%."
TEEN = (
    "The survey involved 428 undergraduate students, and 70% reported checking "
    "social media within 15 minutes of waking."
)
ASSOC = "Screen time was associated with lower sleep in the observed cohort."
NEUTRAL = "Greenhouse gas policy was on the agenda at the committee meeting."
QUOTE = 'The minister said "emissions fell by half last year" during the hearing.'
HEARING = "The hearing discussed the budget and did not repeat the minister."


def _reply(stance: str, fact: str, *, rationale: str | None = None, confidence: float = 0.9):
    return ollama_chat_response({
        "stance": stance,
        "confidence": confidence,
        "rationale": rationale or f"The passage is labelled {stance}.",
        "grounded_facts": [fact],
    })


def _claim(
    text: str,
    *,
    claim_type: str = "statistical",
    number: str | None = None,
    phenomenon: str | None = None,
    population: str | None = None,
) -> AtomicClaim:
    parsed = normalize_number(number) if number else None
    return AtomicClaim(
        artifact_id=uuid4(),
        claim_type=claim_type,  # type: ignore[arg-type]
        source_text=text,
        char_start=0,
        char_end=len(text),
        normalized_text=text,
        number=parsed,
        phenomenon=phenomenon,
        population=population,
    )


def _passage(text: str, passage_id: str = "p1", *, passes: bool = True, group: str = "strong") -> ComparedPassage:
    return ComparedPassage(
        passage_id=passage_id,
        text=text,
        rank=1,
        group=group,
        passes_threshold=passes,
        numeric_match_kind="exact" if passes else None,
    )


def _source(key: str, *passages: ComparedPassage, status: str = "localized", title: str = "Source") -> SourceComparison:
    return SourceComparison(
        canonical_key=key,
        title=title,
        url=f"https://example.org/{key}",
        found_by=["openalex"],
        selection_rank=1,
        status=status,  # type: ignore[arg-type]
        passages=list(passages),
    )


def _comparison(claim: AtomicClaim, *sources: SourceComparison) -> ClaimEvidenceComparison:
    return ClaimEvidenceComparison(
        claim_type=claim.claim_type,
        claim_text=claim.normalized_text,
        has_claim_target=claim.number is not None,
        sources_available=len(sources),
        sources_selected=len(sources),
        sources=list(sources),
    )


def test_primary_livestock_passage_supports_and_is_not_a_verdict():
    claim = livestock_claim()
    client, _transport = fake_client(_reply("supports", "14.5 percent", confidence=0.95))
    result = classify_evidence(
        claim,
        _comparison(claim, _source("doi:10.0000/fao-2013", _passage(PRIMARY))),
        client,
    )
    assert result.status == "success"
    stance = result.classifications[0]
    assert stance.stance == "supports"
    assert stance.passage_text == PRIMARY
    assert stance.numeric_relationship == "exact"
    assert stance.confidence == 0.95
    assert stance.claim_id == str(claim.artifact_id)
    dumped = result.model_dump()
    assert "verdict" not in dumped
    assert "true" not in dumped["classifications"][0]
    assert dumped["stance_counts"] == {"supports": 1}


def test_different_number_on_the_same_metric_contradicts():
    claim = _claim("The survey response rate was 70%.", number="70%", phenomenon="survey response rate")
    client, transport = fake_client(
        _reply("supports", "17%"),
        _reply("contradicts", "17%", rationale="The passage reports 17%, not 70%."),
    )
    result = classify_evidence(
        claim,
        _comparison(claim, _source("src-rate", _passage(RATE_17, passes=False))),
        client,
    )
    assert result.status == "success"
    assert result.classifications[0].stance == "contradicts"
    assert result.classifications[0].numeric_relationship == "no_match"
    assert len(transport.calls) == 2


def test_article_attribution_repeats_and_the_report_supports():
    claim = livestock_claim()
    client, _transport = fake_client(
        _reply("supports", "14.5 percent"),
        _reply("repeats", "According to the FAO"),
    )
    result = classify_evidence(
        claim,
        _comparison(
            claim,
            _source("doi:10.0000/fao-2013", _passage(PRIMARY, "report")),
            _source("url:article", _passage(ARTICLE, "article")),
        ),
        client,
    )
    assert [item.stance for item in result.classifications] == ["supports", "repeats"]
    assert result.stance_counts == {"supports": 1, "repeats": 1}
    assert "verdict" not in result.model_dump()


def test_population_shift_is_contextual():
    claim = _claim(
        "70% of teenagers are addicted to social media.",
        number="70%",
        phenomenon="social media addiction",
        population="teenagers",
    )
    client, _ = fake_client(_reply("contextual", "undergraduate students"))
    result = classify_evidence(claim, _comparison(claim, _source("survey", _passage(TEEN))), client)
    assert result.classifications[0].stance == "contextual"


def test_association_is_not_accepted_as_causes():
    claim = _claim("Screen time causes lower sleep.", claim_type="causal", phenomenon="screen time sleep")
    client, transport = fake_client(
        _reply("supports", "associated with lower sleep"),
        _reply("contextual", "associated with lower sleep"),
    )
    result = classify_evidence(claim, _comparison(claim, _source("cohort", _passage(ASSOC))), client)
    assert result.classifications[0].stance == "contextual"
    assert len(transport.calls) == 2


def test_topic_overlap_can_be_neutral():
    claim = livestock_claim()
    client, _ = fake_client(_reply("neutral", "committee meeting"))
    result = classify_evidence(claim, _comparison(claim, _source("agenda", _passage(NEUTRAL))), client)
    assert result.classifications[0].stance == "neutral"


def test_exact_quote_present_may_support_and_absent_quote_may_not():
    claim = _claim(QUOTE, claim_type="quotation")
    present = "The record quotes the line emissions fell by half last year from the hearing."
    client, transport = fake_client(
        _reply("supports", "emissions fell by half last year"),
        _reply("supports", "the budget"),
        _reply("contextual", "the budget"),
    )
    found = classify_evidence(claim, _comparison(claim, _source("record", _passage(present))), client)
    missing = classify_evidence(claim, _comparison(claim, _source("hearing", _passage(HEARING))), client)
    assert found.classifications[0].stance == "supports"
    assert missing.classifications[0].stance == "contextual"
    assert len(transport.calls) == 3


def test_malformed_json_is_repaired():
    claim = livestock_claim()
    client, transport = fake_client(ollama_chat_response("not json"), _reply("supports", "14.5 percent"))
    result = classify_evidence(claim, _comparison(claim, _source("doi:1", _passage(PRIMARY))), client)
    assert result.status == "success"
    assert result.classifications[0].stance == "supports"
    assert len(transport.calls) == 2


def test_repair_failure_on_one_source_keeps_the_other():
    claim = livestock_claim()
    client, _ = fake_client(
        ollama_chat_response("{"),
        ollama_chat_response("still bad"),
        _reply("repeats", "According to the FAO"),
    )
    result = classify_evidence(
        claim,
        _comparison(
            claim,
            _source("doi:report", _passage(PRIMARY, "report")),
            _source("url:article", _passage(ARTICLE, "article")),
        ),
        client,
    )
    assert result.status == "partial"
    assert [item.passage_id for item in result.classifications] == ["article"]
    assert result.classifications[0].stance == "repeats"
    assert result.failures[0].passage_id == "report"
    assert "rejected after" in result.failures[0].error


def test_two_passages_from_one_source_stay_separate():
    claim = livestock_claim()
    client, _ = fake_client(
        _reply("supports", "14.5 percent"),
        _reply("contextual", "anthropogenic GHG emissions"),
    )
    other = "The same report discusses anthropogenic GHG emissions from feed production without a new figure."
    result = classify_evidence(
        claim,
        _comparison(claim, _source("doi:report", _passage(PRIMARY, "one"), _passage(other, "two"))),
        client,
    )
    assert [(item.passage_id, item.stance) for item in result.classifications] == [
        ("one", "supports"),
        ("two", "contextual"),
    ]


def test_infrastructure_error_does_not_drop_the_next_source():
    claim = livestock_claim()
    client, _ = fake_client(LLMUnavailableError("down"), _reply("repeats", "According to the FAO"))
    result = classify_evidence(
        claim,
        _comparison(
            claim,
            _source("doi:report", _passage(PRIMARY, "report")),
            _source("url:article", _passage(ARTICLE, "article")),
        ),
        client,
    )
    assert result.status == "partial"
    assert result.failures[0].source_id == "doi:report"
    assert result.classifications[0].stance == "repeats"


def test_weak_and_failed_sources_are_not_classified():
    claim = livestock_claim()
    client, transport = fake_client()
    feed = _passage(
        "Diets were formulated to contain 14.5 percent crude protein.",
        passes=False,
        group="compatible",
    )
    comparison = _comparison(
        claim,
        _source("missing", status="fetch_failed"),
        _source("broken", status="parse_failed"),
        _source("terms", _passage("livestock emissions were discussed", group="term_overlap"), status="term_overlap"),
        _source("feed", feed, status="no_relevant_passage"),
    )
    result = classify_evidence(claim, comparison, client)
    assert result.status == "no_classifiable_evidence"
    assert result.classifications == []
    assert transport.calls == []
    assert {item.reason for item in result.skipped_passages} >= {
        "fetch_failed",
        "parse_failed",
        "term_overlap",
        "below_evidence_threshold",
    }


def test_provenance_is_context_only():
    claim = livestock_claim()
    report = cand(FAO)
    article = cand(dict(
        id="https://openalex.org/W_NEWS",
        doi="https://doi.org/10.0000/news",
        title="News recap of the livestock figure",
        abstract="A news recap.",
    ))
    graph = ProvenanceGraph()
    graph.add_node(article)
    graph.add_node(report)
    graph.add_edge(
        article.document.canonical_key,
        report.document.canonical_key,
        "references",
        discovery_method="openalex_referenced_works",
        basis="observed",
    )
    before = graph.to_dict()
    client, transport = fake_client(_reply("repeats", "According to the FAO"))
    classify_evidence(
        claim,
        _comparison(claim, _source(article.document.canonical_key, _passage(ARTICLE))),
        client,
        graph=graph,
    )
    assert graph.to_dict() == before
    user = transport.calls[0]["payload"]["messages"][1]["content"]
    assert "references ->" in user
    assert "Tackling climate change through livestock" in user


def test_fraction_transform_is_not_treated_as_a_mismatch():
    claim = _claim("The share was 20%.", number="20%", phenomenon="participants reported")
    passage = "One in five participants reported persistent symptoms at follow-up."
    assert numeric_relationship(claim, passage) == "transformed"
    client, transport = fake_client(_reply("supports", "One in five"))
    result = classify_evidence(claim, _comparison(claim, _source("trial", _passage(passage))), client)
    assert result.classifications[0].stance == "supports"
    assert len(transport.calls) == 1


def test_serialization_keeps_the_passage_and_omits_hidden_reasoning():
    claim = livestock_claim()
    client, _ = fake_client(_reply("supports", "14.5 percent", rationale="The report states its own 14.5 percent figure."))
    dumped = classify_evidence(
        claim,
        _comparison(claim, _source("doi:10.0000/fao-2013", _passage(PRIMARY, "p"))),
        client,
    ).model_dump()
    row = dumped["classifications"][0]
    assert row["passage_text"] == PRIMARY
    assert row["passage_id"] == "p"
    assert row["source_id"] == "doi:10.0000/fao-2013"
    assert "chain" not in row["rationale"].lower()
    assert set(row) >= {"stance", "confidence", "rationale", "grounded_facts", "claim_id"}
