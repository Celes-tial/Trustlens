"""TrustLens image input.

Validate the bytes, keep safe metadata and hashes, then ask the injected OCR
and QR services for text. Discovered URLs are recorded and never fetched.
"""

from __future__ import annotations

import io
from typing import Any

from PIL import Image, UnidentifiedImageError
from PIL.Image import DecompressionBombError

from sourceroot.inputs.convert import urls_in_text
from sourceroot.inputs.image_services import (
    OCRResult,
    OCRService,
    QRDecoder,
    QRResult,
    UnavailableOCRService,
    UnavailableQRDecoder,
)
from sourceroot.inputs.models import ExtractedContent, InputArtifact, InputProcessingError, InputType
from sourceroot.services.blobstore import sha256_hex

# Pillow format name -> MIME we actually accept. Extension and declared MIME are ignored.
SUPPORTED_FORMATS: dict[str, str] = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
}
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_SIDE = 16_000

# A short, non-authoritative EXIF subset. Tag numbers are the TIFF/EXIF ids.
_EXIF_TAGS: dict[int, str] = {
    271: "make",
    272: "model",
    274: "orientation",
    305: "software",
    306: "datetime",
}


def dhash(image: Image.Image, *, size: int = 8) -> str:
    """64-bit difference hash. Same pixels hash the same; a resize usually stays close.

    This is not a search index and not proof of origin.
    """
    gray = image.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    pixels = list(gray.get_flattened_data())
    width = size + 1
    bits = 0
    for row in range(size):
        for col in range(size):
            left = pixels[row * width + col]
            right = pixels[row * width + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:016x}"


def read_exif(image: Image.Image) -> tuple[dict[str, str], list[str]]:
    """Safe EXIF fields, or a warning. Missing EXIF is normal and not a warning."""
    try:
        raw = image.getexif()
    except Exception as exc:
        return {}, [f"EXIF could not be read: {exc}"]
    if not raw:
        return {}, []
    fields: dict[str, str] = {}
    try:
        for tag, name in _EXIF_TAGS.items():
            if tag not in raw:
                continue
            value = raw.get(tag)
            if isinstance(value, bytes):
                value = value.decode("utf-8", "replace")
            if value is None:
                continue
            fields[name] = str(value)[:200]
    except Exception as exc:
        return {}, [f"EXIF could not be read: {exc}"]
    return fields, []


def open_image(data: bytes) -> Image.Image:
    """Decode PNG, JPEG, or WEBP. Rejects everything else, including bombs."""
    if not data:
        raise InputProcessingError("invalid", "IMAGE payload is empty")
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        try:
            image = Image.open(io.BytesIO(data))
        except DecompressionBombError as exc:
            raise InputProcessingError("parse", "image exceeds the pixel limit") from exc
        except UnidentifiedImageError as exc:
            raise InputProcessingError("parse", "file is not a readable image") from exc
        fmt = (image.format or "").upper()
        if fmt not in SUPPORTED_FORMATS:
            raise InputProcessingError("parse", f"unsupported image format {fmt or 'unknown'!r}")
        width, height = image.size
        if width < 1 or height < 1 or width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
            raise InputProcessingError("parse", f"image dimensions {width}x{height} are not allowed")
        try:
            image.load()
        except DecompressionBombError as exc:
            raise InputProcessingError("parse", "image exceeds the pixel limit") from exc
        except OSError as exc:
            raise InputProcessingError("parse", f"image could not be decoded: {exc}") from exc
        return image
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit


def _image_bytes(artifact: InputArtifact) -> bytes:
    if artifact.payload is not None:
        data = artifact.payload
    elif artifact.blob_path:
        try:
            with open(artifact.blob_path, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            raise InputProcessingError("invalid", f"cannot read image: {exc}") from exc
    else:
        raise InputProcessingError("invalid", "IMAGE input requires payload or blob_path")
    if not data:
        raise InputProcessingError("invalid", "IMAGE payload is empty")
    return data


def _collect_urls(payloads: list[str], ocr_text: str) -> list[str]:
    found: list[str] = []
    for payload in payloads:
        for url in urls_in_text(payload):
            if url not in found:
                found.append(url)
    for url in urls_in_text(ocr_text):
        if url not in found:
            found.append(url)
    return found


class ImageInputAdapter:
    """Image bytes to ExtractedContent. OCR and QR are injected; neither fetches."""

    def __init__(self, *, ocr: OCRService | None = None, qr: QRDecoder | None = None):
        self.ocr: OCRService = ocr or UnavailableOCRService()
        self.qr: QRDecoder = qr or UnavailableQRDecoder()

    def supports(self, artifact: InputArtifact) -> bool:
        return artifact.input_type is InputType.IMAGE

    def extract(self, artifact: InputArtifact) -> ExtractedContent:
        if not self.supports(artifact):
            raise InputProcessingError("invalid", f"{artifact.input_type.value} is not an image")
        data = _image_bytes(artifact)
        image = open_image(data)
        width, height = image.size
        fmt = (image.format or "").upper()
        exif, exif_warnings = read_exif(image)
        digest = sha256_hex(data)
        perceptual = dhash(image)

        warnings = list(exif_warnings)
        ocr_result = self._ocr(image, data)
        warnings.extend(ocr_result.warnings)
        qr_results, qr_warnings = self._qr(image, data)
        warnings.extend(qr_warnings)
        payloads = [item.payload for item in qr_results]

        metadata: dict[str, Any] = dict(artifact.metadata)
        metadata.update({
            "sha256": digest,
            "dhash": perceptual,
            "image": {
                "width": width,
                "height": height,
                "format": fmt,
                "mode": image.mode,
            },
            "exif": exif,
            "qr_payloads": payloads,
            "ocr": {"provider": ocr_result.provider, "confidence": ocr_result.confidence},
        })
        if artifact.mime_type:
            metadata["declared_mime_type"] = artifact.mime_type

        return ExtractedContent(
            artifact_id=artifact.artifact_id,
            input_type=InputType.IMAGE,
            title=None,
            text=ocr_result.text,
            source_url=None,
            language=None,
            document=None,
            extracted_urls=_collect_urls(payloads, ocr_result.text),
            warnings=warnings,
            metadata=metadata,
            filename=artifact.filename,
            mime_type=SUPPORTED_FORMATS[fmt],
            sha256=digest,
            status="ok",
        )

    def _ocr(self, image: Image.Image, data: bytes) -> OCRResult:
        try:
            result = self.ocr.extract_text(image, data)
        except Exception as exc:
            return OCRResult(text="", confidence=None, warnings=[f"OCR failed: {exc}"], provider="error")
        if not isinstance(result, OCRResult):
            return OCRResult(text="", warnings=["OCR returned an unexpected result"], provider="error")
        return result

    def _qr(self, image: Image.Image, data: bytes) -> tuple[list[QRResult], list[str]]:
        try:
            results = self.qr.decode(image, data)
        except Exception as exc:
            return [], [f"QR decode failed: {exc}"]
        if results is None:
            return [], ["QR decoder returned no result list"]
        clean: list[QRResult] = []
        warnings: list[str] = []
        for item in results:
            if isinstance(item, QRResult):
                clean.append(item)
                warnings.extend(item.warnings)
            else:
                warnings.append("QR decoder returned an unexpected result")
        if not clean and isinstance(self.qr, UnavailableQRDecoder):
            warnings.append("QR decoder is not configured")
        return clean, warnings
