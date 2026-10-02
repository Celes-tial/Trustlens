"""Depth-1 expansion: link selection, structured references, provenance, depth limit — offline."""

from __future__ import annotations

import pytest

from sourceroot.contracts import ClaimTarget
from sourceroot.numbers import normalize_number
from sourceroot.pipeline import expand_candidates, prescreen, rank_candidates, select_source_links
from sourceroot.pipeline.expand import MAX_REFERENCES_TO_SCREEN, candidate_from_link
from sourceroot.pipeline.retrieve import W_LINKED_FROM_PARENT
from sourceroot.services.linkdiscovery import DiscoveredLink
from sourceroot.services.search import SearchTimeoutError, classify_candidate
from sourceroot.services.searxng import normalize_result
from tests.fakes import (
    FakeReferenceProvider,
    fake_link_discoverer,
    openalex_work,
    searxng_result,
)
from tests.retrieval.test_retrieve import FAO, UNRELATED, cand

LIVESTOCK = ClaimTarget(
    number=normalize_number("14.5%"),  # type: ignore[arg-type]
    phenomenon="livestock greenhouse gas emissions",
    population="human-caused greenhouse gas emissions",
)

NEWS_URL = "https://news.example.org/livestock-emissions"
ORG_URL = "https://www.fao.org/news/story/en/item/197623/icode/"
REPORT_PDF = "https://www.fao.org/3/i3437e/i3437e.pdf"

NEWS_PAGE = f"""
<html><body>
<nav><a href="/">Home</a><a href="/about">About</a><a href="/subscribe">Subscribe</a></nav>
<article>
  <p>Livestock accounts for 14.5% of emissions, a <a href="https://doi.org/10.1000/secondary">study</a> found,
  citing the <a href="{REPORT_PDF}">FAO report</a>.</p>
  <a href="https://news.example.org/other-story">Another unrelated headline about sports</a>
  <a href="https://twitter.com/intent/tweet?u=x">Share on Twitter</a>
  <a href="https://news.example.org/tag/climate">climate</a>
</article>
<footer><a href="/privacy">Privacy</a><a href="/terms">Terms</a></footer>
</body></html>
"""
ORG_PAGE = f"""
<html><body>
<a href="/">Home</a>
<a href="{REPORT_PDF}">Download the full report (PDF)</a>
<a href="/publications/">Publications</a>
<a href="http://10.0.0.7/internal.pdf">internal mirror</a>
</body></html>
"""


def web(url: str, title: str = "t", content: str | None = None, rank: int = 1):
    c = normalize_result(searxng_result(url=url, title=title, content=content), rank)
    assert c is not None
    return c


# --- link selection ----------------------------------------------------------------


def test_select_source_links_prefers_pdf_and_doi_then_anchor_then_path_and_ignores_nav():
    links = [
        DiscoveredLink("https://news.example.org/", "Home"),
        DiscoveredLink("https://news.example.org/about", "About"),
        DiscoveredLink("https://journal.example.org/articles/123", "the study"),
        DiscoveredLink("https://doi.org/10.1000/x", "here"),
        DiscoveredLink("https://twitter.com/share", "study"),                      # ignored domain
        DiscoveredLink(REPORT_PDF, "full report"),
        DiscoveredLink("https://other.example.org/publications/report-2013", "2013 flagship publication"),
        DiscoveredLink("https://news.example.org/tag/x", "x"),                     # no signal
        DiscoveredLink(NEWS_URL, "permalink"),                                    # the parent itself
    ]
    sel = select_source_links(links, NEWS_URL)
    assert [(s.link.href, s.relation) for s in sel] == [
        ("https://doi.org/10.1000/x", "cites"),
        (REPORT_PDF, "direct_pdf"),
        ("https://journal.example.org/articles/123", "source_link"),
        ("https://other.example.org/publications/report-2013", "source_link"),
    ]
    assert all(s.evidence for s in sel)


def test_select_source_links_same_host_path_only_needs_descriptive_anchor():
    links = [
        DiscoveredLink("https://org.example/publications/abc", "abc"),                 # short anchor, same host
        DiscoveredLink("https://org.example/publications/def", "Global overview of ruminant systems"),
    ]
    sel = select_source_links(links, "https://org.example/news")
    assert [s.link.href for s in sel] == ["https://org.example/publications/def"]
    assert sel[0].relation == "links_to"


def test_candidate_from_link_invents_nothing():
    sel = select_source_links([DiscoveredLink(REPORT_PDF, "Download the full report")], ORG_URL)[0]
    c = candidate_from_link(sel, 1)
    assert c.provider == "link_follow" and c.linked_from_secondary
    assert c.document.title is None and c.publication_year is None and c.authors == []
    assert c.document.oa_url == REPORT_PDF and c.document.landing_url is None
    assert c.source_name == "fao.org"
    assert classify_candidate(c) == "pdf"


