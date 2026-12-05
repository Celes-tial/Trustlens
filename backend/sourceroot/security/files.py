"""File validation from the BYTES, before any parser runs. Nothing is executed, opened or decrypted.

The extension and the declared MIME type are what a sender CLAIMS; the magic numbers are what the bytes ARE. This
module compares them and reads a few structural facts that a parser would otherwise stumble over: an image's
declared size (from its header, without decoding it), whether a PNG/JPEG/WebP ends where it says it ends, whether a
PDF carries script or embedded-file markers, whether anything is encrypted or unreadable.

Findings are described for what they are. Bytes after the end of an image are ``UNEXPECTED_TRAILING_DATA``, not
"malware found"; a file that looks encrypted is ``ENCRYPTED_OR_UNREADABLE_CONTENT`` with the analysis marked limited,
not "malicious". There is no steganography detector here and none is claimed.

Only one finding blocks: a program (Windows or Linux executable, shell script, shortcut) arriving as an image,
document or video. Everything else is reported and processing carries on, because the existing parsers already
refuse what they cannot read safely.
"""

from __future__ import annotations

import math
import re
import struct
from typing import Literal

from sourceroot.security.models import FileFinding, SecuritySignal, make_signal

Expected = Literal["image", "document", "video"]

_EXECUTABLE = frozenset({"pe", "elf", "macho", "script", "lnk"})
_IMAGE_TYPES = frozenset({"png", "jpeg", "webp"})
_DOCUMENT_TYPES = frozenset({"pdf", "html"})
_VIDEO_TYPES = frozenset({"mp4", "webm", "mkv", "avi"})
_ALLOWED: dict[str, frozenset[str]] = {"image": _IMAGE_TYPES, "document": _DOCUMENT_TYPES, "video": _VIDEO_TYPES}
_PARSER = {"image": "pillow", "document": "pymupdf / html parser", "video": "ffprobe / ffmpeg"}

_EXTENSION_FAMILY = {
    "png": "png", "jpg": "jpeg", "jpeg": "jpeg", "jfif": "jpeg", "webp": "webp", "gif": "gif", "bmp": "bmp",
    "tif": "tiff", "tiff": "tiff", "pdf": "pdf", "html": "html", "htm": "html", "xhtml": "html", "txt": "text",
    "mp4": "mp4", "m4v": "mp4", "mov": "mp4", "webm": "webm", "mkv": "mkv", "avi": "avi",
    "exe": "pe", "dll": "pe", "scr": "pe", "msi": "ole", "doc": "ole", "xls": "ole", "ppt": "ole",
    "docx": "zip", "xlsx": "zip", "pptx": "zip", "zip": "zip", "jar": "zip", "apk": "zip",
    "sh": "script", "bat": "script", "cmd": "script", "ps1": "script", "vbs": "script", "lnk": "lnk",
}
_MIME_FAMILY = {
    "image/png": "png", "image/jpeg": "jpeg", "image/jpg": "jpeg", "image/webp": "webp", "image/gif": "gif",
    "image/bmp": "bmp", "image/tiff": "tiff", "application/pdf": "pdf", "application/x-pdf": "pdf",
    "text/html": "html", "application/xhtml+xml": "html", "text/plain": "text",
    "video/mp4": "mp4", "video/quicktime": "mp4", "video/webm": "webm", "video/x-matroska": "mkv",
    "video/x-msvideo": "avi", "application/zip": "zip", "application/x-msdownload": "pe",
    "application/x-dosexec": "pe", "application/x-executable": "elf", "application/x-sh": "script",
}
# Families that are the same thing under two names, so a ``.jpg`` that is a JPEG is not a mismatch.
_EQUIVALENT = {("html", "text"), ("text", "html")}
_CONTAINER_MAGIC = (b"MZ", b"PK\x03\x04", b"%PDF-", b"\x7fELF", b"Rar!", b"\x1f\x8b", b"\xff\xd8\xff", b"\x89PNG")
_MAX_CHUNKS = 20_000
_MAX_JPEG_STEPS = 2_000_000
_PDF_SCAN_BYTES = 8 * 1024 * 1024
_HIGH_ENTROPY = 7.6
# Dimension limits mirror ``inputs/image.py``; kept here as defaults so this module has no dependency on it.
DEFAULT_MAX_PIXELS = 25_000_000
DEFAULT_MAX_SIDE = 16_000
_PIXELS_PER_BYTE_BOMB = 4000          # more than this many pixels per compressed byte is a decompression-bomb shape


