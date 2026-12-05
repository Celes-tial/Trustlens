"""Video probe, keyframes, and transcription boundaries.

ffprobe and ffmpeg are invoked with an argument list, never a shell. A missing
binary is an error, not an invented transcript. Tests inject a runner or a fake
service so the normal suite does not need the binaries or the network.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Literal, Protocol

from PIL import Image
from pydantic import BaseModel, Field

from sourceroot.config import Settings, load_settings

_MAX_STDOUT = 12_000_000        # one PNG frame (a 1280-pixel frame is well under 3 MB)
_MAX_STDERR = 8_000
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_EMPTY = "produced no frame"
_RETRY_BACK_S = 1.0             # how much earlier to read when a time was past the last frame


class VideoMediaError(RuntimeError):
    """Probe or frame extraction failed. `fatal` is false only for a single frame.

    `unavailable` means the tool itself is missing or could not start, as opposed
    to the media being corrupt. The adapter reports those differently.
    """

    def __init__(self, detail: str, *, fatal: bool = True, unavailable: bool = False):
        super().__init__(detail)
        self.fatal = fatal
        self.unavailable = unavailable


class VideoProbe(BaseModel):
    container: str
    duration_s: float | None = None
    # The VIDEO stream's own length, when ffprobe reports one. It can be shorter than the container's
    # (audio often outlasts the last picture), and a frame can only be read from inside it.
    video_duration_s: float | None = None
    width: int | None = None
    height: int | None = None
    frame_rate: float | None = None
    video_codec: str | None = None
    has_audio: bool = False
    audio_codec: str | None = None


@dataclass(frozen=True)
class Keyframe:
    timestamp_s: float
    frame_index: int | None
    image_bytes: bytes
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class KeyframeSet:
    frames: list[Keyframe]
    warnings: list[str]


class TranscriptSegment(BaseModel):
    """One timed piece of speech.

    Only ``start_seconds``, ``end_seconds`` and ``text`` are required. The rest is provenance a real
    engine fills in: ``confidence`` is the engine's own estimate (for Whisper, the mean probability of the
    segment's words; ``number_confidence`` is the lowest among its number words). It says how sure the model was, not whether the words are right, and
    nothing downstream treats it as proof. ``raw_text`` is what the engine said before cleanup, kept
    only when cleanup changed the words.
    """

    start_seconds: float
    end_seconds: float
    text: str
    confidence: float | None = None
    number_confidence: float | None = None     # lowest certainty among the segment's number words
    name_confidence: float | None = None       # lowest certainty among capitalised mid-sentence words (a heuristic; recorded only)
    no_speech_prob: float | None = None
    compression_ratio: float | None = None    # Whisper's repetition indicator for the segment's text
    language: str | None = None
    source: Literal["speech", "ocr"] = "speech"
    raw_text: str | None = None
    # Set by ``asr_guard``: why the segment is not (fully) trusted. Empty = assessed and reliable.
    asr_flags: list[str] = Field(default_factory=list)


class TranscriptResult(BaseModel):
    text: str = ""
    segments: list[TranscriptSegment] = Field(default_factory=list)
    language: str | None = None
    confidence: float | None = None
    warnings: list[str] = Field(default_factory=list)
    provider: str
    # Engine provenance and cost. Internal: shown in logs and stored metadata, never in the public view.
    details: dict[str, object] = Field(default_factory=dict)


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: bytes
    stderr: bytes


class CommandRunner(Protocol):
    def __call__(self, argv: list[str], timeout_s: float) -> CommandResult: ...


class VideoMediaService(Protocol):
    def probe(self, data: bytes, *, container: str) -> VideoProbe: ...

    def extract_keyframes(self, data: bytes, *, timestamps: list[float], container: str) -> KeyframeSet: ...


class TranscriptionService(Protocol):
    def transcribe(self, data: bytes, probe: VideoProbe) -> TranscriptResult: ...


class UnavailableTranscriptionService:
    """No speech engine is wired in. Returns no words and says so."""

    def transcribe(self, data: bytes, probe: VideoProbe) -> TranscriptResult:
        return TranscriptResult(
            text="",
            segments=[],
            warnings=["Transcription is not configured"],
            provider="unavailable",
        )


def subprocess_runner(argv: list[str], timeout_s: float) -> CommandResult:
    """One bounded command. `argv` is a list; the shell is never involved."""
    if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
        raise VideoMediaError("media command must be a list of strings")
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            timeout=timeout_s,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise VideoMediaError(f"media command timed out after {timeout_s}s") from exc
    except OSError as exc:
        raise VideoMediaError(f"media command could not start: {exc}", unavailable=True) from exc
    return CommandResult(
        completed.returncode,
        completed.stdout[:_MAX_STDOUT],
        completed.stderr[:_MAX_STDERR],
    )


def _frame_rate(value: object) -> float | None:
    if not isinstance(value, str) or not value or value == "0/0":
        return None
    if "/" in value:
        num, den = value.split("/", 1)
        try:
            denominator = float(den)
            return float(num) / denominator if denominator else None
        except ValueError:
            return None
    try:
        return float(value)
    except ValueError:
        return None


def _float(value: object) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def probe_from_ffprobe_json(body: dict, *, container: str) -> VideoProbe:
    streams = body.get("streams")
    if not isinstance(streams, list):
        raise VideoMediaError("ffprobe response has no streams")
    video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None)
    if video is None:
        raise VideoMediaError("file has no video stream")
    audio = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None)
    fmt = body.get("format") if isinstance(body.get("format"), dict) else {}
    duration = _float(fmt.get("duration")) or _float(video.get("duration"))
    width = video.get("width") if isinstance(video.get("width"), int) else None
    height = video.get("height") if isinstance(video.get("height"), int) else None
    codec = video.get("codec_name") if isinstance(video.get("codec_name"), str) else None
    audio_codec = audio.get("codec_name") if isinstance(audio, dict) and isinstance(audio.get("codec_name"), str) else None
    return VideoProbe(
        container=container,
        duration_s=duration,
        video_duration_s=_float(video.get("duration")),
        width=width,
        height=height,
        frame_rate=_frame_rate(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        video_codec=codec,
        has_audio=audio is not None,
        audio_codec=audio_codec,
    )


def _write_temp(data: bytes, suffix: str) -> str:
    handle, path = tempfile.mkstemp(prefix="trustlens-video-", suffix=suffix)
    try:
        os.write(handle, data)
    finally:
        os.close(handle)
    return path


class FFmpegVideoMediaService:
    """ffprobe for metadata, ffmpeg for a handful of PNG frames.

    Constructed even when the binaries are absent. The first call then fails
    with VideoMediaError instead of guessing.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        runner: CommandRunner | None = None,
        ffprobe: str | None = None,
        ffmpeg: str | None = None,
    ):
        self.settings = settings or load_settings()
        self._run = runner or subprocess_runner
        self._ffprobe = shutil.which("ffprobe") if ffprobe is None else ffprobe
        self._ffmpeg = shutil.which("ffmpeg") if ffmpeg is None else ffmpeg

    def probe(self, data: bytes, *, container: str) -> VideoProbe:
        if not self._ffprobe:
            raise VideoMediaError("ffprobe is not installed", unavailable=True)
        path = _write_temp(data, f".{container}")
        try:
            argv = [
                self._ffprobe, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", path,
            ]
            result = self._run(argv, self.settings.video_probe_timeout_s)
        finally:
            os.unlink(path)
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", "replace").strip() or f"exit {result.returncode}"
            raise VideoMediaError(f"ffprobe failed: {detail[:300]}")
        try:
            body = json.loads(result.stdout.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise VideoMediaError("ffprobe did not return JSON") from exc
        if not isinstance(body, dict):
            raise VideoMediaError("ffprobe JSON was not an object")
        return probe_from_ffprobe_json(body, container=container)

    def _argv(self, path: str, timestamp: float) -> list[str]:
        """One frame at ``timestamp`` as a PNG on stdout. No audio is decoded; a huge frame is scaled down."""
        side = int(getattr(self.settings, "ocr_max_side_len", 1280))
        scale = f"scale='if(gt(iw,ih),min(iw,{side}),-2)':'if(gt(iw,ih),-2,min(ih,{side}))'"
        return [
            self._ffmpeg or "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", f"{timestamp:.3f}", "-i", path, "-an", "-sn",
            "-frames:v", "1", "-vf", scale, "-f", "image2pipe", "-vcodec", "png", "pipe:1",
        ]

    def extract_keyframes(self, data: bytes, *, timestamps: list[float], container: str) -> KeyframeSet:
        """Up to ``video_ocr_max_frames`` frames (or ``video_max_keyframes`` if that is more). Every one is
        decoded and checked before it is returned.

        Why a requested time can yield nothing: ffmpeg seeks near the time and then discards frames until
        one is at or after it. A time past the last frame's own timestamp (the container, or the audio,
        can be longer than the picture) therefore ends in no frame at all, exit code 0 and empty output.
        The planner keeps clear of the end; if a frame is still missing, one retry reads a little earlier
        and the returned frame carries the time it was really read at.
        """
        if not self._ffmpeg:
            raise VideoMediaError("ffmpeg is not installed", fatal=False, unavailable=True)
        path = _write_temp(data, f".{container}")
        frames: list[Keyframe] = []
        warnings: list[str] = []
        try:
            bound = max(self.settings.video_max_keyframes, getattr(self.settings, "video_ocr_max_frames", 0))
            for timestamp in timestamps[:bound]:
                frame, note = self._one_frame(path, timestamp)
                if frame is None and note == _EMPTY and timestamp > _RETRY_BACK_S:
                    retry_at = round(timestamp - _RETRY_BACK_S, 3)
                    frame, retry_note = self._one_frame(path, retry_at)
                    if frame is not None:
                        warnings.append(
                            f"keyframe at {timestamp:.3f}s was past the last frame; read at {retry_at:.3f}s instead"
                        )
                    else:
                        note = retry_note
                if frame is None:
                    warnings.append(f"keyframe at {timestamp:.3f}s {note}")
                    continue
                frames.append(frame)
        finally:
            os.unlink(path)
        return KeyframeSet(frames=frames, warnings=warnings)

    def _one_frame(self, path: str, timestamp: float) -> tuple[Keyframe | None, str]:
        try:
            result = self._run(self._argv(path, timestamp), self.settings.video_frame_timeout_s)
        except VideoMediaError as exc:
            return None, f"failed: {exc}"
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", "replace").strip().splitlines()
            return None, f"failed: ffmpeg exit {result.returncode}" + (f" ({detail[-1][:120]})" if detail else "")
        if not result.stdout:
            return None, _EMPTY
        if not result.stdout.startswith(_PNG_MAGIC):
            return None, "was not a PNG"
        try:
            with Image.open(io.BytesIO(result.stdout)) as image:
                image.load()                                  # a truncated or corrupt file fails here, not in OCR
                width, height = image.size
        except Exception:
            return None, "could not be decoded as an image"
        if width < 1 or height < 1:
            return None, "had no pixels"
        return Keyframe(
            timestamp_s=timestamp, frame_index=None, image_bytes=result.stdout, width=width, height=height,
        ), ""
