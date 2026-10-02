"""Provenance graph: identity, edges, and a view of federated results. No network."""

from __future__ import annotations

import hashlib

from sourceroot.contracts import Document, RetrievalCandidate
from sourceroot.pipeline.expand import ProvenanceLink, provenance_parent_counts
from sourceroot.pipeline.provenance import build_provenance_graph, provenance_graph
from sourceroot.pipeline.retrieve import provenance_support_score
from tests.fakes import FakeReferenceProvider, FakeSearchProvider
from tests.retrieval.test_federated import (
    PAPER_A,
    PAPER_B,
    livestock_claim,
    router_for,
)
from tests.retrieval.test_retrieve import FAO, cand
from sourceroot.pipeline.federated import federated_search

DOI = "10.1186/2041-7136-4-1"


def _doc(provider: str, *, doi: str | None, url: str, title: str, found_by: list[str] | None = None,
         external_id: str | None = None) -> RetrievalCandidate:
    if doi:
        key = f"doi:{doi}"
    else:
        key = "url:" + hashlib.sha256(f"{provider}:{url}".encode()).hexdigest()
    return RetrievalCandidate(
        document=Document(canonical_key=key, doi=doi, url=url, title=title, fetch_status="not_fetched"),
        provider=provider,  # type: ignore[arg-type]
        rank_in_provider=1,
        external_id=external_id,
        found_by=list(found_by or []),
    )


def _link(parent: RetrievalCandidate, child: RetrievalCandidate, relation: str, via: str, evidence: str) -> ProvenanceLink:
    return ProvenanceLink(
        parent_key=parent.document.canonical_key,
        child_key=child.document.canonical_key,
        relation=relation,  # type: ignore[arg-type]
        discovered_via=via,  # type: ignore[arg-type]
        evidence=evidence,
    )


def test_same_doi_from_two_providers_is_one_node_and_found_by_merges():
    title = "Tackling climate change through livestock"
    oa = _doc("openalex", doi=DOI, url=f"https://doi.org/{DOI}", title=title,
              found_by=["openalex"], external_id="https://openalex.org/W1")
    cr = _doc("crossref", doi=DOI, url="https://publisher.example/livestock", title=title,
              found_by=["crossref"], external_id=f"https://doi.org/{DOI}")
    graph = build_provenance_graph([oa, cr])
    assert len(graph.nodes) == 1
    node = graph.nodes[0]
    assert node.doi == DOI
    assert node.found_by == ["openalex", "crossref"]
    assert node.source_id == f"doi:{DOI}"
    assert all(not edge.from_id == "openalex" for edge in graph.edges)


def test_distinct_dois_stay_distinct_even_with_the_same_title():
    title = "Tackling climate change through livestock emissions"
    a = _doc("openalex", doi="10.1000/one", url="https://publisher.example/one", title=title)
    b = _doc("crossref", doi="10.1000/two", url="https://publisher.example/two", title=title)
    graph = build_provenance_graph([a, b])
    assert len(graph.nodes) == 2


def test_canonical_url_identity_ignores_provider():
    url = "https://publisher.example/livestock-report"
    title = "Tackling climate change through livestock emissions"
    a = _doc("openalex", doi=None, url=url, title=title, found_by=["openalex"])
    b = _doc("web_search", doi=None, url=url, title=title, found_by=["web_search"])
    graph = build_provenance_graph([a, b])
    assert len(graph.nodes) == 1
    assert graph.nodes[0].found_by == ["openalex", "web_search"]


