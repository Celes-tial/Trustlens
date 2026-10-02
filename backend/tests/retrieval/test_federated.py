"""Federated search: router, then existing depth-1 expansion. Offline."""

from __future__ import annotations

from uuid import uuid4

from sourceroot.claims import AtomicClaim
from sourceroot.contracts import Claim, ClaimTarget
from sourceroot.numbers import normalize_number
from sourceroot.pipeline.expand import provenance_parent_counts
from sourceroot.pipeline.federated import federated_search
from sourceroot.pipeline.retrieve import provenance_support_score
from sourceroot.pipeline.router import SearchRouter
from sourceroot.services.search import SearchTimeoutError, SearchUnavailableError
from sourceroot.services.searxng import normalize_result
from tests.fakes import FakeReferenceProvider, FakeSearchProvider, fake_link_discoverer, searxng_result
from tests.retrieval.test_retrieve import FAO, cand

TEXT = "Livestock is responsible for 14.5% of human-caused greenhouse-gas emissions."
PAPER_A = dict(
    id="https://openalex.org/W_A",
    doi="https://doi.org/10.0000/paper-a",
    title="Climate change and livestock: impacts and mitigation",
    abstract="Livestock account for 14.5% of human-caused greenhouse gas emissions.",
)
PAPER_B = dict(
    id="https://openalex.org/W_B",
    doi="https://doi.org/10.0000/paper-b",
    title="Climate change and livestock production: a review",
    abstract="Livestock greenhouse gas emissions are estimated at 14.5 percent.",
)
PAGE = "https://news.example.org/treaty"
PDF = "https://www.fao.org/3/i3437e/i3437e.pdf"


def livestock_claim() -> AtomicClaim:
    number = normalize_number("14.5%")
    assert number is not None
    target = ClaimTarget(
        number=number,
        phenomenon="livestock greenhouse gas emissions",
        population="human-caused greenhouse gas emissions",
    )
    return AtomicClaim(
        artifact_id=uuid4(),
        claim_type="statistical",
        source_text=TEXT,
        char_start=0,
        char_end=len(TEXT),
        normalized_text=TEXT,
        number=number,
        phenomenon=target.phenomenon,
        population=target.population,
        statistical_claim=Claim(
            raw_text=TEXT,
            normalized_text=TEXT,
            target=target,
            extraction_method="regex_fallback",
        ),
    )


def event_claim() -> AtomicClaim:
    text = "The treaty was signed in Geneva."
    return AtomicClaim(
        artifact_id=uuid4(),
        claim_type="event",
        source_text=text,
        char_start=0,
        char_end=len(text),
        normalized_text=text,
    )


def web(url: str, title: str, content: str | None = None):
    candidate = normalize_result(searxng_result(url=url, title=title, content=content), 1)
    assert candidate is not None
    return candidate


def router_for(**providers) -> SearchRouter:
    return SearchRouter(providers, per_query_limit=5, max_queries=1, max_results=10)


def test_livestock_claim_reaches_the_fao_report_through_two_parents_once_each():
    claim = livestock_claim()
    paper_a = cand(PAPER_A)
    paper_b = cand(PAPER_B)
    fao = cand(FAO).model_copy(update={"found_by": ["openalex"]})
    crossref = paper_a.model_copy(update={"provider": "crossref", "found_by": ["crossref"]})
    web_hit = paper_a.model_copy(update={"provider": "web_search", "found_by": []})
    oa = FakeSearchProvider(default=[paper_a, paper_b], name="openalex")
    cr = FakeSearchProvider(default=[crossref], name="crossref")
    web_provider = FakeSearchProvider(default=[web_hit], name="web_search")
    refs = FakeReferenceProvider({
        paper_a.external_id: [fao],
        paper_b.external_id: [fao],
    })
    result = federated_search(
        router_for(openalex=oa, crossref=cr, searxng=web_provider),
        claim=claim,
        reference_provider=refs,
    )

    assert [choice.provider for choice in result.search_plan.selected] == ["openalex", "crossref", "searxng"]
    assert result.status == "success"
    assert result.counts.provider_raw_count == 4
    assert result.counts.provider_merged_count == 2
    assert result.counts.parents_inspected == 2
    assert refs.calls.count(paper_a.external_id) == 1
    assert refs.calls.count(paper_b.external_id) == 1
    assert len(refs.calls) == 2

    parent = next(item for item in result.parents if item.canonical_key == paper_a.document.canonical_key)
    assert parent.provider == "openalex"
    assert parent.found_by == ["openalex", "crossref", "web_search"]
    assert parent.reason.startswith("ranked ")

    fao_hits = [c for c in result.final_candidates if c.document.doi == "10.0000/fao-2013"]
    assert len(fao_hits) == 1
    assert fao_hits[0].found_by == ["openalex"]
    assert provenance_parent_counts(result.provenance_links)[fao_hits[0].document.canonical_key] == 2
    assert fao_hits[0].score_terms["provenance_support"] == provenance_support_score(2)
    assert fao_hits[0].score_terms["linked_from_parent"] > 0
    assert result.counts.children_discovered == 1
    assert result.counts.children_deduped == 1
    assert result.counts.final_unique_sources == 3
    assert result.counts.provenance_links == 2
    assert result.counts.expansion_errors == 0
    assert result.elapsed_ms >= 0
    assert {link.relation for link in result.provenance_links} == {"references"}


