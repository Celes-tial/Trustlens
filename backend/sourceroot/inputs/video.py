"""TrustLens video input.

Sniff the container, ask a media service for metadata and a few frames, then
optionally transcribe and OCR those frames. URLs found in either text are
recorded and never fetched.
"""

from __future__ import annotations

import io
from typing import Any

from PIL import Image

from sourceroot.config import Settings, load_settings
from sourceroot.inputs.convert import urls_in_text
from sourceroot.inputs.image_services import OCRResult, OCRService, UnavailableOCRService
from sourceroot.inputs.models import ExtractedContent, InputArtifact, InputProcessingError, InputType
from sourceroot.inputs.video_services import (
    FFmpegVideoMediaService,
    Keyframe,
    TranscriptResult,
    TranscriptionService,
    UnavailableTranscriptionService,
    VideoMediaError,
    VideoMediaService,
    VideoProbe,
)
from sourceroot.services.blobstore import sha256_hex

# Fractions of the duration. Five samples, never every frame.
_SAMPLE_FRACTIONS = (0.02, 0.25, 0.50, 0.75, 0.98)
_MOV_BRANDS = frozenset({b"qt  ", b"mov "})


def sniff_container(data: bytes) -> str | None:
    """mp4, mov, or webm from the file header. None if it is not one of those."""
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "mov" if data[8:12] in _MOV_BRANDS else "mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    return None


def sample_timestamps(duration_s: float, *, count: int) -> list[float]:
    """Beginning, quarters, and near the end. Stable for a given duration."""
    count = max(1, count)
    if duration_s <= 0:
        return [0.0]
    fracs = _SAMPLE_FRACTIONS[:count]
    stamps: list[float] = []
    for frac in fracs:
        stamp = round(min(duration_s * frac, max(duration_s - 0.05, 0.0)), 3)
        if not stamps or stamp != stamps[-1]:
            stamps.append(stamp)
    return stamps or [0.0]


