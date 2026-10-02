"""extract_input routes by InputType and does not invent image or video support."""

from pathlib import Path
from uuid import UUID

import pytest

from sourceroot.inputs import InputArtifact, InputProcessingError, InputType, extract_input
from tests.fakes import fake_fetcher, html_response

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "documents"
HTML = (FIX / "article_clean.html").read_bytes()
ART = UUID("00000000-0000-4000-8000-000000000006")


def test_text_url_and_document_route_to_their_adapters(tmp_path):
    text = extract_input(InputArtifact(
        artifact_id=ART, input_type=InputType.TEXT, original_text="One exact sentence.",
    ))
    assert text.input_type is InputType.TEXT and text.text == "One exact sentence."

    url = "https://example.org/article"
    fetcher, transport = fake_fetcher({url: html_response(HTML)}, blob_dir=tmp_path)
    page = extract_input(
        InputArtifact(artifact_id=ART, input_type=InputType.URL, source_url=url),
        fetcher=fetcher,
        isolate=False,
    )
    assert page.input_type is InputType.URL and "14.5%" in page.text
    assert transport.calls == [url]

    doc = extract_input(InputArtifact(
        artifact_id=ART,
        input_type=InputType.DOCUMENT,
        filename="article_clean.html",
        mime_type="text/html",
        payload=HTML,
    ), isolate=False)
    assert doc.input_type is InputType.DOCUMENT and "14.5%" in doc.text


def test_url_without_a_fetcher_does_not_open_the_network():
    art = InputArtifact(input_type=InputType.URL, source_url="https://example.org/a")
    with pytest.raises(InputProcessingError) as caught:
        extract_input(art)
    assert caught.value.kind == "invalid"


def test_video_without_bytes_is_rejected_by_the_video_adapter():
    art = InputArtifact(input_type=InputType.VIDEO, filename="clip.mp4", mime_type="video/mp4")
    with pytest.raises(InputProcessingError) as caught:
        extract_input(art)
    assert caught.value.kind == "invalid"
    assert "payload" in str(caught.value)


def test_image_without_bytes_is_rejected_by_the_image_adapter():
    art = InputArtifact(input_type=InputType.IMAGE, filename="shot.png", mime_type="image/png")
    with pytest.raises(InputProcessingError) as caught:
        extract_input(art)
    assert caught.value.kind == "invalid"
    assert "payload" in str(caught.value)
