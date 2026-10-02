"""InputArtifact accepts the five input types and rejects incomplete ones."""

from datetime import datetime, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from sourceroot.inputs import InputArtifact, InputType

ART = UUID("00000000-0000-4000-8000-000000000001")


def test_valid_text_keeps_exact_string_and_metadata():
    created = datetime(2026, 10, 1, tzinfo=timezone.utc)
    art = InputArtifact(
        artifact_id=ART,
        input_type=InputType.TEXT,
        original_text="  Livestock is responsible for 14.5%.  ",
        metadata={"origin": "paste"},
        created_at=created,
    )
    assert art.original_text == "  Livestock is responsible for 14.5%.  "
    assert art.metadata == {"origin": "paste"}
    assert art.created_at == created
    assert art.source_url is None and art.payload is None


def test_empty_and_whitespace_text_are_rejected():
    with pytest.raises(ValidationError, match="original_text"):
        InputArtifact(input_type=InputType.TEXT, original_text="")
    with pytest.raises(ValidationError, match="original_text"):
        InputArtifact(input_type=InputType.TEXT, original_text=" \n\t ")
    with pytest.raises(ValidationError, match="original_text"):
        InputArtifact(input_type=InputType.TEXT)


def test_valid_url_and_missing_url():
    art = InputArtifact(input_type=InputType.URL, source_url="https://example.org/a")
    assert art.source_url == "https://example.org/a"
    assert art.original_text is None
    with pytest.raises(ValidationError, match="source_url"):
        InputArtifact(input_type=InputType.URL)
    with pytest.raises(ValidationError, match="source_url"):
        InputArtifact(input_type=InputType.URL, source_url="  ")


def test_valid_document_payload_or_blob_and_missing_both():
    art = InputArtifact(
        input_type=InputType.DOCUMENT,
        filename="note.pdf",
        mime_type="application/pdf",
        payload=b"%PDF-1.7",
    )
    assert art.payload == b"%PDF-1.7" and art.filename == "note.pdf"
    path = InputArtifact(input_type=InputType.DOCUMENT, blob_path="data/blobs/abc.pdf")
    assert path.blob_path == "data/blobs/abc.pdf" and path.payload is None
    with pytest.raises(ValidationError, match="blob_path or payload"):
        InputArtifact(input_type=InputType.DOCUMENT, filename="note.pdf")


def test_image_and_video_are_structurally_accepted():
    image = InputArtifact(input_type=InputType.IMAGE, filename="shot.png", mime_type="image/png")
    video = InputArtifact(input_type=InputType.VIDEO, filename="clip.mp4", mime_type="video/mp4")
    assert image.input_type is InputType.IMAGE
    assert video.input_type is InputType.VIDEO
    assert image.payload is None and video.original_text is None
