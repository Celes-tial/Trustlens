"""Local OCR for images and video frames: the service that talks to the OCR child process.

    ImageInputAdapter / VideoInputAdapter -> LocalOCRService (this module) -> `ocr_worker.py serve` (child)
                                                                              RapidOCR, loaded once

Why RapidOCR: it runs the PP-OCR detection and recognition models on onnxruntime, so it needs no system
binary (Tesseract), no deep-learning framework (PaddlePaddle, PyTorch for EasyOCR) and no model
download (the models ship in the wheel, about 32 MB). It reads screenshots, captions and burned-in
headlines well on CPU, and it reports a confidence for every line and every word, plus where each line
is. Tesseract needs an installed binary and does worse on stylised overlays; PaddleOCR and EasyOCR pull in
frameworks that have no wheels for this interpreter and are far larger.

The child is the same kind of persistent process as the speech engine (``whisper_process``): one request
at a time, a bounded queue, a typed failure and a clean restart after a crash or a timeout, and it exits
when its parent goes away.

Nothing here raises for "the engine is not usable": that is an ``unavailable`` result. A crash or a
timeout raises ``OCRError`` so the caller records a failure, never empty-but-fine text.
"""

from __future__ import annotations

import io
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image

from sourceroot.config import Settings
from sourceroot.inputs.image_services import (
    OCRLine,
    OCRResult,
    OCRService,
    OCRWord,
    UnavailableOCRService,
)
from sourceroot.inputs.whisper_process import WhisperProcess, shared_process

PROVIDER = "rapidocr"
OCR_WORKER_PATH = Path(__file__).with_name("ocr_worker.py")

# Worker codes that mean "the engine could not be used", as opposed to "it ran and failed".
_UNAVAILABLE_CODES = frozenset({"library_missing", "model_missing", "bad_config"})
_NATIVE_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


class OCRError(RuntimeError):
    """The engine was configured and ran, and it failed (crash, timeout, out of memory)."""

    def __init__(self, code: str, message: str):
        super().__init__(f"OCR failed ({code}): {message}")
        self.code = code