def sniff(data: bytes) -> str | None:
    """What the bytes are, from their opening bytes. None when nothing recognisable (including plain text)."""
    head = data[:2048]
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n\x00")
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[:4] == b"RIFF":
        return "riff"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:2] == b"BM" and len(head) > 14:
        return "bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head[:2] == b"MZ":
        return "pe"
    if head[:4] == b"\x7fELF":
        return "elf"
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        return "macho"
    if head[:4] == b"L\x00\x00\x00" and head[4:8] == b"\x01\x14\x02\x00":
        return "lnk"
    if head[:2] == b"#!":
        return "script"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm" if b"webm" in head[:64].lower() else "mkv"
    if head[:4] == b"PK\x03\x04" or head[:4] == b"PK\x05\x06":
        return "zip"
    if head[:2] == b"\x1f\x8b":
        return "gzip"
    if head[:4] == b"Rar!":
        return "rar"
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    if head[:4] == b"\xd0\xcf\x11\xe0":
        return "ole"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:3] == b"ID3":
        return "mp3"
    low = stripped[:2048].lower()
    if low.startswith((b"<!doctype html", b"<html")) or any(
        marker in low for marker in (b"<html", b"<head", b"<body", b"<title", b"<!doctype", b"<div", b"<p>", b"<article", b"<meta")
    ):
        return "html"
    return None


def entropy(data: bytes) -> float:
    """Shannon entropy in bits per byte (8.0 = indistinguishable from random or compressed data)."""
    if not data:
        return 0.0
    total = len(data)
    return -sum((n / total) * math.log2(n / total) for n in (data.count(bytes([b])) for b in range(256)) if n)


# --- image structure -----------------------------------------------------------------------------------------------


def _png(data: bytes) -> tuple[int | None, int | None, str | None, int | None]:
    """(width, height, problem, trailing bytes). ``problem`` is 'malformed' or 'truncated' or None."""
    if len(data) < 33 or data[12:16] != b"IHDR":
        return None, None, "malformed", None
    width, height = struct.unpack(">II", data[16:24])
    pos, chunks = 8, 0
    while pos + 12 <= len(data) and chunks < _MAX_CHUNKS:
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if end > len(data):
            return width, height, "truncated", None
        pos, chunks = end, chunks + 1
        if kind == b"IEND":
            return width, height, None, len(data) - pos
    return width, height, "truncated", None


def _jpeg(data: bytes) -> tuple[int | None, int | None, str | None, int | None]:
    width = height = None
    pos, steps = 2, 0
    n = len(data)
    while pos + 2 <= n and steps < _MAX_JPEG_STEPS:
        steps += 1
        if data[pos] != 0xFF:
            return width, height, "malformed", None
        marker = data[pos + 1]
        if marker == 0xFF:
            pos += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        if marker == 0xD9:
            return width, height, None, n - (pos + 2)
        if pos + 4 > n:
            break
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF) and pos + 9 <= n:
            height, width = struct.unpack(">HH", data[pos + 5:pos + 9])
        pos += 2 + length
        if marker == 0xDA:                                  # entropy-coded data: find the next real marker
            while steps < _MAX_JPEG_STEPS:
                steps += 1
                nxt = data.find(b"\xff", pos)
                if nxt == -1 or nxt + 1 >= n:
                    return width, height, "truncated", None
                follower = data[nxt + 1]
                if follower == 0x00 or 0xD0 <= follower <= 0xD7:
                    pos = nxt + 2
                    continue
                pos = nxt
                break
    return width, height, "truncated", None


