"""OpenAlexClient: request shape, error mapping, normalization — all offline."""

from __future__ import annotations

from datetime import date

import pytest

from sourceroot.config import Settings
from sourceroot.services.openalex import (
    OpenAlexClient,
    abstract_from_inverted_index,
    normalize_doi,
    normalize_work,
)
from sourceroot.services.search import (
    SearchHTTPError,
    SearchProvider,
    SearchResponseError,
    SearchTimeoutError,
    SearchUnavailableError,
)
from tests.fakes import fake_openalex, inverted_index, openalex_response, openalex_work

# --- request -----------------------------------------------------------------


def test_request_shape_uses_configured_base_url_limit_and_select():
    client, transport = fake_openalex(openalex_response(openalex_work()),
                                      settings=Settings(openalex_base_url="https://alex.test",
                                                        openalex_timeout_s=7.5))
    result = client.search_works("14.5% livestock  emissions", limit=6)

    call = transport.calls[0]
    assert call["url"] == "https://alex.test/works"
    assert call["params"]["search"] == "14.5% livestock emissions"   # whitespace collapsed
    assert call["params"]["per-page"] == "6"
    assert "abstract_inverted_index" in call["params"]["select"]
    assert "api_key" not in call["params"] and "mailto" not in call["params"]
    assert call["timeout_s"] == 7.5
    assert result.provider == "openalex" and result.raw_count == 1
    assert result.latency_ms is not None and result.latency_ms >= 0


def test_optional_key_and_mailto_are_sent_only_when_configured():
    client, transport = fake_openalex(openalex_response(),
                                      settings=Settings(openalex_api_key="k123",
                                                        openalex_mailto="dev@example.org"))
    client.search_works("x", limit=1)
    params = transport.calls[0]["params"]
    assert params["api_key"] == "k123"
    assert params["mailto"] == "dev@example.org"
    assert "mailto:dev@example.org" in transport.calls[0]["headers"]["User-Agent"]


def test_empty_query_makes_no_network_call():
    client, transport = fake_openalex()
    result = client.search_works("   ", limit=5)
    assert result.candidates == [] and transport.calls == []


def test_client_satisfies_provider_protocol():
    client, _ = fake_openalex()
    assert isinstance(client, SearchProvider)
    assert client.name == "openalex"


# --- normalization -----------------------------------------------------------


def test_normal_result_is_fully_normalized():
    c = normalize_work(openalex_work(abstract="Livestock supply chains represent 14.5 percent."), 3)
    assert c is not None
    assert c.provider == "openalex" and c.rank_in_provider == 3
    assert c.external_id == "https://openalex.org/W1"
    assert c.document.doi == "10.1000/abc"
    assert c.document.canonical_key == "doi:10.1000/abc"
    assert c.document.title == "A title"
    assert c.document.url == "https://publisher.example/abc"
    assert c.document.landing_url == "https://publisher.example/abc"
    assert c.document.oa_url == "https://oa.example/abc.pdf"
    assert c.document.type == "journal_article"
    assert c.document.version == "published"
    assert c.document.publisher == "Example Press"
    assert c.document.published_date == date(2013, 9, 26)
    assert c.document.fetch_status == "not_fetched"
    assert c.authors == ["Ada Lovelace"]
    assert c.publication_year == 2013
    assert c.abstract == "Livestock supply chains represent 14.5 percent."
    assert c.source_name == "Journal of Examples"
    assert c.score == 0.0 and c.score_terms == {}     # scoring is the pipeline's job


def test_missing_abstract():
    c = normalize_work(openalex_work(abstract=None), 1)
    assert c is not None and c.abstract is None


def test_missing_doi_falls_back_to_url_hash_key():
    c = normalize_work(openalex_work(doi=None), 1)
    assert c is not None
    assert c.document.doi is None
    assert c.document.canonical_key.startswith("url:") and len(c.document.canonical_key) == 4 + 64
    assert c.document.url == "https://publisher.example/abc"


def test_missing_oa_url():
    c = normalize_work(openalex_work(oa_pdf_url=None), 1)
    assert c is not None and c.document.oa_url is None


def test_multiple_authors_in_order_capped():
    names = tuple(f"Author {i}" for i in range(15))
    c = normalize_work(openalex_work(authors=names), 1)
    assert c is not None
    assert c.authors[:3] == ["Author 0", "Author 1", "Author 2"]
    assert len(c.authors) == 10


