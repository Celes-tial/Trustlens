"""One conversion path from ParsedDocument to ExtractedContent."""

from uuid import UUID

from sourceroot.inputs import InputArtifact, InputType, parsed_document_to_extracted_content
from sourceroot.parsing.models import ParsedBlock, ParsedDocument, ParsedTable

ART = UUID("00000000-0000-4000-8000-000000000003")


def _document() -> ParsedDocument:
    return ParsedDocument(
        document_type="html",
        sha256="a" * 64,
        source_url="https://cdn.example.org/copy",
        final_url="https://example.org/paper",
        title="Livestock emissions",
        page_count=4,
        blocks=[
            ParsedBlock(ordinal=0, kind="heading", text="Results", page=2, section=None),
            ParsedBlock(ordinal=1, kind="paragraph", text="Livestock accounts for 14.5%.", page=2, section="Results"),
        ],
        tables=[
            ParsedTable(ordinal=0, page=3, section="Results", rows=[["Gas", "Share"], ["CH4", "14.5%"]], caption="Table 1"),
        ],
        warnings=["soft warning"],
        parser="test",
        char_count=10,
    )


def test_structure_warnings_and_source_url_survive():
    art = InputArtifact(
        artifact_id=ART,
        input_type=InputType.DOCUMENT,
        payload=b"<html></html>",
        filename="paper.html",
        mime_type="text/html",
        metadata={"batch": "1"},
        source_url="https://example.org/submitted",
    )
    content = parsed_document_to_extracted_content(
        _document(),
        art,
        source_url=art.source_url,
        final_url="https://example.org/paper",
        redirect_chain=["https://example.org/submitted", "https://example.org/paper"],
        sha256="b" * 64,
    )
    assert content.status == "ok"
    assert content.artifact_id == ART
    assert content.title == "Livestock emissions"
    assert "14.5%" in content.text and "CH4" in content.text
    assert content.source_url == "https://example.org/submitted"
    assert content.final_url == "https://example.org/paper"
    assert content.redirect_chain == ["https://example.org/submitted", "https://example.org/paper"]
    assert content.warnings == ["soft warning"]
    assert content.sha256 == "b" * 64
    assert content.filename == "paper.html"
    assert content.metadata == {"batch": "1"}
    assert [b.page for b in content.sections] == [2, 2]
    assert content.sections[1].section == "Results"
    assert content.pages == [2, 3]
    assert content.tables[0].caption == "Table 1"
    assert content.tables[0].rows[1] == ["CH4", "14.5%"]
    assert content.document is not None and content.document.parser == "test"
    assert content.extracted_urls == []
