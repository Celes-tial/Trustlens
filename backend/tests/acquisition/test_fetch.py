"""services/fetch.py with a scripted transport: no network, every failure typed."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from sourceroot.config import Settings
from sourceroot.reason_codes import is_valid_reason_code
from sourceroot.services.fetch import SNIFF_BYTES, TransportError, sniff_type
from tests.fakes import FakeResponse, fake_fetcher, html_response, pdf_response, redirect_response

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "documents"
PDF_BYTES = (FIX / "academic_paper.pdf").read_bytes()
HTML_BYTES = (FIX / "article_clean.html").read_bytes()
URL = "https://example.org/report.pdf"


@pytest.fixture
def blob_dir(tmp_path):
    return tmp_path / "blobs"


# --- success paths ---------------------------------------------------------------------


def test_successful_pdf_is_streamed_hashed_and_stored(blob_dir):
    fetcher, transport = fake_fetcher({URL: pdf_response(PDF_BYTES, **{"content-length": str(len(PDF_BYTES))})},
                                      blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.ok and r.reason_code is None and r.error is None
    assert r.http_status == 200
    assert r.detected_type == "pdf"
    assert r.declared_content_type == "application/pdf"
    assert r.content_length == len(PDF_BYTES) == r.bytes_downloaded
    assert r.sha256 == hashlib.sha256(PDF_BYTES).hexdigest()
    assert Path(r.blob_path).read_bytes() == PDF_BYTES
    assert Path(r.blob_path).name == f"{r.sha256}.pdf"
    assert r.redirect_chain == [URL] and r.final_url == URL
    assert r.latency_ms is not None and r.latency_ms >= 0
    assert transport.calls == [URL]


def test_successful_html(blob_dir):
    url = "https://example.org/article"
    fetcher, _ = fake_fetcher({url: html_response(HTML_BYTES)}, blob_dir=blob_dir)
    r = fetcher.fetch(url)
    assert r.ok and r.detected_type == "html"
    assert Path(r.blob_path).suffix == ".html"


def test_chunked_body_without_content_length_is_assembled_in_order(blob_dir):
    chunks = [PDF_BYTES[i:i + 700] for i in range(0, len(PDF_BYTES), 700)]
    fetcher, _ = fake_fetcher({URL: FakeResponse(200, chunks, {"content-type": "application/pdf"})}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.ok and r.content_length is None
    assert Path(r.blob_path).read_bytes() == PDF_BYTES
    assert r.sha256 == hashlib.sha256(PDF_BYTES).hexdigest()


def test_hash_is_stable_and_duplicate_download_reuses_blob(blob_dir):
    other = "https://mirror.example.net/same.pdf"
    fetcher, _ = fake_fetcher({URL: pdf_response(PDF_BYTES), other: pdf_response(PDF_BYTES)}, blob_dir=blob_dir)
    a = fetcher.fetch(URL)
    b = fetcher.fetch(other)
    assert a.sha256 == b.sha256 and a.blob_path == b.blob_path
    assert a.blob_reused is False and b.blob_reused is True
    assert len(list(blob_dir.iterdir())) == 1


def test_user_agent_is_sourceroot_not_a_browser(blob_dir):
    fetcher, transport = fake_fetcher({URL: pdf_response(PDF_BYTES)}, blob_dir=blob_dir,
                                      settings=Settings(fetch_contact="team@example.edu"))
    fetcher.fetch(URL)
    ua = transport.headers_sent[0]["User-Agent"]
    assert ua.startswith("SourceRoot/0.1 academic-capstone")
    assert "team@example.edu" in ua
    assert "Mozilla" not in ua and "Chrome" not in ua
    assert "Cookie" not in transport.headers_sent[0] and "Authorization" not in transport.headers_sent[0]


def test_configured_timeouts_reach_the_transport(blob_dir):
    fetcher, transport = fake_fetcher({URL: pdf_response(PDF_BYTES)}, blob_dir=blob_dir,
                                      settings=Settings(fetch_connect_timeout_s=3.5, fetch_read_timeout_s=7.0))
    fetcher.fetch(URL)
    assert transport.timeouts == [(3.5, 7.0)]


# --- redirects -----------------------------------------------------------------------------


def test_redirect_is_followed_and_every_hop_recorded(blob_dir):
    final = "https://cdn.example.org/files/report.pdf"
    fetcher, transport = fake_fetcher({
        URL: redirect_response("/files/report.pdf", 301),
        "https://example.org/files/report.pdf": redirect_response(final, 302),
        final: pdf_response(PDF_BYTES),
    }, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.ok and r.final_url == final
    assert r.redirect_chain == [URL, "https://example.org/files/report.pdf", final]
    assert transport.calls == r.redirect_chain


def test_unsafe_redirect_target_is_blocked_before_connecting(blob_dir):
    fetcher, transport = fake_fetcher({URL: redirect_response("http://169.254.169.254/latest/meta-data/")},
                                      blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert not r.ok
    assert r.reason_code == "source_fetch_failed:ssrf_blocked"
    assert r.blocked_url == "http://169.254.169.254/latest/meta-data/"
    assert transport.calls == [URL]                     # the private hop was never opened
    assert r.redirect_chain == [URL]


def test_redirect_to_hostname_resolving_privately_is_blocked(blob_dir):
    fetcher, transport = fake_fetcher({URL: redirect_response("https://intranet.example.org/secret.pdf")},
                                      blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:ssrf_blocked"
    assert "intranet" in (r.blocked_url or "")
    assert len(transport.calls) == 1


def test_too_many_redirects_is_a_controlled_failure(blob_dir):
    routes = {f"https://example.org/hop{i}": redirect_response(f"https://example.org/hop{i + 1}") for i in range(10)}
    fetcher, transport = fake_fetcher(routes, blob_dir=blob_dir, settings=Settings(fetch_max_redirects=3))
    r = fetcher.fetch("https://example.org/hop0")
    assert r.reason_code == "source_fetch_failed:redirect_limit"
    assert len(transport.calls) == 4                    # initial + 3 redirects, then stop
    assert len(r.redirect_chain) == 4


def test_redirect_without_location_is_http_error(blob_dir):
    fetcher, _ = fake_fetcher({URL: FakeResponse(302, b"", {})}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:http_error"
    assert r.http_status == 302


# --- size limits -----------------------------------------------------------------------------


def test_oversized_content_length_rejected_before_download(blob_dir):
    settings = Settings(fetch_max_document_bytes=1_000_000)
    fetcher, _ = fake_fetcher({URL: pdf_response(PDF_BYTES, **{"content-length": "20000000"})},
                              blob_dir=blob_dir, settings=settings)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:too_large"
    assert r.bytes_downloaded == 0
    assert r.content_length == 20_000_000
    assert not blob_dir.exists() or list(blob_dir.iterdir()) == []


def test_stream_exceeding_limit_is_aborted_even_when_content_length_lies(blob_dir):
    settings = Settings(fetch_max_document_bytes=200_000)
    body = [b"%PDF-1.4 " + b"x" * 65_000] + [b"y" * 65_000] * 10     # ~715 KB, says 1000
    fetcher, _ = fake_fetcher({URL: FakeResponse(200, body, {"content-type": "application/pdf",
                                                             "content-length": "1000"})},
                              blob_dir=blob_dir, settings=settings)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:too_large"
    assert 200_000 < r.bytes_downloaded <= 200_000 + 65_000
    assert r.sha256 is None and r.blob_path is None
    assert not blob_dir.exists() or list(blob_dir.iterdir()) == []


# --- transport failures ----------------------------------------------------------------


def test_timeout_is_typed(blob_dir):
    fetcher, _ = fake_fetcher({URL: TransportError("timeout", "read timed out")}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:timeout"
    assert "timed out" in r.error


def test_mid_stream_timeout_is_typed(blob_dir):
    body = [PDF_BYTES[:1000], PDF_BYTES[1000:]]
    fetcher, _ = fake_fetcher({URL: FakeResponse(200, body, {"content-type": "application/pdf"}, error_after=1)},
                              blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:timeout"
    assert r.blob_path is None


def test_connection_failure_is_typed_http_error(blob_dir):
    fetcher, _ = fake_fetcher({URL: TransportError("unavailable", "connection refused")}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:http_error"
    assert "refused" in r.error


@pytest.mark.parametrize("status", [404, 500, 403])
def test_http_error_statuses(blob_dir, status):
    fetcher, _ = fake_fetcher({URL: FakeResponse(status, b"<html>error</html>", {"content-type": "text/html"})},
                              blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:http_error"
    assert r.http_status == status
    assert r.blob_path is None


# --- MIME / sniffing -----------------------------------------------------------------------


def test_unsupported_mime_is_rejected_without_storing(blob_dir):
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 3000
    fetcher, _ = fake_fetcher({URL: FakeResponse(200, png, {"content-type": "image/png"})}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:bad_mime"
    assert "png" in r.error
    assert not blob_dir.exists() or list(blob_dir.iterdir()) == []


def test_zip_claiming_to_be_pdf_is_rejected(blob_dir):
    fetcher, _ = fake_fetcher({URL: pdf_response(b"PK\x03\x04" + b"\x00" * 4000)}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:bad_mime"


def test_pdf_extension_returning_html_is_detected_as_html(blob_dir):
    fetcher, _ = fake_fetcher({URL: FakeResponse(200, HTML_BYTES, {"content-type": "application/pdf"})},
                              blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.ok
    assert r.detected_type == "html"                    # magic beats both extension and header
    assert r.declared_content_type == "application/pdf"
    assert Path(r.blob_path).suffix == ".html"


def test_extensionless_url_returning_pdf_is_detected_as_pdf(blob_dir):
    url = "https://example.org/download?id=123"
    fetcher, _ = fake_fetcher({url: FakeResponse(200, PDF_BYTES, {"content-type": "application/octet-stream"})},
                              blob_dir=blob_dir)
    r = fetcher.fetch(url)
    assert r.ok and r.detected_type == "pdf"


def test_declared_pdf_without_signature_is_bad_mime(blob_dir):
    fetcher, _ = fake_fetcher({URL: pdf_response(b"this is not a pdf at all " * 200)}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:bad_mime"


def test_empty_body_is_bad_mime(blob_dir):
    fetcher, _ = fake_fetcher({URL: pdf_response(b"")}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.reason_code == "source_fetch_failed:bad_mime"
    assert "empty" in r.error


def test_declared_html_plain_text_without_tags_is_accepted_as_html(blob_dir):
    fetcher, _ = fake_fetcher({URL: html_response("Just some text without any tags. " * 20)}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert r.ok and r.detected_type == "html"


def test_sniff_type_unit_cases():
    assert sniff_type(b"%PDF-1.7 ...", None) == ("pdf", None)
    assert sniff_type(b"\xef\xbb\xbf  \n<!DOCTYPE html><html>", None) == ("html", None)
    assert sniff_type(b"<HTML><HEAD>", "text/plain") == ("html", None)
    assert sniff_type(b"PK\x03\x04", "application/pdf")[0] == "unknown"
    assert sniff_type(b"MZ\x90\x00", "application/octet-stream") == ("unknown", "exe")
    assert sniff_type(b"binary\x00junk", "application/octet-stream")[0] == "unknown"
    assert SNIFF_BYTES >= 1024


# --- URL safety --------------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "http://localhost/report.pdf",
    "http://127.0.0.1:8080/x",
    "http://10.0.0.1/x.pdf",
    "http://192.168.1.10/x",
    "http://[::1]/x",
    "http://[::ffff:10.0.0.1]/x",
    "ftp://example.org/x.pdf",
    "file:///etc/passwd",
    "https://user:pass@example.org/x.pdf",
    "https://intranet.example.org/x.pdf",           # resolves privately via the fake resolver
])
def test_ssrf_blocked_urls_never_reach_the_transport(blob_dir, url):
    fetcher, transport = fake_fetcher({}, blob_dir=blob_dir)
    r = fetcher.fetch(url)
    assert not r.ok
    assert r.reason_code == "source_fetch_failed:ssrf_blocked"
    assert r.blocked_url == url
    assert transport.calls == []


@pytest.mark.parametrize("url", ["not a url", "", "https://", "http:///nohost"])
def test_malformed_url_is_a_typed_failure(blob_dir, url):
    fetcher, transport = fake_fetcher({}, blob_dir=blob_dir)
    r = fetcher.fetch(url)
    assert not r.ok and r.reason_code == "source_fetch_failed:ssrf_blocked"
    assert transport.calls == []


def test_every_failure_reason_code_is_registered(blob_dir):
    fetcher, _ = fake_fetcher({URL: TransportError("timeout", "x")}, blob_dir=blob_dir)
    r = fetcher.fetch(URL)
    assert is_valid_reason_code(r.reason_code)
