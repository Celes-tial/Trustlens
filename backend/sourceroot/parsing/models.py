"""Parsed-document models: the output of parsing, the input of (future) passage chunking.

Kept deliberately small. Positional information is enough for the next stage to
tie a passage back to page / section / table / row:

    ParsedBlock  — one paragraph, heading, list item or caption with page + section
    ParsedTable  — rows of cell text with page + ordinal (row index = position)
    ParsedDocument — blocks + tables + warnings + provenance (hash, urls, parser, timing)
    ParseFailure — typed failure with a frozen-registry reason code

These are internal to the parsing stage; contracts.py is untouched.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from sourceroot.reason_codes import is_valid_reason_code

DocumentType = Literal["pdf", "html"]
BlockKind = Literal["paragraph", "heading", "list_item", "caption"]

# A page with fewer extracted characters than this is treated as image-only/scanned.
# From the pre-implementation review: `chars_per_page < 200 -> scanned_no_text`.
MIN_CHARS_PER_PAGE = 200
# HTML needs at least this much body text to count as meaningful content.
MIN_HTML_CHARS = 120


class ParsedBlock(BaseModel):
    ordinal: int
    kind: BlockKind = "paragraph"
    text: str
    page: int | None = None          # 1-based PDF page; None for HTML
    section: str | None = None       # nearest preceding heading text, if any


class ParsedTable(BaseModel):
    ordinal: int
    page: int | None = None
    section: str | None = None
    rows: list[list[str]]            # rows[r][c]; header row (if any) is rows[0]
    caption: str | None = None

    @property
    def row_texts(self) -> list[str]:
        return [" | ".join(cell for cell in row if cell) for row in self.rows]


class ParsedDocument(BaseModel):
    document_type: DocumentType
    sha256: str | None = None
    source_url: str | None = None
    final_url: str | None = None
    title: str | None = None
    page_count: int | None = None    # PDFs only
    blocks: list[ParsedBlock] = Field(default_factory=list)
    tables: list[ParsedTable] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    parser: str                      # e.g. "pymupdf", "pymupdf+find_tables", "readability+bs4"
    parse_ms: float | None = None
    char_count: int = 0              # characters of block text + table cell text

    def full_text(self) -> str:
        """Blocks in order then table rows — a development/inspection helper, not a passage."""
        parts = [b.text for b in self.blocks]
        for table in self.tables:
            parts.extend(table.row_texts)
        return "\n".join(parts)

    def contains(self, needle: str) -> bool:
        return needle in self.full_text()


class ParseFailure(BaseModel):
    reason_code: str                 # source_parse_failed:<suffix>
    detail: str                      # specific cause, e.g. "encrypted", "timeout after 60s"
    parser: str
    document_type: DocumentType | None = None
    warnings: list[str] = Field(default_factory=list)
    parse_ms: float | None = None

    @field_validator("reason_code")
    @classmethod
    def _known(cls, code: str) -> str:
        if not (code.startswith("source_parse_failed:") and is_valid_reason_code(code)):
            raise ValueError(f"parse failures must use source_parse_failed:<suffix>; got {code!r}")
        return code


class ParseError(RuntimeError):
    """Raised inside parsers; converted to ParseFailure at the parse() boundary."""

    def __init__(self, suffix: Literal["scanned_no_text", "corrupt", "unsupported_format"], detail: str):
        super().__init__(f"{suffix}: {detail}")
        self.suffix = suffix
        self.detail = detail


ParseOutcome = ParsedDocument | ParseFailure
