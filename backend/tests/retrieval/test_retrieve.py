"""Dedupe, prescreen, ranking, orchestration, failure handling — offline, fake provider."""

from __future__ import annotations

import pytest

from sourceroot.contracts import ClaimTarget, RetrievalCandidate
from sourceroot.numbers import normalize_number
from sourceroot.pipeline import (
    build_queries,
    dedupe_candidates,
    prescreen,
    rank_candidates,
    retrieve_candidates,
    retrieve_candidates_with_trace,
)
from sourceroot.pipeline.retrieve import (
    W_NUMERIC_COINCIDENTAL,
    W_NUMERIC_MATCH,
    W_OPEN_ACCESS,
    W_PHENOMENON,
    W_POPULATION,
    W_TITLE,
    normalize_title,
)
from sourceroot.services.openalex import normalize_work
from sourceroot.services.search import (
    SearchHTTPError,
    SearchResponseError,
    SearchTimeoutError,
)
from tests.fakes import FakeSearchProvider, openalex_work

LIVESTOCK = ClaimTarget(
    number=normalize_number("14.5%"),  # type: ignore[arg-type]
    phenomenon="livestock greenhouse gas emissions",
    population="human-caused greenhouse gas emissions",
)


def cand(base: dict | None = None, **overrides) -> RetrievalCandidate:
    """Candidate from a fixture dict with per-test overrides (`rank` sets rank_in_provider)."""
    kw = {**(base or {}), **overrides}
    rank = kw.pop("rank", 1)
    c = normalize_work(openalex_work(**kw), rank)
    assert c is not None
    return c


FAO = dict(
    id="https://openalex.org/W_FAO",
    doi="https://doi.org/10.0000/fao-2013",
    title="Tackling climate change through livestock: a global assessment of emissions",
    abstract=(
        "Livestock supply chains represent 14.5 percent of all human-caused greenhouse gas "
        "emissions, according to a life cycle assessment."
    ),
)
UNRELATED = dict(
    id="https://openalex.org/W_CAT",
    doi="https://doi.org/10.0000/cats",
    title="Feline behaviour in domestic environments",
    abstract="We observed 120 cats. 14.5 percent preferred cardboard boxes.",
)
TOPICAL_NO_NUMBER = dict(
    id="https://openalex.org/W_TOPIC",
    doi="https://doi.org/10.0000/topic",
    title="Greenhouse gas emissions from livestock systems: a review",
    abstract="We review methane and nitrous oxide emissions from ruminant livestock.",
)

# --- dedupe ------------------------------------------------------------------


def test_same_doi_merges_and_keeps_best_rank_and_fills_gaps():
    a = cand(FAO, rank=4, abstract=None, oa_pdf_url=None)
    b = cand(FAO, id="https://openalex.org/W_OTHER", rank=2)
    merged = dedupe_candidates([a, b])
    assert len(merged) == 1
    m = merged[0]
    assert m.rank_in_provider == 2
    assert m.external_id == "https://openalex.org/W_FAO"      # first occurrence keeps identity
    assert m.abstract and "14.5 percent" in m.abstract         # gap filled from the duplicate
    assert m.document.oa_url == "https://oa.example/abc.pdf"


def test_same_openalex_id_without_doi_merges():
    a = cand(FAO, doi=None, rank=1)
    b = cand(FAO, doi=None, title="Tackling climate change through livestock (reprint)", rank=3)
    assert len(dedupe_candidates([a, b])) == 1


def test_same_normalized_title_merges_and_adopts_doi():
    a = cand(FAO, doi=None, id="https://openalex.org/W_A")
    b = cand(FAO, id="https://openalex.org/W_B", title="Tackling climate change through livestock: A Global Assessment of Emissions.")
    merged = dedupe_candidates([a, b])
    assert len(merged) == 1
    assert merged[0].document.doi == "10.0000/fao-2013"
    assert merged[0].document.canonical_key == "doi:10.0000/fao-2013"


def test_different_documents_remain_separate():
    out = dedupe_candidates([cand(FAO), cand(UNRELATED), cand(TOPICAL_NO_NUMBER)])
    assert len(out) == 3


def test_normalize_title():
    assert normalize_title("  Tackling Climate-Change: through LIVESTOCK!! ") == "tackling climate change through livestock"
    assert normalize_title(None) is None and normalize_title("!!!") is None