def _score(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _box(value: Any) -> list[list[float]] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        return [[float(p[0]), float(p[1])] for p in value]
    except (TypeError, ValueError, IndexError):
        return None


def parse_lines(raw: Any) -> list[OCRLine]:
    """Engine lines to ``OCRLine``. A malformed row is skipped, never repaired; a missing score stays ``None``."""
    lines: list[OCRLine] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text") or "").split())
        if not text:
            continue
        words = [
            OCRWord(text=str(w.get("text") or ""), confidence=_score(w.get("confidence")), box=_box(w.get("box")))
            for w in (item.get("words") or []) if isinstance(w, dict) and str(w.get("text") or "").strip()
        ]
        lines.append(OCRLine(text=text, confidence=_score(item.get("confidence")), box=_box(item.get("box")), words=words))
    return lines


def mean_confidence(lines: list[OCRLine]) -> float | None:
    """Character-weighted mean of the line confidences the engine gave. ``None`` when it gave none."""
    total = weight = 0.0
    for line in lines:
        if line.confidence is None:
            continue
        span = max(len(line.text), 1)
        total += line.confidence * span
        weight += span
    return round(total / weight, 4) if weight else None


class LocalOCRService:
    """``OCRService`` backed by the persistent OCR child. One image in, one ``OCRResult`` out."""

    provider = PROVIDER

    def __init__(self, settings: Settings, *, python: str | None = None, process: WhisperProcess | None = None):
        self.settings = settings
        self._python = python or settings.ocr_python or settings.whisper_python
        self._shared = process                 # tests inject a process; production uses the shared registry

    # --- the service -----------------------------------------------------------------------------

    def extract_text(self, image: Image.Image, data: bytes) -> OCRResult:
        path = _write_image(image, data)
        started = time.perf_counter()
        try:
            reply = self._process().request(self._request(path), timeout_s=float(self.settings.ocr_timeout_s))
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        wall_ms = round((time.perf_counter() - started) * 1000, 1)
        if not reply.get("ok"):
            code = str(reply.get("code") or "error")
            message = str(reply.get("message") or code)
            if code in _UNAVAILABLE_CODES:
                return OCRResult(
                    text="", provider=UnavailableOCRService.provider,
                    warnings=[f"OCR is not available: {message}"],
                    details={"engine": PROVIDER, "error_code": code},
                )
            raise OCRError(code, message)
        lines = parse_lines(reply.get("lines"))
        process = reply.get("process") if isinstance(reply.get("process"), dict) else {}
        engine = reply.get("engine") if isinstance(reply.get("engine"), dict) else {}
        return OCRResult(
            text="\n".join(line.text for line in lines),
            confidence=mean_confidence(lines),
            provider=PROVIDER,
            lines=lines,
            width=reply.get("width") if isinstance(reply.get("width"), int) else None,
            height=reply.get("height") if isinstance(reply.get("height"), int) else None,
            details={
                "engine": engine.get("name", PROVIDER),
                "engine_version": engine.get("version"),
                "max_side_len": engine.get("max_side_len"),
                "ocr_ms": reply.get("ocr_ms"),
                "load_ms": reply.get("load_ms"),
                "wall_ms": wall_ms,
                "process_warm": reply.get("warm"),
                "process_pid": process.get("pid"),
                "process_spawned": process.get("spawned"),
                "process_restart_count": process.get("restart_count"),
                "queue_wait_ms": reply.get("queue_wait_ms"),
            },
        )

    def warm(self) -> dict[str, Any]:
        """Start the process and load the engine now, so the first real image is not slow."""
        return self._process().warm(self._request("", load_only=True), timeout_s=float(self.settings.ocr_timeout_s))

    def health(self) -> dict[str, Any]:
        return {"persistent": True, **self._process().health()}

    # --- internals -------------------------------------------------------------------------------

    def _request(self, path: str, *, load_only: bool = False) -> dict[str, Any]:
        s = self.settings
        request: dict[str, Any] = {
            "op": "load" if load_only else "ocr",
            "max_side_len": s.ocr_max_side_len,
            "min_score": s.ocr_min_text_score,
            "cpu_threads": s.ocr_cpu_threads,
        }
        if not load_only:
            request["image_path"] = path
        return request

    def _process(self) -> WhisperProcess:
        if self._shared is not None:
            return self._shared
        # The engine never reaches the network: its models ship with the library.
        return shared_process(
            str(self._python), max_pending=self.settings.ocr_queue_max, worker_path=OCR_WORKER_PATH,
            env={"HF_HUB_OFFLINE": "1", "OMP_NUM_THREADS": str(self.settings.ocr_cpu_threads)}, label="ocr",
        )


def _write_image(image: Image.Image, data: bytes) -> str:
    """The submitted bytes when they are already PNG/JPEG/WEBP (nothing re-encoded), else a PNG of the pixels."""
    fmt = (image.format or "").upper()
    suffix = _NATIVE_FORMATS.get(fmt)
    handle, path = tempfile.mkstemp(prefix="trustlens-ocr-", suffix=suffix or ".png")
    try:
        if suffix and data:
            os.write(handle, data)
        else:
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="PNG")
            os.write(handle, buffer.getvalue())
    finally:
        os.close(handle)
    return path


def build_ocr_service(settings: Settings) -> OCRService:
    """The configured OCR engine. No interpreter to run it in, or ``none``, is the honest "not available"."""
    if settings.ocr_provider == "rapidocr" and (settings.ocr_python or settings.whisper_python):
        return LocalOCRService(settings)
    return UnavailableOCRService()


def check_ocr(settings: Settings) -> dict[str, Any]:
    """Can the engine be imported at all? Used by preflight; loads no model."""
    python = settings.ocr_python or settings.whisper_python
    if settings.ocr_provider != "rapidocr" or not python:
        return {"ok": False, "code": "bad_config", "message": "OCR is not configured (set OCR_PYTHON)"}
    import json
    import subprocess

    try:
        proc = subprocess.run(
            [python, str(OCR_WORKER_PATH), "check"], capture_output=True, timeout=60, shell=False, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "code": "library_missing", "message": f"{type(exc).__name__}: {exc}"[:300]}
    text = proc.stdout.decode("utf-8", "replace").strip()
    try:
        value = json.loads(text.splitlines()[-1]) if text else None
    except ValueError:
        value = None
    return value if isinstance(value, dict) else {"ok": False, "code": "library_missing", "message": "no reply"}


__all__ = ["LocalOCRService", "OCRError", "OCR_WORKER_PATH", "PROVIDER", "build_ocr_service", "check_ocr",
           "mean_confidence", "parse_lines"]
