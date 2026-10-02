"""Source independence. Offline. No verdict and no network."""

from __future__ import annotations

from sourceroot.contracts import Document, RetrievalCandidate
from sourceroot.pipeline.intelligence import analyze_source_independence
from sourceroot.pipeline.provenance import ProvenanceGraph
from sourceroot.pipeline.stance import EvidenceStance

FAO_TEXT = (
    "Livestock supply chains emit greenhouse gas emissions representing 14.5 percent "
    "of all anthropogenic GHG emissions."
)
ARTICLE = "According to the FAO, livestock accounts for 14.5% of human-caused greenhouse gas emissions."
OWN = "This study measured a 14.5 percent share of greenhouse gas emissions in the surveyed herd."


def _candidate(doi: str, *providers: str, title: str) -> RetrievalCandidate:
    return RetrievalCandidate(
        document=Document(
            canonical_key=f"doi:{doi}",
            doi=doi,
            url=f"https://publisher.example/{doi}",
            title=title,
            fetch_status="not_fetched",
        ),
        provider=providers[0],  # type: ignore[arg-type]
        rank_in_provider=1,
        external_id=f"ext-{providers[0]}-{doi}",
        found_by=list(providers),
    )


def _graph(*candidates: RetrievalCandidate) -> ProvenanceGraph:
    graph = ProvenanceGraph()
    for candidate in candidates:
        graph.add_node(candidate)
    return graph


def _stance(source_id: str, label: str, text: str, passage_id: str = "p") -> EvidenceStance:
    return EvidenceStance(
        stance_id=f"claim|{source_id}|{passage_id}",
        claim_id="claim",
        source_id=source_id,
        passage_id=passage_id,
        passage_text=text,
        stance=label,  # type: ignore[arg-type]
        confidence=0.9,
        rationale="fixture",
        grounded_facts=[text[:24]],
    )


def _by_id(summary):
    return {source.source_id: source for source in summary.sources}


def test_provider_hits_are_one_source():
    paper = _candidate("10.1000/a", "openalex", title="Livestock emissions study")
    again = _candidate("10.1000/a", "crossref", "web_search", title="Livestock emissions study")
    graph = _graph(paper, again)
    summary = analyze_source_independence(graph)
    assert summary.total_sources == 1
    assert summary.evidence_origin_count == 0
    assert summary.independent_sources == 0
    source = summary.sources[0]
    assert source.found_by == ["openalex", "crossref", "web_search"]
    assert source.independence_status == "unknown"


def test_repost_is_dependent_and_syndication_is_one_cluster():
    blog = _candidate("10.1000/blog", "web_search", title="Blog copy")
    article = _candidate("10.1000/article", "web_search", title="Original article")
    wire = _candidate("10.1000/wire", "web_search", title="Wire story")
    syndicated = _candidate("10.1000/syndicated", "web_search", title="Syndicated copy")
    graph = _graph(blog, article, wire, syndicated)
    graph.add_edge(blog.document.canonical_key, article.document.canonical_key, "reposts",
                   basis="observed", discovery_method="future_syndication_match")
    graph.add_edge(syndicated.document.canonical_key, wire.document.canonical_key, "syndicated_from",
                   basis="inferred", discovery_method="future_syndication_match")
    summary = analyze_source_independence(graph)
    sources = _by_id(summary)
    assert sources[blog.document.canonical_key].independence_status == "dependent"
    assert sources[blog.document.canonical_key].evidence_role == "repost"
    assert sources[blog.document.canonical_key].repeated_from == [article.document.canonical_key]
    syndicated_cluster = next(
        cluster for cluster in summary.clusters if syndicated.document.canonical_key in cluster.member_ids
    )
    assert wire.document.canonical_key in syndicated_cluster.member_ids
    assert syndicated_cluster.root_id == wire.document.canonical_key
    assert syndicated_cluster.root_status == "known"


def test_repeats_with_attribution_depends_on_the_report():
    report = _candidate("10.0000/fao-2013", "openalex", title="FAO livestock report")
    article = _candidate("10.1000/news", "web_search", title="News recap")
    graph = _graph(report, article)
    graph.add_edge(article.document.canonical_key, report.document.canonical_key, "attributes_to",
                   basis="observed", discovery_method="explicit_attribution")
    summary = analyze_source_independence(graph, [
        _stance(report.document.canonical_key, "supports", FAO_TEXT),
        _stance(article.document.canonical_key, "repeats", ARTICLE),
    ])
    sources = _by_id(summary)
    assert sources[article.document.canonical_key].independence_status == "dependent"
    assert sources[article.document.canonical_key].repeated_from == [report.document.canonical_key]
    assert sources[article.document.canonical_key].evidence_role == "secondary_reporting"
    assert sources[report.document.canonical_key].evidence_role == "primary_evidence"
    assert sources[report.document.canonical_key].independence_status == "independent"