def test_malformed_optional_fields_are_tolerated():
    work = openalex_work()
    work["authorships"] = "not-a-list"
    work["primary_location"] = None
    work["best_oa_location"] = "junk"
    work["open_access"] = None
    work["publication_year"] = "2013"          # wrong type -> None
    work["publication_date"] = "not-a-date"
    work["type"] = "dataset"
    work["abstract_inverted_index"] = {"a": "bad", 3: [0]}
    c = normalize_work(work, 1)
    assert c is not None
    assert c.authors == []
    assert c.publication_year is None
    assert c.document.published_date is None
    assert c.document.type == "unknown"
    assert c.document.landing_url is None and c.document.oa_url is None
    assert c.document.url == "https://doi.org/10.1000/abc"   # falls back to the DOI URL
    assert c.abstract is None


def test_unusable_records_are_skipped_not_fabricated():
    assert normalize_work("string", 1) is None
    assert normalize_work({"doi": "10.1/x"}, 1) is None       # no id
    client, _ = fake_openalex(openalex_response(openalex_work(), "junk", {"no": "id"}))
    result = client.search_works("q", limit=5)
    assert result.raw_count == 3 and len(result.candidates) == 1


def test_doi_normalization():
    assert normalize_doi("https://doi.org/10.1000/ABC") == "10.1000/abc"
    assert normalize_doi("http://dx.doi.org/10.1000/abc") == "10.1000/abc"
    assert normalize_doi("doi:10.1000/abc") == "10.1000/abc"
    assert normalize_doi("10.1000/abc") == "10.1000/abc"
    assert normalize_doi("not a doi") is None
    assert normalize_doi(None) is None


def test_abstract_inverted_index_roundtrip():
    text = "Livestock supply chains represent 14.5 percent of emissions of emissions"
    assert abstract_from_inverted_index(inverted_index(text)) == text
    assert abstract_from_inverted_index(None) is None
    assert abstract_from_inverted_index({}) is None
    assert abstract_from_inverted_index({"word": []}) is None


def test_type_and_version_mapping():
    c = normalize_work(openalex_work(type="preprint", version="submittedVersion"), 1)
    assert c is not None and c.document.type == "preprint" and c.document.version == "submitted"
    c = normalize_work(openalex_work(type="report", version=None), 1)
    assert c is not None and c.document.type == "report" and c.document.version == "unknown"


# --- failures ----------------------------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        SearchTimeoutError("slow"),
        SearchUnavailableError("down"),
        SearchHTTPError("OpenAlex", 503, "busy"),
        SearchResponseError("not json"),
    ],
)
def test_transport_errors_propagate_typed(exc: Exception):
    client, _ = fake_openalex(exc)
    with pytest.raises(type(exc)):
        client.search_works("q", limit=5)


def test_unexpected_body_shape_is_a_response_error():
    for body in ({"meta": {}}, [], "text", {"results": "nope"}):
        client, _ = fake_openalex(body)
        with pytest.raises(SearchResponseError):
            client.search_works("q", limit=5)


def test_limit_bounds():
    client, _ = fake_openalex()
    with pytest.raises(ValueError):
        client.search_works("q", limit=0)


def test_httpx_transport_maps_exceptions_without_network(monkeypatch):
    """Exercise the real transport's exception mapping against a stub httpx module."""
    import types

    import httpx

    from sourceroot.services import openalex as mod

    class Boom(httpx.TimeoutException):
        pass

    class StubClient:
        def __init__(self, *a, **k): ...
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, *a, **k): raise Boom("timeout")

    monkeypatch.setattr(httpx, "Client", StubClient)
    with pytest.raises(SearchTimeoutError):
        mod.httpx_transport("https://x/works", {}, {}, 1.0)

    class Stub500(StubClient):
        def get(self, *a, **k):
            return types.SimpleNamespace(status_code=500, text="oops", json=lambda: {})

    monkeypatch.setattr(httpx, "Client", Stub500)
    with pytest.raises(SearchHTTPError) as ei:
        mod.httpx_transport("https://x/works", {}, {}, 1.0)
    assert ei.value.status == 500

    class StubBadJSON(StubClient):
        def get(self, *a, **k):
            def bad(): raise ValueError("bad json")
            return types.SimpleNamespace(status_code=200, text="<html>", json=bad)

    monkeypatch.setattr(httpx, "Client", StubBadJSON)
    with pytest.raises(SearchResponseError):
        mod.httpx_transport("https://x/works", {}, {}, 1.0)

    class StubConn(StubClient):
        def get(self, *a, **k): raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "Client", StubConn)
    with pytest.raises(SearchUnavailableError):
        mod.httpx_transport("https://x/works", {}, {}, 1.0)


