"""DocumentInputAdapter parses local PDF and HTML with the existing parsers."""

from pathlib import Path
from uuid import UUID

import pytest

from sourceroot.inputs import DocumentInputAdapter, InputArtifact, InputProcessingError, InputType

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "documents"
ART = UUID("00000000-0000-4000-8000-000000000005")


def _doc(**kwargs) -> InputArtifact:
    return InputArtifact(artifact_id=ART, input_type=InputType.DOCUMENT, metadata={"upload": "1"}, **kwargs)


def test_pdf_payload_keeps_pages_tables_and_filename():
    content = DocumentInputAdapter(isolate=False).extract(_doc(
        filename="report_with_tables.pdf",
        mime_type="application/pdf",
        payload=(FIX / "report_with_tables.pdf").read_bytes(),
    ))
    assert content.status == "ok"
    assert content.filename == "report_with_tables.pdf"
    assert content.mime_type == "application/pdf"
    assert content.metadata == {"upload": "1"}
    assert content.document is not None and content.document.document_type == "pdf"
    assert content.document.page_count and content.document.page_count >= 1
    assert content.pages
    assert content.tables
    assert content.tables[0].page is not None
    assert content.tables[0].rows
    assert any(block.kind == "heading" for block in content.sections)
    assert content.text


def test_html_payload_keeps_sections_and_drops_script_noise():
    content = DocumentInputAdapter(isolate=False).extract(_doc(
        filename="article_clean.html",
        mime_type="text/html",
        payload=(FIX / "article_clean.html").read_bytes(),
    ))
    assert content.document is not None and content.document.document_type == "html"
    assert content.title and "Fibre intake" in content.title
    assert any(block.kind == "heading" and block.section is None for block in content.sections)
    assert any(block.section for block in content.sections)
    assert "14.5%" in content.text
    assert "TRACKING_TOKEN_123" not in content.text


def test_html_blob_path_is_parsed_without_using_the_filename_as_a_path(tmp_path):
    blob = tmp_path / "stored.html"
    blob.write_bytes((FIX / "article_clean.html").read_bytes())
    content = DocumentInputAdapter(isolate=False).extract(_doc(
        filename="not-the-path.html",
        mime_type="text/html",
        blob_path=str(blob),
    ))
    assert "14.5%" in content.text
    assert content.filename == "not-the-path.html"


def test_corrupt_pdf_and_unsupported_type_and_missing_blob_are_typed(tmp_path):
    adapter = DocumentInputAdapter(isolate=False)
    with pytest.raises(InputProcessingError) as caught:
        adapter.extract(_doc(
            filename="corrupt.pdf",
            mime_type="application/pdf",
            payload=(FIX / "corrupt_truncated.pdf").read_bytes(),
        ))
    assert caught.value.kind == "parse"
    assert caught.value.reason_code == "source_parse_failed:corrupt"
    assert caught.value.parse_failure is not None

    with pytest.raises(InputProcessingError) as caught:
        adapter.extract(_doc(filename="notes.txt", mime_type="text/plain", payload=b"hello"))
    assert caught.value.reason_code == "source_parse_failed:unsupported_format"

    missing = tmp_path / "gone.pdf"
    with pytest.raises(InputProcessingError) as caught:
        adapter.extract(_doc(filename="gone.pdf", blob_path=str(missing)))
    assert caught.value.kind == "parse"
    assert caught.value.reason_code == "source_parse_failed:corrupt"
