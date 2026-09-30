"""End-to-end localize(): numeric filter → context rank → threshold → LocalizationResult."""

from __future__ import annotations

from sourceroot.parsing.models import ParsedDocument
from sourceroot.pipeline.localize import DEFAULT_TOP_K, localize
from sourceroot.reason_codes import TARGET_NOT_FOUND_IN_SOURCE

from tests.localization.conftest import parsed_doc, target


def test_exact_prose_is_accepted_as_evidence():
    doc = parsed_doc([
        ("heading", "Greenhouse gas emissions"),
        ("paragraph", "Livestock supply chains account for 14.5 percent of all human-caused greenhouse gas emissions."),
    ])
    result = localize(doc, target())
    assert result.outcome == "evidence_found"
    assert result.top is not None and result.top.passes_threshold
    assert "Livestock supply chains account for 14.5 percent" in result.top.passage.text
    assert result.top.numeric_match_kind == "exact"
    assert result.top.components["numeric_match"] == 4.0
    assert result.trace.reason_code is None
    assert "figure_confirmed" not in str(result.model_dump())
    assert "figure_mismatch" not in str(result.model_dump())


def test_wrong_context_same_number_is_not_evidence():
    doc = parsed_doc([
        ("heading", "Feed composition"),
        ("paragraph", "Diets were formulated to contain 14.5 percent CP and 2.6 Mcal ME per kg of dry matter."),
    ])
    result = localize(doc, target())
    assert result.candidate_count == 1
    assert result.ranked[0].numeric_match_kind == "exact"
    assert result.ranked[0].context_score == 0.0
    assert result.outcome == "no_relevant_passage"
    assert result.top is None
    assert result.trace.reason_code == TARGET_NOT_FOUND_IN_SOURCE
    assert any("same number is not the same evidence" in w for w in result.warnings)


def test_multiple_same_numbers_rank_correct_context_first():
    doc = parsed_doc([
        ("paragraph", "Feed contained 14.5 percent crude protein on a dry-matter basis."),
        ("paragraph", "The national herd grew to 14.5 million head in 2019."),
        ("paragraph", "Livestock accounts for 14.5% of greenhouse gas emissions from human activities."),
        ("paragraph", "Milk yield increased by 14.5 percent over the decade."),
    ])
    result = localize(doc, target())
    assert result.outcome == "evidence_found"
    assert result.ranked[0].passage.text.startswith("Livestock accounts for 14.5%")
    assert result.ranked[0].context_score > result.ranked[1].context_score
    # coincidental 14.5% rows are still numeric candidates, just below the threshold
    assert result.trace.strong_count >= 3


def test_table_only_statistic_is_recovered():
    doc = parsed_doc(
        blocks=[("heading", "Results"), ("paragraph", "Sector totals are reported below.")],
        tables=[{
            "caption": "Table 1. Share of anthropogenic emissions",
            "section": "Results",
            "rows": [
                ["Population", "Share of emissions", "Total"],
                ["Adults", "14.5%", "7.1"],
            ],
        }],
    )
    result = localize(doc, target("14.5%", phenomenon="share of anthropogenic emissions", population="adults"))
    assert result.outcome == "evidence_found"
    top = result.top
    assert top is not None
    assert top.passage.passage_type == "table_row"
    assert top.passage.row_cells == ["Adults", "14.5%", "7.1"]
    assert "14.5%" in top.passage.text
    assert top.matched_fact is not None and top.matched_fact.number.value == 14.5


def test_table_headers_contribute_context_even_when_cells_are_bare():
    """A row 'Livestock | 14.5%' is ambiguous; headers make it evidence."""
    doc = parsed_doc(tables=[{
        "caption": "Sector emissions",
        "rows": [
            ["Sector", "Greenhouse gas emission share"],
            ["Livestock", "14.5%"],
        ],
    }])
    result = localize(doc, target())
    assert result.outcome == "evidence_found"
    assert result.top is not None
    assert "Greenhouse gas emission share" in (result.top.passage.text + " " + (result.top.passage.context or ""))


def test_range_and_fraction_and_hr_are_viable_candidates():
    range_doc = parsed_doc([("paragraph", "Response rates across the surveyed clinics ranged from 30–40%.")])
    r = localize(range_doc, target("35%", phenomenon="response rate", population="surveyed clinics"))
    assert r.outcome == "evidence_found" and r.top.numeric_match_kind == "range_match"

    frac_doc = parsed_doc([("paragraph", "One in five participants reported persistent symptoms at follow-up.")])
    f = localize(frac_doc, target("20%", phenomenon="reported persistent symptoms", population="participants"))
    assert f.outcome == "evidence_found" and f.top.numeric_match_kind == "transformed"

    hr_doc = parsed_doc([("paragraph", "Treatment reduced mortality risk among treated patients (HR 0.30).")])
    h = localize(hr_doc, target("70%", direction="decrease", phenomenon="reduction in mortality risk",
                                population="treated patients"))
    assert h.outcome == "evidence_found"
    assert h.top.numeric_match_kind == "transformed"
    assert h.top.transform_applied == "ratio_to_pct_decrease"


def test_topic_passage_without_a_number_is_not_preferred_over_a_numeric_candidate():
    doc = parsed_doc([
        ("paragraph", "Livestock greenhouse gas emissions from human-caused sources dominate the inventory chapter."),
        ("paragraph", "Feed contained 14.5 percent crude protein."),
    ])
    result = localize(doc, target())
    assert result.ranked[0].group == "strong"
    assert all(r.group != "fallback" for r in result.ranked)


