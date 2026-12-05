"""SSRF-safe, size-bounded, streaming document acquisition.

    url -> validate_url (DNS-resolved) -> open stream -> [3xx: validate next hop, repeat]
        -> reject on Content-Length > cap -> stream chunks, count, hash, abort over cap
        -> sniff type (magic bytes + declared Content-Type) -> store by SHA-256 -> FetchResult

Acquisition answers "can I safely obtain these bytes and what are they?" and
nothing else. It never parses documents, never trusts a file extension, never
sends cookies or credentials, never executes anything. Every failure is a typed
`source_fetch_failed:<suffix>` reason code from the frozen registry, with the
specific cause in `FetchResult.error`. No httpx object leaves this module.

Safety reuses services/urlsafe.validate_url — the SAME validator as link
discovery — on the initial URL and on every redirect target, with DNS resolution.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager
from typing import Literal, Protocol
from urllib.parse import urljoin

from pydantic import BaseModel, Field, field_validator

from sourceroot.config import Settings, load_settings
from sourceroot.reason_codes import is_valid_reason_code
from sourceroot.services.blobstore import BlobStore
from sourceroot.services.urlsafe import Resolver, UnsafeURLError, _ip_is_public, _literal_ip, validate_url

DetectedType = Literal["pdf", "html", "unknown"]

# How many leading bytes the sniffer inspects.
SNIFF_BYTES = 2048
_CHUNK = 65536

_PDF_MAGIC = b"%PDF-"
_HTML_MARKERS = (b"<!doctype html", b"<html", b"<head", b"<body", b"<title", b"<div", b"<p>", b"<p ",
                 b"<article", b"<main", b"<meta", b"<script", b"<h1", b"<!doctype")
# Signatures that are definitely not documents we parse: fail fast, don't download.
_REJECT_MAGIC = (
    (b"PK\x03\x04", "zip"), (b"\x89PNG", "png"), (b"GIF8", "gif"), (b"\xff\xd8\xff", "jpeg"),
    (b"MZ", "exe"), (b"\x7fELF", "elf"), (b"Rar!", "rar"), (b"\x1f\x8b", "gzip"), (b"ID3", "mp3"),
    (b"OggS", "ogg"), (b"RIFF", "riff"), (b"%!PS", "postscript"), (b"\xd0\xcf\x11\xe0", "ole"),
)
_CONTENT_TYPE_PDF = ("application/pdf", "application/x-pdf")
_CONTENT_TYPE_HTML = ("text/html", "application/xhtml+xml")


# --- transport protocol (httpx behind it; fakes in tests) -------------------------


class TransportError(RuntimeError):
    """Connection-level failure translated by the transport. `label` is stable."""

    def __init__(self, label: Literal["timeout", "unavailable"], message: str):
        super().__init__(message)
        self.label = label


class StreamResponse(Protocol):
    status: int
    headers: dict[str, str]            # lower-cased keys

    def iter_bytes(self) -> Iterator[bytes]: ...


class StreamTransport(Protocol):
    """Open ONE GET without following redirects. Must raise TransportError on
    connection problems/timeouts. The returned context manager closes the response."""

    def open(self, url: str, headers: dict[str, str], *, connect_timeout_s: float,
             read_timeout_s: float) -> AbstractContextManager[StreamResponse]: ...


class HttpxStreamTransport:
    """Default transport. No cookies persisted, no env proxies/credentials, no redirects."""

    def open(self, url: str, headers: dict[str, str], *, connect_timeout_s: float,
             read_timeout_s: float) -> AbstractContextManager[StreamResponse]:
        import httpx

        timeout = httpx.Timeout(connect=connect_timeout_s, read=read_timeout_s,
                                write=read_timeout_s, pool=connect_timeout_s)
        client = httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)
        outer = self

        class _Ctx:
            def __enter__(self_inner):
                try:
                    self_inner._stream = client.stream("GET", url, headers=headers)
                    self_inner._resp = self_inner._stream.__enter__()
                    outer._check_peer(self_inner._resp, url)
                except UnsafeURLError:
                    self_inner._stream.__exit__(None, None, None)
                    client.close()
                    raise
                except httpx.TimeoutException as exc:
                    client.close()
                    raise TransportError("timeout", f"timeout connecting to {url}: {exc}") from exc
                except httpx.HTTPError as exc:
                    client.close()
                    raise TransportError("unavailable", f"cannot reach {url}: {exc}") from exc
                return outer._wrap(self_inner._resp)

            def __exit__(self_inner, *args):
                try:
                    self_inner._stream.__exit__(*args)
                finally:
                    client.close()
                return False

        return _Ctx()

    @staticmethod
    def _check_peer(resp, url: str) -> None:
        """The address we really connected to must be public too. validate_url checked what the name resolved to a
        moment ago; a hostile DNS server can answer differently the second time (DNS rebinding). The body is never read."""
        stream = resp.extensions.get("network_stream")
        peer = stream.get_extra_info("server_addr") if stream is not None else None
        ip = _literal_ip(str(peer[0])) if peer else None
        if ip is not None and not _ip_is_public(ip):
            raise UnsafeURLError("private_ip", url, f"connected to {ip}")

    @staticmethod
    def _wrap(resp) -> StreamResponse:
        import httpx

        class _Resp:
            status = resp.status_code
            headers = {k.lower(): v for k, v in resp.headers.items()}

            def iter_bytes(self):
                try:
                    yield from resp.iter_bytes(chunk_size=_CHUNK)
                except httpx.TimeoutException as exc:
                    raise TransportError("timeout", f"read timeout: {exc}") from exc
                except httpx.HTTPError as exc:
                    raise TransportError("unavailable", f"read failed: {exc}") from exc

        return _Resp()


# --- result ------------------------------------------------------------------------------


class FetchResult(BaseModel):
    source_url: str
    final_url: str | None = None
    ok: bool
    http_status: int | None = None
    declared_content_type: str | None = None
    detected_type: DetectedType = "unknown"
    content_length: int | None = None          # declared Content-Length, if any
    bytes_downloaded: int = 0
    sha256: str | None = None
    blob_path: str | None = None
    blob_reused: bool = False
    redirect_chain: list[str] = Field(default_factory=list)   # every URL visited, in order
    blocked_url: str | None = None             # the hop that failed SSRF validation, if any
    latency_ms: float | None = None
    reason_code: str | None = None             # source_fetch_failed:<suffix> when not ok
    error: str | None = None                   # specific cause (never a raw exception object)

    @field_validator("reason_code")
    @classmethod
    def _known(cls, code: str | None) -> str | None:
        if code is not None and not is_valid_reason_code(code):
            raise ValueError(f"unknown reason code: {code!r}")
        return code


# --- sniffing ------------------------------------------------------------------------------


def _norm_content_type(value: str | None) -> str | None:
    if not value:
        return None
    return value.split(";", 1)[0].strip().lower() or None


def sniff_type(head: bytes, declared: str | None) -> tuple[DetectedType, str | None]:
    """(detected type, rejection label). Magic bytes win over the declared type;
    the declared type only breaks ties for text that has no recognizable tags."""
    sample = head[:SNIFF_BYTES]
    stripped = sample.lstrip(b"\xef\xbb\xbf \t\r\n\x00")
    if stripped.startswith(_PDF_MAGIC) or _PDF_MAGIC in sample[:1024]:
        return "pdf", None
    for magic, label in _REJECT_MAGIC:
        if stripped.startswith(magic):
            return "unknown", label
    low = stripped[:SNIFF_BYTES].lower()
    if any(m in low for m in _HTML_MARKERS):
        return "html", None
    ctype = _norm_content_type(declared)
    if ctype in _CONTENT_TYPE_HTML and b"\x00" not in sample:
        return "html", None                     # declared HTML, plain text body: trust it
    if ctype in _CONTENT_TYPE_PDF:
        return "unknown", "declared pdf without %PDF- signature"
    return "unknown", ctype or "no recognizable signature"


# --- fetcher -------------------------------------------------------------------------------


class Fetcher:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: StreamTransport | None = None,
        store: BlobStore | None = None,
        resolver: Resolver | None = None,
    ):
        self.settings = settings or load_settings()
        self._transport: StreamTransport = transport or HttpxStreamTransport()
        self.store = store or BlobStore(self.settings.blob_dir)
        self._resolver = resolver

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.settings.user_agent,
            "Accept": "application/pdf, text/html;q=0.9, application/xhtml+xml;q=0.9, */*;q=0.1",
        }

    def fetch(self, url: str) -> FetchResult:
        """Acquire one URL. Never raises for per-URL problems; see FetchResult.reason_code."""
        started = time.perf_counter()
        s = self.settings
        chain: list[str] = []
        current = url

        def fail(suffix: str, error: str, **extra) -> FetchResult:
            return FetchResult(
                source_url=url, ok=False, redirect_chain=chain, reason_code=f"source_fetch_failed:{suffix}",
                error=error[:300], latency_ms=(time.perf_counter() - started) * 1000.0, **extra,
            )

        for hop in range(s.fetch_max_redirects + 1):
            try:
                current = validate_url(current, resolve=True, resolver=self._resolver)
            except UnsafeURLError as exc:
                return fail("ssrf_blocked", f"{exc.reason}: {current}", blocked_url=current)
            chain.append(current)
            try:
                with self._transport.open(current, self._headers(), connect_timeout_s=s.fetch_connect_timeout_s,
                                          read_timeout_s=s.fetch_read_timeout_s) as resp:
                    status = resp.status
                    headers = resp.headers
                    if 300 <= status < 400:
                        location = headers.get("location")
                        if not location:
                            return fail("http_error", f"HTTP {status} without Location", http_status=status,
                                        final_url=current)
                        current = urljoin(current, location)
                        continue                    # validated at the top of the next iteration
                    if status >= 400:
                        return fail("http_error", f"HTTP {status}", http_status=status, final_url=current)

                    declared = headers.get("content-type")
                    length: int | None = None
                    raw_len = headers.get("content-length")
                    if raw_len and raw_len.strip().isdigit():
                        length = int(raw_len.strip())
                        if length > s.fetch_max_document_bytes:
                            return fail("too_large", f"Content-Length {length} > {s.fetch_max_document_bytes}",
                                        http_status=status, final_url=current, declared_content_type=declared,
                                        content_length=length)

                    hasher = hashlib.sha256()
                    chunks: list[bytes] = []
                    total = 0
                    detected: DetectedType | None = None
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > s.fetch_max_document_bytes:
                            return fail("too_large", f"stream exceeded {s.fetch_max_document_bytes} bytes",
                                        http_status=status, final_url=current, declared_content_type=declared,
                                        content_length=length, bytes_downloaded=total)
                        chunks.append(chunk)
                        hasher.update(chunk)
                        if detected is None and total >= SNIFF_BYTES:
                            detected, reject = sniff_type(b"".join(chunks), declared)
                            if detected == "unknown":
                                return fail("bad_mime", f"unsupported content: {reject}", http_status=status,
                                            final_url=current, declared_content_type=declared,
                                            content_length=length, bytes_downloaded=total)
                    data = b"".join(chunks)
                    if not data:
                        return fail("bad_mime", "empty body", http_status=status, final_url=current,
                                    declared_content_type=declared, content_length=length)
                    if detected is None:            # short body: sniff whatever we have
                        detected, reject = sniff_type(data, declared)
                        if detected == "unknown":
                            return fail("bad_mime", f"unsupported content: {reject}", http_status=status,
                                        final_url=current, declared_content_type=declared,
                                        content_length=length, bytes_downloaded=total)
            except UnsafeURLError as exc:
                return fail("ssrf_blocked", f"{exc.reason}: {current}", blocked_url=current)
            except TransportError as exc:
                suffix = "timeout" if exc.label == "timeout" else "http_error"
                return fail(suffix, str(exc), final_url=current)

            blob = self.store.put(data, detected, sha256=hasher.hexdigest())
            return FetchResult(
                source_url=url, final_url=current, ok=True, http_status=status, declared_content_type=declared,
                detected_type=detected, content_length=length, bytes_downloaded=total, sha256=blob.sha256,
                blob_path=str(blob.path), blob_reused=blob.reused, redirect_chain=chain,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        return fail("redirect_limit", f"more than {s.fetch_max_redirects} redirects")