# --- html expansion ----------------------------------------------------------------------


def test_explicit_hyperlink_creates_child_with_provenance():
    disc, fetcher = fake_link_discoverer({NEWS_URL: NEWS_PAGE})
    parent = web(NEWS_URL, "Livestock and climate")
    result = expand_candidates([parent], LIVESTOCK, link_discoverer=disc)

    hrefs = [c.document.url for c in result.children]
    assert hrefs == ["https://doi.org/10.1000/secondary", REPORT_PDF]
    rels = {(l.relation, l.discovered_via) for l in result.links}
    assert rels == {("cites", "html_link_discovery"), ("direct_pdf", "html_link_discovery")}
    for l in result.links:
        assert l.parent_key == parent.document.canonical_key
        assert l.child_key in {c.document.canonical_key for c in result.children}
    pdf_link = next(l for l in result.links if l.relation == "direct_pdf")
    assert "FAO report" in pdf_link.evidence
    assert result.trace.parents_inspected == [parent.document.canonical_key]
    assert result.trace.children_found == 2
    assert result.trace.relation_counts == {"cites": 1, "direct_pdf": 1}
    assert fetcher.calls == [NEWS_URL]


def test_unrelated_navigation_and_share_links_ignored():
    disc, _ = fake_link_discoverer({NEWS_URL: NEWS_PAGE})
    result = expand_candidates([web(NEWS_URL)], LIVESTOCK, link_discoverer=disc)
    urls = " ".join(c.document.url for c in result.children)
    for bad in ("/about", "/subscribe", "/privacy", "/terms", "twitter.com", "other-story", "/tag/"):
        assert bad not in urls


def test_children_are_never_expanded_and_depth_is_exactly_one():
    child_page = "<a href='https://deeper.example.org/report.pdf'>full report</a>"
    disc, fetcher = fake_link_discoverer({NEWS_URL: NEWS_PAGE, "https://doi.org/10.1000/secondary": child_page})
    result = expand_candidates([web(NEWS_URL)], LIVESTOCK, link_discoverer=disc, max_depth=1)
    assert fetcher.calls == [NEWS_URL]                                   # only the parent was fetched
    assert not any("deeper.example.org" in c.document.url for c in result.children)
    with pytest.raises(ValueError):
        expand_candidates([web(NEWS_URL)], LIVESTOCK, link_discoverer=disc, max_depth=2)


def test_depth_zero_disables_expansion():
    disc, fetcher = fake_link_discoverer({NEWS_URL: NEWS_PAGE})
    result = expand_candidates([web(NEWS_URL)], LIVESTOCK, link_discoverer=disc, max_depth=0)
    assert result.children == [] and result.links == [] and fetcher.calls == []


def test_max_parents_limits_fetches_in_rank_order():
    disc, fetcher = fake_link_discoverer({NEWS_URL: NEWS_PAGE, ORG_URL: ORG_PAGE})
    parents = [web(NEWS_URL, rank=1), web(ORG_URL, rank=2), web("https://third.example.org/x", rank=3)]
    result = expand_candidates(parents, LIVESTOCK, link_discoverer=disc, max_parents=2)
    assert fetcher.calls == [NEWS_URL, ORG_URL]
    assert result.trace.parents_inspected == [p.document.canonical_key for p in parents[:2]]


def test_duplicate_children_across_parents_are_deduplicated_but_both_relations_kept():
    disc, _ = fake_link_discoverer({NEWS_URL: NEWS_PAGE, ORG_URL: ORG_PAGE})
    result = expand_candidates([web(NEWS_URL), web(ORG_URL)], LIVESTOCK, link_discoverer=disc)
    pdf_children = [c for c in result.children if c.document.url == REPORT_PDF]
    assert len(pdf_children) == 1
    pdf_key = pdf_children[0].document.canonical_key
    parents_linking_pdf = {l.parent_key for l in result.links if l.child_key == pdf_key}
    assert len(parents_linking_pdf) == 2


def test_unsafe_discovered_links_are_blocked_and_recorded():
    disc, _ = fake_link_discoverer({ORG_URL: ORG_PAGE})
    result = expand_candidates([web(ORG_URL)], LIVESTOCK, link_discoverer=disc)
    assert "http://10.0.0.7/internal.pdf" in result.trace.blocked_urls
    assert not any("10.0.0.7" in c.document.url for c in result.children)


def test_unsafe_parent_and_fetch_error_do_not_abort_expansion():
    disc, _ = fake_link_discoverer({ORG_URL: ORG_PAGE})
    bad_parent = web("https://reports.internal-example.org/page")     # resolves to private -> blocked
    missing = web("https://missing.example.org/page")                 # 404
    result = expand_candidates([bad_parent, missing, web(ORG_URL)], LIVESTOCK, link_discoverer=disc)
    assert "https://reports.internal-example.org/page" in result.trace.blocked_urls
    assert any("http_error" in e for e in result.trace.errors)
    assert any(c.document.url == REPORT_PDF for c in result.children)


