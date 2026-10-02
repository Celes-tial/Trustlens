"""Claim-to-evidence comparison. Offline: a fake fetcher, no verdict."""

from __future__ import annotations

from uuid import uuid4

from sourceroot.claims import AtomicClaim
from sourceroot.pipeline.compare import compare_claim
from sourceroot.pipeline.federated import federated_search
from tests.fakes import FakeReferenceProvider, FakeResponse, FakeSearchProvider, fake_fetcher, html_response
from tests.retrieval.test_federated import livestock_claim, router_for
from tests.retrieval.test_retrieve import FAO, cand

LIVESTOCK_HTML = """<!DOCTYPE html><html><head><title>Livestock emissions</title></head><body><article>
<h1>Greenhouse gas emissions</h1>
<p>Livestock supply chains account for 14.5 percent of all human-caused greenhouse gas emissions.</p>
<p>The assessment covers feed production, enteric fermentation, manure handling, and processing.</p>
</article></body></html>"""

WRONG_HTML = """<!DOCTYPE html><html><head><title>Feed trial</title></head><body><article>
<h1>Feed composition</h1>
<p>Diets were formulated to contain 14.5 percent CP and 2.6 Mcal ME per kg of dry matter.</p>
<p>The trial recorded intake, gain, and pen conditions for the full measurement period.</p>
</article></body></html>"""

PARIS_HTML = """<!DOCTYPE html><html><head><title>Paris</title></head><body><article>
<h1>The signing</h1>
<p>The climate treaty was signed in Paris by the assembled governments after the final session.</p>
<p>Delegations remained in the hall to record the closing statements and the attendance list.</p>
</article></body></html>"""

LIVESTOCK_URL = "https://reports.example.org/livestock.html"
WRONG_URL = "https://reports.example.org/feed.html"
PARIS_URL = "https://reports.example.org/paris.html"
MISSING_URL = "https://reports.example.org/missing.html"


def _with_page(candidate, url: str):
    """One fetchable URL. The DOI resolver is not added, so a failed page is one attempt."""
    document = candidate.document.model_copy(update={
        "oa_url": url,
        "url": url,
        "landing_url": None,
        "doi": None,
    })
    return candidate.model_copy(update={"document": document, "found_by": ["openalex"]})


def _result_for(*candidates):
    claim = livestock_claim()
    return federated_search(
        router_for(
            openalex=FakeSearchProvider(default=list(candidates), name="openalex"),
            crossref=FakeSearchProvider(default=[], name="crossref"),
            searxng=FakeSearchProvider(default=[], name="web_search"),
        ),
        claim=claim,
    )


def _factual() -> AtomicClaim:
    text = "The climate treaty was signed in Paris."
    return AtomicClaim(
        artifact_id=uuid4(),
        claim_type="factual",
        source_text=text,
        char_start=0,
        char_end=len(text),
        normalized_text=text,
        phenomenon="Paris climate treaty",
    )


def test_statistical_claim_localizes_the_passage_without_a_verdict(tmp_path):
    report = _with_page(cand(FAO), LIVESTOCK_URL)
    search = _result_for(report)
    before = [(c.document.canonical_key, c.score, c.document.fetch_status) for c in search.final_candidates]
    fetcher, transport = fake_fetcher({LIVESTOCK_URL: html_response(LIVESTOCK_HTML)}, blob_dir=tmp_path)
    compared = compare_claim(livestock_claim(), search, fetcher, isolate=False)
    after = [(c.document.canonical_key, c.score, c.document.fetch_status) for c in search.final_candidates]
    assert before == after
    assert compared.sources_selected == 1
    source = compared.sources[0]
    assert source.status == "localized"
    assert source.localization_outcome == "evidence_found"
    assert source.found_by == ["openalex"]
    assert source.passages[0].passes_threshold
    assert "14.5 percent" in source.passages[0].text
    assert source.passages[0].numeric_match_kind == "exact"
    assert transport.calls == [LIVESTOCK_URL]
    blob = compared.model_dump()
    assert "verdict" not in blob
    dumped = str(blob)
    assert "figure_confirmed" not in dumped
    assert "figure_mismatch" not in dumped


def test_same_number_in_the_wrong_context_is_not_treated_as_evidence(tmp_path):
    report = _with_page(cand(FAO), WRONG_URL)
    fetcher, _ = fake_fetcher({WRONG_URL: html_response(WRONG_HTML)}, blob_dir=tmp_path)
    compared = compare_claim(livestock_claim(), _result_for(report), fetcher, isolate=False)
    source = compared.sources[0]
    assert source.status == "no_relevant_passage"
    assert source.passages
    assert all(not passage.passes_threshold for passage in source.passages)


