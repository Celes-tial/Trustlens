"""Ranking hardening: context-gated numeric match + provenance support + final re-rank.

Motivated by a live observation (a report recovered through two independent
structured references ranked below unrelated papers whose abstracts merely
contained the same digits). Rules under test are general; no claim is special-cased.
"""

from __future__ import annotations

from sourceroot.contracts import ClaimTarget
from sourceroot.numbers import normalize_number
from sourceroot.pipeline import (
    expand_candidates,
    prescreen,
    provenance_parent_counts,
    rank_candidates,
    retrieve_sources_with_trace,
)
from sourceroot.pipeline.expand import ProvenanceLink
from sourceroot.pipeline.retrieve import (
    PROVENANCE_SUPPORT_CAP,
    W_DIRECT_PDF,
    W_LINKED_FROM_PARENT,
    W_NUMERIC_COINCIDENTAL,
    W_NUMERIC_MATCH,
    W_OPEN_ACCESS,
    W_ORGANIZATION,
    W_PHENOMENON,
    W_PROVENANCE_SUPPORT,
    W_REPORT_SIGNAL,
    W_SCHOLARLY_METADATA,
    has_meaningful_context,
    provenance_support_score,
)
from sourceroot.services.searxng import normalize_result
from tests.fakes import FakeReferenceProvider, FakeSearchProvider, fake_link_discoverer, searxng_result
from tests.retrieval.test_retrieve import FAO, TOPICAL_NO_NUMBER, UNRELATED, cand

LIVESTOCK = ClaimTarget(
    number=normalize_number("14.5%"),  # type: ignore[arg-type]
    phenomenon="livestock greenhouse gas emissions",
    population="human-caused greenhouse gas emissions",
)

# Same digits, unrelated topics (modelled on what OpenAlex actually returned).
POULTRY = dict(id="https://openalex.org/W_POULTRY", doi="https://doi.org/10.0000/poultry",
               title="Plasma progesterone and luteinizing hormone in heat-stressed hens",
               abstract="Plasma progesterone fell 14.5 percent in heat-stressed hens during the first cycle.")
IRRIGATION = dict(id="https://openalex.org/W_IRRIG", doi="https://doi.org/10.0000/irrigation",
                  title="Mediterranean irrigation under climate change",
                  abstract="Irrigation water requirements rise by 14.5% under the warming scenario.")
# Topical, references the statistic, no abstract number (like the recovered report record).
REPORT_NO_NUMBER = dict(id="https://openalex.org/W_REPORT", doi=None,
                        title="Tackling climate change through livestock: a global assessment of emissions",
                        abstract="A global life cycle assessment of the livestock sector.",
                        landing_url="https://portals.example.org/library/node/1", oa_pdf_url=None)


def web(url: str, title: str | None = "t", content: str | None = None, rank: int = 1):
    c = normalize_result(searxng_result(url=url, title=title, content=content), rank)
    assert c is not None
    return c


# --- 1. context gate --------------------------------------------------------------------


def test_gate_definition_is_explicit_and_deterministic():
    assert has_meaningful_context(0.5, 0.0, 0.0)
    assert has_meaningful_context(0.0, 0.0, 0.5)
    assert has_meaningful_context(0.25, 1.0, 0.0)          # one phenomenon term + population context
    assert not has_meaningful_context(0.25, 0.0, 0.2)      # a single shared word is not context
    assert not has_meaningful_context(0.0, 1.0, 0.0)       # population alone is not the phenomenon
    assert not has_meaningful_context(0.0, 0.0, 0.0)


def test_correct_number_with_correct_topic_ranks_strongly():
    c = prescreen(cand(FAO), LIVESTOCK)
    assert c.score_terms["numeric_match"] == W_NUMERIC_MATCH
    assert c.score_terms["numeric_coincidental"] == 0.0
    assert c.score >= W_NUMERIC_MATCH + W_PHENOMENON


def test_correct_number_with_unrelated_topic_is_substantially_penalized():
    for fixture in (POULTRY, IRRIGATION, UNRELATED):
        c = prescreen(cand(fixture), LIVESTOCK)
        assert c.abstract_contains_target is True                 # the number IS there — we do not hide that
        assert c.score_terms["numeric_match"] == 0.0
        assert c.score_terms["numeric_coincidental"] == W_NUMERIC_COINCIDENTAL
        assert c.score < W_NUMERIC_MATCH                          # loses at least 2/3 of the old credit
    assert W_NUMERIC_COINCIDENTAL < W_PHENOMENON


def test_relevant_candidate_without_exact_number_outranks_coincidental_number():
    topical = prescreen(cand(TOPICAL_NO_NUMBER), LIVESTOCK)           # livestock GHG review, no 14.5
    report = prescreen(cand(REPORT_NO_NUMBER), LIVESTOCK)             # topical report, no 14.5
    poultry = prescreen(cand(POULTRY), LIVESTOCK)
    irrigation = prescreen(cand(IRRIGATION), LIVESTOCK)
    ranked = rank_candidates([poultry, irrigation, topical, report])
    assert [c.external_id for c in ranked[:2]] == [topical.external_id, report.external_id]
    assert ranked[-2:] == [poultry, irrigation] or ranked[-2:] == [irrigation, poultry]


