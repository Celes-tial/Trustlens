"""PDF table extraction backends.

A statistic may live ONLY in a table ("Adults | 14.5%"), so table rows must survive
parsing as rows, not as jumbled page text. Preferred split (spec §16):

    PyMuPDF     -> normal page text          (pdf.py)
    pdfplumber  -> tables / rows             (this module)

`default_table_backend()` returns pdfplumber when it is importable and otherwise
PyMuPDF's `Page.find_tables()`, which is a port of pdfplumber's line/edge-based
algorithm. (On 32-bit Windows Python, pdfplumber's `cryptography` dependency has
no wheel, so that machine runs the PyMuPDF backend; both produce the same RawTable
shape and the same tests run against whichever is present.)
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Protocol

_WS = re.compile(r"\s+")


@dataclass
class RawTable:
    page: int                                  # 1-based
    rows: list[list[str]]
    bbox: tuple[float, float, float, float] | None = None
    warnings: list[str] = field(default_factory=list)


class TableBackend(Protocol):
    name: str

    def extract(self, data: bytes) -> list[RawTable]: ...


def clean_cell(cell: object) -> str:
    if cell is None:
        return ""
    return _WS.sub(" ", str(cell)).strip()


def clean_rows(rows: list[list[object]]) -> list[list[str]]:
    """Normalize cells, drop empty rows, and skip 'tables' that are really one cell."""
    out: list[list[str]] = []
    for row in rows:
        cells = [clean_cell(c) for c in row]
        if any(cells):
            out.append(cells)
    if len(out) < 2 or max(len(r) for r in out) < 2:
        return []
    return out


# --- page pre-filter --------------------------------------------------------------------
# Both backends' default ("lines") strategy can only find tables drawn with ruling lines.
# Running the finder on every page of a 200-page report costs tens of seconds and finds
# nothing on prose pages, so we first do a cheap vector scan and only run the finder on
# pages that have at least MIN_RULES distinct horizontal rules (or several filled cells).
# This is deterministic (no time budget) and cannot drop a table the finder could detect.
MIN_RULES = 3
MIN_CELL_RECTS = 4
_MIN_RULE_WIDTH = 50.0


def pymupdf_page_may_have_table(page) -> bool:
    rule_ys: set[int] = set()
    cell_rects = 0
    for drawing in page.get_drawings():
        for item in drawing.get("items", []):
            kind = item[0]
            if kind == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) < 1.0 and abs(p1.x - p2.x) >= _MIN_RULE_WIDTH:
                    rule_ys.add(round(p1.y))
            elif kind == "re":
                r = item[1]
                if r.width >= _MIN_RULE_WIDTH and r.height < 1.5:
                    rule_ys.add(round(r.y0))
                elif r.width >= 20 and r.height >= 5:
                    cell_rects += 1
    return len(rule_ys) >= MIN_RULES or cell_rects >= MIN_CELL_RECTS


class PyMuPDFTableBackend:
    name = "pymupdf.find_tables"

    def __init__(self, *, prefilter: bool = True):
        self.prefilter = prefilter
        self.last_stats: dict[str, int] = {}

    def extract(self, data: bytes) -> list[RawTable]:
        import pymupdf

        from sourceroot.parsing.pdf import _quiet_pymupdf

        _quiet_pymupdf(pymupdf)
        found: list[RawTable] = []
        scanned = 0
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            for index, page in enumerate(doc, start=1):
                if self.prefilter and not pymupdf_page_may_have_table(page):
                    continue
                scanned += 1
                try:
                    finder = page.find_tables()
                except Exception as exc:  # pragma: no cover - depends on library internals
                    found.append(RawTable(page=index, rows=[], warnings=[f"page {index}: table finder failed: {exc}"]))
                    continue
                for table in finder.tables:
                    rows = clean_rows(table.extract())
                    if rows:
                        found.append(RawTable(page=index, rows=rows, bbox=tuple(table.bbox)))
            self.last_stats = {"pages": doc.page_count, "scanned": scanned}
        return found


class PdfplumberTableBackend:
    name = "pdfplumber"

    def __init__(self, *, prefilter: bool = True):
        self.prefilter = prefilter
        self.last_stats: dict[str, int] = {}

    def extract(self, data: bytes) -> list[RawTable]:
        import pdfplumber

        found: list[RawTable] = []
        scanned = 0
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for index, page in enumerate(pdf.pages, start=1):
                if self.prefilter:
                    rules = {round(l["top"]) for l in page.lines if abs(l["top"] - l["bottom"]) < 1.0
                             and l["width"] >= _MIN_RULE_WIDTH}
                    if len(rules) < MIN_RULES and len(page.rects) < MIN_CELL_RECTS:
                        continue
                scanned += 1
                try:
                    tables = page.find_tables()
                except Exception as exc:  # pragma: no cover
                    found.append(RawTable(page=index, rows=[], warnings=[f"page {index}: table finder failed: {exc}"]))
                    continue
                for table in tables:
                    rows = clean_rows(table.extract())
                    if rows:
                        found.append(RawTable(page=index, rows=rows, bbox=tuple(table.bbox)))
            self.last_stats = {"pages": len(pdf.pages), "scanned": scanned}
        return found


def pdfplumber_available() -> bool:
    try:
        import pdfplumber  # noqa: F401
    except ImportError:
        return False
    return True


def default_table_backend() -> TableBackend:
    return PdfplumberTableBackend() if pdfplumber_available() else PyMuPDFTableBackend()