def test_event_uses_only_the_router_selection_and_existing_link_expansion():
    page = f'<a href="{PDF}">FAO report</a>'
    discoverer, fetcher = fake_link_discoverer({PAGE: page})
    oa = FakeSearchProvider(default=[cand(PAPER_A)], name="openalex")
    cr = FakeSearchProvider(default=[cand(PAPER_B)], name="crossref")
    web_provider = FakeSearchProvider(default=[web(PAGE, "Treaty signed in Geneva")], name="web_search")
    refs = FakeReferenceProvider({cand(PAPER_A).external_id: [cand(FAO)]})
    result = federated_search(
        router_for(openalex=oa, crossref=cr, searxng=web_provider),
        claim=event_claim(),
        reference_provider=refs,
        link_discoverer=discoverer,
    )
    assert [item.provider for item in result.provider_executions] == ["searxng"]
    assert oa.calls == [] and cr.calls == [] and refs.calls == []
    assert fetcher.calls == [PAGE]
    assert result.status == "success"
    assert any(c.document.url == PDF for c in result.final_candidates)
    assert result.counts.children_discovered == 1
    assert all(c.score == 0.0 for c in result.final_candidates)


def test_searxng_outage_stays_partial_after_expansion():
    claim = livestock_claim()
    paper = cand(PAPER_A)
    fao = cand(FAO)
    refs = FakeReferenceProvider({paper.external_id: [fao]})
    result = federated_search(
        router_for(
            openalex=FakeSearchProvider(default=[paper], name="openalex"),
            crossref=FakeSearchProvider(
                default=[paper.model_copy(update={"provider": "crossref", "found_by": ["crossref"]})],
                name="crossref",
            ),
            searxng=FakeSearchProvider(default=SearchTimeoutError("down"), name="web_search"),
        ),
        claim=claim,
        reference_provider=refs,
    )
    assert result.status == "partial"
    assert "searxng" in [choice.provider for choice in result.search_plan.selected]
    web_exec = result.provider_executions[2]
    assert web_exec.status == "unavailable" and web_exec.failure_code == "timeout"
    assert refs.calls == [paper.external_id]
    assert any(c.document.doi == "10.0000/fao-2013" for c in result.final_candidates)


def test_all_providers_failing_does_not_expand():
    refs = FakeReferenceProvider({"https://openalex.org/W_A": [cand(FAO)]})
    discoverer, fetcher = fake_link_discoverer({PAGE: "<a href='https://www.fao.org/3/i3437e/i3437e.pdf'>report</a>"})
    result = federated_search(
        router_for(
            openalex=FakeSearchProvider(default=SearchUnavailableError("oa"), name="openalex"),
            crossref=FakeSearchProvider(default=SearchUnavailableError("cr"), name="crossref"),
            searxng=FakeSearchProvider(default=SearchUnavailableError("web"), name="web_search"),
        ),
        claim=livestock_claim(),
        reference_provider=refs,
        link_discoverer=discoverer,
    )
    assert result.status == "failed"
    assert result.final_candidates == []
    assert refs.calls == [] and fetcher.calls == []
    assert result.counts.parents_inspected == 0


def test_successful_empty_providers_are_no_results():
    refs = FakeReferenceProvider({"https://openalex.org/W_A": [cand(FAO)]})
    result = federated_search(
        router_for(
            openalex=FakeSearchProvider(default=[], name="openalex"),
            crossref=FakeSearchProvider(default=[], name="crossref"),
            searxng=FakeSearchProvider(default=[], name="web_search"),
        ),
        claim=livestock_claim(),
        reference_provider=refs,
    )
    assert result.status == "no_results"
    assert result.counts.final_unique_sources == 0
    assert refs.calls == []
    assert all(item.status == "success" for item in result.provider_executions)