def test_coincidental_number_plus_every_hint_cannot_beat_topic_alone():
    junk = prescreen(web("https://www.agency.gov/reports/budget.pdf", title="Annual budget report",
                         content="Spending rose 14.5 percent."), LIVESTOCK)
    hints = W_NUMERIC_COINCIDENTAL + W_DIRECT_PDF + W_ORGANIZATION + W_REPORT_SIGNAL + W_OPEN_ACCESS + W_SCHOLARLY_METADATA
    assert junk.score <= hints < W_PHENOMENON
    topical = prescreen(cand(TOPICAL_NO_NUMBER, oa_pdf_url=None), LIVESTOCK)
    assert topical.score > junk.score


def test_partial_topic_overlap_with_number_is_in_context():
    # Two of four phenomenon terms present -> gate opens -> full numeric credit.
    c = prescreen(cand(dict(id="https://openalex.org/W_HALF", doi="https://doi.org/10.0000/half",
                            title="Methane from cattle",
                            abstract="Enteric emissions from livestock were 14.5% of the total.")), LIVESTOCK)
    assert c.score_terms["phenomenon_overlap"] == W_PHENOMENON * 0.5
    assert c.score_terms["numeric_match"] == W_NUMERIC_MATCH


def test_single_shared_word_does_not_open_the_gate():
    # Only "emissions" (1 of 4 phenomenon terms) + the number: still coincidental.
    c = prescreen(cand(dict(id="https://openalex.org/W_ONE", doi="https://doi.org/10.0000/one",
                            title="Nitrification inhibitors for agricultural N2O",
                            abstract="N2O emissions fell 14.5 percent with inhibitors.")), LIVESTOCK)
    assert c.score_terms["phenomenon_overlap"] == W_PHENOMENON * 0.25
    assert c.score_terms["numeric_match"] == 0.0 and c.score_terms["numeric_coincidental"] == W_NUMERIC_COINCIDENTAL


def test_existing_valid_numeric_ranking_intact_where_context_matches():
    fao = prescreen(cand(FAO), LIVESTOCK)
    topical = prescreen(cand(TOPICAL_NO_NUMBER), LIVESTOCK)
    assert fao.score - topical.score >= W_NUMERIC_MATCH - 0.5          # the number still matters a lot
    assert rank_candidates([topical, fao])[0] is fao
    assert fao.score == round(sum(fao.score_terms.values()), 4)


def test_ranking_deterministic_under_permutation():
    items = [cand(POULTRY), cand(FAO), cand(TOPICAL_NO_NUMBER), cand(IRRIGATION), cand(REPORT_NO_NUMBER)]
    a = [c.external_id for c in rank_candidates([prescreen(c, LIVESTOCK) for c in items])]
    b = [c.external_id for c in rank_candidates([prescreen(c, LIVESTOCK) for c in reversed(items)])]
    c_ = [c.external_id for c in rank_candidates([prescreen(c, LIVESTOCK) for c in items[2:] + items[:2]])]
    assert a == b == c_


# --- 2. provenance support ----------------------------------------------------------------


def _link(parent: str, child: str, relation="references") -> ProvenanceLink:
    return ProvenanceLink(parent_key=parent, child_key=child, relation=relation,
                          discovered_via="openalex_referenced_works", evidence="e")


def test_distinct_parents_counted_and_duplicate_links_from_same_parent_count_once():
    links = [_link("A", "X"), _link("A", "X", "cites"), _link("B", "X"), _link("B", "Y"), _link("B", "Y", "direct_pdf")]
    assert provenance_parent_counts(links) == {"X": 2, "Y": 1}


def test_provenance_support_scale_and_cap():
    assert provenance_support_score(0) == 0.0
    assert provenance_support_score(1) == 0.0                                   # linked_from_parent covers one
    assert provenance_support_score(2) == W_PROVENANCE_SUPPORT
    assert provenance_support_score(3) == W_PROVENANCE_SUPPORT * PROVENANCE_SUPPORT_CAP
    assert provenance_support_score(50) == W_PROVENANCE_SUPPORT * PROVENANCE_SUPPORT_CAP
    assert W_LINKED_FROM_PARENT + W_PROVENANCE_SUPPORT * PROVENANCE_SUPPORT_CAP < W_PHENOMENON


def test_one_parent_gives_no_provenance_support_two_give_modest_boost():
    child = cand(REPORT_NO_NUMBER)
    one = prescreen(child.model_copy(update={"linked_from_secondary": True}), LIVESTOCK, provenance_parents=1)
    two = prescreen(child.model_copy(update={"linked_from_secondary": True}), LIVESTOCK, provenance_parents=2)
    assert one.score_terms["provenance_support"] == 0.0
    assert two.score_terms["provenance_support"] == W_PROVENANCE_SUPPORT
    assert two.score - one.score == W_PROVENANCE_SUPPORT


