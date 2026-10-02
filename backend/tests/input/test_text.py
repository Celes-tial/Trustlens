"""TextInputAdapter copies the submission and does nothing else."""

from uuid import UUID

from sourceroot.inputs import ExtractedContent, InputArtifact, InputType, TextInputAdapter

CLAIM = "Livestock is responsible for 14.5% of human-caused greenhouse-gas emissions."
ART = UUID("00000000-0000-4000-8000-000000000002")


def _artifact() -> InputArtifact:
    return InputArtifact(
        artifact_id=ART,
        input_type=InputType.TEXT,
        original_text=CLAIM,
        metadata={"origin": "paste"},
        filename=None,
    )


def test_exact_text_metadata_and_no_document():
    content = TextInputAdapter().extract(_artifact())
    assert isinstance(content, ExtractedContent)
    assert content.status == "ok"
    assert content.text == CLAIM
    assert content.artifact_id == ART
    assert content.input_type is InputType.TEXT
    assert content.title is None and content.document is None
    assert content.source_url is None and content.warnings == []
    assert content.metadata == {"origin": "paste"}
    assert content.sections == [] and content.pages == [] and content.tables == []


def test_repeated_extraction_is_deterministic():
    adapter = TextInputAdapter()
    art = _artifact()
    assert adapter.extract(art).model_dump() == adapter.extract(art).model_dump()


def test_url_written_in_the_text_is_recorded_and_not_fetched():
    art = InputArtifact(
        artifact_id=ART,
        input_type=InputType.TEXT,
        original_text="See https://example.org/report.pdf for the 14.5% figure.",
    )
    content = TextInputAdapter().extract(art)
    assert content.extracted_urls == ["https://example.org/report.pdf"]
    assert content.text.startswith("See https://example.org/report.pdf")
