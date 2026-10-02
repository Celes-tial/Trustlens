"""Combined scholarly + web retrieval: merge, ranking signals, expansion wiring,
failure resilience, trace — offline with fake providers."""

from __future__ import annotations

import pytest

from sourceroot.contracts import ClaimTarget
from sourceroot.numbers import normalize_number
from sourceroot.pipeline import (
    build_queries,
    build_web_queries,
    dedupe_candidates,
    prescreen,
    rank_candidates,
    retrieve_sources_with_trace,
)
from sourceroot.pipeline.retrieve import (
    W_DIRECT_PDF,
    W_OPEN_ACCESS,
    W_ORGANIZATION,
    W_PHENOMENON,
    W_REPORT_SIGNAL,
    W_SCHOLARLY_METADATA,
)
from sourceroot.services.search import (
    SearchHTTPError,
    SearchTimeoutError,
    SearchUnavailableError,
    classify_candidate,
)
from sourceroot.services.searxng import normalize_result
from tests.fakes import FakeReferenceProvider, FakeSearchProvider, fake_link_discoverer, searxng_result
from tests.retrieval.test_retrieve import FAO, TOPICAL_NO_NUMBER, UNRELATED, cand

LIVESTOCK = ClaimTarget(
    number=normalize_number("14.5%"),  # type: ignore[arg-type]
    phenomenon="livestock greenhouse gas emissions",
    population="human-caused greenhouse gas emissions",
)
ORG_URL = "https://www.fao.org/news/story/en/item/197623/icode/"
REPORT_PDF = "https://www.fao.org/3/i3437e/i3437e.pdf"


def web(url: str, title: str | None = "t", content: str | None = None, rank: int = 1):
    c = normalize_result(searxng_result(url=url, title=title, content=content), rank)
    assert c is not None
    return c


def providers(scholarly_items=None, web_items=None, *, scholarly_exc=None, web_exc=None):
    s = FakeSearchProvider(default=scholarly_exc or list(scholarly_items or []), name="openalex")
    w = FakeSearchProvider(default=web_exc or list(web_items or []), name="web_search")
    return s, w


# --- merge / dedupe across providers -------------------------------------------------------


def test_same_doi_across_providers_merges_keeping_metadata_from_both():
    scholarly = cand(FAO, oa_pdf_url=None)
    from_web = web("https://doi.org/10.0000/fao-2013", title="Tackling climate change through livestock",
                   content="Snippet from the web.")
    merged = dedupe_candidates([from_web, scholarly])
    assert len(merged) == 1
    m = merged[0]
    assert m.provider == "web_search"                        # first occurrence keeps position/provider
    assert m.external_id == "https://openalex.org/W_FAO"     # filled from the scholarly record
    assert m.authors and m.publication_year == 2013
    assert m.abstract.startswith("Livestock supply chains")   # longer abstract wins over the web snippet
    assert m.document.doi == "10.0000/fao-2013" and m.document.canonical_key == "doi:10.0000/fao-2013"


def test_same_canonical_url_merges():
    a = web("https://www.fao.org/news/story/en/item/197623/icode/?utm_source=x", title="FAO news")
    b = web("https://fao.org/news/story/en/item/197623/icode", title=None)
    merged = dedupe_candidates([a, b])
    assert len(merged) == 1 and merged[0].document.title == "FAO news"


def test_openalex_landing_url_matches_web_url():
    scholarly = cand(FAO, doi=None, landing_url="https://publisher.example/abc", oa_pdf_url=None)
    from_web = web("https://www.publisher.example/abc/", title="Web copy of the same landing page here")
    assert len(dedupe_candidates([scholarly, from_web])) == 1


def test_same_long_normalized_title_merges_but_short_generic_titles_do_not():
    a = web("https://a.example/1", title="Tackling Climate Change Through Livestock")
    b = web("https://b.example/2", title="tackling climate change through livestock!")
    assert len(dedupe_candidates([a, b])) == 1
    c = web("https://c.example/", title="Publications")
    d = web("https://d.example/", title="Publications")
    assert len(dedupe_candidates([c, d])) == 2


