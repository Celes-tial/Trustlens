"""Injectable OCR and QR boundaries for TrustLens image input.

Neither service may open a network connection. A QR payload is data, not a
request. The default implementations do not invent text: OCR reports that it
is not configured, and QR decode reports that no decoder is configured.

An ``OCRResult`` carries what an engine really reported and nothing else. ``text`` is the lines
joined by newlines. ``confidence``, a line's ``box`` and a word's ``confidence`` are filled only when the
engine gave them; an engine that does not leaves them ``None`` and nothing downstream makes one up.
"""

from __future__ import annotations

from typing import Any, Protocol

from PIL import Image
from pydantic import BaseModel, Field


class OCRWord(BaseModel):
    text: str
    confidence: float | None = None
    box: list[list[float]] | None = None          # four corner points, image pixels


class OCRLine(BaseModel):
    text: str
    confidence: float | None = None
    box: list[list[float]] | None = None
    words: list[OCRWord] = Field(default_factory=list)


class OCRResult(BaseModel):
    text: str = ""
    confidence: float | None = None
    warnings: list[str] = Field(default_factory=list)
    provider: str
    # Engines that read line by line fill these. A service that only returns text leaves them empty.
    lines: list[OCRLine] = Field(default_factory=list)
    width: int | None = None
    height: int | None = None
    # Engine name and version, model, timings. Internal: logs and stored metadata, never the public view.
    details: dict[str, Any] = Field(default_factory=dict)


class QRResult(BaseModel):
    payload: str
    kind: str | None = None
    warnings: list[str] = Field(default_factory=list)


class OCRService(Protocol):
    def extract_text(self, image: Image.Image, data: bytes) -> OCRResult: ...


class QRDecoder(Protocol):
    def decode(self, image: Image.Image, data: bytes) -> list[QRResult]: ...


class UnavailableOCRService:
    """No local OCR engine is wired in. Returns no text and says so."""

    provider = "unavailable"

    def extract_text(self, image: Image.Image, data: bytes) -> OCRResult:
        return OCRResult(
            text="",
            confidence=None,
            warnings=["OCR is not configured"],
            provider=self.provider,
        )


class UnavailableQRDecoder:
    """No QR library is wired in. Returns no payloads and says so."""

    def decode(self, image: Image.Image, data: bytes) -> list[QRResult]:
        return []
