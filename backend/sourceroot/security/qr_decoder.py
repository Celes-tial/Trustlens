"""A real QR decoder behind the existing ``QRDecoder`` interface (``inputs/image_services.py``).

The interface says a QR payload is data and the decoder may not open a connection; this one honours that by running
OpenCV's detector in a bounded child process (``qr_worker.py``) that is handed raw grey pixels and nothing else: no
file format is parsed there, there is no network, and a hang or crash costs one timeout, not the worker.

OpenCV is optional. Without it ``build_qr_decoder`` returns the existing ``UnavailableQRDecoder``, QR is reported as
not configured, and nothing is invented.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from typing import Any

from PIL import Image

from sourceroot.inputs.image_services import QRDecoder, QRResult, UnavailableQRDecoder
from sourceroot.parsing.subprocess_runner import _child_env
from sourceroot.security.qr import DEFAULT_MAX_CODES

MAX_SIDE = 1600
_STDERR_TAIL = 300


class QRDecodeError(RuntimeError):
    """The decoder was configured and ran, and it failed (timeout, crash, unreadable output)."""


class IsolatedQRDecoder:
    def __init__(self, *, timeout_s: float = 15.0, max_codes: int = DEFAULT_MAX_CODES, max_side: int = MAX_SIDE) -> None:
        self.timeout_s = float(timeout_s)
        self.max_codes = max(1, int(max_codes))
        self.max_side = int(max_side)
        self.last_total = 0

    def decode(self, image: Image.Image, data: bytes) -> list[QRResult]:
        gray = image.convert("L")
        if max(gray.size) > self.max_side:
            gray = gray.copy()
            gray.thumbnail((self.max_side, self.max_side), Image.Resampling.LANCZOS)
        width, height = gray.size
        header = json.dumps({"width": width, "height": height, "max": self.max_codes}).encode() + b"\n"
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "sourceroot.security.qr_worker"], input=header + gray.tobytes(),
                capture_output=True, timeout=self.timeout_s, env=_child_env(), check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise QRDecodeError(f"QR decoding timed out after {self.timeout_s:g}s") from exc
        except OSError as exc:
            raise QRDecodeError(f"QR decoder could not start: {type(exc).__name__}") from exc
        if proc.returncode != 0:
            tail = proc.stderr.decode("utf-8", errors="replace")[-_STDERR_TAIL:].strip()
            raise QRDecodeError(f"QR decoder exited {proc.returncode}: {tail or 'no stderr'}")
        try:
            line = proc.stdout.decode("utf-8", errors="replace").strip().splitlines()[-1]
            result: dict[str, Any] = json.loads(line)
        except Exception as exc:                                   # noqa: BLE001
            raise QRDecodeError("QR decoder returned unreadable output") from exc
        if result.get("status") != "ok":
            raise QRDecodeError(f"QR decoder: {result.get('status')}")
        self.last_total = int(result.get("total") or 0)
        payloads = [str(item) for item in result.get("payloads") or []]
        warnings = []
        if self.last_total > len(payloads):
            warnings.append(f"{self.last_total - len(payloads)} more QR code(s) were found and not read (limit {self.max_codes})")
        return [QRResult(payload=text, kind="qr", warnings=warnings if index == 0 else []) for index, text in enumerate(payloads)]


def opencv_available() -> bool:
    try:
        return importlib.util.find_spec("cv2") is not None
    except (ImportError, ValueError):
        return False


def build_qr_decoder(settings: Any) -> QRDecoder:
    """The OpenCV decoder when it is enabled and installed, else the existing 'not configured' one."""
    if not getattr(settings, "security_qr_enabled", True) or not opencv_available():
        return UnavailableQRDecoder()
    return IsolatedQRDecoder(
        timeout_s=float(getattr(settings, "security_qr_timeout_s", 15.0)),
        max_codes=int(getattr(settings, "security_qr_max_codes", DEFAULT_MAX_CODES)),
    )