def test_different_dois_never_merge_even_with_identical_titles_or_urls():
    a = cand(FAO, title="Greenhouse gas emissions from livestock supply chains")
    b = cand(UNRELATED, title="Greenhouse gas emissions from livestock supply chains")
    assert len(dedupe_candidates([a, b])) == 2
    c = cand(FAO, landing_url="https://shared.example/page", oa_pdf_url=None)
    d = cand(UNRELATED, landing_url="https://shared.example/page", oa_pdf_url=None)
    assert len(dedupe_candidates([c, d])) == 2


def test_genuinely_different_documents_stay_separate():
    items = [web("https://a.example/x", title="Livestock emissions in Brazil: a regional assessment"),
             web("https://a.example/y", title="Livestock emissions in India: a regional assessment"),
             cand(FAO), cand(TOPICAL_NO_NUMBER)]
    assert len(dedupe_candidates(items)) == 4


# --- ranking signals ---------------------------------------------------------------------------


def test_new_discovery_signals_are_inspectable_and_small():
    pdf = prescreen(web(REPORT_PDF, title="Tackling climate change through livestock report"), LIVESTOCK)
    t = pdf.score_terms
    assert t["direct_pdf"] == W_DIRECT_PDF
    assert t["organization_signal"] == W_ORGANIZATION
    assert t["report_signal"] == W_REPORT_SIGNAL
    assert t["open_access"] == W_OPEN_ACCESS                       # oa_url is the PDF itself
    assert t["scholarly_metadata"] == 0.0 and t["linked_from_parent"] == 0.0
    assert pdf.score == round(sum(t.values()), 4)
    scholarly = prescreen(cand(FAO), LIVESTOCK)
    assert scholarly.score_terms["scholarly_metadata"] == W_SCHOLARLY_METADATA
    assert scholarly.score_terms["organization_signal"] == 0.0        # doi.org is a resolver, not an org
    assert classify_candidate(pdf) == "pdf" and classify_candidate(scholarly) == "scholarly"


def test_report_pdf_org_signals_cannot_dominate_relevance():
    total_hints = W_DIRECT_PDF + W_ORGANIZATION + W_REPORT_SIGNAL + W_OPEN_ACCESS + W_SCHOLARLY_METADATA
    assert total_hints < W_PHENOMENON
    irrelevant_gov_pdf = prescreen(web("https://www.epa.gov/reports/budget-2024.pdf", title="Annual budget report"), LIVESTOCK)
    relevant_blog = prescreen(web("https://blog.example/post", title="How much do livestock greenhouse gas emissions matter?",
                                  content="Livestock greenhouse gas emissions explained."), LIVESTOCK)
    assert rank_candidates([irrelevant_gov_pdf, relevant_blog])[0] is relevant_blog


def test_numeric_match_still_dominates_across_providers():
    web_hit = prescreen(web(ORG_URL, title="Major cuts within reach",
                            content="Livestock supply chains represent 14.5 percent of human-caused emissions."), LIVESTOCK)
    topical = prescreen(cand(TOPICAL_NO_NUMBER), LIVESTOCK)
    assert rank_candidates([topical, web_hit])[0] is web_hit


def test_ranking_is_deterministic_across_input_order():
    items = [web(ORG_URL, content="14.5 percent"), cand(FAO), cand(TOPICAL_NO_NUMBER), web(REPORT_PDF, title="Report")]
    a = [c.document.canonical_key for c in rank_candidates([prescreen(c, LIVESTOCK) for c in items])]
    b = [c.document.canonical_key for c in rank_candidates([prescreen(c, LIVESTOCK) for c in reversed(items)])]
    assert a == b


# --- combined orchestration -------------------------------------------------------------------


