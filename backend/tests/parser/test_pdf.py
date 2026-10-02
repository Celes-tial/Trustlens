"""parsing/pdf.py over the three synthetic PDF fixtures (PyMuPDF text path)."""

from __future__ import annotations

import pymupdf
import pytest

from sourceroot.numbers import extract_numeric_facts
from sourceroot.parsing import ParsedDocument, parse_bytes
from sourceroot.parsing.models import MIN_CHARS_PER_PAGE, ParseError
from sourceroot.parsing.pdf import parse_pdf_bytes
from sourceroot.services.blobstore import sha256_hex


def _doc(data: bytes, **kw) -> ParsedDocument:
    out = parse_bytes("pdf", data, **kw)
    assert isinstance(out, ParsedDocument), out
    return out


# --- PDF 1: ordinary academic paper -------------------------------------------------------


def test_academic_paper_text_title_and_sections(academic_pdf):
    doc = _doc(academic_pdf)
    assert doc.document_type == "pdf" and doc.page_count == 1
    assert doc.parser.startswith("pymupdf")
    assert doc.title == "Dietary fibre intake and cardiometabolic risk in a synthetic cohort"
    headings = [b.text for b in doc.blocks if b.kind == "heading"]
    assert headings[1:] == ["Abstract", "1. Introduction", "2. Methods"]
    abstract = next(b for b in doc.blocks if b.section == "Abstract")
    assert abstract.kind == "paragraph" and abstract.page == 1
    assert "2,400 adults" in abstract.text
    assert doc.char_count > MIN_CHARS_PER_PAGE


def test_statistic_survives_exactly_for_numbers_py(academic_pdf):
    doc = _doc(academic_pdf)
    text = doc.full_text()
    assert "14.5%" in text
    assert "0.855" in text and "95% CI 0.79 to 0.92" in text
    found = extract_numeric_facts(text)
    assert any(f.number.value == 14.5 and f.number.kind == "percent" for f in found)


def test_wrapped_hyphenated_word_is_rejoined(academic_pdf):
    doc = _doc(academic_pdf)
    assert "hyphenated word" in doc.full_text()
    assert "hyphen- ated" not in doc.full_text()


def test_no_tables_is_a_warning_not_a_failure(academic_pdf):
    doc = _doc(academic_pdf)
    assert doc.tables == []
    assert "no tables detected" in doc.warnings


def test_sha_and_urls_are_carried_through(academic_pdf):
    sha = sha256_hex(academic_pdf)
    doc = _doc(academic_pdf, sha256=sha, source_url="https://a.example.org/p.pdf", final_url="https://b.example.org/p.pdf")
    assert doc.sha256 == sha
    assert doc.source_url == "https://a.example.org/p.pdf" and doc.final_url == "https://b.example.org/p.pdf"
    assert doc.parse_ms is not None and doc.parse_ms >= 0


# --- PDF 3: multi-page bulletin -----------------------------------------------------------


def test_multipage_pages_in_order_with_page_attribution(multipage_pdf):
    doc = _doc(multipage_pdf)
    assert doc.page_count == 3
    pages = [b.page for b in doc.blocks]
    assert pages == sorted(pages) and set(pages) == {1, 2, 3}
    sec2 = [b for b in doc.blocks if b.page == 2 and b.kind == "paragraph"]
    assert len(sec2) == 1 and "14.5%" in sec2[0].text
    assert sec2[0].section == "Section 2: Health indicators"
    assert "14.5%" not in " ".join(b.text for b in doc.blocks if b.page == 1)


def test_bare_page_number_footers_are_dropped(multipage_pdf):
    doc = _doc(multipage_pdf)
    assert all(b.text.strip() not in {"1", "2", "3"} for b in doc.blocks)


def test_numbers_spread_across_pages_all_present(multipage_pdf):
    text = _doc(multipage_pdf).full_text()
    for needle in ("62%", "4.1 percentage points", "5,000 households", "71.3%", "14.5%", "3.2%", "1 in 7", "14.3%"):
        assert needle in text, needle


# --- parse-level behaviours -----------------------------------------------------------------


def test_empty_pdf_is_scanned_no_text_failure():
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes()
    with pytest.raises(ParseError) as exc:
        parse_pdf_bytes(data)
    assert exc.value.suffix == "scanned_no_text"


def test_image_only_pages_are_scanned_no_text():
    doc = pymupdf.open()
    for _ in range(3):
        page = doc.new_page()
        page.draw_rect(pymupdf.Rect(50, 50, 300, 300), color=(0, 0, 0), fill=(0.5, 0.5, 0.5))
    with pytest.raises(ParseError) as exc:
        parse_pdf_bytes(doc.tobytes())
    assert exc.value.suffix == "scanned_no_text"


def test_partial_text_below_threshold_is_failure_but_threshold_is_configurable():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Only a few words here 14.5%", fontsize=11)
    data = doc.tobytes()
    with pytest.raises(ParseError):
        parse_pdf_bytes(data)
    small = parse_pdf_bytes(data, min_chars_per_page=10)
    assert "14.5%" in small.full_text()


def test_parse_bytes_wraps_errors_as_typed_failures():
    out = parse_bytes("pdf", b"%PDF-1.4 garbage")
    assert out.__class__.__name__ == "ParseFailure"
    assert out.reason_code.startswith("source_parse_failed:")


def test_unknown_kind_is_unsupported_format():
    out = parse_bytes("docx", b"PK\x03\x04")
    assert out.reason_code == "source_parse_failed:unsupported_format"


def test_ordinals_are_sequential_and_stable(report_pdf):
    a = _doc(report_pdf)
    b = _doc(report_pdf)
    assert [blk.ordinal for blk in a.blocks] == list(range(len(a.blocks)))
    assert a.model_dump(exclude={"parse_ms"}) == b.model_dump(exclude={"parse_ms"})