def test_one_reference_lookup_failure_keeps_the_other_parent_and_the_report():
    paper_a = cand(PAPER_A)
    paper_b = cand(PAPER_B)
    refs = FakeReferenceProvider({
        paper_a.external_id: SearchUnavailableError("refs down"),
        paper_b.external_id: [cand(FAO)],
    })
    result = federated_search(
        router_for(
            openalex=FakeSearchProvider(default=[paper_a, paper_b], name="openalex"),
            crossref=FakeSearchProvider(default=[], name="crossref"),
            searxng=FakeSearchProvider(default=[], name="web_search"),
        ),
        claim=livestock_claim(),
        reference_provider=refs,
    )
    assert result.status == "success"
    assert result.counts.expansion_errors == 1
    assert any("unavailable" in error for error in result.expansion_errors)
    assert any(c.document.canonical_key == paper_a.document.canonical_key for c in result.final_candidates)
    assert any(c.document.doi == "10.0000/fao-2013" for c in result.final_candidates)


def test_blocked_link_is_recorded_and_not_fetched_as_a_source():
    page = f'<a href="http://10.0.0.7/secret.pdf">full report</a><a href="{PDF}">FAO report</a>'
    discoverer, _ = fake_link_discoverer({PAGE: page})
    result = federated_search(
        router_for(searxng=FakeSearchProvider(default=[web(PAGE, "Treaty signed in Geneva")], name="web_search")),
        claim=event_claim(),
        link_discoverer=discoverer,
    )
    assert result.status == "success"
    assert "http://10.0.0.7/secret.pdf" in result.blocked_links
    assert result.counts.blocked_links == 1
    assert not any("10.0.0.7" in c.document.url for c in result.final_candidates)
    assert any(c.document.url == PDF for c in result.final_candidates)
    assert any(c.document.url == PAGE for c in result.final_candidates)


def test_link_discovery_failure_keeps_the_parent():
    discoverer, _ = fake_link_discoverer({})
    result = federated_search(
        router_for(searxng=FakeSearchProvider(default=[web(PAGE, "Treaty signed in Geneva")], name="web_search")),
        claim=event_claim(),
        link_discoverer=discoverer,
    )
    assert result.status == "success"
    assert result.counts.children_discovered == 0
    assert result.counts.expansion_errors == 1
    assert any("http_error" in error for error in result.expansion_errors)
    assert any(c.document.url == PAGE for c in result.final_candidates)


def test_zero_children_leaves_a_successful_parent_pool():
    paper = cand(PAPER_A)
    refs = FakeReferenceProvider({paper.external_id: []})
    result = federated_search(
        router_for(
            openalex=FakeSearchProvider(default=[paper], name="openalex"),
            crossref=FakeSearchProvider(default=[], name="crossref"),
            searxng=FakeSearchProvider(default=[], name="web_search"),
        ),
        claim=livestock_claim(),
        reference_provider=refs,
    )
    assert result.status == "success"
    assert result.counts.children_discovered == 0
    assert result.counts.parents_inspected == 1
    assert result.final_candidates[0].document.canonical_key == paper.document.canonical_key
    assert result.expansion_errors == []


def test_a_child_that_was_also_searched_stays_one_source():
    paper = cand(PAPER_A)
    fao = cand(FAO).model_copy(update={"found_by": ["openalex"]})
    refs = FakeReferenceProvider({paper.external_id: [fao]})
    result = federated_search(
        router_for(
            openalex=FakeSearchProvider(default=[paper, fao], name="openalex"),
            crossref=FakeSearchProvider(default=[], name="crossref"),
            searxng=FakeSearchProvider(default=[], name="web_search"),
        ),
        claim=livestock_claim(),
        reference_provider=refs,
    )
    fao_hits = [c for c in result.final_candidates if c.document.doi == "10.0000/fao-2013"]
    assert len(fao_hits) == 1
    assert fao_hits[0].found_by == ["openalex"]
    assert result.counts.final_unique_sources == 2
    assert result.counts.children_deduped == 1


def test_depth_zero_does_not_inspect_parents():
    paper = cand(PAPER_A)
    refs = FakeReferenceProvider({paper.external_id: [cand(FAO)]})
    result = federated_search(
        router_for(openalex=FakeSearchProvider(default=[paper], name="openalex")),
        claim=livestock_claim(),
        reference_provider=refs,
        expansion_max_depth=0,
    )
    assert refs.calls == []
    assert result.counts.parents_inspected == 0
    assert result.expansion is None
    assert result.status == "partial"  # crossref and searxng were selected and are not registered
