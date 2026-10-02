"""CrossrefClient: request shape, DOI lookup, normalization, dedupe — all offline."""

from __future__ import annotations

from datetime import date

import pytest

from sourceroot.config import Settings
from sourceroot.pipeline.query import Query
from sourceroot.pipeline.retrieve import dedupe_candidates, run_provider
from sourceroot.services.crossref import CrossrefClient, normalize_item
from sourceroot.services.openalex import normalize_work
from sourceroot.services.search import (
    SearchHTTPError,
    SearchProvider,
    SearchResponseError,
    SearchTimeoutError,
    SearchUnavailableError,
    classify_candidate,
)
from tests.fakes import FakeSearchTransport, openalex_work

DOI = "10.1186/2041-7136-4-1"


def crossref_item(
    *,
    doi: str | None = "10.1186/2041-7136-4-1",
    title: str | None = "Tackling climate change through livestock",
    authors: tuple[dict, ...] | None = ({"given": "Pierre", "family": "Gerber"},),
    year: int | None = 2013,
    month: int | None = 9,
    day: int | None = 26,
    publisher: str | None = "Springer",
    container: str | None = "Pastoralism",
    type: str = "journal-article",
    url: str | None = "https://doi.org/10.1186/2041-7136-4-1",
    reference_count: int | None = 42,
    abstract: str | None = "<jats:p>Livestock supply chains.</jats:p>",
) -> dict:
    item: dict = {"type": type}
    if doi is not None:
        item["DOI"] = doi
    if title is not None:
        item["title"] = [title]
    if authors is not None:
        item["author"] = list(authors)
    if year is not None:
        parts = [year]
        if month is not None:
            parts.append(month)
        if day is not None and month is not None:
            parts.append(day)
        item["issued"] = {"date-parts": [parts]}
    if publisher is not None:
        item["publisher"] = publisher
    if container is not None:
        item["container-title"] = [container]
    if url is not None:
        item["URL"] = url
    if reference_count is not None:
        item["reference-count"] = reference_count
    if abstract is not None:
        item["abstract"] = abstract
    return item


def work_list(*items: dict) -> dict:
    return {"status": "ok", "message-type": "work-list", "message": {"items": list(items)}}


def work_object(item: dict) -> dict:
    return {"status": "ok", "message-type": "work", "message": item}


def fake_crossref(*responses, settings: Settings | None = None):
    transport = FakeSearchTransport(*responses)
    client = CrossrefClient(settings=settings or Settings(), transport=transport)
    return client, transport


# --- request -----------------------------------------------------------------


def test_search_request_uses_configured_base_url_rows_and_select():
    client, transport = fake_crossref(
        work_list(crossref_item()),
        settings=Settings(crossref_base_url="https://crossref.test", crossref_timeout_s=7.5),
    )
    result = client.search("livestock   emissions", limit=6)
    call = transport.calls[0]
    assert call["url"] == "https://crossref.test/works"
    assert call["params"]["query"] == "livestock emissions"
    assert call["params"]["rows"] == "6"
    assert "DOI" in call["params"]["select"] and "container-title" in call["params"]["select"]
    assert "mailto" not in call["params"]
    assert call["headers"]["User-Agent"] == "TrustLens/0.1 (academic-capstone)"
    assert call["timeout_s"] == 7.5
    assert result.provider == "crossref" and result.raw_count == 1
    assert result.latency_ms is not None and result.latency_ms >= 0


def test_contact_email_is_sent_only_when_configured():
    client, transport = fake_crossref(
        work_list(),
        settings=Settings(crossref_contact_email="dev@example.org"),
    )
    client.search("x", limit=1)
    call = transport.calls[0]
    assert call["params"]["mailto"] == "dev@example.org"
    assert call["headers"]["User-Agent"] == "TrustLens/0.1 (academic-capstone; mailto:dev@example.org)"


def test_bibliographic_search_uses_its_own_parameter():
    client, transport = fake_crossref(work_list(crossref_item()))
    result = client.search_bibliographic("Gerber 2013 livestock 14.5%", limit=3)
    params = transport.calls[0]["params"]
    assert params["query.bibliographic"] == "Gerber 2013 livestock 14.5%"
    assert "query" not in params
    assert result.candidates[0].document.doi == DOI


