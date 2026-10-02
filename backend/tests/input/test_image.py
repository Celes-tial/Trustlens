"""Image input: real bytes, fake OCR/QR, no network."""

from __future__ import annotations

import io
import struct
import zlib
from uuid import UUID

import pytest
from PIL import Image

from sourceroot.inputs import InputArtifact, InputProcessingError, InputType, extract_input
from sourceroot.inputs.image import dhash, read_exif
from sourceroot.inputs.image_services import OCRResult, QRResult
from sourceroot.services.blobstore import sha256_hex

ART = UUID("00000000-0000-4000-8000-000000000007")
LOCALHOST = "http://127.0.0.1/admin"


class FakeOCR:
    def __init__(self, result: OCRResult | None = None, error: Exception | None = None):
        self.result = result if result is not None else OCRResult(text="", provider="fake")
        self.error = error
        self.calls = 0

    def extract_text(self, image, data: bytes) -> OCRResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class FakeQR:
    def __init__(self, results: list[QRResult] | None = None, error: Exception | None = None):
        self.results = results or []
        self.error = error
        self.calls = 0

    def decode(self, image, data: bytes) -> list[QRResult]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.results


def _png(color: str = "red", size: tuple[int, int] = (48, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_with_exif() -> bytes:
    buf = io.BytesIO()
    image = Image.new("RGB", (40, 20), "blue")
    exif = Image.Exif()
    exif[271] = "TrustLensCam"
    exif[306] = "2026:10:01 12:00:00"
    image.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def _webp() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (30, 18), "green").save(buf, format="WEBP")
    return buf.getvalue()


def _pattern(seed: int, size: tuple[int, int] = (64, 64)) -> Image.Image:
    image = Image.new("RGB", size)
    pixels = image.load()
    assert pixels is not None
    for y in range(size[1]):
        for x in range(size[0]):
            pixels[x, y] = ((x * seed) % 256, (y * 17 + seed) % 256, (x * 3 + y) % 256)
    return image


def _png_ihdr(width: int, height: int) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def _artifact(payload: bytes | None, **kwargs) -> InputArtifact:
    return InputArtifact(artifact_id=ART, input_type=InputType.IMAGE, payload=payload, **kwargs)


def _extract(payload: bytes, *, ocr: FakeOCR | None = None, qr: FakeQR | None = None, **kwargs):
    return extract_input(_artifact(payload, **kwargs), ocr=ocr, qr=qr)


def test_png_jpeg_and_webp_are_accepted_from_bytes_not_the_filename():
    png = _extract(_png(), filename="not-really.gif", mime_type="application/pdf", ocr=FakeOCR(), qr=FakeQR())
    assert png.mime_type == "image/png"
    assert png.metadata["image"] == {"width": 48, "height": 24, "format": "PNG", "mode": "RGB"}
    assert png.metadata["declared_mime_type"] == "application/pdf"
    assert png.filename == "not-really.gif"
    assert png.document is None and png.status == "ok"

    jpeg = _extract(_jpeg_with_exif(), filename="shot.png", ocr=FakeOCR(), qr=FakeQR())
    assert jpeg.metadata["image"]["format"] == "JPEG"
    assert jpeg.metadata["image"]["width"] == 40 and jpeg.metadata["image"]["height"] == 20
    assert jpeg.mime_type == "image/jpeg"

    webp = _extract(_webp(), filename="shot.jpg", ocr=FakeOCR(), qr=FakeQR())
    assert webp.metadata["image"]["format"] == "WEBP"
    assert webp.mime_type == "image/webp"


def test_corrupt_fake_extension_unsupported_and_empty_are_fatal():
    with pytest.raises(InputProcessingError) as caught:
        _extract(b"\x89PNG\r\n\x1a\n" + b"this is not a png")
    assert caught.value.kind == "parse"

    with pytest.raises(InputProcessingError) as caught:
        _extract(b"%PDF-1.7 not an image", filename="photo.png", mime_type="image/png")
    assert caught.value.kind == "parse"
    assert "not a readable image" in str(caught.value)

    gif = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(gif, format="GIF")
    with pytest.raises(InputProcessingError) as caught:
        _extract(gif.getvalue(), filename="anim.gif", mime_type="image/gif")
    assert caught.value.kind == "parse" and "unsupported" in str(caught.value)

    with pytest.raises(InputProcessingError) as caught:
        _extract(b"")
    assert caught.value.kind == "invalid"

    with pytest.raises(InputProcessingError) as caught:
        extract_input(InputArtifact(input_type=InputType.IMAGE, filename="missing.png"))
    assert caught.value.kind == "invalid"


def test_oversized_header_is_rejected_before_it_is_treated_as_content():
    with pytest.raises(InputProcessingError) as caught:
        _extract(_png_ihdr(20_000, 20_000))
    assert caught.value.kind == "parse"
    assert "20000x20000" in str(caught.value) or "pixel" in str(caught.value)


def test_exif_is_kept_when_present_and_absent_is_not_a_failure():
    jpeg = _extract(_jpeg_with_exif(), ocr=FakeOCR(), qr=FakeQR())
    assert jpeg.metadata["exif"]["make"] == "TrustLensCam"
    assert "datetime" in jpeg.metadata["exif"]
    assert not any("EXIF" in warning for warning in jpeg.warnings)

    png = _extract(_png(), ocr=FakeOCR(), qr=FakeQR())
    assert png.metadata["exif"] == {}
    assert png.status == "ok"


def test_malformed_exif_is_a_warning():
    class Boom:
        def getexif(self):
            raise ValueError("truncated exif")

    fields, warnings = read_exif(Boom())  # type: ignore[arg-type]
    assert fields == {}
    assert warnings and "EXIF could not be read" in warnings[0]


def test_sha256_matches_the_bytes_and_changes_when_they_do():
    first = _png("red")
    second = _png("blue")
    a = _extract(first, ocr=FakeOCR(), qr=FakeQR())
    b = _extract(second, ocr=FakeOCR(), qr=FakeQR())
    assert a.sha256 == sha256_hex(first) == a.metadata["sha256"]
    assert a.sha256 != b.sha256
    again = _extract(first, ocr=FakeOCR(), qr=FakeQR())
    assert again.sha256 == a.sha256


def test_dhash_is_stable_for_the_same_pixels_and_close_after_recompression():
    image = _pattern(3)
    same = dhash(image)
    assert dhash(image) == same
    small = image.resize((32, 32), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    small.save(buf, format="JPEG", quality=70)
    recompressed = Image.open(io.BytesIO(buf.getvalue()))
    distance = (int(same, 16) ^ int(dhash(recompressed), 16)).bit_count()
    assert distance <= 12
    other = (int(same, 16) ^ int(dhash(_pattern(9)), 16)).bit_count()
    assert other >= 16


def test_ocr_text_is_preserved_and_failures_do_not_invent_text():
    ocr = FakeOCR(OCRResult(
        text="Livestock is responsible for 14.5%. See https://example.org/report.",
        confidence=0.91,
        warnings=["low contrast"],
        provider="fake",
    ))
    content = _extract(_png(), ocr=ocr, qr=FakeQR(), metadata={"batch": "img"})
    assert content.text.startswith("Livestock is responsible for 14.5%")
    assert content.metadata["ocr"] == {"provider": "fake", "confidence": 0.91}
    assert "low contrast" in content.warnings
    assert content.extracted_urls == ["https://example.org/report"]
    assert content.metadata["batch"] == "img"
    assert ocr.calls == 1

    empty = _extract(_png(), ocr=FakeOCR(OCRResult(text="", warnings=["no text"], provider="fake")), qr=FakeQR())
    assert empty.text == "" and empty.status == "ok" and "no text" in empty.warnings

    failed = _extract(_png(), ocr=FakeOCR(error=RuntimeError("engine down")), qr=FakeQR())
    assert failed.text == ""
    assert any("OCR failed" in warning for warning in failed.warnings)
    assert failed.sha256 and failed.metadata["image"]["format"] == "PNG"


def test_qr_payloads_are_recorded_and_urls_are_deduplicated():
    qr = FakeQR([
        QRResult(payload="not a url"),
        QRResult(payload="https://example.org/a"),
        QRResult(payload="see https://example.org/a again"),
    ])
    ocr = FakeOCR(OCRResult(text="also https://example.org/a and https://example.org/b", provider="fake"))
    content = _extract(_png(), ocr=ocr, qr=qr)
    assert content.metadata["qr_payloads"] == [
        "not a url",
        "https://example.org/a",
        "see https://example.org/a again",
    ]
    assert content.extracted_urls == ["https://example.org/a", "https://example.org/b"]
    assert content.text.startswith("also https://example.org/a")


def test_no_qr_is_valid_and_a_decoder_error_does_not_drop_the_image():
    quiet = _extract(_png(), ocr=FakeOCR(OCRResult(text="plain photo", provider="fake")), qr=FakeQR())
    assert quiet.metadata["qr_payloads"] == []
    assert quiet.text == "plain photo"
    assert not any("QR" in warning for warning in quiet.warnings)

    broken = _extract(_png(), ocr=FakeOCR(), qr=FakeQR(error=RuntimeError("qr boom")))
    assert broken.metadata["qr_payloads"] == []
    assert broken.text == ""
    assert any("QR decode failed" in warning for warning in broken.warnings)
    assert broken.status == "ok"


def test_localhost_qr_is_recorded_and_never_fetched(monkeypatch):
    def explode(*_args, **_kwargs):
        raise AssertionError("image extraction must not touch the network")

    monkeypatch.setattr("sourceroot.services.fetch.Fetcher.fetch", explode)
    monkeypatch.setattr("sourceroot.services.urlsafe.validate_url", explode)
    monkeypatch.setattr("sourceroot.services.urlsafe.default_resolver", explode)
    qr = FakeQR([QRResult(payload=LOCALHOST, kind="url")])
    content = _extract(_png(), ocr=FakeOCR(OCRResult(text=f"visit {LOCALHOST}", provider="fake")), qr=qr)
    assert content.metadata["qr_payloads"] == [LOCALHOST]
    assert content.extracted_urls == [LOCALHOST]
    assert content.text == f"visit {LOCALHOST}"


def test_blob_path_is_read_and_dispatch_uses_the_image_adapter(tmp_path):
    path = tmp_path / "shot.png"
    path.write_bytes(_png())
    content = extract_input(
        InputArtifact(artifact_id=ART, input_type=InputType.IMAGE, filename="shot.png", blob_path=str(path)),
        ocr=FakeOCR(OCRResult(text="from disk", provider="fake")),
        qr=FakeQR(),
    )
    assert content.text == "from disk"
    assert content.input_type is InputType.IMAGE
    assert content.sha256 == sha256_hex(path.read_bytes())


def test_unconfigured_ocr_and_qr_do_not_invent_text():
    content = _extract(_png(), metadata={"origin": "upload"})
    assert content.text == ""
    assert content.metadata["qr_payloads"] == []
    assert content.extracted_urls == []
    assert "OCR is not configured" in content.warnings
    assert "QR decoder is not configured" in content.warnings
    assert content.metadata["origin"] == "upload"
    assert content.metadata["ocr"]["provider"] == "unavailable"