def test_combined_run_merges_both_providers_and_records_trace():
    s, w = providers([cand(FAO), cand(TOPICAL_NO_NUMBER)], [web(ORG_URL, content="14.5 percent"), web(REPORT_PDF)])
    run = retrieve_sources_with_trace(LIVESTOCK, scholarly=s, web=w)
    providers_seen = {c.provider for c in run.candidates}
    assert providers_seen == {"openalex", "web_search"}
    t = run.trace
    assert t.scholarly and t.scholarly.provider == "openalex" and t.scholarly.failed is None
    assert t.web and t.web.provider == "web_search" and t.web.failed is None
    assert [q.text for q in t.scholarly.queries] == [q.text for q in build_queries(LIVESTOCK)]
    assert [q.text for q in t.web.queries] == [q.text for q in build_web_queries(LIVESTOCK)]
    assert t.scholarly.raw_count == 2 * len(t.scholarly.queries)     # fake returns the same 2 per query
    assert t.merged_count == 4 and t.final_count == 4
    assert t.reason_code is None and t.expansion is None
    assert all(qt.latency_ms is not None for qt in t.scholarly.query_traces)
    scores = [c.score for c in run.candidates]
    assert scores == sorted(scores, reverse=True)


def test_openalex_success_plus_web_failure_still_returns_results():
    s, w = providers([cand(FAO)], web_exc=SearchTimeoutError("searxng timed out"))
    run = retrieve_sources_with_trace(LIVESTOCK, scholarly=s, web=w)
    assert [c.provider for c in run.candidates] == ["openalex"]
    assert run.trace.web.failed.startswith("timeout")
    assert all(qt.error for qt in run.trace.web.query_traces)
    assert run.trace.reason_code is None


def test_web_success_plus_scholarly_failure_still_returns_results():
    s, w = providers(scholarly_exc=SearchHTTPError("OpenAlex", 503, "down"), web_items=[web(ORG_URL, content="14.5 percent")])
    run = retrieve_sources_with_trace(LIVESTOCK, scholarly=s, web=w)
    assert [c.provider for c in run.candidates] == ["web_search"]
    assert run.trace.scholarly.failed.startswith("http_error")


def test_all_providers_failing_is_a_controlled_typed_failure():
    s, w = providers(scholarly_exc=SearchUnavailableError("no openalex"), web_exc=SearchTimeoutError("no searxng"))
    with pytest.raises(SearchTimeoutError):
        retrieve_sources_with_trace(LIVESTOCK, scholarly=s, web=w)


def test_partial_query_failures_within_a_provider_do_not_fail_it():
    queries = build_queries(LIVESTOCK)
    s = FakeSearchProvider({queries[0].text: SearchTimeoutError("slow")}, default=[cand(FAO)])
    run = retrieve_sources_with_trace(LIVESTOCK, scholarly=s)
    assert run.trace.scholarly.failed is None
    assert sum(1 for qt in run.trace.scholarly.query_traces if qt.error) == 1
    assert run.candidates


def test_no_candidates_from_working_providers_sets_reason_code():
    s, w = providers([], [])
    run = retrieve_sources_with_trace(LIVESTOCK, scholarly=s, web=w)
    assert run.candidates == [] and run.trace.reason_code == "retrieval_no_candidates"


def test_at_least_one_provider_required_and_web_only_is_allowed():
    with pytest.raises(ValueError):
        retrieve_sources_with_trace(LIVESTOCK)
    _, w = providers(web_items=[web(ORG_URL)])
    run = retrieve_sources_with_trace(LIVESTOCK, web=w)
    assert run.trace.scholarly is None and run.candidates


def test_blocked_urls_from_providers_surface_in_trace():
    from sourceroot.services.search import SearchResult

    class BlockingWeb(FakeSearchProvider):
        def search(self, query, *, limit):
            return SearchResult(provider="web_search", query=query, candidates=[web(ORG_URL)], raw_count=2,
                                blocked_urls=["http://localhost:8080/admin"])

    run = retrieve_sources_with_trace(LIVESTOCK, web=BlockingWeb(name="web_search"))
    assert "http://localhost:8080/admin" in run.trace.blocked_urls


# --- expansion wiring -----------------------------------------------------------------------------


ORG_PAGE = f"<a href='/'>Home</a><a href='{REPORT_PDF}'>Download the full report (PDF)</a>"