# --- referenced works (depth-1 structured references) ---------------------------------


def test_referenced_works_uses_structured_relation_in_two_requests():
    single = {"id": "https://openalex.org/W_SEC",
              "referenced_works": ["https://openalex.org/W_FAO", "https://openalex.org/W_OTHER"]}
    batch = openalex_response(
        openalex_work(id="https://openalex.org/W_OTHER", doi="https://doi.org/10.1/other", title="Other paper title"),
        openalex_work(id="https://openalex.org/W_FAO", doi="https://doi.org/10.1/fao", title="Tackling climate change"),
    )
    client, transport = fake_openalex(single, batch, settings=Settings(openalex_mailto="dev@example.org"))
    refs = client.referenced_works("https://openalex.org/W_SEC")

    assert transport.calls[0]["url"] == "https://api.openalex.org/works/W_SEC"
    assert transport.calls[0]["params"] == {"select": "id,referenced_works", "mailto": "dev@example.org"}
    assert transport.calls[1]["url"] == "https://api.openalex.org/works"
    assert transport.calls[1]["params"]["filter"] == "ids.openalex:W_FAO|W_OTHER"
    assert transport.calls[1]["params"]["per-page"] == "2"
    # order follows the parent's reference list, not the batch response order
    assert [r.external_id for r in refs] == ["https://openalex.org/W_FAO", "https://openalex.org/W_OTHER"]
    assert [r.rank_in_provider for r in refs] == [1, 2]
    assert refs[0].provider == "openalex" and refs[0].document.doi == "10.1/fao"


def test_referenced_works_empty_or_missing_relation_makes_no_batch_call():
    client, transport = fake_openalex({"id": "https://openalex.org/W_X", "referenced_works": []})
    assert client.referenced_works("W_X") == [] and len(transport.calls) == 1
    client, transport = fake_openalex({"id": "https://openalex.org/W_X"})
    assert client.referenced_works("W_X") == [] and len(transport.calls) == 1
    client, transport = fake_openalex()
    assert client.referenced_works("") == [] and transport.calls == []


def test_referenced_works_respects_limit_and_batch_ceiling():
    from sourceroot.services.openalex import MAX_REFERENCES_PER_PARENT

    ids = [f"https://openalex.org/W{i}" for i in range(80)]
    client, transport = fake_openalex({"id": "W_P", "referenced_works": ids}, openalex_response())
    client.referenced_works("W_P", limit=500)
    assert transport.calls[1]["params"]["filter"].count("|") == MAX_REFERENCES_PER_PARENT - 1
    client, _ = fake_openalex()
    with pytest.raises(ValueError):
        client.works_by_ids(ids)


def test_referenced_works_bad_shapes_are_response_errors():
    client, _ = fake_openalex(["not", "an", "object"])
    with pytest.raises(SearchResponseError):
        client.referenced_works("W_X")
    client, _ = fake_openalex({"id": "W_X", "referenced_works": "W_Y"})
    with pytest.raises(SearchResponseError):
        client.referenced_works("W_X")
    client, _ = fake_openalex({"id": "W_X", "referenced_works": ["W_Y"]}, {"meta": {}})
    with pytest.raises(SearchResponseError):
        client.referenced_works("W_X")


def test_referenced_works_skips_unusable_records_and_dropped_ids():
    client, _ = fake_openalex(
        {"id": "W_X", "referenced_works": ["W_A", "W_B", "W_C"]},
        openalex_response(openalex_work(id="https://openalex.org/W_C", title="C paper"), {"id": None}, "junk"),
    )
    refs = client.referenced_works("W_X")
    assert [r.external_id for r in refs] == ["https://openalex.org/W_C"]
