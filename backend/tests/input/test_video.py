"""Video input: container sniff, fake probe/transcript/OCR, no network."""

from __future__ import annotations

import io
import struct
from uuid import UUID

import pytest
from PIL import Image

from sourceroot.config import Settings
from sourceroot.inputs import InputArtifact, InputProcessingError, InputType, extract_input
from sourceroot.inputs.image_services import OCRResult
from sourceroot.inputs.video import sample_timestamps, sniff_container
from sourceroot.inputs.video_services import (
    Keyframe,
    KeyframeSet,
    TranscriptResult,
    TranscriptSegment,
    VideoMediaError,
    VideoProbe,
)
from sourceroot.services.blobstore import sha256_hex

ART = UUID("00000000-0000-4000-8000-000000000008")
LOCALHOST = "http://127.0.0.1/admin"
SETTINGS = Settings()


def _ftyp(brand: bytes = b"isom") -> bytes:
    body = brand + b"\x00\x00\x00\x00" + brand
    return struct.pack(">I", 8 + len(body)) + b"ftyp" + body + b"\x00" * 64


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 4), "red").save(buf, format="PNG")
    return buf.getvalue()


class FakeOCR:
    def __init__(self, result: OCRResult | None = None, error: Exception | None = None):
        self.result = result if result is not None else OCRResult(text="", provider="fake")
        self.error = error
        self.calls = 0

    def extract_text(self, image, data: bytes) -> OCRResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class FakeTranscript:
    def __init__(self, result: TranscriptResult | None = None, error: Exception | None = None):
        self.result = result if result is not None else TranscriptResult(text="", provider="fake")
        self.error = error

    def transcribe(self, data: bytes, probe: VideoProbe) -> TranscriptResult:
        if self.error is not None:
            raise self.error
        return self.result


class FakeMedia:
    def __init__(self, probe: VideoProbe | None = None, frames: list[Keyframe] | None = None,
                 probe_error: Exception | None = None, frame_error: Exception | None = None,
                 frame_warnings: list[str] | None = None):
        self.probe_result = probe or VideoProbe(
            container="mp4", duration_s=20.0, width=320, height=180, frame_rate=25.0,
            video_codec="h264", has_audio=True, audio_codec="aac",
        )
        self.frames = frames if frames is not None else [
            Keyframe(0.4, 10, _png(), 8, 4),
            Keyframe(5.0, 125, _png(), 8, 4),
        ]
        self.probe_error = probe_error
        self.frame_error = frame_error
        self.frame_warnings = frame_warnings or []
        self.asked: list[float] = []

    def probe(self, data: bytes, *, container: str) -> VideoProbe:
        if self.probe_error is not None:
            raise self.probe_error
        return self.probe_result.model_copy(update={"container": container})

    def extract_keyframes(self, data: bytes, *, timestamps: list[float], container: str) -> KeyframeSet:
        self.asked = list(timestamps)
        if self.frame_error is not None:
            raise self.frame_error
        return KeyframeSet(frames=list(self.frames), warnings=list(self.frame_warnings))


def _extract(payload: bytes, *, media: FakeMedia | None = None, ocr: FakeOCR | None = None,
             transcription: FakeTranscript | None = None, settings: Settings = SETTINGS, **kwargs):
    return extract_input(
        InputArtifact(artifact_id=ART, input_type=InputType.VIDEO, payload=payload, **kwargs),
        media=media or FakeMedia(),
        ocr=ocr or FakeOCR(),
        transcription=transcription or FakeTranscript(),
        settings=settings,
    )


def test_mp4_mov_and_webm_headers_are_recognized_and_pdf_is_not():
    assert sniff_container(_ftyp(b"isom")) == "mp4"
    assert sniff_container(_ftyp(b"qt  ")) == "mov"
    assert sniff_container(b"\x1a\x45\xdf\xa3" + b"\x00" * 16) == "webm"
    assert sniff_container(b"%PDF-1.7 not a video") is None


def test_declared_mime_and_extension_do_not_make_a_pdf_a_video():
    with pytest.raises(InputProcessingError) as caught:
        _extract(b"%PDF-1.7 not a video", filename="clip.mp4", mime_type="video/mp4")
    assert caught.value.kind == "parse"
    assert "unsupported" in str(caught.value)


def test_empty_oversized_and_unreadable_are_fatal():
    with pytest.raises(InputProcessingError) as caught:
        _extract(b"")
    assert caught.value.kind == "invalid"
    with pytest.raises(InputProcessingError) as caught:
        extract_input(InputArtifact(input_type=InputType.VIDEO, filename="clip.mp4"), settings=SETTINGS)
    assert caught.value.kind == "invalid"

    with pytest.raises(InputProcessingError) as caught:
        _extract(_ftyp(), settings=Settings(video_max_bytes=20))
    assert "limit" in str(caught.value)

    with pytest.raises(InputProcessingError) as caught:
        _extract(_ftyp(), media=FakeMedia(probe_error=VideoMediaError("file has no video stream")))
    assert caught.value.kind == "parse"
    assert "no video stream" in str(caught.value)

    with pytest.raises(InputProcessingError) as caught:
        _extract(_ftyp(), media=FakeMedia(probe=VideoProbe(container="mp4", duration_s=9999, has_audio=True)))
    assert "duration" in str(caught.value)


