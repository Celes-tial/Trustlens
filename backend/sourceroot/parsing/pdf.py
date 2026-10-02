"""PDF -> ParsedDocument with PyMuPDF (text) + a table backend (rows).

    bytes -> pymupdf.open -> [encrypted? -> corrupt] -> per page, sorted text blocks
          -> heading/caption heuristics -> skip text inside detected table regions
          -> tables as rows -> scanned/empty check -> ParsedDocument (or ParseError)

Reading order is PyMuPDF's sorted block order — good enough for ordinary reports
and papers; we do not try to solve multi-column layout perfectly in v1. A page
that fails to extract becomes a warning, not a failure; a document where NO page
yields text (or the average page is image-only) is a typed failure.
"""

from __future__ import annotations

import re
import time
from collections import Counter

from sourceroot.parsing.models import (
    MIN_CHARS_PER_PAGE,
    ParsedBlock,
    ParsedDocument,
    ParsedTable,
    ParseError,
)
from sourceroot.parsing.tables import RawTable, TableBackend, default_table_backend

_WS = re.compile(r"\s+")
_CAPTION = re.compile(r"^(table|figure|fig\.)\s*\d+[a-z]?\b", re.IGNORECASE)
_PAGE_NUMBER = re.compile(r"^\s*(page\s+)?\d{1,4}(\s*(/|of)\s*\d{1,4})?\s*$", re.IGNORECASE)
HEADING_SIZE_RATIO = 1.15
HEADING_MAX_CHARS = 120
_BOLD_FLAG = 16


def _quiet_pymupdf(pymupdf) -> None:
    """Keep MuPDF's C-level error chatter and the layout-package hint off stdout/stderr:
    the subprocess runner speaks JSON on stdout, and we report problems via warnings."""
    try:
        pymupdf.TOOLS.mupdf_display_errors(False)
    except Exception:  # pragma: no cover
        pass
    hush = getattr(pymupdf, "no_recommend_layout", None)
    if callable(hush):
        hush()


def _join_lines(lines: list[str]) -> str:
    """Join wrapped lines; undo end-of-line hyphenation when the next line continues lowercase."""
    out = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if not out:
            out = line
        elif out.endswith("-") and line[:1].islower():
            out = out[:-1] + line
        else:
            out += " " + line
    return _WS.sub(" ", out).strip()


def _inside(bbox: tuple[float, float, float, float], region: tuple[float, float, float, float]) -> bool:
    cx = (bbox[0] + bbox[2]) / 2
    cy = (bbox[1] + bbox[3]) / 2
    return region[0] <= cx <= region[2] and region[1] <= cy <= region[3]


def _body_font_size(pages_dicts: list[dict]) -> float:
    weights: Counter[float] = Counter()
    for page in pages_dicts:
        for block in page.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text = span.get("text", "")
                    if text.strip():
                        weights[round(float(span.get("size", 0.0)), 1)] += len(text)
    return weights.most_common(1)[0][0] if weights else 0.0