def test_references_and_pdf_links_keep_direction_and_basis():
    paper = cand(PAPER_A)
    report = cand(FAO)
    links = [
        _link(paper, report, "references", "openalex_referenced_works", "W_A referenced_works -> W_FAO"),
        _link(paper, report, "direct_pdf", "html_link_discovery", "pdf href; anchor='FAO report'"),
    ]
    graph = build_provenance_graph([paper, report], links)
    reference = next(edge for edge in graph.edges if edge.relation == "references")
    link = next(edge for edge in graph.edges if edge.relation == "links_to")
    assert reference.from_id == paper.document.canonical_key
    assert reference.to_id == report.document.canonical_key
    assert reference.basis == "observed"
    assert reference.observations[0].discovery_method == "openalex_referenced_works"
    assert reference.observations[0].discovered_by == ["openalex"]
    assert "W_FAO" in (reference.observations[0].supporting_text or "")
    assert link.basis == "observed"
    assert link.observations[0].original_relation == "direct_pdf"
    assert link.observations[0].supporting_url == paper.document.url
    assert graph.distinct_parent_count(report.document.canonical_key) == 1


def test_future_relations_are_accepted_and_inferred_edges_stay_inferred():
    article = _doc("web_search", doi=None, url="https://news.example/story", title="A syndicated livestock story online")
    wire = _doc("web_search", doi=None, url="https://wires.example/story", title="The wire livestock story online")
    image_a = _doc("web_search", doi=None, url="https://cdn.example/a.jpg", title="Pasture photo one from the report")
    image_b = _doc("web_search", doi=None, url="https://cdn.example/b.jpg", title="Pasture photo two from the report")
    graph = build_provenance_graph([article, wire, image_a, image_b])
    syndicated = graph.add_edge(
        article.document.canonical_key, wire.document.canonical_key, "syndicated_from",
        basis="inferred", discovery_method="future_syndication_match",
    )
    same = graph.add_edge(
        image_a.document.canonical_key, image_b.document.canonical_key, "same_image_as",
        basis="inferred", discovery_method="future_perceptual_hash",
    )
    quoted = graph.add_edge(
        article.document.canonical_key, wire.document.canonical_key, "quotes",
        basis="observed", discovery_method="explicit_attribution",
        supporting_text="according to the wire",
    )
    assert syndicated.basis == "inferred"
    assert same.relation == "same_image_as" and same.basis == "inferred"
    assert quoted.basis == "observed"
    assert graph.children_of(article.document.canonical_key)


def test_duplicate_observations_do_not_add_a_parent():
    paper = cand(PAPER_A)
    report = cand(FAO)
    link = _link(paper, report, "references", "openalex_referenced_works", "W_A referenced_works -> W_FAO")
    graph = build_provenance_graph([paper, report], [link, link])
    assert len(graph.edges) == 1
    assert len(graph.edges[0].observations) == 1
    graph.add_edge(
        paper.document.canonical_key, report.document.canonical_key, "references",
        basis="observed", discovery_method="html_link_discovery",
        supporting_text="bibliography href", original_relation="source_link",
    )
    assert len(graph.edges) == 1
    assert len(graph.edges[0].observations) == 2
    assert graph.distinct_parent_count(report.document.canonical_key) == 1


def test_two_papers_make_two_parents_and_a_duplicate_provider_does_not():
    paper_a = cand(PAPER_A)
    paper_b = cand(PAPER_B)
    report = cand(FAO)
    crossref_a = paper_a.model_copy(update={"provider": "crossref", "found_by": ["crossref"]})
    links = [
        _link(paper_a, report, "references", "openalex_referenced_works", "A references FAO"),
        _link(paper_b, report, "references", "openalex_referenced_works", "B references FAO"),
        _link(crossref_a, report, "structured_reference", "openalex_referenced_works", "A references FAO again"),
    ]
    graph = build_provenance_graph([paper_a, crossref_a, paper_b, report], links)
    assert len(graph.nodes) == 3
    assert {node.doi for node in graph.nodes} == {
        "10.0000/paper-a", "10.0000/paper-b", "10.0000/fao-2013",
    }
    fao_id = report.document.canonical_key
    assert graph.distinct_parent_count(fao_id) == 2
    assert {node.doi for node in graph.parents_of(fao_id)} == {"10.0000/paper-a", "10.0000/paper-b"}
    paper_node = graph.get_node(paper_a.document.canonical_key)
    assert paper_node is not None and paper_node.found_by == ["openalex", "crossref"]
    assert len(graph.outgoing_edges(paper_a.document.canonical_key)) == 1
    assert len(graph.incoming_edges(fao_id)) == 2