def test_metadata_hash_and_sampling_are_preserved():
    payload = _ftyp()
    media = FakeMedia()
    content = _extract(payload, media=media, metadata={"batch": "v"})
    assert content.status == "ok" and content.input_type is InputType.VIDEO
    assert content.mime_type == "video/mp4"
    assert content.metadata["video"] == {
        "container": "mp4",
        "duration_s": 20.0,
        "width": 320,
        "height": 180,
        "frame_rate": 25.0,
        "video_codec": "h264",
        "has_audio": True,
        "audio_codec": "aac",
    }
    assert content.sha256 == sha256_hex(payload) == content.metadata["sha256"]
    assert _extract(payload + b"\x01", media=FakeMedia()).sha256 != content.sha256
    assert media.asked == sample_timestamps(20.0, count=5)
    assert media.asked[0] == 0.4 and media.asked[2] == 10.0
    assert len(media.asked) == 5
    assert len(content.metadata["keyframes"]) == 2
    assert content.metadata["keyframes"][0]["timestamp_s"] == 0.4
    assert content.metadata["keyframes"][0]["frame_index"] == 10
    assert content.metadata["batch"] == "v"
    assert "no audio" not in " ".join(content.warnings)


def test_silent_video_and_partial_keyframes_still_succeed():
    silent = VideoProbe(container="mp4", duration_s=8, width=16, height=16, frame_rate=10,
                        video_codec="vp9", has_audio=False)
    media = FakeMedia(probe=silent, frames=[Keyframe(0.16, 1, _png(), 8, 4)],
                      frame_warnings=["keyframe at 6.000s was not a PNG"])
    content = _extract(b"\x1a\x45\xdf\xa3" + b"\x00" * 20, media=media)
    assert content.metadata["video"]["has_audio"] is False
    assert content.metadata["video"]["container"] == "webm"
    assert content.mime_type == "video/webm"
    assert any("no audio" in warning for warning in content.warnings)
    assert any("not a PNG" in warning for warning in content.warnings)
    assert len(content.metadata["keyframes"]) == 1

    failed_frames = _extract(_ftyp(), media=FakeMedia(frame_error=VideoMediaError("ffmpeg missing", fatal=False)))
    assert failed_frames.status == "ok"
    assert failed_frames.metadata["keyframes"] == []
    assert any("keyframe extraction failed" in warning for warning in failed_frames.warnings)


def test_transcript_segments_are_kept_and_failures_invent_nothing():
    transcript = FakeTranscript(TranscriptResult(
        text="Livestock accounts for 14.5 percent.",
        language="en",
        confidence=0.8,
        provider="fake",
        segments=[
            TranscriptSegment(start_seconds=12.0, end_seconds=18.5, text="Livestock accounts for 14.5 percent."),
        ],
    ))
    content = _extract(_ftyp(), transcription=transcript, ocr=FakeOCR())
    assert content.text == "Livestock accounts for 14.5 percent."
    assert content.language == "en"
    assert content.metadata["transcript_segments"] == [{
        "start_seconds": 12.0,
        "end_seconds": 18.5,
        "text": "Livestock accounts for 14.5 percent.",
    }]
    assert content.metadata["transcript"]["provider"] == "fake"

    empty = _extract(_ftyp(), transcription=FakeTranscript(TranscriptResult(
        text="", warnings=["Transcription is not configured"], provider="unavailable",
    )))
    assert empty.text == ""
    assert "Transcription is not configured" in empty.warnings
    assert empty.metadata["transcript_segments"] == []

    broken = _extract(_ftyp(), transcription=FakeTranscript(error=RuntimeError("model missing")))
    assert broken.text == ""
    assert any("transcription failed" in warning for warning in broken.warnings)
    assert broken.sha256


def test_keyframe_ocr_keeps_timestamp_and_does_not_fetch_urls(monkeypatch):
    def explode(*_args, **_kwargs):
        raise AssertionError("video extraction must not touch the network")

    monkeypatch.setattr("sourceroot.services.fetch.Fetcher.fetch", explode)
    monkeypatch.setattr("sourceroot.services.urlsafe.validate_url", explode)
    monkeypatch.setattr("sourceroot.services.urlsafe.default_resolver", explode)
    ocr = FakeOCR(OCRResult(text=f"see {LOCALHOST}", provider="fake"))
    transcript = FakeTranscript(TranscriptResult(
        text=f"go to {LOCALHOST} now",
        provider="fake",
        segments=[TranscriptSegment(start_seconds=1, end_seconds=2, text=f"go to {LOCALHOST} now")],
    ))
    content = _extract(_ftyp(), ocr=ocr, transcription=transcript)
    assert content.extracted_urls == [LOCALHOST]
    assert content.metadata["keyframe_ocr"][0]["text"] == f"see {LOCALHOST}"
    assert content.metadata["keyframe_ocr"][0]["timestamp_s"] == 0.4
    assert ocr.calls == 2

    failed = _extract(_ftyp(), ocr=FakeOCR(error=RuntimeError("ocr down")), transcription=FakeTranscript())
    assert failed.status == "ok"
    assert all(row["text"] == "" for row in failed.metadata["keyframe_ocr"])
    assert any("OCR failed" in warning for warning in failed.warnings)


def test_blob_path_routes_through_the_video_adapter(tmp_path):
    path = tmp_path / "clip.bin"
    payload = _ftyp(b"qt  ")
    path.write_bytes(payload)
    content = extract_input(
        InputArtifact(artifact_id=ART, input_type=InputType.VIDEO, filename="clip.mp4", blob_path=str(path)),
        media=FakeMedia(),
        ocr=FakeOCR(),
        transcription=FakeTranscript(TranscriptResult(text="from disk", provider="fake")),
        settings=SETTINGS,
    )
    assert content.text == "from disk"
    assert content.mime_type == "video/quicktime"
    assert content.sha256 == sha256_hex(payload)
