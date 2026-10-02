"""pipeline/acquire.py: deterministic URL preference, honest attempt recording, Document update."""

from __future__ import annotations

from pathlib import Path

import pytest

from sourceroot.contracts import Document, RetrievalCandidate
from sourceroot.pipeline.acquire import DOI_RESOLVER, acquire, select_urls
from sourceroot.services.fetch import TransportError
from tests.fakes import FakeResponse, fake_fetcher, html_response, pdf_response

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "documents"
PDF_BYTES = (FIX / "academic_paper.pdf").read_bytes()
HTML_BYTES = (FIX / "article_clean.html").read_bytes()


def candidate(**doc_fields) -> RetrievalCandidate:
    base = dict(canonical_key="doi:10.1000/test", url="https://publisher.example.org/article/1")
    base.update(doc_fields)
    return RetrievalCandidate(document=Document(**base), provider="openalex", rank_in_provider=1)


# --- URL selection ------------------------------------------------------------------------


def test_preference_order_oa_then_landing_then_url_then_doi():
    c = candidate(doi="10.1000/test", oa_url="https://repo.example.org/paper.pdf",
                  landing_url="https://publisher.example.org/landing/1")
    roles = [(u.role, u.url) for u in select_urls(c)]
    assert roles == [
        ("open_access_url", "https://repo.example.org/paper.pdf"),
        ("landing_url", "https://publisher.example.org/landing/1"),
        ("candidate_url", "https://publisher.example.org/article/1"),
        ("doi_resolver", DOI_RESOLVER + "10.1000/test"),
    ]
    assert all(u.why for u in select_urls(c))


def test_only_existing_fields_are_used_nothing_invented():
    c = candidate()
    choices = select_urls(c)
    assert [u.role for u in choices] == ["candidate_url"]


def test_duplicate_urls_collapse_to_the_most_preferred_role():
    c = candidate(oa_url="https://publisher.example.org/article/1/",
                  landing_url="https://www.publisher.example.org/article/1?utm_source=x")
    choices = select_urls(c)
    assert len(choices) == 1 and choices[0].role == "open_access_url"


def test_selection_is_deterministic():
    c = candidate(doi="10.1000/test", oa_url="https://a.example.org/x.pdf", landing_url="https://b.example.org/y")
    assert [u.url for u in select_urls(c)] == [u.url for u in select_urls(c)]


# --- acquire ------------------------------------------------------------------------------


def test_acquire_uses_first_working_url_and_fills_document(tmp_path):
    c = candidate(doi="10.1000/test", oa_url="https://repo.example.org/paper.pdf")
    fetcher, transport = fake_fetcher({"https://repo.example.org/paper.pdf": pdf_response(PDF_BYTES)}, blob_dir=tmp_path)
    result = acquire(c, fetcher)
    assert result.ok
    assert result.selected.role == "open_access_url"
    assert result.fetch.detected_type == "pdf"
    assert len(result.attempts) == 1 and transport.calls == ["https://repo.example.org/paper.pdf"]
    doc = result.document
    assert doc.fetch_status == "ok" and doc.fetch_error_code is None
    assert doc.content_hash == result.fetch.sha256
    assert doc.text_ref == result.fetch.blob_path
    assert doc.canonical_key == c.document.canonical_key            # identity untouched
    assert c.document.fetch_status == "not_fetched"                   # input candidate not mutated


def test_acquire_falls_through_to_next_url_when_oa_download_fails(tmp_path):
    c = candidate(doi="10.1000/test", oa_url="https://repo.example.org/paper.pdf",
                  landing_url="https://publisher.example.org/landing/1")
    fetcher, transport = fake_fetcher({
        "https://repo.example.org/paper.pdf": FakeResponse(404, b"gone", {"content-type": "text/plain"}),
        "https://publisher.example.org/landing/1": html_response(HTML_BYTES),
    }, blob_dir=tmp_path)
    result = acquire(c, fetcher)
    assert result.ok and result.selected.role == "landing_url"
    assert result.fetch.detected_type == "html"                       # we record what we GOT
    assert [a.reason_code for a in result.attempts] == ["source_fetch_failed:http_error", None]
    assert transport.calls == ["https://repo.example.org/paper.pdf", "https://publisher.example.org/landing/1"]


def test_doi_resolver_is_last_resort_and_its_result_is_not_assumed_to_be_pdf(tmp_path):
    c = candidate(doi="10.1000/test")
    fetcher, _ = fake_fetcher({
        "https://publisher.example.org/article/1": TransportError("unavailable", "refused"),
        DOI_RESOLVER + "10.1000/test": html_response(HTML_BYTES),     # publisher landing page
    }, blob_dir=tmp_path)
    result = acquire(c, fetcher)
    assert result.ok and result.selected.role == "doi_resolver"
    assert result.fetch.detected_type == "html"


def test_all_attempts_fail_records_every_reason_and_marks_document(tmp_path):
    c = candidate(doi="10.1000/test", oa_url="http://10.0.0.9/paper.pdf")
    fetcher, _ = fake_fetcher({
        "https://publisher.example.org/article/1": TransportError("timeout", "slow"),
        DOI_RESOLVER + "10.1000/test": FakeResponse(500, b"", {}),
    }, blob_dir=tmp_path)
    result = acquire(c, fetcher)
    assert not result.ok and result.fetch is None and result.selected is None
    assert [a.reason_code for a in result.attempts] == [
        "source_fetch_failed:ssrf_blocked",
        "source_fetch_failed:timeout",
        "source_fetch_failed:http_error",
    ]
    assert result.reason_code == "source_fetch_failed:http_error"    # last, most specific attempt
    assert result.document.fetch_status == "fetch_failed"
    assert result.document.fetch_error_code == "source_fetch_failed:http_error"
    assert result.document.content_hash is None


def test_max_attempts_bounds_the_number_of_urls_tried(tmp_path):
    c = candidate(doi="10.1000/test", oa_url="https://a.example.org/x.pdf", landing_url="https://b.example.org/y")
    fetcher, transport = fake_fetcher({}, blob_dir=tmp_path)          # everything 404s
    result = acquire(c, fetcher, max_attempts=2)
    assert len(result.attempts) == 2 and len(transport.calls) == 2


def test_acquire_never_raises_for_document_problems(tmp_path):
    c = candidate(url="not a url at all")
    fetcher, _ = fake_fetcher({}, blob_dir=tmp_path)
    result = acquire(c, fetcher)
    assert not result.ok
    assert result.attempts[0].reason_code == "source_fetch_failed:ssrf_blocked"


@pytest.mark.parametrize("field", ["oa_url", "landing_url"])
def test_open_access_claim_does_not_imply_download_success(tmp_path, field):
    c = candidate(**{field: "https://repo.example.org/paper.pdf"})
    fetcher, _ = fake_fetcher({"https://repo.example.org/paper.pdf": FakeResponse(403, b"paywall", {})}, blob_dir=tmp_path)
    result = acquire(c, fetcher)
    # The primary URL is also tried; both fail honestly.
    assert not result.ok
    assert all(a.reason_code == "source_fetch_failed:http_error" for a in result.attempts)
