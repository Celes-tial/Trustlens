"""UrlInputAdapter uses the existing Fetcher. No network in this module."""

from pathlib import Path
from uuid import UUID

import pytest

from sourceroot.config import Settings
from sourceroot.inputs import ExtractedContent, InputArtifact, InputProcessingError, InputType, UrlInputAdapter
from sourceroot.services.fetch import TransportError
from tests.fakes import FakeResponse, fake_fetcher, html_response, pdf_response, redirect_response

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "documents"
PDF = (FIX / "academic_paper.pdf").read_bytes()
HTML = (FIX / "article_clean.html").read_bytes()
CORRUPT = (FIX / "corrupt_truncated.pdf").read_bytes()
ART = UUID("00000000-0000-4000-8000-000000000004")


def _url(source: str) -> InputArtifact:
    return InputArtifact(artifact_id=ART, input_type=InputType.URL, source_url=source, metadata={"via": "user"})


def _adapter(routes, blob_dir, settings: Settings | None = None):
    fetcher, transport = fake_fetcher(routes, blob_dir=blob_dir, settings=settings)
    return UrlInputAdapter(fetcher, isolate=False), transport


def test_safe_html_url_is_parsed_through_the_fetcher(tmp_path):
    url = "https://example.org/article"
    adapter, transport = _adapter({url: html_response(HTML)}, tmp_path)
    content = adapter.extract(_url(url))
    assert isinstance(content, ExtractedContent)
    assert transport.calls == [url]
    assert content.text and "14.5%" in content.text
    assert content.title and "Fibre intake" in content.title
    assert content.source_url == url and content.final_url == url
    assert content.redirect_chain == [url]
    assert content.sha256 and (tmp_path / f"{content.sha256}.html").is_file()
    assert content.document is not None and content.document.document_type == "html"
    assert any(block.kind == "heading" for block in content.sections)
    assert content.metadata == {"via": "user"}
    assert "TRACKING_TOKEN_123" not in content.text


def test_safe_pdf_url_keeps_page_metadata(tmp_path):
    url = "https://example.org/paper.pdf"
    adapter, transport = _adapter({url: pdf_response(PDF)}, tmp_path)
    content = adapter.extract(_url(url))
    assert transport.calls == [url]
    assert content.document is not None
    assert content.document.document_type == "pdf"
    assert content.document.page_count == 1
    assert content.pages == [1]
    assert content.title == "Dietary fibre intake and cardiometabolic risk in a synthetic cohort"
    assert any(block.section for block in content.sections)


def test_redirect_is_preserved(tmp_path):
    start = "https://example.org/go"
    final = "https://example.org/article"
    adapter, transport = _adapter({start: redirect_response(final), final: html_response(HTML)}, tmp_path)
    content = adapter.extract(_url(start))
    assert transport.calls == [start, final]
    assert content.source_url == start
    assert content.final_url == final
    assert content.redirect_chain == [start, final]
    assert "14.5%" in content.text


def test_localhost_and_private_ip_never_open_a_connection(tmp_path):
    adapter, transport = _adapter({}, tmp_path)
    for url in ("http://localhost/secret", "http://10.1.2.3/secret"):
        with pytest.raises(InputProcessingError) as caught:
            adapter.extract(_url(url))
        err = caught.value
        assert err.kind == "fetch"
        assert err.reason_code == "source_fetch_failed:ssrf_blocked"
        assert err.fetch is not None and err.fetch.ok is False
        assert err.fetch.blocked_url
    assert transport.calls == []


def test_timeout_redirect_limit_and_unsupported_mime_stay_fetch_failures(tmp_path):
    url = "https://example.org/slow"
    adapter, transport = _adapter({url: TransportError("timeout", "read timed out")}, tmp_path)
    with pytest.raises(InputProcessingError) as caught:
        adapter.extract(_url(url))
    assert caught.value.kind == "fetch" and caught.value.reason_code == "source_fetch_failed:timeout"
    assert transport.calls == [url]

    start = "https://example.org/loop"
    limited, calls = _adapter(
        {start: redirect_response("https://example.org/next")},
        tmp_path,
        settings=Settings(fetch_max_redirects=0),
    )
    with pytest.raises(InputProcessingError) as caught:
        limited.extract(_url(start))
    assert caught.value.reason_code == "source_fetch_failed:redirect_limit"
    assert calls.calls == [start]

    png = "https://example.org/pic.png"
    body = b"\x89PNG\r\n\x1a\n" + b"\x00" * 3000
    image, _ = _adapter({png: FakeResponse(200, body, {"content-type": "image/png"})}, tmp_path)
    with pytest.raises(InputProcessingError) as caught:
        image.extract(_url(png))
    assert caught.value.reason_code == "source_fetch_failed:bad_mime"
    assert caught.value.fetch is not None and caught.value.fetch.ok is False


def test_corrupt_pdf_is_a_parse_failure_not_empty_content(tmp_path):
    url = "https://example.org/broken.pdf"
    adapter, _ = _adapter({url: pdf_response(CORRUPT)}, tmp_path)
    with pytest.raises(InputProcessingError) as caught:
        adapter.extract(_url(url))
    err = caught.value
    assert err.kind == "parse"
    assert err.reason_code == "source_parse_failed:corrupt"
    assert err.parse_failure is not None
    assert err.fetch is not None and err.fetch.ok is True