def parse_pdf_bytes(
    data: bytes,
    *,
    sha256: str | None = None,
    source_url: str | None = None,
    final_url: str | None = None,
    extract_tables: bool = True,
    table_backend: TableBackend | None = None,
    min_chars_per_page: int = MIN_CHARS_PER_PAGE,
) -> ParsedDocument:
    """Parse PDF bytes in-process. Raises ParseError for typed failures."""
    import pymupdf

    started = time.perf_counter()
    warnings: list[str] = []
    _quiet_pymupdf(pymupdf)
    if not data.lstrip(b"\xef\xbb\xbf \t\r\n\x00")[:1024].startswith(b"%PDF-") and b"%PDF-" not in data[:1024]:
        raise ParseError("corrupt", "missing %PDF- signature (not a PDF; HTML error page?)")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ParseError("corrupt", f"cannot open PDF: {type(exc).__name__}: {str(exc)[:120]}") from exc

    with doc:
        if doc.is_encrypted and not doc.authenticate(""):
            raise ParseError("corrupt", "encrypted PDF (password required)")
        page_count = doc.page_count
        if page_count == 0:
            raise ParseError("corrupt", "PDF has no pages")
        # MuPDF silently rebuilds damaged files (truncated downloads, bad xref). Keep the
        # text if there is real text; otherwise this is a corrupt file, not a scanned one.
        repaired = bool(getattr(doc, "is_repaired", False))
        if repaired:
            warnings.append("PDF structure was damaged and repaired by MuPDF; content may be incomplete")

        # --- tables first: their regions are excluded from the text pass ---------
        raw_tables: list[RawTable] = []
        backend_name = None
        if extract_tables:
            backend = table_backend or default_table_backend()
            backend_name = backend.name
            try:
                raw_tables = backend.extract(data)
            except Exception as exc:
                warnings.append(f"table extraction failed ({backend.name}): {type(exc).__name__}: {str(exc)[:100]}")
                raw_tables = []
            for t in raw_tables:
                warnings.extend(t.warnings)
            raw_tables = [t for t in raw_tables if t.rows]
        regions: dict[int, list[tuple[float, float, float, float]]] = {}
        for t in raw_tables:
            if t.bbox:
                regions.setdefault(t.page, []).append(t.bbox)

        # --- text pass ---------------------------------------------------------------
        page_dicts: list[dict | None] = []
        for index, page in enumerate(doc, start=1):
            try:
                page_dicts.append(page.get_text("dict", sort=True))
            except Exception as exc:
                page_dicts.append(None)
                warnings.append(f"page {index}: text extraction failed: {type(exc).__name__}")
        body_size = _body_font_size([d for d in page_dicts if d])

        blocks: list[ParsedBlock] = []
        section: str | None = None
        captions_by_page: dict[int, list[str]] = {}
        chars = 0
        pages_with_text = 0
        for index, pdict in enumerate(page_dicts, start=1):
            if not pdict:
                continue
            page_chars = 0
            for block in pdict.get("blocks", []):
                if block.get("type", 0) != 0:
                    continue
                bbox = tuple(block.get("bbox", (0, 0, 0, 0)))
                if any(_inside(bbox, region) for region in regions.get(index, [])):
                    continue                                   # table text is carried by the table
                lines: list[str] = []
                max_size = 0.0
                bold_chars = 0
                total_chars = 0
                for line in block.get("lines", []):
                    spans = line.get("spans", [])
                    lines.append("".join(s.get("text", "") for s in spans))
                    for s in spans:
                        n = len(s.get("text", "").strip())
                        if n:
                            total_chars += n
                            max_size = max(max_size, float(s.get("size", 0.0)))
                            if int(s.get("flags", 0)) & _BOLD_FLAG:
                                bold_chars += n
                text = _join_lines(lines)
                if not text or _PAGE_NUMBER.match(text):
                    continue
                kind = "paragraph"
                if _CAPTION.match(text):
                    kind = "caption"
                    captions_by_page.setdefault(index, []).append(text)
                elif len(text) <= HEADING_MAX_CHARS and not text.endswith((".", ";", ",")) and (
                    (body_size and max_size >= body_size * HEADING_SIZE_RATIO)
                    or (total_chars and bold_chars / total_chars > 0.8)
                ):
                    kind = "heading"
                    section = text
                blocks.append(ParsedBlock(ordinal=len(blocks), kind=kind, text=text, page=index,
                                          section=section if kind != "heading" else None))
                page_chars += len(text)
            chars += page_chars
            if page_chars:
                pages_with_text += 1

        tables: list[ParsedTable] = []
        for t in raw_tables:
            caption = next((c for c in captions_by_page.get(t.page, []) if c.lower().startswith("table")), None)
            # Section = the last heading that appears on or before the table's page.
            heading = next((b.text for b in reversed(blocks) if b.kind == "heading" and (b.page or 0) <= t.page), None)
            tables.append(ParsedTable(ordinal=len(tables), page=t.page, rows=t.rows, caption=caption, section=heading))
            chars += sum(len(c) for row in t.rows for c in row)

        title = (doc.metadata or {}).get("title") or None
        if title:
            title = _WS.sub(" ", title).strip() or None
        if not title:
            first_heading = next((b for b in blocks if b.kind == "heading"), None)
            title = first_heading.text if first_heading else None

    if repaired and chars < min_chars_per_page * page_count:
        raise ParseError("corrupt", f"damaged PDF (repaired by MuPDF) yielded only {chars} chars of text")
    if chars == 0:
        raise ParseError("scanned_no_text", "no extractable text on any page (image-only or empty PDF)")
    if chars < min_chars_per_page * page_count:
        raise ParseError(
            "scanned_no_text",
            f"{chars} chars across {page_count} pages (< {min_chars_per_page}/page): likely scanned or image-only",
        )
    if pages_with_text < page_count:
        warnings.append(f"{page_count - pages_with_text} of {page_count} pages had no extractable text")
    if extract_tables and not tables:
        warnings.append("no tables detected")

    parser = "pymupdf" + (f"+{backend_name}" if backend_name else "")
    return ParsedDocument(
        document_type="pdf", sha256=sha256, source_url=source_url, final_url=final_url, title=title,
        page_count=page_count, blocks=blocks, tables=tables, warnings=warnings, parser=parser,
        parse_ms=(time.perf_counter() - started) * 1000.0, char_count=chars,
    )
