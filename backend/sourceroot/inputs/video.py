"""TrustLens video input.

Sniff the container, ask a media service for metadata and a few frames, then
optionally transcribe and OCR those frames. URLs found in either text are
recorded and never fetched.
"""

from __future__ import annotations

import io
import time
from typing import Any

from PIL import Image

from sourceroot.config import Settings, load_settings
from sourceroot.inputs.asr_guard import GuardSummary, GuardThresholds, assess_segments, usable_segments
from sourceroot.inputs.capabilities import (
    FAILED,
    MEDIA_INVALID,
    MEDIA_TOOL_UNAVAILABLE,
    MEDIA_UNSUPPORTED,
    NOT_APPLICABLE,
    OK,
    UNAVAILABLE,
    UNSUPPORTED_LANGUAGE,
)
from sourceroot.inputs.convert import urls_in_text
from sourceroot.inputs.image_services import (
    OCRResult,
    OCRService,
    QRDecoder,
    UnavailableOCRService,
    UnavailableQRDecoder,
)
from sourceroot.inputs.media_timeline import build_timeline
from sourceroot.inputs.models import ExtractedContent, InputArtifact, InputProcessingError, InputType
from sourceroot.inputs.ocr_text import (
    OcrObservation,
    OcrThresholds,
    build_segments,
    claim_text as ocr_claim_text,
    result_lines,
)
from sourceroot.inputs.transcript import (
    LOW_CONFIDENCE,
    clean_segments,
    compose_text,
    same_words,
    weighted_confidence,
)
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

_MOV_BRANDS = frozenset({b"qt  ", b"mov "})


def sniff_container(data: bytes) -> str | None:
    """mp4, mov, or webm from the file header. None if it is not one of those."""
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "mov" if data[8:12] in _MOV_BRANDS else "mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    return None


def sample_timestamps(duration_s: float, *, count: int, margin_s: float = 0.05) -> list[float]:
    """``count`` evenly spaced times, each in the middle of its own slice of the video.

    Deterministic for a given duration. Never every frame, and never closer to the end than
    ``margin_s``: the last picture of a stream starts before the stream's reported length, and a time
    after it has no frame to read (the cause of the old "keyframe ... was not a PNG" warning).
    """
    count = max(1, count)
    if duration_s <= 0:
        return [0.0]
    last = max(duration_s - max(margin_s, 0.0), 0.0)
    stamps: list[float] = []
    for index in range(count):
        stamp = round(min(duration_s * (index + 0.5) / count, last), 3)
        if not stamps or stamp != stamps[-1]:
            stamps.append(stamp)
    return stamps or [0.0]


