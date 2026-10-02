"""Injectable OCR and QR boundaries for TrustLens image input.

Neither service may open a network connection. A QR payload is data, not a
request. The default implementations do not invent text: OCR reports that it
is not configured, and QR decode reports that no decoder is configured.
"""

from __future__ import annotations

from typing import Protocol

from PIL import Image
from pydantic import BaseModel, Field


class OCRResult(BaseModel):
    text: str = ""
    confidence: float | None = None
    warnings: list[str] = Field(default_factory=list)
    provider: str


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