def test_empty_query_makes_no_network_call():
    client, transport = fake_crossref()
    result = client.search("   ", limit=5)
    assert result.candidates == [] and transport.calls == []


def test_client_satisfies_provider_protocol():
    client, _ = fake_crossref()
    assert isinstance(client, SearchProvider)
    assert client.name == "crossref"


def test_result_limit_caps_the_request_and_the_candidates():
    items = tuple(
        crossref_item(doi=f"10.1000/item-{i}", url=f"https://publisher.example/{i}", title=f"Title number {i}")
        for i in range(4)
    )
    client, transport = fake_crossref(
        work_list(*items),
        settings=Settings(crossref_max_results=2),
    )
    result = client.search("livestock", limit=10)
    assert transport.calls[0]["params"]["rows"] == "2"
    assert result.raw_count == 4
    assert [c.rank_in_provider for c in result.candidates] == [1, 2]
    assert len(result.candidates) == 2


def test_limit_bounds():
    client, _ = fake_crossref()
    with pytest.raises(ValueError):
        client.search("q", limit=0)
    with pytest.raises(ValueError):
        client.search("q", limit=101)


# --- normalization -----------------------------------------------------------


def test_normal_result_is_a_retrieval_candidate():
    c = normalize_item(crossref_item(), 3)
    assert c is not None
    assert c.provider == "crossref" and c.rank_in_provider == 3
    assert c.found_by == ["crossref"]
    assert c.external_id == f"https://doi.org/{DOI}"
    assert c.document.doi == DOI
    assert c.document.canonical_key == f"doi:{DOI}"
    assert c.document.title == "Tackling climate change through livestock"
    assert c.document.url == f"https://doi.org/{DOI}"
    assert c.document.type == "journal_article"
    assert c.document.publisher == "Springer"
    assert c.document.published_date == date(2013, 9, 26)
    assert c.document.fetch_status == "not_fetched"
    assert c.authors == ["Pierre Gerber"]
    assert c.publication_year == 2013
    assert c.source_name == "Pastoralism"
    assert c.reference_count == 42
    assert c.abstract == "Livestock supply chains."
    assert c.score == 0.0 and c.score_terms == {}


def test_multiple_results_keep_provider_order():
    client, _ = fake_crossref(work_list(
        crossref_item(doi="10.1000/one", title="First paper title"),
        crossref_item(doi="10.1000/two", title="Second paper title"),
    ))
    result = client.search("q", limit=5)
    assert [c.document.doi for c in result.candidates] == ["10.1000/one", "10.1000/two"]
    assert [c.rank_in_provider for c in result.candidates] == [1, 2]


@pytest.mark.parametrize("raw", [
    "10.1186/2041-7136-4-1",
    "doi:10.1186/2041-7136-4-1",
    "DOI:10.1186/2041-7136-4-1",
    "https://doi.org/10.1186/2041-7136-4-1",
    "http://dx.doi.org/10.1186/2041-7136-4-1",
])
def test_doi_normalization_is_one_identity(raw: str):
    c = normalize_item(crossref_item(doi=raw), 1)
    assert c is not None
    assert c.document.doi == DOI
    assert c.document.canonical_key == f"doi:{DOI}"


def test_missing_doi_uses_a_url_identity():
    c = normalize_item(crossref_item(doi=None, url="https://publisher.example/paper"), 1)
    assert c is not None
    assert c.document.doi is None
    assert c.document.canonical_key.startswith("url:") and len(c.document.canonical_key) == 4 + 64
    assert c.external_id == "https://publisher.example/paper"
    assert classify_candidate(c) == "scholarly"


def test_missing_authors():
    c = normalize_item(crossref_item(authors=None), 1)
    assert c is not None and c.authors == []


def test_missing_publication_year():
    c = normalize_item(crossref_item(year=None), 1)
    assert c is not None
    assert c.publication_year is None and c.document.published_date is None


def test_missing_container_title():
    c = normalize_item(crossref_item(container=None), 1)
    assert c is not None and c.source_name is None