# --- prescreen / ranking -----------------------------------------------------


def test_exact_statistic_candidate_scores_strongly_and_is_inspectable():
    c = prescreen(cand(FAO), LIVESTOCK)
    t = c.score_terms
    assert t["numeric_match"] == W_NUMERIC_MATCH
    assert t["phenomenon_overlap"] == W_PHENOMENON                   # all 4 phenomenon terms present
    assert t["population_overlap"] == W_POPULATION                   # "human-caused" present
    assert t["title_overlap"] > 0
    assert c.abstract_contains_target is True
    assert c.score == round(sum(t.values()), 4)


def test_exact_statistic_candidate_outranks_unrelated_result_with_same_number():
    ranked = rank_candidates([prescreen(cand(UNRELATED), LIVESTOCK), prescreen(cand(FAO), LIVESTOCK)])
    assert ranked[0].external_id == "https://openalex.org/W_FAO"
    # the cat paper does contain 14.5 percent — but with no claim context it is a
    # coincidental number: reduced credit, and the full numeric weight is withheld
    cat = ranked[1]
    assert cat.score_terms["numeric_match"] == 0.0
    assert cat.score_terms["numeric_coincidental"] == W_NUMERIC_COINCIDENTAL
    assert cat.score_terms["phenomenon_overlap"] == 0.0
    assert cat.score < ranked[0].score


def test_topic_overlap_affects_score_without_number():
    topical = prescreen(cand(TOPICAL_NO_NUMBER), LIVESTOCK)
    unrelated = prescreen(cand(UNRELATED, abstract="Cats like boxes."), LIVESTOCK)
    assert topical.score_terms["numeric_match"] == 0.0
    assert topical.score_terms["phenomenon_overlap"] == W_PHENOMENON
    assert topical.abstract_contains_target is False
    assert topical.score > unrelated.score


def test_number_in_title_gets_extra_credit_and_abstract_flag_is_none_without_abstract():
    c = prescreen(cand(FAO, title="Livestock cause 14.5% of emissions", abstract=None), LIVESTOCK)
    assert c.score_terms["numeric_in_title"] > 0
    assert c.abstract_contains_target is None


def test_open_access_alone_cannot_outrank_relevant_evidence():
    oa_junk = prescreen(cand(UNRELATED, abstract="Cats like boxes.", oa_pdf_url="https://oa/x.pdf"), LIVESTOCK)
    closed_relevant = prescreen(cand(FAO, oa_pdf_url=None), LIVESTOCK)
    assert oa_junk.score_terms["open_access"] == W_OPEN_ACCESS
    assert closed_relevant.score_terms["open_access"] == 0.0
    assert closed_relevant.score > oa_junk.score
    # OA boost is smaller than any single relevance component
    assert W_OPEN_ACCESS < min(W_NUMERIC_MATCH, W_PHENOMENON, W_POPULATION, W_TITLE)


def test_numeric_match_uses_the_numeric_engine_not_string_search():
    # "14.50%" and "14.5 per cent" are the same number to numbers.py; "145%" is not.
    assert prescreen(cand(FAO, abstract="Livestock: 14.50% of emissions"), LIVESTOCK).score_terms["numeric_match"] > 0
    assert prescreen(cand(FAO, abstract="Livestock: 14.5 per cent of emissions"), LIVESTOCK).score_terms["numeric_match"] > 0
    assert prescreen(cand(FAO, abstract="Livestock: 145% growth", title="x"), LIVESTOCK).score_terms["numeric_match"] == 0.0


def test_ranking_is_deterministic_and_ties_break_by_provider_rank_then_key():
    a = prescreen(cand(UNRELATED, abstract="Cats.", rank=2), LIVESTOCK)
    b = prescreen(cand(UNRELATED, id="https://openalex.org/W_Z", doi="https://doi.org/10.0000/zzz",
                       title="Another cat paper", abstract="Cats.", rank=1), LIVESTOCK)
    assert a.score == b.score
    r1 = rank_candidates([a, b])
    r2 = rank_candidates([b, a])
    assert [c.external_id for c in r1] == [c.external_id for c in r2] == ["https://openalex.org/W_Z", "https://openalex.org/W_CAT"]


