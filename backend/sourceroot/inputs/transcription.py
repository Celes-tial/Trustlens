"""Local speech transcription with faster-whisper.

``FasterWhisperTranscription`` implements the ``TranscriptionService`` protocol of ``video_services``.
It does four things and nothing else:

1. writes the video bytes to a private temp file (the engine decodes the audio track itself, through
   PyAV; no ffmpeg command line is built from anything user-controlled);
2. asks ``whisper_worker`` to transcribe it, in a child process when ``WHISPER_PYTHON`` is set and in
   this process otherwise;
3. turns the reply into timestamped ``TranscriptSegment`` objects, copying times and words exactly;
4. reports every failure as a typed result. It never produces words the engine did not produce.

The model is loaded lazily on the first request and is never downloaded here: with
``WHISPER_ALLOW_DOWNLOAD`` off, a missing model is ``provider="unavailable"``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sourceroot.config import Settings
from sourceroot.inputs.transcript import compose_text, weighted_confidence
from sourceroot.inputs.whisper_process import WORKER_PATH, WhisperProcess, shared_process, shutdown_all
from sourceroot.inputs.video_services import (
    TranscriptionService,
    TranscriptResult,
    TranscriptSegment,
    UnavailableTranscriptionService,
    VideoProbe,
    _write_temp,
)

PROVIDER = "faster_whisper"
_IN_PROCESS_LOCK = threading.Lock()

# Worker codes that mean "the engine could not be used", as opposed to "it ran and failed".
_UNAVAILABLE_CODES = frozenset({"library_missing", "model_missing", "bad_config"})

Runner = Callable[[dict[str, Any]], dict[str, Any]]


def _suffix(container: str) -> str:
    return {"mp4": ".mp4", "mov": ".mov", "webm": ".webm"}.get(container, ".bin")


class FasterWhisperTranscription:
    def __init__(self, settings: Settings, *, runner: Runner | None = None, process: WhisperProcess | None = None):
        self.settings = settings
        self._runner = runner               # tests inject a fake worker; production leaves it None
        self._shared = process              # tests inject a process; production uses the shared registry

    # --- the service -----------------------------------------------------------------------------

    def transcribe(self, data: bytes, probe: VideoProbe) -> TranscriptResult:
        started = time.perf_counter()
        mode = "injected" if self._runner is not None else ("persistent" if self.settings.whisper_python else "in_process")
        path = _write_temp(data, _suffix(probe.container))
        try:
            reply = self._run(self._request(path, probe))
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        wall_ms = (time.perf_counter() - started) * 1000
        return self._result(reply, probe, wall_ms=wall_ms, mode=mode)

    def check(self) -> dict[str, Any]:
        """Can the engine be imported at all? Used by preflight; loads no model."""
        if self._runner is not None:
            return {"ok": True, "injected": True}
        if self.settings.whisper_python:
            try:
                proc = subprocess.run(
                    [self.settings.whisper_python, str(WORKER_PATH), "check"],
                    capture_output=True, timeout=60, shell=False, check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return {"ok": False, "code": "library_missing", "message": f"{type(exc).__name__}: {exc}"[:300]}
            return _parse_reply(proc.stdout) or {"ok": False, "code": "library_missing", "message": "no reply"}
        if importlib.util.find_spec("faster_whisper") is None or importlib.util.find_spec("ctranslate2") is None:
            return {"ok": False, "code": "library_missing", "message": "faster-whisper is not installed in this interpreter"}
        from sourceroot.inputs import whisper_worker
        return whisper_worker.check()

    # --- internals -------------------------------------------------------------------------------

    def _request(self, audio_path: str, probe: VideoProbe) -> dict[str, Any]:
        s = self.settings
        return {
            "audio_path": audio_path,
            "model": s.whisper_model,
            "device": s.whisper_device,
            "compute_type": s.whisper_compute_type,
            "model_dir": s.whisper_model_dir,
            "cpu_threads": s.whisper_cpu_threads,
            "beam_size": s.whisper_beam_size,
            "language": s.whisper_language,
            "allow_download": s.whisper_allow_download,
            # The probe already enforced VIDEO_MAX_DURATION_S; this is the engine-side backstop.
            "max_audio_s": float(s.video_max_duration_s) + 5.0,
            "vad_filter": True,
        }

    def _run(self, request: dict[str, Any]) -> dict[str, Any]:
        if self._runner is not None:
            return self._guard(self._runner, request)
        if self.settings.whisper_python:
            return self._process().request(request, timeout_s=float(self.settings.whisper_timeout_s))
        if importlib.util.find_spec("faster_whisper") is None or importlib.util.find_spec("ctranslate2") is None:
            return {
                "ok": False, "code": "library_missing",
                "message": "faster-whisper is not installed in this interpreter (set WHISPER_PYTHON to one that has it)",
            }
        from sourceroot.inputs import whisper_worker
        with _IN_PROCESS_LOCK:                                  # one transcription at a time, model kept in this interpreter
            return self._guard(whisper_worker.run_request, request)

    def _process(self) -> WhisperProcess:
        if self._shared is not None:
            return self._shared
        env = {} if self.settings.whisper_allow_download else {"HF_HUB_OFFLINE": "1"}   # no network without consent
        return shared_process(
            str(self.settings.whisper_python), max_pending=self.settings.whisper_queue_max, env=env,
        )

    def warm(self) -> dict[str, Any]:
        """Start the persistent process and load the model now, so the first real request is not slow."""
        if not self.settings.whisper_python or self._runner is not None:
            return {"ok": False, "code": "not_persistent", "message": "no persistent process is configured"}
        request = {k: v for k, v in self._request("", None).items() if k not in ("audio_path", "max_audio_s", "vad_filter")}  # type: ignore[arg-type]
        return self._process().warm(request, timeout_s=float(self.settings.whisper_timeout_s))

    def health(self) -> dict[str, Any]:
        """Internal state of the persistent process. Not exposed through the API."""
        if not self.settings.whisper_python or self._runner is not None:
            return {"persistent": False}
        return {"persistent": True, **self._process().health()}

    @staticmethod
    def _guard(runner: Runner, request: dict[str, Any]) -> dict[str, Any]:
        try:
            reply = runner(request)
        except Exception as exc:                                # a broken engine is a typed failure
            return {"ok": False, "code": "error", "message": f"{type(exc).__name__}: {exc}"[:300]}
        return reply if isinstance(reply, dict) else {"ok": False, "code": "error", "message": "unexpected reply"}

    def _result(self, reply: dict[str, Any], probe: VideoProbe, *, wall_ms: float, mode: str) -> TranscriptResult:
        if not reply.get("ok"):
            code = str(reply.get("code") or "error")
            message = str(reply.get("message") or code)
            provider = "unavailable" if code in _UNAVAILABLE_CODES else "error"
            return TranscriptResult(
                text="", segments=[], provider=provider,
                warnings=[f"transcription unavailable: {message}" if provider == "unavailable"
                          else f"transcription failed ({code}): {message}"],
                details={"engine": PROVIDER, "mode": mode, "error_code": code, "wall_ms": round(wall_ms, 1),
                         "model": self.settings.whisper_model},
            )

        language = reply.get("language") or None
        segments: list[TranscriptSegment] = []
        for raw in reply.get("segments") or []:
            try:
                start, end = float(raw["start"]), float(raw["end"])
                text = str(raw.get("text") or "")
            except (KeyError, TypeError, ValueError):
                continue                                         # a malformed row is skipped, never repaired

            def number(key: str) -> float | None:
                value = raw.get(key)
                return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

            # Nothing is dropped here, repetition loops included: the reliability guard (``asr_guard``)
            # flags what it distrusts, and flagged speech stays in the trace.
            segments.append(TranscriptSegment(
                start_seconds=start, end_seconds=max(end, start), text=text,
                confidence=number("confidence"),
                number_confidence=number("number_confidence"),
                name_confidence=number("name_confidence"),
                no_speech_prob=number("no_speech_prob"),
                compression_ratio=number("compression_ratio"),
                language=language, source="speech",
            ))
        duration = reply.get("audio_duration_s") or probe.duration_s
        rtf = round((wall_ms / 1000.0) / duration, 3) if duration else None
        process = reply.get("process") if isinstance(reply.get("process"), dict) else {}
        return TranscriptResult(
            text=compose_text(segments),
            segments=segments,
            language=language,
            confidence=weighted_confidence(segments),
            warnings=[],
            provider=PROVIDER,
            details={
                "engine": PROVIDER,
                "mode": mode,
                "model": reply.get("model") or self.settings.whisper_model,
                "device": reply.get("device"),
                "compute_type": reply.get("compute_type"),
                "language_probability": reply.get("language_probability"),
                "audio_duration_s": reply.get("audio_duration_s"),
                "speech_duration_s": reply.get("speech_duration_s"),
                "load_ms": reply.get("load_ms"),
                "transcribe_ms": reply.get("transcribe_ms"),
                "wall_ms": round(wall_ms, 1),
                "real_time_factor": rtf,
                "segment_count": len(segments),
                "process_warm": bool(reply.get("warm")) if "warm" in reply else None,
                "process_pid": process.get("pid"),
                "process_spawned": process.get("spawned"),
                "process_restart_count": process.get("restart_count"),
                "queue_wait_ms": reply.get("queue_wait_ms"),
            },
        )


def _parse_reply(raw: bytes) -> dict[str, Any] | None:
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return None
    for candidate in (text, text.splitlines()[-1]):
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def build_transcription_service(settings: Settings) -> TranscriptionService:
    """The configured speech engine. ``none`` is the honest "not available" service."""
    if settings.transcription_provider == "faster_whisper":
        return FasterWhisperTranscription(settings)
    return UnavailableTranscriptionService()


def local_model_present(settings: Settings) -> bool | None:
    """Is the configured model already on disk? ``None`` when that cannot be told cheaply."""
    name = settings.whisper_model
    candidate = Path(name)
    if candidate.is_dir():
        return (candidate / "model.bin").exists()
    roots = [Path(settings.whisper_model_dir)] if settings.whisper_model_dir else []
    cache = os.environ.get("HF_HOME") or str(Path.home() / ".cache" / "huggingface")
    roots.append(Path(cache) / "hub")
    folder = f"models--Systran--faster-whisper-{name}"
    for root in roots:
        snapshots = root / folder / "snapshots"
        if snapshots.is_dir() and any((child / "model.bin").exists() for child in snapshots.iterdir()):
            return True
    return False


def shutdown_transcription() -> None:
    """Stop the persistent transcription process, if one is running. Safe to call at any time."""
    shutdown_all()


__all__ = [
    "FasterWhisperTranscription", "build_transcription_service", "local_model_present", "shutdown_transcription",
    "WORKER_PATH", "PROVIDER",
]