def _webp(data: bytes) -> tuple[int | None, int | None, str | None, int | None]:
    if len(data) < 30:
        return None, None, "malformed", None
    declared = struct.unpack("<I", data[4:8])[0] + 8
    width = height = None
    fourcc = data[12:16]
    if fourcc == b"VP8 " and len(data) >= 30:
        width, height = struct.unpack("<HH", data[26:30])
        width, height = width & 0x3FFF, height & 0x3FFF
    elif fourcc == b"VP8L" and len(data) >= 25:
        bits = struct.unpack("<I", data[21:25])[0]
        width, height = (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    elif fourcc == b"VP8X" and len(data) >= 30:
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
    if declared > len(data):
        return width, height, "truncated", None
    return width, height, None, len(data) - declared


# --- the analysis ----------------------------------------------------------------------------------------------------


def _extension(filename: str | None) -> str | None:
    name = (filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else None


def analyze_file(
    data: bytes, *, filename: str | None = None, declared_mime: str | None = None, expected: Expected,
    max_bytes: int | None = None, max_pixels: int = DEFAULT_MAX_PIXELS, max_side: int = DEFAULT_MAX_SIDE,
    total_size: int | None = None, complete: bool = True,
) -> FileFinding:
    """Describe a file from its bytes. Pure: no filesystem, no network, nothing executed. Never raises.

    ``complete=False`` says ``data`` is only the start of the file (a large video): checks that need the end are skipped."""
    signals: list[SecuritySignal] = []
    notes: list[str] = []

    def add(code: str, detail: str = "", evidence: str | None = None, **kw) -> None:
        signals.append(make_signal(code, source="file", detail=detail, evidence=evidence, **kw))

    detected = sniff(data)
    extension = _extension(filename)
    mime = (declared_mime or "").split(";", 1)[0].strip().lower() or None
    ext_family = _EXTENSION_FAMILY.get(extension or "")
    mime_family = _MIME_FAMILY.get(mime or "")
    width = height = None
    blocked = False

    size = total_size if total_size is not None else len(data)
    if max_bytes and size > max_bytes:
        add("OVERSIZED_FILE", f"{size} bytes is over the {max_bytes} byte limit")

    if detected in _EXECUTABLE:
        add("EXECUTABLE_AS_DOCUMENT", f"the bytes are a program ({detected}), not {'an' if expected == 'image' else 'a'} {expected}",
            f".{extension}" if extension else None)
        blocked = True
    else:
        claimed = [family for family in (ext_family, mime_family) if family]
        if detected and any(
            family != detected and (family, detected) not in _EQUIVALENT and not (detected == "riff" and family in {"webp", "avi"})
            for family in claimed
        ):
            what = [f".{extension}" if ext_family and ext_family != detected else None,
                    mime if mime_family and mime_family != detected else None]
            add("FILE_TYPE_MISMATCH", f"{' / '.join(w for w in what if w)} says one thing, the contents are {detected}",
                f".{extension}" if extension else mime)
        text_like = b"\x00" not in data[:2048]
        if detected is None and any(f not in {"text"} and not (f == "html" and text_like) for f in claimed):
            add("FILE_TYPE_MISMATCH", "the file name or type promises a known format that the contents do not show",
                f".{extension}" if extension else mime)
        allowed = _ALLOWED[expected]
        if detected not in allowed and not (expected == "document" and detected is None and ext_family in {"text", None}):
            add("UNSUPPORTED_FILE", f"{detected or 'unrecognised content'} is not a supported {expected} format")

    if detected in _IMAGE_TYPES and expected == "image":
        problem = trailing = None
        if detected == "png":
            width, height, problem, trailing = _png(data)
        elif detected == "jpeg":
            width, height, problem, trailing = _jpeg(data)
        else:
            width, height, problem, trailing = _webp(data)
        if problem == "malformed":
            add("MALFORMED_FILE", f"the {detected} header is not valid")
        elif problem == "truncated":
            add("TRUNCATED_FILE", f"the {detected} data ends before the image is complete")
        if trailing and trailing > 16:
            tail = data[len(data) - trailing:]
            polyglot = any(magic in tail[:4096] for magic in _CONTAINER_MAGIC)
            add("UNEXPECTED_TRAILING_DATA", f"{trailing} bytes follow the end of the image"
                + (" and include another file's signature" if polyglot else ""),
                f"{trailing} bytes", strength="moderate" if polyglot else "weak")
        if width is not None and height is not None:
            if width < 1 or height < 1:
                add("MALFORMED_FILE", "the image declares a zero size")
            else:
                pixels = width * height
                if pixels > max_pixels:
                    add("DECOMPRESSION_RISK", f"{width}x{height} ({pixels:,} pixels) is over the {max_pixels:,} pixel limit",
                        f"{width}x{height}")
                elif len(data) and pixels / len(data) > _PIXELS_PER_BYTE_BOMB and pixels > 4_000_000:
                    add("DECOMPRESSION_RISK", f"{pixels:,} pixels in {len(data):,} bytes expands enormously when decoded",
                        f"{width}x{height}")
                if max(width, height) > max_side or (max(width, height) > 2000 and max(width, height) / max(1, min(width, height)) > 100):
                    add("SUSPICIOUS_DIMENSIONS", f"{width}x{height} is an unusual size for a picture", f"{width}x{height}")

    if detected == "pdf" and expected in {"document"}:
        _pdf(data, add, notes, complete)

    if detected is None and len(data) >= 256:
        sample = data[:65536]
        if entropy(sample) >= _HIGH_ENTROPY and extension not in {"txt", "html", "htm"}:
            add("ENCRYPTED_OR_UNREADABLE_CONTENT",
                "the bytes look encrypted or compressed and match no known format; TrustLens does not try to decrypt them")
            add("SECURITY_ANALYSIS_LIMITED", "the contents could not be inspected")
            notes.append("high-entropy content with no recognisable format")

    return FileFinding(
        detected_type=detected, declared_mime=mime, extension=extension, parser=_PARSER[expected],
        size_bytes=size, width=width, height=height, signals=signals, blocked=blocked, notes=notes,
    )


_PDF_ACTIVE = (
    (re.compile(rb"/JavaScript\b|/JS\b"), "JavaScript"), (re.compile(rb"/OpenAction\b"), "an open-on-load action"),
    (re.compile(rb"/Launch\b"), "a launch action"), (re.compile(rb"/AA\b"), "additional actions"),
    (re.compile(rb"/RichMedia\b"), "rich media"), (re.compile(rb"/XFA\b"), "XFA forms"),
)


def _pdf(data: bytes, add, notes: list[str], complete: bool = True) -> None:
    body = data[:_PDF_SCAN_BYTES]
    if complete and b"%%EOF" not in data[-2048:]:
        add("TRUNCATED_FILE", "the PDF does not end with an end-of-file marker")
    if re.search(rb"/Encrypt\b", body[-65536:] + body[:65536]):
        add("ENCRYPTED_OR_UNREADABLE_CONTENT", "the PDF is encrypted; TrustLens does not try to open it")
        add("SECURITY_ANALYSIS_LIMITED", "an encrypted PDF cannot be inspected")
        return
    found = [label for pattern, label in _PDF_ACTIVE if pattern.search(body)]
    if found:
        add("PDF_ACTIVE_CONTENT", "contains " + ", ".join(found) + " (never run by TrustLens)", ", ".join(found))
    if re.search(rb"/EmbeddedFile\b|/Filespec\b", body):
        add("PDF_EMBEDDED_FILE", "contains an embedded file (never opened by TrustLens)")
    notes.append("markers inside compressed object streams are not visible to this check")
