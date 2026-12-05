"""Speech-to-text for video: the audio is transcribed on this machine by whisper.cpp.

This is a `TranscriptionService` (see video_services.py). ffmpeg turns the video's audio into 16 kHz mono
WAV, `whisper-cli` transcribes it, and the words come back with timestamps. Nothing leaves the machine and
the transcript is data: it never says whether anything is true.

A missing binary or model returns an empty transcript with a warning (the same as no engine configured),
so the video adapter records the gap instead of guessing. A transcript is never invented.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile

from sourceroot.config import Settings, load_settings
from sourceroot.inputs.video_services import (
    CommandRunner,
    TranscriptResult,
    TranscriptSegment,
    VideoMediaError,
    VideoProbe,
    subprocess_runner,
)

_NON_SPEECH = re.compile(r"^\s*[\[(][^\])]*[\])]\s*$")   # "[BLANK_AUDIO]", "(music)"


def _clean_segments(items: list) -> list[TranscriptSegment]:
    segments: list[TranscriptSegment] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()
        if not text or _NON_SPEECH.match(text):
            continue
        offsets = item.get("offsets") or {}
        start, end = offsets.get("from"), offsets.get("to")
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            continue
        segments.append(TranscriptSegment(start_seconds=round(start / 1000, 2), end_seconds=round(end / 1000, 2), text=text))
    return segments


class WhisperCppTranscriptionService:
    """Local speech-to-text. Constructed even when the tools are absent; the first call then says so."""

    def __init__(self, settings: Settings | None = None, *, runner: CommandRunner | None = None,
                 ffmpeg: str | None = None, whisper: str | None = None, model_path: str | None = None):
        self.settings = settings or load_settings()
        self._run = runner or subprocess_runner
        self._ffmpeg = shutil.which("ffmpeg") if ffmpeg is None else ffmpeg
        self._whisper = shutil.which("whisper-cli") if whisper is None else whisper
        self.model_path = os.path.expanduser(model_path or self.settings.whisper_model_path)

    @property
    def provider(self) -> str:
        return f"whisper.cpp:{os.path.basename(self.model_path)}"

    def _unavailable(self, why: str) -> TranscriptResult:
        return TranscriptResult(text="", warnings=[f"Transcription is not available: {why}"], provider="unavailable")

    def transcribe(self, data: bytes, probe: VideoProbe) -> TranscriptResult:
        if not self._ffmpeg:
            return self._unavailable("ffmpeg is not installed")
        if not self._whisper:
            return self._unavailable("whisper-cli is not installed")
        if not os.path.isfile(self.model_path):
            return self._unavailable(f"speech model not found at {self.model_path}")
        workdir = tempfile.mkdtemp(prefix="trustlens-asr-")
        try:
            source = os.path.join(workdir, f"in.{probe.container or 'mp4'}")
            wav = os.path.join(workdir, "audio.wav")
            with open(source, "wb") as handle:
                handle.write(data)
            timeout = self.settings.whisper_timeout_s
            made = self._run(
                [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", source,
                 "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", wav], timeout)
            if made.returncode != 0 or not os.path.isfile(wav):
                detail = made.stderr.decode("utf-8", "replace").strip()[:200] or f"exit {made.returncode}"
                raise VideoMediaError(f"audio could not be extracted: {detail}")
            prefix = os.path.join(workdir, "out")
            done = self._run(
                [self._whisper, "-m", self.model_path, "-f", wav, "-oj", "-of", prefix, "-l", "en", "-np"], timeout)
            if done.returncode != 0 or not os.path.isfile(prefix + ".json"):
                detail = done.stderr.decode("utf-8", "replace").strip()[-200:] or f"exit {done.returncode}"
                raise VideoMediaError(f"whisper-cli failed: {detail}")
            with open(prefix + ".json", encoding="utf-8") as handle:
                body = json.load(handle)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        segments = _clean_segments(body.get("transcription", []) if isinstance(body, dict) else [])
        text = " ".join(s.text for s in segments)
        warnings = [] if text else ["no speech was recognised in the audio"]
        return TranscriptResult(text=text, segments=segments, language="en", warnings=warnings, provider=self.provider)