def test_malformed_item_is_skipped_not_fabricated():
    assert normalize_item("string", 1) is None
    assert normalize_item({"title": ["No identity"]}, 1) is None
    client, _ = fake_crossref(work_list(crossref_item(), "junk", {"publisher": "Only"}))
    result = client.search("q", limit=5)
    assert result.raw_count == 3 and len(result.candidates) == 1


def test_empty_result():
    client, _ = fake_crossref(work_list())
    result = client.search("nothing", limit=5)
    assert result.candidates == [] and result.raw_count == 0


# --- DOI lookup --------------------------------------------------------------


@pytest.mark.parametrize("raw", [
    DOI,
    f"doi:{DOI}",
    f"https://doi.org/{DOI}",
])
def test_exact_doi_lookup_is_separate_from_search(raw: str):
    client, transport = fake_crossref(
        work_object(crossref_item()),
        settings=Settings(crossref_base_url="https://crossref.test"),
    )
    cand = client.lookup_doi(raw)
    assert cand is not None
    assert cand.document.doi == DOI
    assert cand.provider == "crossref"
    assert transport.calls[0]["url"] == f"https://crossref.test/works/{DOI.replace('/', '%2F')}"
    assert "query" not in transport.calls[0]["params"]
    assert "rows" not in transport.calls[0]["params"]
    assert "select" not in transport.calls[0]["params"]


def test_doi_lookup_rejects_non_doi_without_a_request():
    client, transport = fake_crossref()
    with pytest.raises(ValueError):
        client.lookup_doi("not a doi")
    assert transport.calls == []


def test_doi_lookup_malformed_body_is_a_response_error():
    client, _ = fake_crossref({"status": "ok", "message": {"items": []}})
    with pytest.raises(SearchResponseError):
        client.lookup_doi(DOI)


# --- failures ----------------------------------------------------------------


@pytest.mark.parametrize("exc", [
    SearchTimeoutError("slow"),
    SearchUnavailableError("down"),
    SearchHTTPError("Crossref", 429, "rate limit"),
    SearchHTTPError("Crossref", 500, "unavailable"),
    SearchResponseError("not json"),
])
def test_transport_errors_propagate_typed(exc: Exception):
    client, _ = fake_crossref(exc)
    with pytest.raises(type(exc)) as raised:
        client.search("q", limit=5)
    if isinstance(exc, SearchHTTPError):
        assert raised.value.status == exc.status


def test_unexpected_body_shape_is_a_response_error():
    for body in ({"message": {}}, [], "text", {"message": {"items": "nope"}}):
        client, _ = fake_crossref(body)
        with pytest.raises(SearchResponseError):
            client.search("q", limit=5)


def test_outage_is_recorded_by_the_existing_runner_and_not_an_empty_success():
    client, _ = fake_crossref(SearchHTTPError("Crossref", 429, "slow down"))
    run = run_provider([Query(text="livestock emissions", purpose="topic")], client, per_query_limit=5)
    assert run.candidates == []
    assert run.failed is not None and run.failed.status == 429
    assert run.query_traces[0].provider == "crossref"
    assert run.query_traces[0].error.startswith("http_error:")


# --- dedupe compatibility ----------------------------------------------------


def test_openalex_and_crossref_same_doi_are_one_source():
    oa = normalize_work(openalex_work(
        doi=f"https://doi.org/{DOI}",
        title="Tackling climate change through livestock",
        landing_url="https://publisher.example/livestock",
    ), 1)
    cr = normalize_item(crossref_item(doi=f"doi:{DOI}"), 4)
    assert oa is not None and cr is not None
    assert oa.document.doi == cr.document.doi == DOI
    assert oa.document.canonical_key == cr.document.canonical_key == f"doi:{DOI}"
    merged = dedupe_candidates([oa, cr])
    assert len(merged) == 1
    assert merged[0].document.canonical_key == f"doi:{DOI}"
    assert merged[0].found_by == ["openalex", "crossref"]
    assert merged[0].provider == "openalex"
    assert merged[0].reference_count == 42


def test_distinct_dois_stay_distinct():
    a = normalize_item(crossref_item(doi=DOI), 1)
    b = normalize_item(crossref_item(doi="10.1000/other-paper", title="A different paper title"), 2)
    assert a is not None and b is not None
    assert len(dedupe_candidates([a, b])) == 2
