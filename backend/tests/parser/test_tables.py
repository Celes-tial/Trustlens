"""Table extraction: a statistic that lives ONLY in a table must survive as a table row."""

from __future__ import annotations

import pytest

from sourceroot.numbers import extract_numeric_facts
from sourceroot.parsing import ParsedDocument, parse_bytes
from sourceroot.parsing.pdf import parse_pdf_bytes
from sourceroot.parsing.tables import (
    PdfplumberTableBackend,
    PyMuPDFTableBackend,
    clean_rows,
    default_table_backend,
    pdfplumber_available,
)


def _doc(data: bytes, **kw) -> ParsedDocument:
    out = parse_bytes("pdf", data, **kw)
    assert isinstance(out, ParsedDocument), out
    return out


def test_report_tables_are_extracted_as_rows_with_page_numbers(report_pdf):
    doc = _doc(report_pdf)
    assert len(doc.tables) == 2
    t1, t2 = doc.tables
    assert t1.page == 1 and t2.page == 2
    assert t1.rows[0] == ["Population", "Share of emissions", "Emissions (Gt CO2-eq)"]
    assert ["Adults", "14.5%", "7.1"] in t1.rows
    assert ["Children", "3.2%", "1.6"] in t1.rows
    assert t2.rows[0] == ["Region", "Cattle (million head)", "Share of sector total"]
    assert ["South", "310", "41%"] in t2.rows


def test_statistic_only_in_table_is_preserved_and_recognizable(report_pdf):
    doc = _doc(report_pdf)
    prose = " ".join(b.text for b in doc.blocks)
    assert "14.5" not in prose                        # the fixture never says it in running text
    assert doc.contains("14.5%")
    row = next(r for t in doc.tables for r in t.row_texts if r.startswith("Adults"))
    assert row == "Adults | 14.5% | 7.1"
    assert any(f.number.value == 14.5 and f.number.kind == "percent" for f in extract_numeric_facts(row))


def test_table_caption_and_section_are_attached(report_pdf):
    doc = _doc(report_pdf)
    assert doc.tables[0].caption.startswith("Table 1.")
    assert doc.tables[0].section == "Executive summary"
    assert doc.tables[1].caption.startswith("Table 2.")
    assert doc.tables[1].section == "Regional breakdown"


def test_table_text_is_not_duplicated_as_paragraphs(report_pdf):
    doc = _doc(report_pdf)
    assert not any(b.text.strip() == "Adults" or b.text.startswith("Population Share") for b in doc.blocks)


def test_tables_can_be_disabled(report_pdf):
    doc = parse_pdf_bytes(report_pdf, extract_tables=False)
    assert doc.tables == [] and doc.parser == "pymupdf"
    assert "no tables detected" not in doc.warnings
    # Without table detection the cell text falls back into ordinary page text.
    assert "14.5%" in doc.full_text()


def test_backend_failure_degrades_to_warning_not_failure(report_pdf):
    class Broken:
        name = "broken"

        def extract(self, data: bytes):
            raise RuntimeError("boom")

    doc = parse_pdf_bytes(report_pdf, table_backend=Broken())
    assert doc.tables == []
    assert any("table extraction failed (broken)" in w for w in doc.warnings)
    assert "14.5%" in doc.full_text()                 # text pass still carries the cell text


def test_clean_rows_drops_empty_rows_and_single_cell_pseudo_tables():
    assert clean_rows([["a", None], [None, ""], ["b ", " c\nd"]]) == [["a", ""], ["b", "c d"]]
    assert clean_rows([["only"], ["one"]]) == []
    assert clean_rows([["a", "b"]]) == []


def test_default_backend_reports_which_library_is_in_use():
    backend = default_table_backend()
    if pdfplumber_available():
        assert isinstance(backend, PdfplumberTableBackend)
    else:
        assert isinstance(backend, PyMuPDFTableBackend)
    assert backend.name in ("pdfplumber", "pymupdf.find_tables")


def test_pymupdf_backend_directly(report_pdf):
    backend = PyMuPDFTableBackend()
    raw = backend.extract(report_pdf)
    assert [t.page for t in raw] == [1, 2]
    assert all(t.bbox is not None for t in raw)
    assert backend.last_stats == {"pages": 2, "scanned": 2}


def test_prefilter_skips_prose_pages_without_ruling_lines(academic_pdf, multipage_pdf, report_pdf):
    """The finder only runs on pages with ruling lines; prose-only pages cost nothing.
    Pre-filtering never changes the result, only the work done."""
    for data, expected_scanned in ((academic_pdf, 0), (multipage_pdf, 0), (report_pdf, 2)):
        filtered = PyMuPDFTableBackend(prefilter=True)
        unfiltered = PyMuPDFTableBackend(prefilter=False)
        a = filtered.extract(data)
        b = unfiltered.extract(data)
        assert filtered.last_stats["scanned"] == expected_scanned
        assert unfiltered.last_stats["scanned"] == unfiltered.last_stats["pages"]
        assert [(t.page, t.rows) for t in a] == [(t.page, t.rows) for t in b]


@pytest.mark.skipif(not pdfplumber_available(), reason="pdfplumber not importable on this interpreter")
def test_pdfplumber_backend_directly(report_pdf):
    raw = PdfplumberTableBackend().extract(report_pdf)
    assert [t.page for t in raw] == [1, 2]
    assert ["Adults", "14.5%", "7.1"] in raw[0].rows