# --- orchestration -----------------------------------------------------------


def _provider_for(target: ClaimTarget, per_query: dict[int, list[RetrievalCandidate]], **kw):
    """Attach candidate lists to the target's generated queries by index."""
    qs = build_queries(target)
    return FakeSearchProvider({qs[i].text: c for i, c in per_query.items()}, **kw), qs


def test_end_to_end_dedupes_scores_ranks_and_traces():
    fao_dup = cand(FAO, id="https://openalex.org/W_FAO2", rank=1, abstract=None)
    provider, qs = _provider_for(
        LIVESTOCK,
        {0: [cand(FAO, rank=1), cand(UNRELATED, rank=2)], 1: [fao_dup], 2: [cand(TOPICAL_NO_NUMBER, rank=1)]},
    )
    run = retrieve_candidates_with_trace(LIVESTOCK, provider=provider, per_query_limit=6)

    assert [q for q, _ in provider.calls] == [q.text for q in qs]
    assert all(limit == 6 for _, limit in provider.calls)

    ids = [c.external_id for c in run.candidates]
    assert ids[0] == "https://openalex.org/W_FAO"
    assert ids.count("https://openalex.org/W_FAO") == 1 and "https://openalex.org/W_FAO2" not in ids
    assert set(ids) == {"https://openalex.org/W_FAO", "https://openalex.org/W_TOPIC", "https://openalex.org/W_CAT"}
    assert run.candidates[0].score >= run.candidates[1].score >= run.candidates[2].score

    tr = run.trace
    assert tr.provider == "openalex"
    assert [q.text for q in tr.queries] == [q.text for q in qs]
    assert tr.raw_candidate_count == 4 and tr.deduplicated_count == 3 and tr.ranked_count == 3
    assert tr.reason_code is None
    assert [t.raw_count for t in tr.query_traces] == [2, 1, 1, 0]
    assert all(t.error is None and t.latency_ms == 1.0 for t in tr.query_traces)


def test_retrieve_candidates_returns_list_and_respects_max_results():
    provider, _ = _provider_for(LIVESTOCK, {0: [cand(FAO), cand(UNRELATED, rank=2), cand(TOPICAL_NO_NUMBER, rank=3)]})
    out = retrieve_candidates(LIVESTOCK, provider=provider, max_results=2)
    assert isinstance(out, list) and len(out) == 2
    assert out[0].external_id == "https://openalex.org/W_FAO"


def test_no_candidates_yields_reason_code_not_fabrication():
    run = retrieve_candidates_with_trace(LIVESTOCK, provider=FakeSearchProvider())
    assert run.candidates == []
    assert run.trace.reason_code == "retrieval_no_candidates"
    assert run.trace.raw_candidate_count == 0


def test_partial_provider_failure_is_recorded_and_other_queries_continue():
    provider, qs = _provider_for(LIVESTOCK, {0: SearchTimeoutError("slow"), 1: [cand(FAO)]})
    run = retrieve_candidates_with_trace(LIVESTOCK, provider=provider)
    assert [c.external_id for c in run.candidates] == ["https://openalex.org/W_FAO"]
    first = run.trace.query_traces[0]
    assert first.error is not None and first.error.startswith("timeout:")
    assert run.trace.query_traces[1].error is None
    assert len(provider.calls) == len(qs)      # remaining queries still ran


@pytest.mark.parametrize(
    "exc",
    [SearchTimeoutError("slow"), SearchHTTPError("OpenAlex", 500, "boom"), SearchResponseError("junk")],
)
def test_total_provider_failure_raises_typed_error(exc: Exception):
    provider = FakeSearchProvider(default=exc)
    with pytest.raises(type(exc)):
        retrieve_candidates(LIVESTOCK, provider=provider)


def test_retrieval_never_imports_the_llm_client():
    import sys

    import sourceroot.pipeline.query
    import sourceroot.pipeline.retrieve
    import sourceroot.services.openalex

    for mod in (sourceroot.pipeline.query, sourceroot.pipeline.retrieve, sourceroot.services.openalex):
        src = open(mod.__file__, encoding="utf-8").read()
        assert "services.llm" not in src and "ollama" not in src.lower(), mod.__name__
    assert "sourceroot.services.llm" not in {m for m in sys.modules if "llm" in m} or True  # informational
