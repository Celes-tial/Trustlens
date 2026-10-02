"""Corrupt / pathological inputs fail cleanly, and the subprocess runner bounds execution."""

from __future__ import annotations

import time

import pymupdf
import pytest

from sourceroot.config import Settings
from sourceroot.parsing import ParsedDocument, ParseFailure, parse, parse_blob, parse_bytes
from sourceroot.parsing.subprocess_runner import TEST_SLEEP_ENV, run_parse_subprocess
from sourceroot.reason_codes import is_valid_reason_code
from sourceroot.services.fetch import FetchResult


def _failure(kind: str, data: bytes) -> ParseFailure:
    out = parse_bytes(kind, data)
    assert isinstance(out, ParseFailure), out
    assert is_valid_reason_code(out.reason_code)
    return out


def test_truncated_pdf_fixture_is_corrupt(corrupt_pdf):
    out = _failure("pdf", corrupt_pdf)
    assert out.reason_code == "source_parse_failed:corrupt"
    assert "damaged" in out.detail or "repaired" in out.detail
    assert "Traceback" not in out.detail


def test_html_served_for_a_pdf_url_is_corrupt_not_a_crash(clean_html):
    out = _failure("pdf", clean_html)
    assert out.reason_code == "source_parse_failed:corrupt"
    assert "%PDF-" in out.detail


def test_random_bytes_with_pdf_header_is_corrupt():
    out = _failure("pdf", b"%PDF-1.7\n" + bytes(range(256)) * 8)
    assert out.reason_code == "source_parse_failed:corrupt"


def test_encrypted_pdf_is_corrupt_with_encrypted_detail():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Secret text 14.5% that should not be readable " * 6, fontsize=10)
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    out = _failure("pdf", data)
    assert out.reason_code == "source_parse_failed:corrupt"
    assert "encrypted" in out.detail


def test_empty_pdf_is_scanned_no_text():
    doc = pymupdf.open()
    doc.new_page()
    out = _failure("pdf", doc.tobytes())
    assert out.reason_code == "source_parse_failed:scanned_no_text"


def test_empty_html_is_scanned_no_text():
    out = _failure("html", b"<html><body>   </body></html>")
    assert out.reason_code == "source_parse_failed:scanned_no_text"


def test_partial_success_keeps_warnings_instead_of_failing(academic_pdf):
    out = parse_bytes("pdf", academic_pdf)
    assert isinstance(out, ParsedDocument)
    assert out.warnings == ["no tables detected"]


# --- subprocess isolation -----------------------------------------------------------------


def test_subprocess_parses_pdf_fixture(tmp_path, report_pdf):
    path = tmp_path / "blob.pdf"
    path.write_bytes(report_pdf)
    out = run_parse_subprocess("pdf", path, timeout_s=60, sha256="ab" * 32, source_url="https://x.example.org/r.pdf")
    assert isinstance(out, ParsedDocument)
    assert out.sha256 == "ab" * 32 and out.source_url == "https://x.example.org/r.pdf"
    assert out.page_count == 2 and len(out.tables) == 2
    assert out.contains("14.5%")


def test_subprocess_parses_html_fixture(tmp_path, noisy_html):
    path = tmp_path / "blob.html"
    path.write_bytes(noisy_html)
    out = run_parse_subprocess("html", path, timeout_s=60)
    assert isinstance(out, ParsedDocument) and out.contains("14.5%")


def test_subprocess_returns_typed_failure_for_corrupt_pdf(tmp_path, corrupt_pdf):
    path = tmp_path / "blob.pdf"
    path.write_bytes(corrupt_pdf)
    out = run_parse_subprocess("pdf", path, timeout_s=60)
    assert isinstance(out, ParseFailure)
    assert out.reason_code == "source_parse_failed:corrupt"


def test_subprocess_timeout_is_bounded_and_typed(tmp_path, academic_pdf, monkeypatch):
    path = tmp_path / "blob.pdf"
    path.write_bytes(academic_pdf)
    monkeypatch.setenv(TEST_SLEEP_ENV, "30")
    started = time.perf_counter()
    out = run_parse_subprocess("pdf", path, timeout_s=2.0)
    elapsed = time.perf_counter() - started
    assert elapsed < 15
    assert isinstance(out, ParseFailure)
    assert out.reason_code == "source_parse_failed:corrupt"
    assert "timeout" in out.detail


def test_subprocess_missing_blob_is_typed(tmp_path):
    out = run_parse_subprocess("pdf", tmp_path / "missing.pdf", timeout_s=30)
    assert isinstance(out, ParseFailure)
    assert "cannot read blob" in out.detail


# --- parse() dispatch from a FetchResult -----------------------------------------------------


def test_parse_dispatches_on_detected_type_and_carries_provenance(tmp_path, report_pdf):
    path = tmp_path / "x.pdf"
    path.write_bytes(report_pdf)
    fetch = FetchResult(source_url="https://a.example.org/r", final_url="https://cdn.example.org/r.pdf", ok=True,
                        http_status=200, detected_type="pdf", sha256="cd" * 32, blob_path=str(path))
    out = parse(fetch, settings=Settings(parse_in_subprocess=False))
    assert isinstance(out, ParsedDocument)
    assert out.source_url == "https://a.example.org/r" and out.final_url == "https://cdn.example.org/r.pdf"
    assert out.sha256 == "cd" * 32


def test_parse_of_failed_fetch_is_unsupported_format_not_an_exception():
    fetch = FetchResult(source_url="https://a.example.org/r", ok=False, reason_code="source_fetch_failed:timeout")
    out = parse(fetch)
    assert isinstance(out, ParseFailure) and out.reason_code == "source_parse_failed:unsupported_format"


def test_parse_blob_in_process_and_isolated_agree(tmp_path, multipage_pdf):
    path = tmp_path / "m.pdf"
    path.write_bytes(multipage_pdf)
    a = parse_blob("pdf", path, settings=Settings(parse_in_subprocess=False))
    b = parse_blob("pdf", path, settings=Settings(parse_in_subprocess=True, parse_timeout_s=60))
    assert isinstance(a, ParsedDocument) and isinstance(b, ParsedDocument)
    assert a.model_dump(exclude={"parse_ms"}) == b.model_dump(exclude={"parse_ms"})


@pytest.mark.parametrize("kind", ["pdf", "html"])
def test_failure_details_never_contain_tracebacks(kind):
    out = parse_bytes(kind, b"\x00\x01\x02garbage" * 50)
    assert isinstance(out, ParseFailure)
    assert "Traceback" not in out.detail and "File \"" not in out.detail