def frame_count_for(duration_s: float, *, max_frames: int, min_interval_s: float) -> int:
    """Frames worth reading: no more than ``max_frames``, and no closer together than ``min_interval_s``."""
    if duration_s <= 0 or min_interval_s <= 0:
        return max(1, max_frames)
    return max(1, min(max_frames, int(duration_s // min_interval_s)))


_SIGNATURE_SIDE = 128


def _signature(image: Image.Image) -> bytes:
    """A small grey picture of the frame, to tell whether it still shows what the last read frame showed."""
    return image.convert("L").resize((_SIGNATURE_SIDE, _SIGNATURE_SIDE), Image.Resampling.BILINEAR).tobytes()


def _unchanged(a: bytes, b: bytes) -> bool:
    """True only when nothing on screen changed. One changed digit is enough to say it did (it is a few dozen
    cells at this size), because "500" turning into "50" is exactly the change that must not be skipped."""
    if len(a) != len(b) or not a:
        return False
    total = strong = 0
    for x, y in zip(a, b):
        diff = abs(x - y)
        total += diff
        if diff > 20:
            strong += 1
    return total / len(a) < 0.5 and strong / len(a) < 0.0005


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
        raise InputProcessingError("invalid", "VIDEO payload is empty", code=MEDIA_INVALID)
    return data


def _compose_text(transcript: str, ocr_lines: list[str]) -> tuple[str, list[str]]:
    """Transcript, then the distinct on-screen lines the OCR guard trusts. Only text a capability produced.

    With no OCR text the result is the transcript, unchanged. Nothing is generated here.
    """
    # A caption that repeats the words that are said is not a second statement. It is dropped here by literal
    # word overlap (same_words), so the same sentence is never offered to claim discovery twice. Its segment
    # stays in `ocr_segments`/`media_segments`, so speech/screen fusion still sees that it was on screen.
    lines = _dedupe([
        line.strip()
        for raw in ocr_lines
        for line in str(raw or "").splitlines()
        if line.strip() and line.strip() not in transcript
        and not (transcript.strip() and same_words(line, transcript))
    ])
    sources: list[str] = []
    if transcript.strip():
        sources.append("transcript")
    if lines:
        sources.append("keyframe_ocr")
    if not lines:
        return transcript, sources
    ocr_block = "\n".join(lines)
    return (f"{transcript}\n{ocr_block}" if transcript.strip() else ocr_block), sources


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
        qr: QRDecoder | None = None,
    ):
        self.settings = settings or load_settings()
        # Optional QR reading on a few keyframes. The default reads nothing and records nothing, so a video without a
        # configured decoder is extracted exactly as before. A QR payload is data and is never opened.
        self.qr: QRDecoder = qr or UnavailableQRDecoder()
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
                code=MEDIA_INVALID,
            )
        container = sniff_container(data)
        if container is None:
            raise InputProcessingError(
                "parse", "unsupported or unrecognized video container", code=MEDIA_UNSUPPORTED,
            )
        try:
            probe = self.media.probe(data, container=container)
        except VideoMediaError as exc:
            raise InputProcessingError(
                "parse", str(exc), code=MEDIA_TOOL_UNAVAILABLE if exc.unavailable else MEDIA_INVALID,
            ) from exc
        if probe.duration_s is not None and probe.duration_s > self.settings.video_max_duration_s:
            raise InputProcessingError(
                "parse",
                f"video duration {probe.duration_s}s exceeds {self.settings.video_max_duration_s}s",
                code=MEDIA_INVALID,
            )

        warnings: list[str] = []
        if not probe.has_audio:
            warnings.append("video has no audio stream")
        started = time.perf_counter()
        timestamps = self._plan_frames(probe)
        frames, frame_warnings, keyframe_status = self._frames(data, timestamps, container)
        warnings.extend(frame_warnings)
        frames_ms = (time.perf_counter() - started) * 1000
        ocr_started = time.perf_counter()
        ocr_rows, observations, ocr_warnings = self._ocr_frames(frames)
        ocr_ms = (time.perf_counter() - ocr_started) * 1000
        warnings.extend(ocr_warnings)
        ocr_segments, ocr_summary = build_segments(
            observations, thresholds=OcrThresholds.from_settings(self.settings),
        )
        screen_text = ocr_claim_text(ocr_segments)
        if ocr_summary.segments and not screen_text:
            warnings.append("Text was found on screen but it was too unclear to rely on.")
        transcript, transcript_warnings = self._transcribe(data, probe)
        warnings.extend(transcript_warnings)
        transcript, cleanup, language_supported, guard, claim_text = self._prepare_transcript(transcript)
        warnings.extend(cleanup.warnings)
        if guard.excluded:
            warnings.append(
                f"{guard.excluded} spoken segment(s) were too unreliable to investigate (noise, very low "
                "confidence, a repetition loop or an uncertain language); they are kept in the trace only"
            )
        low_confidence = self._low_confidence(transcript, cleanup.low_confidence)
        if low_confidence:
            warnings.append(
                "speech was recognised with low confidence; numbers, names and places may be misheard"
            )
        if not language_supported:
            warnings.append(
                f"speech was transcribed as {transcript.language!r}, which claim discovery does not read "
                "reliably; the transcript was kept but no claim was taken from it"
            )

        qr_payloads, qr_status = self._qr_frames(frames)
        digest = sha256_hex(data)
        ocr_text = "\n".join(row["text"] for row in ocr_rows if row["text"])
        capabilities = {
            "keyframes": keyframe_status,
            "ocr": self._ocr_status(frames, ocr_rows),
            "transcription": self._transcription_status(probe, transcript, language_supported),
        }
        if qr_status is not None:
            capabilities["qr"] = qr_status
        # Words that reach claim discovery come from the transcript only when it is in a supported language.
        speech_text = claim_text if language_supported else ""
        text, text_sources = _compose_text(speech_text, screen_text.splitlines())
        preprocessing_ms = (time.perf_counter() - started) * 1000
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
            # On-screen text as timed segments: one caption across many frames is one segment (first/last seen),
            # each with the guard's flags. Flagged segments stay here and never reach claim discovery.
            "ocr_segments": [segment.model_dump() for segment in ocr_segments],
            "ocr_summary": {
                **ocr_summary.as_dict(),
                "frames_extracted": len(frames),
                "frames_read": sum(1 for row in ocr_rows if not row.get("reused") and row.get("provider") != "skipped"),
                "frames_reused": sum(1 for row in ocr_rows if row.get("reused")),
                "frames_planned": len(timestamps),
                "frames_ms": round(frames_ms, 1),
                "ocr_ms": round(ocr_ms, 1),
                "preprocessing_ms": round(preprocessing_ms, 1),
            },
            "transcript": {
                "provider": transcript.provider,
                "language": transcript.language,
                "confidence": transcript.confidence,
                "claim_language_supported": language_supported,
                "low_confidence": low_confidence,
                # model, device, compute type, timings, real-time factor, segment counts: provenance and
                # cost of this run. Internal metadata only; the public view never carries it.
                "details": dict(transcript.details),
                "cleanup": {
                    "dropped_empty": cleanup.dropped_empty,
                    "dropped_noise": cleanup.dropped_noise,
                    "dropped_duplicates": cleanup.dropped_duplicates,
                    "edited": cleanup.edited,
                },
                # The ASR reliability guard: how much of the speech may be investigated, and why not.
                "reliability": guard.as_dict(),
            },
            # `exclude_unset`: a segment carries exactly the fields its engine reported.
            "transcript_segments": [segment.model_dump(exclude_unset=True) for segment in transcript.segments],
            # Speech and on-screen text on one timeline, each tagged with its source.
            "media_segments": build_timeline(transcript.segments, ocr_segments),
            # What each capability actually did, and which of them produced `text`.
            "capabilities": capabilities,
            "text_sources": text_sources,
        })
        if qr_status is not None:
            metadata["qr_payloads"] = qr_payloads
        if artifact.mime_type:
            metadata["declared_mime_type"] = artifact.mime_type
        return ExtractedContent(
            artifact_id=artifact.artifact_id,
            input_type=InputType.VIDEO,
            title=None,
            text=text,
            source_url=None,
            language=transcript.language,
            document=None,
            extracted_urls=_dedupe(urls_in_text(speech_text) + urls_in_text(ocr_text) + [u for p in qr_payloads for u in urls_in_text(p)]),
            warnings=_dedupe(warnings),
            metadata=metadata,
            filename=artifact.filename,
            mime_type={"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"}.get(container),
            sha256=digest,
            status="ok",
        )

    def _qr_frames(self, frames: list[Keyframe]) -> tuple[list[str], str | None]:
        """QR payloads read from a bounded, evenly spaced sample of keyframes, or ([], None) when no decoder is configured."""
        if isinstance(self.qr, UnavailableQRDecoder) or not frames:
            return [], None
        limit = max(1, int(getattr(self.settings, "security_qr_max_frames", 4)))
        step = max(1, len(frames) // limit)
        payloads: list[str] = []
        failed = False
        for frame in frames[::step][:limit]:
            try:
                results = self.qr.decode(Image.open(io.BytesIO(frame.image_bytes)), frame.image_bytes)
            except Exception:
                failed = True
                continue
            for item in results or []:
                if getattr(item, "payload", None) and item.payload not in payloads:
                    payloads.append(item.payload)
            if len(payloads) >= int(getattr(self.settings, "security_qr_max_codes", 8)):
                break
        return payloads, (FAILED if failed and not payloads else OK)

    def _frames(
        self, data: bytes, timestamps: list[float], container: str,
    ) -> tuple[list[Keyframe], list[str], str]:
        try:
            extracted = self.media.extract_keyframes(data, timestamps=timestamps, container=container)
        except VideoMediaError as exc:
            status = UNAVAILABLE if exc.unavailable else FAILED
            return [], [f"keyframe extraction failed: {exc}"], status
        except Exception as exc:
            return [], [f"keyframe extraction failed: {exc}"], FAILED
        frames = list(extracted.frames)
        # Every requested frame failing is a failure, not an empty-but-fine result.
        return frames, list(extracted.warnings), OK if frames or not timestamps else FAILED

    def _ocr_status(self, frames: list[Keyframe], rows: list[dict[str, Any]]) -> str:
        if not frames:
            return NOT_APPLICABLE  # OCR had nothing to read; the "keyframes" capability reports why
        if isinstance(self.ocr, UnavailableOCRService) or (rows and all(r.get("provider") == "unavailable" for r in rows)):
            return UNAVAILABLE
        if not rows:
            return FAILED
        if all(r.get("provider") == "error" for r in rows):
            return FAILED
        return OK

    def _transcription_status(
        self, probe: VideoProbe, transcript: TranscriptResult, language_supported: bool = True,
    ) -> str:
        if not probe.has_audio:
            return NOT_APPLICABLE
        if isinstance(self.transcription, UnavailableTranscriptionService) or transcript.provider == "unavailable":
            return UNAVAILABLE
        if transcript.provider == "error":
            return FAILED
        if not language_supported:
            return UNSUPPORTED_LANGUAGE
        return OK

    def _prepare_transcript(self, transcript: TranscriptResult):
        """Reliability guard, conservative cleanup, then the language check.

        Returns ``(transcript, report, language_supported, summary, claim_text)``.

        * The ASR guard runs FIRST, on the engine's own segments, so repetition loops are seen before
          cleanup could collapse them. It flags; it never deletes.
        * Cleanup drops silence/noise/duplicates and removes non-lexical fillers; it never rewrites
          words (see inputs/transcript.py) and leaves flagged segments exactly as heard.
        * ``transcript.segments`` keeps EVERY segment (flagged ones included) for the trace and for
          timestamps. ``claim_text`` is built only from segments the guard trusts, and it is the only
          speech text that reaches claim discovery. When nothing was flagged or changed, the engine's
          own ``text`` is kept byte for byte.
        """
        from sourceroot.inputs.transcript import CleanupReport

        if transcript.provider in ("unavailable", "error", "not_applicable") or not transcript.segments:
            return transcript, CleanupReport(segments=list(transcript.segments)), True, GuardSummary(), transcript.text
        probability = transcript.details.get("language_probability")
        assessed, summary = assess_segments(
            list(transcript.segments),
            language_probability=float(probability) if isinstance(probability, (int, float)) else None,
            thresholds=GuardThresholds.from_settings(self.settings),
        )
        report = clean_segments(assessed)
        reliable = usable_segments(report.segments)
        updates: dict[str, Any] = {"segments": report.segments}
        if report.changed or summary.excluded:
            updates["text"] = compose_text(reliable)
            updates["confidence"] = weighted_confidence(reliable)
        cleaned = transcript.model_copy(update=updates)
        language = (cleaned.language or "").lower().split("-")[0]
        supported = {code.split("-")[0] for code in self.settings.transcript_claim_languages}
        # An unknown language is not "unsupported": only an engine-reported different language is.
        language_supported = not language or language in supported
        return cleaned, report, language_supported, summary, cleaned.text

    @staticmethod
    def _low_confidence(transcript: TranscriptResult, low_segments: int) -> bool:
        if not transcript.segments:
            return False
        if transcript.confidence is not None and transcript.confidence < LOW_CONFIDENCE:
            return True
        return low_segments > 0 and low_segments * 2 >= len(transcript.segments)

    def _plan_frames(self, probe: VideoProbe) -> list[float]:
        """Where to take pictures. A fixed, deterministic spread, bounded by settings; never every frame.

        The video STREAM's length is used when it is known (a container can run longer than its picture), and
        the last frame is kept clear of the end: asking for a time past the last picture returns nothing.
        """
        settings = self.settings
        durations = [d for d in (probe.video_duration_s, probe.duration_s) if d]
        duration = min(durations) if durations else 0.0
        count = frame_count_for(
            duration, max_frames=max(settings.video_max_keyframes, settings.video_ocr_max_frames),
            min_interval_s=settings.video_ocr_min_interval_s,
        )
        if isinstance(self.ocr, UnavailableOCRService):
            # No OCR to feed: the few frames kept are only a record, so the cheap bound is enough.
            count = min(count, settings.video_max_keyframes)
        fps = probe.frame_rate or 0.0
        margin = max(2.0 / fps, 0.1) if fps > 0 else 0.5
        return sample_timestamps(duration, count=count, margin_s=margin)

    def _ocr_frames(
        self, frames: list[Keyframe],
    ) -> tuple[list[dict[str, Any]], list[OcrObservation], list[str]]:
        """Read the frames: ``(rows for the trace, readings for segmenting, warnings)``.

        A frame that looks like the last one read is not read again (its reading is carried over, marked
        ``reused``); the same pictures are never paid for twice. The loop stops on the time budget, and after
        repeated engine failures or an unconfigured engine, so a broken OCR can never hold a video for long.
        """
        rows: list[dict[str, Any]] = []
        observations: list[OcrObservation] = []
        warnings: list[str] = []
        settings = self.settings
        deadline = time.perf_counter() + settings.video_ocr_time_budget_s
        last_signature: bytes | None = None
        last_observation: OcrObservation | None = None
        last_row: dict[str, Any] | None = None
        failures = 0
        for position, frame in enumerate(frames):
            if time.perf_counter() > deadline:
                warnings.append("On-screen text was read from only part of the video (time limit reached).")
                break
            try:
                image = Image.open(io.BytesIO(frame.image_bytes))
                image.load()
                signature = _signature(image)
                if (
                    settings.video_ocr_skip_unchanged and last_signature is not None and last_observation is not None
                    and last_row is not None and _unchanged(last_signature, signature)
                ):
                    observations.append(OcrObservation(
                        position, frame.timestamp_s, last_observation.lines, last_observation.provider, reused=True,
                    ))
                    rows.append({**last_row, "timestamp_s": frame.timestamp_s, "frame_index": position, "reused": True,
                                 "ocr_ms": 0.0})
                    continue
                began = time.perf_counter()
                result = self.ocr.extract_text(image, frame.image_bytes)
            except InputProcessingError:
                raise  # adult content on a frame: stop the whole investigation, as for a photo
            except Exception as exc:
                warnings.append(f"OCR failed at {frame.timestamp_s:.3f}s: {exc}")
                rows.append({"timestamp_s": frame.timestamp_s, "text": "", "provider": "error", "source": "ocr",
                             "frame_index": position})
                failures += 1
                if failures >= 2:
                    warnings.append("On-screen text reading was stopped after repeated failures.")
                    break
                continue
            if not isinstance(result, OCRResult):
                warnings.append(f"OCR returned an unexpected result at {frame.timestamp_s:.3f}s")
                rows.append({"timestamp_s": frame.timestamp_s, "text": "", "provider": "error", "source": "ocr",
                             "frame_index": position})
                failures += 1
                if failures >= 2:
                    break
                continue
            failures = 0
            elapsed = (time.perf_counter() - began) * 1000
            warnings.extend(result.warnings)
            lines = result_lines(result)
            row = {
                "timestamp_s": frame.timestamp_s,
                "frame_index": position,
                "text": result.text,
                "provider": result.provider,
                "confidence": result.confidence,
                "source": "ocr",
                "reused": False,
                "ocr_ms": round(elapsed, 1),
                "lines": [
                    {"text": line.text, "confidence": line.confidence, "box": line.box,
                     "words": [{"text": w.text, "confidence": w.confidence} for w in line.words][:40]}
                    for line in result.lines[:40]
                ] if result.lines else [],
            }
            rows.append(row)
            if result.provider == UnavailableOCRService.provider:
                break                                  # not configured: no point asking for the other frames
            observations.append(OcrObservation(position, frame.timestamp_s, lines, result.provider, ocr_ms=elapsed))
            last_signature, last_observation, last_row = signature, observations[-1], row
        return rows, observations, _dedupe(warnings)

    def _transcribe(self, data: bytes, probe: VideoProbe) -> tuple[TranscriptResult, list[str]]:
        if not probe.has_audio:
            # Nothing to transcribe: the engine is not asked, and a silent clip is not a transcription gap.
            return TranscriptResult(text="", provider="not_applicable"), []
        try:
            result = self.transcription.transcribe(data, probe)
        except Exception as exc:
            return TranscriptResult(text="", provider="error", warnings=[]), [f"transcription failed: {exc}"]
        if not isinstance(result, TranscriptResult):
            return TranscriptResult(text="", provider="error"), ["transcription returned an unexpected result"]
        self._log_transcription(result, probe)
        return result, list(result.warnings)

    @staticmethod
    def _log_transcription(result: TranscriptResult, probe: VideoProbe) -> None:
        """One internal timing line: model, device, duration, wall clock and real-time factor."""
        try:
            from sourceroot.pipeline.timing import log_timing

            details = dict(result.details)
            log_timing(
                "transcription",
                provider=result.provider,
                audio_s=probe.duration_s,
                language=result.language,
                segments=len(result.segments),
                **{k: v for k, v in details.items() if k not in {"engine"} and not isinstance(v, (dict, list))},
            )
        except Exception:                                    # logging is never worth failing an input for
            return