def test_a_cycle_is_stored_and_a_trail_stops():
    a = _doc("web_search", doi=None, url="https://news.example/a", title="Livestock story alpha from the wire")
    b = _doc("web_search", doi=None, url="https://news.example/b", title="Livestock story beta from the wire")
    c = _doc("web_search", doi=None, url="https://news.example/c", title="Livestock story gamma from the wire")
    graph = build_provenance_graph([a, b, c])
    graph.add_edge(a.document.canonical_key, b.document.canonical_key, "links_to",
                   basis="observed", discovery_method="html_link_discovery")
    graph.add_edge(b.document.canonical_key, a.document.canonical_key, "links_to",
                   basis="observed", discovery_method="html_link_discovery")
    graph.add_edge(b.document.canonical_key, c.document.canonical_key, "attributes_to",
                   basis="observed", discovery_method="explicit_attribution",
                   supporting_text="attributes the figure to gamma")
    assert len(graph.edges) == 3
    trails = graph.trails(a.document.canonical_key, max_depth=4)
    assert trails
    assert all(len(trail) <= 4 for trail in trails)
    assert any(len(trail) == 2 and trail[1].relation == "attributes_to" for trail in trails)
    assert all(len({edge.from_id for edge in trail} | {edge.to_id for edge in trail}) == len(trail) + 1
               for trail in trails)


def test_serialization_is_stable_and_has_no_provider_payload():
    paper = cand(PAPER_A).model_copy(update={"found_by": ["openalex"]})
    report = cand(FAO)
    graph = build_provenance_graph([report, paper], [
        _link(paper, report, "references", "openalex_referenced_works", "A references FAO"),
    ])
    first = graph.to_dict()
    second = build_provenance_graph([paper, report], [
        _link(paper, report, "references", "openalex_referenced_works", "A references FAO"),
    ]).to_dict()
    assert first == second
    assert [node["source_id"] for node in first["nodes"]] == sorted(node["source_id"] for node in first["nodes"])
    blob = str(first)
    assert "abstract_inverted_index" not in blob
    assert "openalex" in first["nodes"][0]["found_by"] or "openalex" in first["nodes"][1]["found_by"]
    assert len(first["nodes"]) == 2 and len(first["edges"]) == 1


def test_federated_result_builds_the_same_parent_count_without_changing_scores():
    claim = livestock_claim()
    paper_a = cand(PAPER_A)
    paper_b = cand(PAPER_B)
    fao = cand(FAO).model_copy(update={"found_by": ["openalex"]})
    crossref = paper_a.model_copy(update={"provider": "crossref", "found_by": ["crossref"]})
    refs = FakeReferenceProvider({
        paper_a.external_id: [fao],
        paper_b.external_id: [fao],
    })
    result = federated_search(
        router_for(
            openalex=FakeSearchProvider(default=[paper_a, paper_b], name="openalex"),
            crossref=FakeSearchProvider(default=[crossref], name="crossref"),
            searxng=FakeSearchProvider(default=[], name="web_search"),
        ),
        claim=claim,
        reference_provider=refs,
    )
    before = [(c.document.canonical_key, c.score, dict(c.score_terms)) for c in result.final_candidates]
    graph = provenance_graph(result)
    after = [(c.document.canonical_key, c.score, dict(c.score_terms)) for c in result.final_candidates]
    assert before == after
    fao_id = next(c.document.canonical_key for c in result.final_candidates if c.document.doi == "10.0000/fao-2013")
    assert graph.distinct_parent_count(fao_id) == 2
    assert provenance_parent_counts(result.provenance_links)[fao_id] == 2
    fao_node = graph.get_node(fao_id)
    assert fao_node is not None and fao_node.found_by == ["openalex"]
    scored = next(c for c in result.final_candidates if c.document.canonical_key == fao_id)
    assert scored.score_terms["provenance_support"] == provenance_support_score(2)
    assert len(graph.nodes) == 3
    assert {edge.relation for edge in graph.edges} == {"references"}