def test_number_but_no_context_returns_no_sufficiently_relevant_passage():
    doc = parsed_doc([
        ("heading", "Study area"),
        ("paragraph", "The catchment covers 14.5 km2 of mixed farmland and irrigation reached 14.5% of holdings."),
    ])
    result = localize(doc, target())
    assert result.outcome == "no_relevant_passage"
    assert result.top is None
    assert result.candidate_count >= 1


def test_heading_supplies_context_for_an_otherwise_weak_sentence():
    doc = parsed_doc([
        ("heading", "Greenhouse gas emissions from livestock"),
        ("paragraph", "This accounted for 14.5 percent of the anthropogenic total in the reference year."),
        ("heading", "Crude protein concentration"),
        ("paragraph", "This averaged 14.5 percent across the sampled diets."),
    ])
    result = localize(doc, target())
    assert result.outcome == "evidence_found"
    assert "anthropogenic total" in result.top.passage.text
    assert result.top.passage.context == "Greenhouse gas emissions from livestock"
    assert "Greenhouse gas emissions from livestock" not in result.top.passage.text
    protein = next(r for r in result.ranked if "sampled diets" in r.passage.text)
    assert not protein.passes_threshold


def test_empty_document_is_no_passages():
    doc = ParsedDocument(document_type="pdf", parser="synthetic")
    result = localize(doc, target())
    assert result.outcome == "no_passages"
    assert result.ranked == []
    assert result.top is None
    assert result.trace.reason_code == TARGET_NOT_FOUND_IN_SOURCE


def test_zero_numeric_facts_is_no_numeric_candidates_with_explicit_fallback():
    doc = parsed_doc([
        ("paragraph", "Livestock are a major source of greenhouse gas emissions through enteric fermentation."),
    ])
    result = localize(doc, target())
    assert result.outcome == "no_numeric_candidates"
    assert result.candidate_count == 0
    assert result.ranked[0].group == "fallback"
    assert not result.ranked[0].passes_threshold
    assert result.top is None
    assert any("fallback" in w for w in result.warnings)


def test_top_k_is_bounded_and_ranks_are_dense():
    blocks = [("paragraph", f"Livestock greenhouse gas emissions were {10 + i / 10:.1f}% in scenario {i}.")
              for i in range(12)]
    # one exact 14.5 plus many incompatible percents — only 14.5 is compatible
    blocks.append(("paragraph", "Livestock accounts for 14.5% of greenhouse gas emissions."))
    result = localize(parsed_doc(blocks), target(), top_k=5)
    assert len(result.ranked) <= DEFAULT_TOP_K
    assert [r.rank for r in result.ranked] == list(range(1, len(result.ranked) + 1))


def test_ranking_is_deterministic():
    doc = parsed_doc([
        ("heading", "Greenhouse gas emissions from livestock"),
        ("paragraph", "This accounted for 14.5 percent of the anthropogenic total."),
        ("paragraph", "Feed contained 14.5 percent crude protein."),
        ("paragraph", "Livestock accounts for 14.5% of greenhouse gas emissions."),
    ])
    a = localize(doc, target())
    b = localize(doc, target())
    assert [r.passage.id for r in a.ranked] == [r.passage.id for r in b.ranked]
    assert [r.total for r in a.ranked] == [r.total for r in b.ranked]
    assert [r.components for r in a.ranked] == [r.components for r in b.ranked]
    assert a.outcome == b.outcome


def test_trace_answers_why_this_passage():
    doc = parsed_doc([
        ("heading", "Greenhouse gas emissions"),
        ("paragraph", "Livestock supply chains account for 14.5 percent of all human-caused greenhouse gas emissions."),
    ])
    result = localize(doc, target())
    tr = result.trace
    assert tr.chunk.passage_count >= 1
    assert tr.numeric_compatible_count == 1
    assert tr.candidate_ids
    assert tr.claim_terms["phenomenon"]
    assert tr.min_context_score > 0
    assert tr.duration_ms >= 0
    top = result.ranked[0]
    assert set(top.components) >= {
        "numeric_match", "phenomenon_overlap", "population_overlap", "context_overlap", "term_proximity",
    }
    assert abs(top.total - sum(top.components.values())) < 1e-6


def test_listed_14_5_before_percent_cp_is_not_livestock_evidence():
    """The real FAO wording: '16.6, 14.5, and 11.3 percent CP'. numbers.py attaches
    percent to the last item, so 14.5 is a count — and the surrounding context is silage,
    not greenhouse-gas emissions."""
    doc = parsed_doc([
        ("heading", "Dry matter intake (% of BW)"),
        ("paragraph",
         "A good example of forage quality is a study that investigated three grass silage maturities "
         "(16.6, 14.5, and 11.3 percent CP and 47.7, 53.3, and 60.1 percent NDF)."),
        ("paragraph", "Livestock greenhouse gas emissions are discussed in a different chapter."),
    ])
    result = localize(doc, target())
    assert all("percent CP" not in r.passage.text or not r.passes_threshold for r in result.ranked)
    if result.top is not None:
        assert "percent CP" not in result.top.passage.text


def test_missing_section_metadata_does_not_raise():
    doc = parsed_doc(tables=[{"rows": [["Share", "Value"], ["Livestock greenhouse gas emissions", "14.5%"]]}])
    result = localize(doc, target())
    assert result.outcome in {"evidence_found", "no_relevant_passage"}
    assert result.trace.duration_ms >= 0