def test_pdf_parents_are_not_fetched_for_links():
    disc, fetcher = fake_link_discoverer({})
    result = expand_candidates([web(REPORT_PDF)], LIVESTOCK, link_discoverer=disc)
    assert fetcher.calls == [] and result.children == [] and result.trace.errors == []


# --- structured scholarly references ---------------------------------------------------------


def test_structured_reference_creates_child_with_provenance_and_is_screened():
    secondary = cand(dict(id="https://openalex.org/W_SEC", doi="https://doi.org/10.0000/secondary",
                          title="Meat consumption and climate: a review",
                          abstract="Livestock emissions are often cited at 14.5 percent."))
    refs = [cand(UNRELATED, rank=1), cand(FAO, rank=2), cand(dict(id="https://openalex.org/W_NOISE", doi="https://doi.org/10.0000/noise",
                                                                   title="Soil microbiome sampling protocols", abstract="Sampling."), rank=3)]
    provider = FakeReferenceProvider({"https://openalex.org/W_SEC": refs})
    result = expand_candidates([secondary], LIVESTOCK, reference_provider=provider, max_children_per_parent=2)

    assert provider.calls == ["https://openalex.org/W_SEC"]
    titles = [c.document.title for c in result.children]
    assert titles[0].startswith("Tackling climate change through livestock")   # best-screened first
    assert len(titles) == 2 and "Soil microbiome" not in " ".join(titles)
    assert all(c.linked_from_secondary for c in result.children)
    link = next(l for l in result.links if l.child_key == "doi:10.0000/fao-2013")
    assert link.relation == "references" and link.discovered_via == "openalex_referenced_works"
    assert "W_SEC" in link.evidence and "W_FAO" in link.evidence
    assert link.parent_key == secondary.document.canonical_key


def test_reference_children_are_not_expanded_again():
    a = cand(dict(id="https://openalex.org/W_A", doi="https://doi.org/10.0000/a", title="A long enough title here"))
    b = cand(dict(id="https://openalex.org/W_B", doi="https://doi.org/10.0000/b", title="B long enough title here"))
    c = cand(dict(id="https://openalex.org/W_C", doi="https://doi.org/10.0000/c", title="C long enough title here"))
    provider = FakeReferenceProvider({"https://openalex.org/W_A": [b], "https://openalex.org/W_B": [c]})
    result = expand_candidates([a], LIVESTOCK, reference_provider=provider)
    assert provider.calls == ["https://openalex.org/W_A"]
    assert [x.external_id for x in result.children] == ["https://openalex.org/W_B"]


def test_reference_provider_failure_is_recorded_not_raised():
    a = cand(FAO)
    provider = FakeReferenceProvider({a.external_id: SearchTimeoutError("slow")})
    result = expand_candidates([a], LIVESTOCK, reference_provider=provider)
    assert result.children == []
    assert result.trace.errors and "timeout" in result.trace.errors[0]


def test_reference_provider_only_used_for_matching_provider_and_screens_at_most_limit():
    a = cand(FAO)
    provider = FakeReferenceProvider({a.external_id: []})
    expand_candidates([a, web(NEWS_URL)], LIVESTOCK, reference_provider=provider)
    assert provider.calls == [a.external_id]                # the web parent has no external id
    assert MAX_REFERENCES_TO_SCREEN == 50


def test_scholarly_parent_prefers_structured_references_over_fetching_its_page():
    disc, fetcher = fake_link_discoverer({})
    a = cand(FAO)
    provider = FakeReferenceProvider({a.external_id: [cand(UNRELATED)]})
    expand_candidates([a], LIVESTOCK, reference_provider=provider, link_discoverer=disc)
    assert provider.calls == [a.external_id] and fetcher.calls == []


# --- children in ranking --------------------------------------------------------------------


def test_linked_child_gets_small_inspectable_boost_that_cannot_beat_topic_relevance():
    sel = select_source_links([DiscoveredLink("https://org.example/x.pdf", "full report")], ORG_URL)[0]
    child = prescreen(candidate_from_link(sel, 1), LIVESTOCK)
    assert child.score_terms["linked_from_parent"] == W_LINKED_FROM_PARENT
    assert child.score_terms["direct_pdf"] > 0
    relevant = prescreen(cand(dict(id="https://openalex.org/W_T", doi="https://doi.org/10.0000/t",
                                   title="Livestock greenhouse gas emissions in cattle systems", abstract="Emissions.")), LIVESTOCK)
    assert rank_candidates([child, relevant])[0] is relevant