def test_one_fetch_failure_does_not_drop_the_next_source(tmp_path):
    missing = _with_page(cand(FAO), MISSING_URL)
    report = _with_page(
        cand(dict(
            id="https://openalex.org/W_OK",
            doi="https://doi.org/10.0000/ok-report",
            title="Livestock greenhouse gas emissions assessment",
            abstract="A second report.",
        )),
        LIVESTOCK_URL,
    )
    fetcher, transport = fake_fetcher({
        MISSING_URL: FakeResponse(404, b"gone", {"content-type": "text/plain"}),
        LIVESTOCK_URL: html_response(LIVESTOCK_HTML),
    }, blob_dir=tmp_path)
    compared = compare_claim(livestock_claim(), _result_for(missing, report), fetcher, isolate=False)
    assert [source.status for source in compared.sources] == ["fetch_failed", "localized"]
    assert compared.sources[0].fetch_reason_code == "source_fetch_failed:http_error"
    assert "14.5 percent" in compared.sources[1].passages[0].text
    assert transport.calls == [MISSING_URL, LIVESTOCK_URL]


def test_selection_is_bounded_and_does_not_fetch_the_rest(tmp_path):
    first = _with_page(cand(FAO), LIVESTOCK_URL)
    second = _with_page(
        cand(dict(
            id="https://openalex.org/W_OTHER",
            doi="https://doi.org/10.0000/other",
            title="Another livestock greenhouse gas emissions paper",
            abstract="Another abstract.",
        )),
        WRONG_URL,
    )
    fetcher, transport = fake_fetcher({
        LIVESTOCK_URL: html_response(LIVESTOCK_HTML),
        WRONG_URL: html_response(WRONG_HTML),
    }, blob_dir=tmp_path)
    search = _result_for(first, second)
    compared = compare_claim(livestock_claim(), search, fetcher, max_sources=1, isolate=False)
    assert compared.sources_selected == 1
    assert compared.sources_available == 2
    assert len(transport.calls) == 1
    assert any("compared 1 of 2" in warning for warning in compared.warnings)


def test_unparseable_document_is_recorded(tmp_path):
    report = _with_page(cand(FAO), LIVESTOCK_URL)
    fetcher, _ = fake_fetcher({
        LIVESTOCK_URL: html_response("<html><body><p>x</p></body></html>"),
    }, blob_dir=tmp_path)
    compared = compare_claim(livestock_claim(), _result_for(report), fetcher, isolate=False)
    source = compared.sources[0]
    assert source.status == "parse_failed"
    assert source.parse_reason_code
    assert source.passages == []


def test_claim_without_a_number_records_term_overlap_not_evidence(tmp_path):
    page = _with_page(cand(FAO), PARIS_URL)
    search = _result_for(page)
    fetcher, _ = fake_fetcher({PARIS_URL: html_response(PARIS_HTML)}, blob_dir=tmp_path)
    compared = compare_claim(_factual(), search, fetcher, isolate=False)
    assert compared.has_claim_target is False
    source = compared.sources[0]
    assert source.status == "term_overlap"
    assert source.localization_outcome is None
    assert source.passages[0].passes_threshold is False
    assert "paris" in source.passages[0].matched_terms
    assert "treaty" in source.passages[0].matched_terms


def test_duplicate_final_candidate_is_fetched_once(tmp_path):
    report = _with_page(cand(FAO), LIVESTOCK_URL)
    search = _result_for(report)
    search = search.model_copy(update={"final_candidates": [report, report]})
    fetcher, transport = fake_fetcher({LIVESTOCK_URL: html_response(LIVESTOCK_HTML)}, blob_dir=tmp_path)
    compared = compare_claim(livestock_claim(), search, fetcher, isolate=False)
    assert compared.sources_selected == 1
    assert transport.calls == [LIVESTOCK_URL]


def test_empty_result_compares_nothing(tmp_path):
    search = _result_for()
    fetcher, transport = fake_fetcher({}, blob_dir=tmp_path)
    compared = compare_claim(livestock_claim(), search, fetcher, isolate=False)
    assert compared.sources == []
    assert compared.sources_selected == 0
    assert transport.calls == []
    assert any("no ranked candidates" in warning for warning in compared.warnings)