def _video_bytes(artifact: InputArtifact) -> bytes:
    if artifact.payload is not None:
        data = artifact.payload
    elif artifact.blob_path:
        try:
            with open(artifact.blob_path, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            raise InputProcessingError("invalid", f"cannot read video: {exc}") from exc
    else:
        raise InputProcessingError("invalid", "VIDEO input requires payload or blob_path")
    if not data:
        raise InputProcessingError("invalid", "VIDEO payload is empty")
    return data


def _dedupe(items: list[str]) -> list[str]:
    found: list[str] = []
    for item in items:
        if item and item not in found:
            found.append(item)
    return found


class VideoInputAdapter:
    """Video bytes to ExtractedContent. Media, OCR, and transcription are injected."""

    def __init__(
        self,
        *,
        media: VideoMediaService | None = None,
        ocr: OCRService | None = None,
        transcription: TranscriptionService | None = None,
        settings: Settings | None = None,
    ):
        self.settings = settings or load_settings()
        self.media: VideoMediaService = media or FFmpegVideoMediaService(self.settings)
        self.ocr: OCRService = ocr or UnavailableOCRService()
        self.transcription: TranscriptionService = transcription or UnavailableTranscriptionService()

    def supports(self, artifact: InputArtifact) -> bool:
        return artifact.input_type is InputType.VIDEO

    def extract(self, artifact: InputArtifact) -> ExtractedContent:
        if not self.supports(artifact):
            raise InputProcessingError("invalid", f"{artifact.input_type.value} is not a video")
        data = _video_bytes(artifact)
        if len(data) > self.settings.video_max_bytes:
            raise InputProcessingError(
                "invalid",
                f"video is {len(data)} bytes; limit is {self.settings.video_max_bytes}",
            )
        container = sniff_container(data)
        if container is None:
            raise InputProcessingError("parse", "unsupported or unrecognized video container")
        try:
            probe = self.media.probe(data, container=container)
        except VideoMediaError as exc:
            raise InputProcessingError("parse", str(exc)) from exc
        if probe.duration_s is not None and probe.duration_s > self.settings.video_max_duration_s:
            raise InputProcessingError(
                "parse",
                f"video duration {probe.duration_s}s exceeds {self.settings.video_max_duration_s}s",
            )

        warnings: list[str] = []
        if not probe.has_audio:
            warnings.append("video has no audio stream")
        timestamps = sample_timestamps(probe.duration_s or 0.0, count=self.settings.video_max_keyframes)
        frames, frame_warnings = self._frames(data, timestamps, container)
        warnings.extend(frame_warnings)
        ocr_rows, ocr_warnings = self._ocr_frames(frames)
        warnings.extend(ocr_warnings)
        transcript, transcript_warnings = self._transcribe(data, probe)
        warnings.extend(transcript_warnings)

        digest = sha256_hex(data)
        ocr_text = "\n".join(row["text"] for row in ocr_rows if row["text"])
        metadata: dict[str, Any] = dict(artifact.metadata)
        metadata.update({
            "sha256": digest,
            "video": {
                "container": probe.container,
                "duration_s": probe.duration_s,
                "width": probe.width,
                "height": probe.height,
                "frame_rate": probe.frame_rate,
                "video_codec": probe.video_codec,
                "has_audio": probe.has_audio,
                "audio_codec": probe.audio_codec,
            },
            "keyframes": [
                {
                    "timestamp_s": frame.timestamp_s,
                    "frame_index": frame.frame_index,
                    "width": frame.width,
                    "height": frame.height,
                    "sha256": sha256_hex(frame.image_bytes),
                }
                for frame in frames
            ],
            "keyframe_ocr": ocr_rows,
            "transcript": {
                "provider": transcript.provider,
                "language": transcript.language,
                "confidence": transcript.confidence,
            },
            "transcript_segments": [segment.model_dump() for segment in transcript.segments],
        })
        if artifact.mime_type:
            metadata["declared_mime_type"] = artifact.mime_type
        return ExtractedContent(
            artifact_id=artifact.artifact_id,
            input_type=InputType.VIDEO,
            title=None,
            text=transcript.text,
            source_url=None,
            language=transcript.language,
            document=None,
            extracted_urls=_dedupe(urls_in_text(transcript.text) + urls_in_text(ocr_text)),
            warnings=_dedupe(warnings),
            metadata=metadata,
            filename=artifact.filename,
            mime_type={"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"}.get(container),
            sha256=digest,
            status="ok",
        )

    def _frames(self, data: bytes, timestamps: list[float], container: str) -> tuple[list[Keyframe], list[str]]:
        try:
            extracted = self.media.extract_keyframes(data, timestamps=timestamps, container=container)
        except VideoMediaError as exc:
            return [], [f"keyframe extraction failed: {exc}"]
        except Exception as exc:
            return [], [f"keyframe extraction failed: {exc}"]
        return list(extracted.frames), list(extracted.warnings)

    def _ocr_frames(self, frames: list[Keyframe]) -> tuple[list[dict[str, Any]], list[str]]:
        rows: list[dict[str, Any]] = []
        warnings: list[str] = []
        for frame in frames:
            try:
                image = Image.open(io.BytesIO(frame.image_bytes))
                image.load()
                result = self.ocr.extract_text(image, frame.image_bytes)
            except Exception as exc:
                warnings.append(f"OCR failed at {frame.timestamp_s:.3f}s: {exc}")
                rows.append({"timestamp_s": frame.timestamp_s, "text": "", "provider": "error"})
                continue
            if not isinstance(result, OCRResult):
                warnings.append(f"OCR returned an unexpected result at {frame.timestamp_s:.3f}s")
                rows.append({"timestamp_s": frame.timestamp_s, "text": "", "provider": "error"})
                continue
            warnings.extend(result.warnings)
            rows.append({
                "timestamp_s": frame.timestamp_s,
                "text": result.text,
                "provider": result.provider,
                "confidence": result.confidence,
            })
        return rows, _dedupe(warnings)

    def _transcribe(self, data: bytes, probe: VideoProbe) -> tuple[TranscriptResult, list[str]]:
        try:
            result = self.transcription.transcribe(data, probe)
        except Exception as exc:
            return TranscriptResult(text="", provider="error", warnings=[]), [f"transcription failed: {exc}"]
        if not isinstance(result, TranscriptResult):
            return TranscriptResult(text="", provider="error"), ["transcription returned an unexpected result"]
        return result, list(result.warnings)