def test_several_repeaters_are_one_supporting_origin():
    report = _candidate("10.0000/fao-2013", "openalex", title="FAO livestock report")
    papers = [
        _candidate(f"10.1000/paper-{name}", "openalex", title=f"Paper {name}")
        for name in ("a", "b", "c")
    ]
    graph = _graph(report, *papers)
    stances = [_stance(report.document.canonical_key, "supports", FAO_TEXT)]
    for paper in papers:
        graph.add_edge(paper.document.canonical_key, report.document.canonical_key, "references",
                       basis="observed", discovery_method="openalex_referenced_works")
        stances.append(_stance(paper.document.canonical_key, "repeats", ARTICLE, paper.document.doi or "p"))
    summary = analyze_source_independence(graph, stances)
    assert summary.total_sources == 4
    assert summary.origin_cluster_count == 1
    assert summary.evidence_origin_count == 1
    assert summary.independent_support_origins == 1
    assert summary.repeating_sources == 3
    assert summary.supporting_passage_count == 1
    assert summary.clusters[0].member_ids == sorted(source.source_id for source in summary.sources)
    assert "verdict" not in summary.model_dump()


def test_two_primary_studies_without_a_dependence_edge_are_two_origins():
    study_a = _candidate("10.1000/study-a", "openalex", title="Herd study A")
    study_b = _candidate("10.1000/study-b", "crossref", title="Herd study B")
    graph = _graph(study_a, study_b)
    summary = analyze_source_independence(graph, [
        _stance(study_a.document.canonical_key, "supports", OWN, "a"),
        _stance(study_b.document.canonical_key, "supports", OWN, "b"),
    ])
    assert summary.independent_sources == 2
    assert summary.independent_support_origins == 2
    assert summary.evidence_origin_count == 2
    assert summary.origin_cluster_count == 2


def test_no_provenance_is_unknown_not_independent():
    left = _candidate("10.1000/left", "web_search", title="Page left")
    right = _candidate("10.1000/right", "web_search", title="Page right")
    summary = analyze_source_independence(_graph(left, right))
    assert summary.unknown_sources == 2
    assert summary.independent_sources == 0
    assert summary.evidence_origin_count == 0
    assert all(source.independence_status == "unknown" for source in summary.sources)


def test_repeated_contradictions_are_one_origin():
    report = _candidate("10.1000/critique", "openalex", title="Critical report")
    articles = [_candidate(f"10.1000/echo-{i}", "web_search", title=f"Echo {i}") for i in range(3)]
    graph = _graph(report, *articles)
    stances = [_stance(report.document.canonical_key, "contradicts", "The measured rate was 17 percent.")]
    for article in articles:
        graph.add_edge(article.document.canonical_key, report.document.canonical_key, "references",
                       basis="observed", discovery_method="html_link_discovery")
        stances.append(_stance(
            article.document.canonical_key, "repeats", "According to the report, the rate was 17 percent.", article.document.doi or "e",
        ))
    summary = analyze_source_independence(graph, stances)
    assert summary.independent_contradict_origins == 1
    assert summary.contradicting_passage_count == 1
    assert summary.repeating_sources == 3
    assert summary.evidence_origin_count == 1
    assert summary.independent_support_origins == 0


def test_a_cycle_is_finite_and_a_bare_link_is_not_dependence():
    left = _candidate("10.1000/left", "web_search", title="Page left")
    right = _candidate("10.1000/right", "web_search", title="Page right")
    graph = _graph(left, right)
    graph.add_edge(left.document.canonical_key, right.document.canonical_key, "reposts",
                   basis="observed", discovery_method="future_syndication_match")
    graph.add_edge(right.document.canonical_key, left.document.canonical_key, "reposts",
                   basis="observed", discovery_method="future_syndication_match")
    summary = analyze_source_independence(graph)
    assert summary.origin_cluster_count == 1
    assert summary.clusters[0].root_status == "unknown"
    assert {source.independence_status for source in summary.sources} == {"dependent"}

    background = _candidate("10.1000/background", "web_search", title="Background page")
    page = _candidate("10.1000/page", "web_search", title="Article page")
    linked = _graph(background, page)
    linked.add_edge(page.document.canonical_key, background.document.canonical_key, "links_to",
                    basis="observed", discovery_method="html_link_discovery")
    snapshot = linked.to_dict()
    linked_summary = analyze_source_independence(linked, [
        _stance(page.document.canonical_key, "supports", OWN),
        _stance(background.document.canonical_key, "supports", OWN, "b"),
    ])
    assert linked.to_dict() == snapshot
    sources = _by_id(linked_summary)
    assert sources[page.document.canonical_key].independence_status == "independent"
    assert sources[page.document.canonical_key].upstream_sources == []
    assert linked_summary.independent_support_origins == 2