def test_expansion_children_join_pool_with_provenance_and_are_ranked():
    disc, fetcher = fake_link_discoverer({ORG_URL: ORG_PAGE})
    _, w = providers(web_items=[web(ORG_URL, title="Major cuts within reach", content="14.5 percent of human-caused emissions")])
    run = retrieve_sources_with_trace(LIVESTOCK, web=w, link_discoverer=disc)

    assert fetcher.calls == [ORG_URL]
    child = next(c for c in run.candidates if c.document.url == REPORT_PDF)
    parent = next(c for c in run.candidates if c.document.url == ORG_URL)
    assert child.provider == "link_follow" and child.linked_from_secondary
    assert child.score_terms["linked_from_parent"] > 0
    assert run.candidates.index(parent) < run.candidates.index(child)   # numeric match outranks the bare link
    assert run.provenance == run.trace.provenance
    assert len(run.provenance) == 1
    link = run.provenance[0]
    assert link.parent_key == parent.document.canonical_key
    assert link.child_key == child.document.canonical_key
    assert link.relation == "direct_pdf" and link.discovered_via == "html_link_discovery"
    assert run.trace.expansion.children_found == 1
    assert run.trace.final_count == 2


def test_expanded_child_that_duplicates_a_search_result_merges_and_provenance_points_at_survivor():
    disc, _ = fake_link_discoverer({ORG_URL: ORG_PAGE})
    _, w = providers(web_items=[web(ORG_URL, content="14.5 percent"), web(REPORT_PDF, title="Tackling climate change", rank=2)])
    run = retrieve_sources_with_trace(LIVESTOCK, web=w, link_discoverer=disc)
    pdfs = [c for c in run.candidates if c.document.url == REPORT_PDF]
    assert len(pdfs) == 1
    assert pdfs[0].provider == "web_search"                     # the search hit survived...
    assert pdfs[0].linked_from_secondary                        # ...and now carries the link evidence
    assert run.provenance[0].child_key == pdfs[0].document.canonical_key


def test_structured_references_wired_through_combined_run():
    secondary = cand(dict(id="https://openalex.org/W_SEC", doi="https://doi.org/10.0000/secondary",
                          title="Meat and climate review", abstract="Often cited at 14.5 percent of livestock emissions."))
    refs = FakeReferenceProvider({"https://openalex.org/W_SEC": [cand(FAO)]})
    s, _ = providers([secondary])
    run = retrieve_sources_with_trace(LIVESTOCK, scholarly=s, reference_provider=refs)
    keys = {c.document.canonical_key for c in run.candidates}
    assert "doi:10.0000/fao-2013" in keys
    assert run.provenance[0].relation == "references"
    assert run.provenance[0].parent_key == "doi:10.0000/secondary"
    assert run.provenance[0].child_key == "doi:10.0000/fao-2013"


def test_expansion_depth_zero_and_missing_tools_skip_expansion():
    disc, fetcher = fake_link_discoverer({ORG_URL: ORG_PAGE})
    _, w = providers(web_items=[web(ORG_URL)])
    run = retrieve_sources_with_trace(LIVESTOCK, web=w, link_discoverer=disc, expansion_max_depth=0)
    assert fetcher.calls == [] and run.trace.expansion is None and run.provenance == []
    run2 = retrieve_sources_with_trace(LIVESTOCK, web=w)
    assert run2.trace.expansion is None


def test_max_results_truncates_after_expansion_and_prunes_dangling_provenance():
    disc, _ = fake_link_discoverer({ORG_URL: ORG_PAGE})
    _, w = providers(web_items=[web(ORG_URL, content="14.5 percent"), web("https://x.example/a", title="Livestock greenhouse gas emissions overview"),
                                web("https://x.example/b", title="Cats")])
    run = retrieve_sources_with_trace(LIVESTOCK, web=w, link_discoverer=disc, max_results=2, expansion_max_parents=1)
    assert len(run.candidates) == 2
    kept = {c.document.canonical_key for c in run.candidates}
    assert all(l.parent_key in kept or l.child_key in kept for l in run.provenance)
