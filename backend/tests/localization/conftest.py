"""Shared builders for localization tests. No network."""

from __future__ import annotations

from pathlib import Path

import pytest

from sourceroot.contracts import ClaimTarget
from sourceroot.numbers import normalize_number
from sourceroot.parsing.models import ParsedBlock, ParsedDocument, ParsedTable

DOC_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "documents"


def target(
    number: str = "14.5%",
    phenomenon: str = "livestock greenhouse gas emissions",
    population: str | None = "human-caused emissions",
    **kw,
) -> ClaimTarget:
    nv = normalize_number(number)
    assert nv is not None, number
    return ClaimTarget(number=nv, phenomenon=phenomenon, population=population, **kw)


def parsed_doc(
    blocks: list[tuple[str, str]] | None = None,
    tables: list[dict] | None = None,
    *,
    sha256: str | None = "a" * 64,
    title: str | None = None,
) -> ParsedDocument:
    """Inline ParsedDocument. A heading sets the section of the blocks that follow."""
    parsed_blocks: list[ParsedBlock] = []
    section: str | None = None
    for i, (kind, text) in enumerate(blocks or []):
        parsed_blocks.append(ParsedBlock(ordinal=i, kind=kind, text=text, page=1, section=section))
        if kind == "heading":
            section = text
    parsed_tables = [
        ParsedTable(
            ordinal=i,
            rows=t["rows"],
            caption=t.get("caption"),
            page=t.get("page", 1),
            section=t.get("section"),
        )
        for i, t in enumerate(tables or [])
    ]
    chars = sum(len(b.text) for b in parsed_blocks) + sum(
        len(c) for t in parsed_tables for r in t.rows for c in r
    )
    return ParsedDocument(
        document_type="pdf",
        sha256=sha256,
        title=title,
        blocks=parsed_blocks,
        tables=parsed_tables,
        parser="synthetic",
        char_count=chars,
    )


@pytest.fixture(scope="session")
def academic_pdf() -> bytes:
    return (DOC_FIXTURES / "academic_paper.pdf").read_bytes()


@pytest.fixture(scope="session")
def report_pdf() -> bytes:
    return (DOC_FIXTURES / "report_with_tables.pdf").read_bytes()


@pytest.fixture(scope="session")
def multipage_pdf() -> bytes:
    return (DOC_FIXTURES / "multipage_stats.pdf").read_bytes()