def test_livestock_lineage_is_one_supporting_origin():
    report = _candidate("10.0000/fao-2013", "openalex", title="Tackling climate change through livestock")
    paper_a = _candidate("10.0000/paper-a", "openalex", title="Climate change and livestock")
    paper_b = _candidate("10.0000/paper-b", "crossref", title="Livestock production review")
    graph = _graph(report, paper_a, paper_b)
    for paper, relation in ((paper_a, "references"), (paper_b, "references")):
        graph.add_edge(paper.document.canonical_key, report.document.canonical_key, relation,
                       basis="observed", discovery_method="openalex_referenced_works")
    before = graph.to_dict()
    summary = analyze_source_independence(graph, [
        _stance(report.document.canonical_key, "supports", FAO_TEXT, "fao"),
        _stance(paper_a.document.canonical_key, "contextual", "The FAO figure applies to a global livestock assessment.", "a"),
        _stance(paper_b.document.canonical_key, "repeats", ARTICLE, "b"),
    ])
    assert graph.to_dict() == before
    assert summary.origin_cluster_count == 1
    assert set(summary.clusters[0].member_ids) == {
        report.document.canonical_key, paper_a.document.canonical_key, paper_b.document.canonical_key,
    }
    assert summary.clusters[0].root_id == report.document.canonical_key
    assert summary.independent_support_origins == 1
    assert summary.repeating_sources == 1
    sources = _by_id(summary)
    assert sources[paper_a.document.canonical_key].independence_status == "possibly_dependent"
    assert sources[paper_b.document.canonical_key].independence_status == "dependent"
    assert sources[report.document.canonical_key].evidence_role == "primary_evidence"
    dumped = summary.model_dump()
    assert "verdict" not in dumped
    assert dumped == analyze_source_independence(graph, [
        _stance(report.document.canonical_key, "supports", FAO_TEXT, "fao"),
        _stance(paper_a.document.canonical_key, "contextual", "The FAO figure applies to a global livestock assessment.", "a"),
        _stance(paper_b.document.canonical_key, "repeats", ARTICLE, "b"),
    ]).model_dump()


def test_repeats_without_a_parent_does_not_invent_a_shared_root():
    one = _candidate("10.1000/one", "web_search", title="Repeater one")
    two = _candidate("10.1000/two", "web_search", title="Repeater two")
    summary = analyze_source_independence(_graph(one, two), [
        _stance(one.document.canonical_key, "repeats", ARTICLE, "one"),
        _stance(two.document.canonical_key, "repeats", ARTICLE, "two"),
    ])
    assert summary.origin_cluster_count == 2
    assert summary.evidence_origin_count == 0
    assert summary.independent_support_origins == 0
    assert all(source.independence_status == "possibly_dependent" for source in summary.sources)
    assert all(cluster.root_id is None for cluster in summary.clusters)


def test_a_supporting_study_that_cites_background_is_not_merged():
    study = _candidate("10.1000/study", "openalex", title="Original herd study")
    background = _candidate("10.1000/background", "openalex", title="Background review")
    graph = _graph(study, background)
    graph.add_edge(study.document.canonical_key, background.document.canonical_key, "cites",
                   basis="observed", discovery_method="openalex_referenced_works")
    summary = analyze_source_independence(graph, [
        _stance(study.document.canonical_key, "supports", OWN),
        _stance(background.document.canonical_key, "neutral", "Greenhouse gas policy was discussed.", "n"),
    ])
    sources = _by_id(summary)
    assert sources[study.document.canonical_key].independence_status == "possibly_dependent"
    assert sources[study.document.canonical_key].origin_cluster_id != sources[background.document.canonical_key].origin_cluster_id
    assert summary.independent_support_origins == 0
