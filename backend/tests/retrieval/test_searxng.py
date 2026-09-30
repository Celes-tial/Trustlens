"""SearXNG client: request shaping, error mapping, and normalization — offline."""

from __future__ import annotations

import pytest

from sourceroot.config import Settings
from sourceroot.services.search import (
    SearchHTTPError,
    SearchProvider,
    SearchResponseError,
    SearchTimeoutError,
    SearchUnavailableError,
    classify_candidate,
)
from sourceroot.services.searxng import SearXNGClient, doi_from_url, normalize_result
from sourceroot.services.urlsafe import UnsafeURLError
from tests.fakes import fake_searxng, searxng_response, searxng_result

# --- request shaping -----------------------------------------------------------


def test_implements_search_provider_protocol():
    client, _ = fake_searxng()
    assert isinstance(client, SearchProvider)
    assert client.name == "web_search"


def test_request_targets_configured_instance_with_json_format():
    settings = Settings(searxng_base_url="http://searx.example:8888", web_search_timeout_s=7.5)
    client, transport = fake_searxng(searxng_response(), settings=settings)
    client.search("  14.5%   livestock  ", limit=5)
    call = transport.calls[0]
    assert call["url"] == "http://searx.example:8888/search"
    assert call["params"]["q"] == "14.5% livestock"
    assert call["params"]["format"] == "json"
    assert call["timeout_s"] == 7.5
    assert "SourceRoot" in call["headers"]["User-Agent"]


def test_blank_query_makes_no_request():
    client, transport = fake_searxng()
    result = client.search("   ", limit=5)
    assert result.candidates == [] and transport.calls == []


@pytest.mark.parametrize("limit", [0, 51])
def test_limit_out_of_range_rejected(limit):
    client, _ = fake_searxng()
    with pytest.raises(ValueError):
        client.search("x", limit=limit)


# --- responses ------------------------------------------------------------------


def test_normal_response_becomes_candidates_in_order():
    client, _ = fake_searxng(
        searxng_response(
            searxng_result(url="https://www.fao.org/a", title="A"),
            searxng_result(url="https://www.fao.org/b", title="B"),
            searxng_result(url="https://www.fao.org/c", title="C"),
        )
    )
    result = client.search("livestock", limit=2)
    assert result.raw_count == 3
    assert [c.document.title for c in result.candidates] == ["A", "B"]
    assert [c.rank_in_provider for c in result.candidates] == [1, 2]
    assert all(c.provider == "web_search" for c in result.candidates)
    assert result.latency_ms is not None and result.latency_ms >= 0


def test_empty_result_list_is_a_valid_empty_result():
    client, _ = fake_searxng(searxng_response())
    result = client.search("nothing", limit=5)
    assert result.candidates == [] and result.raw_count == 0


def test_missing_optional_fields_are_left_empty_not_invented():
    client, _ = fake_searxng(searxng_response(searxng_result(url="https://example.org/x", title=None, content=None)))
    c = client.search("q", limit=5).candidates[0]
    assert c.document.title is None
    assert c.abstract is None
    assert c.document.doi is None
    assert c.publication_year is None
    assert c.authors == []
    assert c.external_id is None
    assert c.source_name == "example.org"


def test_malformed_results_are_skipped():
    client, _ = fake_searxng(
        searxng_response("junk", {"title": "no url"}, {"url": ""}, {"url": 42}, searxng_result(url="https://example.org/ok"))
    )
    result = client.search("q", limit=5)
    assert [c.document.url for c in result.candidates] == ["https://example.org/ok"]
    assert result.raw_count == 5


def test_unsafe_result_urls_are_dropped_and_recorded():
    client, _ = fake_searxng(
        searxng_response(
            searxng_result(url="http://localhost:8080/admin"),
            searxng_result(url="http://192.168.1.4/report.pdf"),
            searxng_result(url="file:///etc/passwd"),
            searxng_result(url="https://example.org/ok"),
        )
    )
    result = client.search("q", limit=5)
    assert [c.document.url for c in result.candidates] == ["https://example.org/ok"]
    assert result.blocked_urls == ["http://localhost:8080/admin", "http://192.168.1.4/report.pdf", "file:///etc/passwd"]


@pytest.mark.parametrize("body", [{"nope": []}, [], "text", {"results": "not a list"}, None])
def test_response_without_results_list_is_a_response_error(body):
    client, _ = fake_searxng(body)
    with pytest.raises(SearchResponseError):
        client.search("q", limit=5)


@pytest.mark.parametrize(
    "exc",
    [SearchTimeoutError("timeout"), SearchUnavailableError("refused"), SearchHTTPError("SearXNG", 403, "forbidden"),
     SearchResponseError("invalid json")],
)
def test_transport_errors_propagate_unchanged(exc):
    client, _ = fake_searxng(exc)
    with pytest.raises(type(exc)):
        client.search("q", limit=5)


# --- normalization -------------------------------------------------------------------


def test_html_result_normalization():
    c = normalize_result(
        searxng_result(url="https://www.fao.org/news/story/en/item/197623/icode/",
                       title="Major cuts within reach", content="Livestock: 14.5 percent.",
                       published="2013-09-26T00:00:00"),
        rank_in_provider=3,
    )
    assert c is not None
    d = c.document
    assert d.type == "web_page" and d.landing_url == d.url and d.oa_url is None
    assert d.canonical_key.startswith("url:") and len(d.canonical_key) == 4 + 64
    assert d.published_date is not None and d.published_date.year == 2013
    assert c.publication_year == 2013
    assert c.abstract == "Livestock: 14.5 percent."
    assert c.source_name == "fao.org"
    assert d.publisher is None                      # a domain is not a publisher
    assert c.rank_in_provider == 3
    assert classify_candidate(c) == "organization_page"


def test_pdf_result_normalization():
    c = normalize_result(searxng_result(url="https://www.fao.org/3/i3437e/i3437e.pdf", title="Tackling climate change"), 1)
    assert c is not None
    assert c.document.type == "unknown"             # a PDF might be a report or a paper: don't guess
    assert c.document.oa_url == c.document.url and c.document.landing_url is None
    assert classify_candidate(c) == "pdf"


def test_doi_only_from_explicit_doi_org_url():
    c = normalize_result(searxng_result(url="https://doi.org/10.1000/ABC.123"), 1)
    assert c is not None and c.document.doi == "10.1000/abc.123"
    assert c.document.canonical_key == "doi:10.1000/abc.123"
    assert classify_candidate(c) == "scholarly"
    c2 = normalize_result(searxng_result(url="https://www.nature.com/articles/s41586-020-1"), 1)
    assert c2 is not None and c2.document.doi is None
    assert doi_from_url("https://example.org/10.1000/notdoi") is None


def test_same_page_with_tracking_params_gets_same_canonical_key():
    a = normalize_result(searxng_result(url="https://www.example.org/report?utm_source=tw"), 1)
    b = normalize_result(searxng_result(url="https://example.org/report/"), 1)
    assert a and b and a.document.canonical_key == b.document.canonical_key


def test_bad_date_is_ignored_and_authors_only_when_provided():
    c = normalize_result(searxng_result(url="https://example.org/x", published="yesterday", authors=["A. Author", ""]), 1)
    assert c is not None and c.document.published_date is None and c.publication_year is None
    assert c.authors == ["A. Author"]


def test_unsafe_url_raises_for_caller_to_record():
    with pytest.raises(UnsafeURLError):
        normalize_result(searxng_result(url="http://127.0.0.1/"), 1)


def test_non_dict_or_missing_url_returns_none():
    assert normalize_result(None, 1) is None
    assert normalize_result({"title": "t"}, 1) is None
