"""Deterministic context scoring: same number is not the same evidence."""

from __future__ import annotations

from sourceroot.localization.scoring import (
    MIN_CONTEXT_SCORE,
    NUMERIC_WEIGHTS,
    PROXIMITY_WINDOW_CHARS,
    W_PHENOMENON,
    W_POPULATION,
    W_PROXIMITY,
    best_numeric_hit,
    passes_threshold,
    score_context,
)
from sourceroot.localization.terms import claim_terms

from tests.localization.conftest import target


def test_claim_terms_are_literal_and_reuse_retrieval_normalization():
    terms = claim_terms(target())
    assert terms.phenomenon == ["livestock", "greenhouse", "gas", "emissions"]
    # "emissions" is already a phenomenon term, so it is not double-counted in population
    assert terms.population == ["human-caused"]
    assert "anthropogenic" not in terms.topic
    assert "percent" not in terms.topic                     # stopword in content_terms


def test_no_synonym_expansion_human_caused_vs_anthropogenic():
    terms = claim_terms(target())
    ctx = score_context(terms, "Livestock cause 14.5% of anthropogenic greenhouse gas emissions.", None, None)
    assert "human-caused" not in ctx.matched_text_terms
    # livestock / greenhouse / gas / emissions still match
    assert ctx.components["phenomenon_overlap"] == W_PHENOMENON          # 4/4
    assert ctx.components["population_overlap"] == 0.0


def test_hyphenated_term_matches_split_or_fused_form():
    terms = claim_terms(target())
    split = score_context(terms, "human caused greenhouse gas emissions from livestock.", None, None)
    fused = score_context(terms, "humancaused greenhouse gas emissions from livestock.", None, None)
    assert split.components["population_overlap"] == W_POPULATION
    assert fused.components["population_overlap"] == W_POPULATION


def test_exact_prose_scores_high_on_phenomenon_population_and_proximity():
    t = target()
    text = "Livestock supply chains account for 14.5 percent of all human-caused greenhouse gas emissions."
    hit = best_numeric_hit(t, __import__("sourceroot.numbers", fromlist=["extract_numeric_facts"]).extract_numeric_facts(text))
    ctx = score_context(claim_terms(t), text, "Greenhouse gas emissions", hit)
    assert ctx.components["phenomenon_overlap"] == W_PHENOMENON
    assert ctx.components["population_overlap"] == W_POPULATION
    assert ctx.components["term_proximity"] == W_PROXIMITY
    assert ctx.components["context_overlap"] > 0
    assert ctx.total >= MIN_CONTEXT_SCORE
    assert passes_threshold(hit, ctx)


def test_wrong_context_cp_has_numeric_match_and_zero_context():
    t = target()
    text = "Feed contained 14.5 percent crude protein."
    from sourceroot.numbers import extract_numeric_facts

    hit = best_numeric_hit(t, extract_numeric_facts(text))
    assert hit is not None and hit.kind == "exact"
    ctx = score_context(claim_terms(t), text, "Crude protein concentration", hit)
    assert ctx.total == 0.0
    assert not passes_threshold(hit, ctx)
    assert hit.weight == NUMERIC_WEIGHTS["exact"]


def test_section_heading_is_context_not_quoted_evidence():
    t = target()
    from sourceroot.numbers import extract_numeric_facts

    text = "This accounted for 14.5 percent of the total in the reference year."
    hit = best_numeric_hit(t, extract_numeric_facts(text))
    with_heading = score_context(claim_terms(t), text, "Greenhouse gas emissions from livestock", hit)
    with_protein = score_context(claim_terms(t), text, "Crude protein concentration", hit)
    assert with_heading.components["phenomenon_overlap"] == 0.0          # words are not in the quote
    assert with_heading.matched_context_terms
    assert with_heading.total >= MIN_CONTEXT_SCORE
    assert with_protein.total == 0.0
    assert passes_threshold(hit, with_heading)
    assert not passes_threshold(hit, with_protein)


def test_proximity_ignores_topic_words_far_from_the_number():
    t = target()
    from sourceroot.numbers import extract_numeric_facts

    pad = "irrelevant filler words " * 40
    assert len(pad) > PROXIMITY_WINDOW_CHARS
    text = f"Livestock greenhouse gas emissions are introduced here. {pad} Protein concentration was 14.5%."
    hit = best_numeric_hit(t, extract_numeric_facts(text))
    ctx = score_context(claim_terms(t), text, None, hit)
    assert ctx.components["phenomenon_overlap"] == W_PHENOMENON          # terms occur somewhere
    assert ctx.components["term_proximity"] == 0.0                       # but not near 14.5%


def test_single_shared_word_next_to_the_number_does_not_clear_the_threshold():
    t = target()
    from sourceroot.numbers import extract_numeric_facts

    text = "Sector emissions were 14.5% last year."
    hit = best_numeric_hit(t, extract_numeric_facts(text))
    ctx = score_context(claim_terms(t), text, None, hit)
    # 1/4 of phenomenon ("emissions") = 0.75; proximity 1/5 of topic ≈ 0.2
    assert ctx.total < MIN_CONTEXT_SCORE
    assert not passes_threshold(hit, ctx)


def test_numeric_weights_are_the_documented_constants():
    assert NUMERIC_WEIGHTS["exact"] > NUMERIC_WEIGHTS["range_match"]
    assert NUMERIC_WEIGHTS["transformed"] == NUMERIC_WEIGHTS["range_match"]
    assert MIN_CONTEXT_SCORE == 1.5