def test_provenance_support_alone_cannot_lift_unrelated_child_over_relevant_candidate():
    junk = prescreen(cand(POULTRY, ).model_copy(update={"linked_from_secondary": True}), LIVESTOCK, provenance_parents=10)
    relevant = prescreen(cand(TOPICAL_NO_NUMBER), LIVESTOCK)
    assert rank_candidates([junk, relevant])[0] is relevant


# --- 3. final re-rank after expansion ----------------------------------------------------


def test_child_referenced_by_two_distinct_parents_gets_support_in_final_ranking():
    parent_a = cand(dict(id="https://openalex.org/W_A", doi="https://doi.org/10.0000/a",
                         title="Climate change and livestock: impacts and mitigation",
                         abstract="Livestock account for 14.5% of human-caused greenhouse gas emissions."))
    parent_b = cand(dict(id="https://openalex.org/W_B", doi="https://doi.org/10.0000/b",
                         title="Climate change and livestock production: a review",
                         abstract="Livestock greenhouse gas emissions are estimated at 14.5 percent."))
    report = cand(REPORT_NO_NUMBER)
    refs = FakeReferenceProvider({"https://openalex.org/W_A": [report, cand(POULTRY)],
                                  "https://openalex.org/W_B": [report, cand(IRRIGATION)]})
    scholarly = FakeSearchProvider(default=[parent_a, parent_b, cand(POULTRY, rank=3)], name="openalex")
    run = retrieve_sources_with_trace(LIVESTOCK, scholarly=scholarly, reference_provider=refs)

    by_key = {c.document.canonical_key: c for c in run.candidates}
    report_key = report.document.canonical_key
    child = by_key[report_key]
    assert provenance_parent_counts(run.provenance)[report_key] == 2
    assert child.score_terms["provenance_support"] == W_PROVENANCE_SUPPORT
    assert child.score_terms["linked_from_parent"] == W_LINKED_FROM_PARENT
    # coincidental-number papers (searched AND referenced) rank below the referenced topical report
    order = [c.document.canonical_key for c in run.candidates]
    assert order.index(report_key) < order.index("doi:10.0000/poultry")
    assert order.index(report_key) < order.index("doi:10.0000/irrigation")
    # parents keep their in-context numeric lead
    assert order[:2] == ["doi:10.0000/a", "doi:10.0000/b"]
    # the three search parents were inspected; referenced children never were
    assert refs.calls == ["https://openalex.org/W_A", "https://openalex.org/W_B", "https://openalex.org/W_POULTRY"]
    assert "https://openalex.org/W_REPORT" not in refs.calls and "https://openalex.org/W_IRRIG" not in refs.calls


def test_child_reached_by_two_link_types_from_one_parent_counts_once():
    page = ("<a href='https://org.example/r.pdf'>full report</a>"
            "<a href='https://org.example/r.pdf?utm_source=x'>download the report</a>")
    disc, _ = fake_link_discoverer({"https://org.example/news": page})
    parent = web("https://org.example/news", title="Livestock emissions news", content="14.5 percent of livestock emissions")
    run = retrieve_sources_with_trace(LIVESTOCK, web=FakeSearchProvider(default=[parent], name="web_search"),
                                      link_discoverer=disc)
    child = next(c for c in run.candidates if c.document.url.startswith("https://org.example/r.pdf"))
    assert provenance_parent_counts(run.provenance).get(child.document.canonical_key, 0) == 1
    assert child.score_terms["provenance_support"] == 0.0
    assert child.score_terms["linked_from_parent"] == W_LINKED_FROM_PARENT


def test_final_ordering_is_deterministic_across_runs_and_depth_is_one():
    parent = cand(FAO)
    refs = FakeReferenceProvider({parent.external_id: [cand(TOPICAL_NO_NUMBER), cand(POULTRY)],
                                  "https://openalex.org/W_TOPIC": [cand(IRRIGATION)]})
    scholarly = FakeSearchProvider(default=[parent, cand(UNRELATED, rank=2)], name="openalex")
    r1 = retrieve_sources_with_trace(LIVESTOCK, scholarly=scholarly, reference_provider=refs)
    r2 = retrieve_sources_with_trace(LIVESTOCK, scholarly=scholarly, reference_provider=refs)
    assert [c.document.canonical_key for c in r1.candidates] == [c.document.canonical_key for c in r2.candidates]
    assert [c.score for c in r1.candidates] == [c.score for c in r2.candidates]
    assert "https://openalex.org/W_TOPIC" not in refs.calls          # the referenced child was not expanded
    assert r1.trace.expansion.max_depth == 1
    assert not any(c.external_id == "https://openalex.org/W_IRRIG" for c in r1.candidates)
