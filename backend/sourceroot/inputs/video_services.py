"""Video probe, keyframes, and transcription boundaries.

ffprobe and ffmpeg are invoked with an argument list, never a shell. A missing
binary is an error, not an invented transcript. Tests inject a runner or a fake
service so the normal suite does not need the binaries or the network.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, Field

from sourceroot.config import Settings, load_settings

_MAX_STDOUT = 1_000_000
_MAX_STDERR = 8_000


class VideoMediaError(RuntimeError):
    """Probe or frame extraction failed. `fatal` is false only for a single frame."""

    def __init__(self, detail: str, *, fatal: bool = True):
        super().__init__(detail)
        self.fatal = fatal


class VideoProbe(BaseModel):
    container: str
    duration_s: float | None = None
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
    start_seconds: float
    end_seconds: float
    text: str


class TranscriptResult(BaseModel):
    text: str = ""
    segments: list[TranscriptSegment] = Field(default_factory=list)
    language: str | None = None
    confidence: float | None = None
    warnings: list[str] = Field(default_factory=list)
    provider: str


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
        raise VideoMediaError(f"media command could not start: {exc}") from exc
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
            raise VideoMediaError("ffprobe is not installed")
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

    def extract_keyframes(self, data: bytes, *, timestamps: list[float], container: str) -> KeyframeSet:
        if not self._ffmpeg:
            raise VideoMediaError("ffmpeg is not installed", fatal=False)
        path = _write_temp(data, f".{container}")
        frames: list[Keyframe] = []
        warnings: list[str] = []
        try:
            for timestamp in timestamps[: self.settings.video_max_keyframes]:
                argv = [
                    self._ffmpeg, "-hide_banner", "-loglevel", "error",
                    "-ss", f"{timestamp:.3f}", "-i", path,
                    "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1",
                ]
                try:
                    result = self._run(argv, self.settings.video_frame_timeout_s)
                except VideoMediaError as exc:
                    warnings.append(f"keyframe at {timestamp:.3f}s failed: {exc}")
                    continue
                if result.returncode != 0 or not result.stdout.startswith(b"\x89PNG"):
                    warnings.append(f"keyframe at {timestamp:.3f}s was not a PNG")
                    continue
                frames.append(Keyframe(timestamp_s=timestamp, frame_index=None, image_bytes=result.stdout))
        finally:
            os.unlink(path)
        return KeyframeSet(frames=frames, warnings=warnings)
