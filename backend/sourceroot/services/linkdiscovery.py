"""Minimal, security-bounded HTML link discovery for depth-1 source expansion.

This is NOT the document-acquisition/parsing subsystem. It does exactly one thing:

    candidate URL -> SSRF validation -> small bounded GET -> <a href> list -> STOP

It never extracts article bodies, never parses PDFs (a PDF response yields zero
links), never follows links it discovers, and never stores page text. Hard
limits: response bytes (Settings.link_discovery_max_bytes), timeout
(Settings.link_discovery_timeout_s), redirects (MAX_REDIRECTS, each hop
re-validated). Failures are returned as data on the result — expansion is
best-effort and must never abort retrieval.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urljoin

from sourceroot.config import Settings, load_settings
from sourceroot.services.urlsafe import Resolver, UnsafeURLError, validate_url

MAX_REDIRECTS = 3
_HTML_TYPES = ("text/html", "application/xhtml+xml")


class LinkDiscoveryError(RuntimeError):
    """Fetch-level problem (timeout, connection, HTTP status, wrong content type)."""

    label: str = "error"

    def __init__(self, label: str, message: str):
        super().__init__(message)
        self.label = label


@dataclass(frozen=True)
class FetchedPage:
    final_url: str
    content_type: str | None
    text: str
    bytes_read: int
    truncated: bool


class PageFetcher(Protocol):
    """GET `url`, following at most MAX_REDIRECTS hops (each validated), reading at
    most `max_bytes`. Must raise LinkDiscoveryError or UnsafeURLError on failure."""

    def __call__(self, url: str, *, timeout_s: float, max_bytes: int, resolver: Resolver | None) -> FetchedPage: ...


def httpx_page_fetcher(
    url: str, *, timeout_s: float, max_bytes: int, resolver: Resolver | None = None
) -> FetchedPage:
    """Default fetcher. Redirects are followed manually so every hop passes validate_url."""
    import httpx

    headers = {"User-Agent": "SourceRoot/0.1 (link discovery; claim provenance)",
               "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1"}
    current = url
    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=False) as client:
            for _ in range(MAX_REDIRECTS + 1):
                current = validate_url(current, resolve=True, resolver=resolver)
                with client.stream("GET", current, headers=headers) as response:
                    if 300 <= response.status_code < 400 and response.headers.get("location"):
                        current = urljoin(current, response.headers["location"])
                        continue
                    if response.status_code >= 400:
                        raise LinkDiscoveryError("http_error", f"HTTP {response.status_code} for {current}")
                    ctype = response.headers.get("content-type", "").split(";")[0].strip().lower() or None
                    if ctype and not ctype.startswith(_HTML_TYPES):
                        # PDFs and other binaries carry no <a href>; that is a normal outcome.
                        return FetchedPage(current, ctype, "", 0, False)
                    chunks: list[bytes] = []
                    read = 0
                    truncated = False
                    for chunk in response.iter_bytes():
                        if read + len(chunk) > max_bytes:
                            chunks.append(chunk[: max_bytes - read])
                            read = max_bytes
                            truncated = True
                            break
                        chunks.append(chunk)
                        read += len(chunk)
                    encoding = response.encoding or "utf-8"
                    text = b"".join(chunks).decode(encoding, errors="replace")
                    return FetchedPage(current, ctype, text, read, truncated)
            raise LinkDiscoveryError("redirect_limit", f"more than {MAX_REDIRECTS} redirects from {url}")
    except httpx.TimeoutException as exc:
        raise LinkDiscoveryError("timeout", f"link discovery timed out after {timeout_s}s: {url}") from exc
    except httpx.HTTPError as exc:
        raise LinkDiscoveryError("unavailable", f"cannot reach {current}: {exc}") from exc


# --- HTML -> links ------------------------------------------------------------


@dataclass(frozen=True)
class DiscoveredLink:
    href: str          # absolute
    text: str          # anchor text, whitespace-collapsed (may be empty)
    rel: str | None = None


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str | None, list[str]]] = []   # href, rel, text parts
        self._open: list[int] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        a = dict(attrs)
        href = (a.get("href") or "").strip()
        if not href:
            return
        self.anchors.append((href, a.get("rel"), []))
        self._open.append(len(self.anchors) - 1)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._open:
            self._open.pop()

    def handle_data(self, data: str) -> None:
        for idx in self._open:
            self.anchors[idx][2].append(data)


def extract_links(html: str, base_url: str) -> list[DiscoveredLink]:
    """All <a href> targets as absolute http(s) URLs, document order, deduplicated by href.
    javascript:/mailto:/tel:/data: and pure fragments are dropped here; safety
    validation of the remaining URLs is the caller's job."""
    parser = _AnchorParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 — malformed HTML must never abort discovery
        pass
    out: list[DiscoveredLink] = []
    seen: set[str] = set()
    for href, rel, parts in parser.anchors:
        low = href.lower()
        if low.startswith(("javascript:", "mailto:", "tel:", "data:", "#")):
            continue
        absolute = urljoin(base_url, href).split("#", 1)[0]
        if not absolute.lower().startswith(("http://", "https://")) or absolute in seen:
            continue
        seen.add(absolute)
        out.append(DiscoveredLink(href=absolute, text=" ".join("".join(parts).split()), rel=rel))
    return out


# --- discoverer ----------------------------------------------------------------


@dataclass(frozen=True)
class LinkDiscoveryResult:
    url: str
    final_url: str | None = None
    links: list[DiscoveredLink] = field(default_factory=list)
    content_type: str | None = None
    bytes_read: int = 0
    truncated: bool = False
    latency_ms: float | None = None
    blocked_reason: str | None = None      # UnsafeURLError.reason if we refused to fetch
    error: str | None = None               # "<label>: message" if the fetch failed

    @property
    def ok(self) -> bool:
        return self.error is None and self.blocked_reason is None


class LinkDiscoverer:
    """Fetch one page's links within the configured bounds. Never raises for
    per-URL problems; they are reported on the result."""

    def __init__(
        self,
        settings: Settings | None = None,
        fetcher: PageFetcher | None = None,
        resolver: Resolver | None = None,
    ):
        self.settings = settings or load_settings()
        self._fetch: PageFetcher = fetcher or httpx_page_fetcher
        self._resolver = resolver

    def discover(self, url: str) -> LinkDiscoveryResult:
        started = time.perf_counter()
        try:
            safe = validate_url(url, resolve=True, resolver=self._resolver)
        except UnsafeURLError as exc:
            return LinkDiscoveryResult(url=url, blocked_reason=exc.reason)
        try:
            page = self._fetch(
                safe,
                timeout_s=self.settings.link_discovery_timeout_s,
                max_bytes=self.settings.link_discovery_max_bytes,
                resolver=self._resolver,
            )
        except UnsafeURLError as exc:            # a redirect hop pointed somewhere private
            return LinkDiscoveryResult(url=url, blocked_reason=exc.reason,
                                       latency_ms=(time.perf_counter() - started) * 1000.0)
        except LinkDiscoveryError as exc:
            return LinkDiscoveryResult(url=url, error=f"{exc.label}: {exc}"[:200],
                                       latency_ms=(time.perf_counter() - started) * 1000.0)
        links = extract_links(page.text, page.final_url) if page.text else []
        return LinkDiscoveryResult(
            url=url,
            final_url=page.final_url,
            links=links,
            content_type=page.content_type,
            bytes_read=page.bytes_read,
            truncated=page.truncated,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )
