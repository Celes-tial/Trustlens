"""Numeric-first filter: numbers.match_numbers is the only equivalence engine."""

from __future__ import annotations

from sourceroot.localization.scoring import STRONG_KINDS, best_numeric_hit
from sourceroot.numbers import extract_numeric_facts, match_numbers
from sourceroot.pipeline.chunk import chunk
from sourceroot.pipeline.localize import localize

from tests.localization.conftest import parsed_doc, target


def _facts(text: str):
    return extract_numeric_facts(text)


def test_exact_percent_is_a_strong_hit():
    t = target("14.5%")
    hit = best_numeric_hit(t, _facts("Livestock accounts for 14.5% of emissions."))
    assert hit is not None and hit.kind == "exact" and hit.strong
    assert hit.fact.number.value == 14.5


def test_percent_word_form_matches_percent_sign():
    hit = best_numeric_hit(target("14.5%"), _facts("account for 14.5 percent of emissions"))
    assert hit is not None and hit.kind in STRONG_KINDS


def test_range_30_40_is_compatible_with_35_percent():
    t = target("35%", phenomenon="response rate")
    hit = best_numeric_hit(t, _facts("Values ranged from 30–40%."))
    assert hit is not None and hit.kind == "range_match" and not hit.strong
    assert match_numbers(t.number, hit.fact.number).kind == "range_match"


def test_one_in_five_transforms_to_20_percent():
    t = target("20%", phenomenon="reported symptoms")
    hit = best_numeric_hit(t, _facts("One in five participants reported persistent symptoms."))
    assert hit is not None and hit.kind == "transformed"
    assert hit.transform == "fraction_to_pct"


def test_hr_0_30_transforms_to_70_percent_reduction():
    t = target("70%", phenomenon="reduction in mortality risk", direction="decrease")
    hit = best_numeric_hit(t, _facts("Treatment reduced mortality (HR 0.30, 95% CI 0.21–0.43)."))
    assert hit is not None and hit.kind == "transformed"
    assert hit.transform == "ratio_to_pct_decrease"


def test_unrelated_kind_is_not_compatible():
    t = target("14.5%")
    assert best_numeric_hit(t, _facts("The national herd grew to 14.5 million head.")) is None
    assert best_numeric_hit(t, _facts("Follow-up lasted 14.5 years.")) is None


def test_no_facts_yields_no_hit():
    assert best_numeric_hit(target(), []) is None


def test_best_hit_prefers_strong_over_transformed_in_the_same_passage():
    t = target("70%", phenomenon="reduction", direction="decrease")
    facts = _facts("Adherence was 70% and the hazard ratio was HR 0.30.")
    hit = best_numeric_hit(t, facts)
    assert hit is not None and hit.kind == "exact"          # 70% exact beats HR transform


def test_localize_groups_strong_vs_compatible_vs_absent():
    doc = parsed_doc([
        ("paragraph", "Livestock accounts for 14.5% of greenhouse gas emissions."),
        ("paragraph", "Response rates ranged from 30–40% across clinics."),
        ("paragraph", "Livestock are a major source of greenhouse gas emissions."),
    ])
    livestock = localize(doc, target("14.5%"))
    assert livestock.trace.strong_count == 1
    assert livestock.trace.compatible_count == 0
    assert livestock.ranked[0].group == "strong"

    rng = localize(doc, target("35%", phenomenon="response rate", population="clinics"))
    assert rng.ranked[0].group == "compatible"
    assert rng.ranked[0].numeric_match_kind == "range_match"

    none = localize(doc, target("99%", phenomenon="unrelated figure"))
    assert none.candidate_count == 0
    assert none.outcome == "no_numeric_candidates"


def test_passages_without_a_compatible_number_never_outrank_numeric_candidates():
    doc = parsed_doc([
        ("paragraph", "Livestock greenhouse gas emissions from human-caused sources are discussed at length here."),
        ("paragraph", "Feed contained 14.5 percent crude protein."),
    ])
    result = localize(doc, target())
    assert result.candidate_count == 1
    assert result.ranked[0].passage.text.startswith("Feed contained")
    assert result.ranked[0].group == "strong"
    assert all(r.group != "fallback" for r in result.ranked)


def test_chunked_passages_are_what_the_filter_sees():
    doc = parsed_doc([("paragraph", "Livestock accounts for 14.5% of greenhouse gas emissions.")])
    passages = chunk(doc).passages
    hit = best_numeric_hit(target(), passages[0].numeric_facts)
    assert hit is not None and hit.kind == "exact"
