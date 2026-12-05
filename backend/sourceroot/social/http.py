"""A small, bounded GET for the few public JSON/media URLs a platform resolver is allowed to read.

``services.fetch.Fetcher`` is a DOCUMENT fetcher: it refuses anything that is not a PDF or HTML page. A platform's
public embed endpoint answers JSON and its media CDN answers images and video, so this module adds the missing
shape WITHOUT a second network stack. It reuses what already enforces safety:

* ``services.urlsafe.validate_url`` (DNS-resolved SSRF validation) on the first URL and on every redirect hop;
* the ``StreamTransport`` abstraction (httpx behind it, no redirects, no cookies, no env proxies, fakes in tests);
* the same per-request timeouts from ``Settings``.

On top of that it adds what the platform case needs: a host ALLOWLIST (a resolver may only talk to the platform's
own embed host and its own media CDN), a declared content-type allowlist, and a hard byte cap enforced while
streaming. It never sends credentials or cookies, never follows a redirect off the allowlist, and never raises for
a per-URL problem: the outcome carries a stable label instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from sourceroot.config import Settings, load_settings
from sourceroot.services.fetch import HttpxStreamTransport, StreamTransport, TransportError
from sourceroot.services.urlsafe import Resolver, UnsafeURLError, validate_url

_CHUNK = 65536

# Stable labels. ``blocked`` means the host refused us (login wall, anti-automation); it is never "worked around".
OK = "ok"
BLOCKED = "blocked"               # 401 / 403 / 429 / 451
NOT_FOUND = "not_found"           # 404 / 410
UNAVAILABLE = "unavailable"       # timeout, connection failure, 5xx, other statuses
TOO_LARGE = "too_large"
UNSUPPORTED_TYPE = "unsupported_type"
UNSAFE_URL = "unsafe_url"         # failed SSRF validation, or off the allowlist
EMPTY = "empty"


@dataclass
class HttpOutcome:
    label: str
    status: int | None = None
    body: bytes = b""
    content_type: str | None = None
    final_url: str | None = None
    detail: str = ""
    redirects: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.label == OK


def host_allowed(host: str, allowed: frozenset[str] | None) -> bool:
    """True when ``host`` is one of ``allowed`` or a subdomain of one. ``None`` allows any (already validated) host."""
    if allowed is None:
        return True
    host = host.lower().rstrip(".")
    return any(host == name or host.endswith("." + name) for name in allowed)


class PublicHttp:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: StreamTransport | None = None,
        resolver: Resolver | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self._transport: StreamTransport = transport or HttpxStreamTransport()
        self._resolver = resolver

    def get(
        self,
        url: str,
        *,
        allowed_hosts: frozenset[str] | None,
        max_bytes: int,
        accept: str = "application/json",
        content_types: tuple[str, ...] | None = None,
    ) -> HttpOutcome:
        s = self.settings
        chain: list[str] = []
        current = url
        headers = {"User-Agent": s.user_agent, "Accept": accept}
        for _ in range(s.fetch_max_redirects + 1):
            try:
                current = validate_url(current, resolve=True, resolver=self._resolver)
            except UnsafeURLError as exc:
                return HttpOutcome(UNSAFE_URL, detail=exc.reason, redirects=chain)
            host = urlsplit(current).hostname or ""
            if not host_allowed(host, allowed_hosts):
                return HttpOutcome(UNSAFE_URL, detail="host_not_allowed", redirects=chain)
            chain.append(current)
            try:
                with self._transport.open(
                    current, headers, connect_timeout_s=s.fetch_connect_timeout_s, read_timeout_s=s.fetch_read_timeout_s,
                ) as response:
                    status = response.status
                    if 300 <= status < 400:
                        location = response.headers.get("location")
                        if not location:
                            return HttpOutcome(UNAVAILABLE, status, final_url=current, detail="redirect_without_location")
                        current = urljoin(current, location)
                        continue
                    if status in (401, 403, 429, 451):
                        return HttpOutcome(BLOCKED, status, final_url=current, redirects=chain)
                    if status in (404, 410):
                        return HttpOutcome(NOT_FOUND, status, final_url=current, redirects=chain)
                    if status >= 400:
                        return HttpOutcome(UNAVAILABLE, status, final_url=current, redirects=chain)
                    declared = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower() or None
                    if content_types is not None and (declared is None or not _type_ok(declared, content_types)):
                        return HttpOutcome(
                            UNSUPPORTED_TYPE, status, content_type=declared, final_url=current, redirects=chain,
                        )
                    raw_length = response.headers.get("content-length", "")
                    if raw_length.strip().isdigit() and int(raw_length.strip()) > max_bytes:
                        return HttpOutcome(TOO_LARGE, status, content_type=declared, final_url=current, redirects=chain)
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            return HttpOutcome(
                                TOO_LARGE, status, content_type=declared, final_url=current, redirects=chain,
                            )
                        chunks.append(chunk)
            except TransportError as exc:
                return HttpOutcome(UNAVAILABLE, final_url=current, detail=exc.label, redirects=chain)
            body = b"".join(chunks)
            if not body:
                return HttpOutcome(EMPTY, status, content_type=declared, final_url=current, redirects=chain)
            return HttpOutcome(OK, status, body, declared, current, redirects=chain)
        return HttpOutcome(UNAVAILABLE, detail="redirect_limit", redirects=chain)


def _type_ok(declared: str, allowed: tuple[str, ...]) -> bool:
    return any(declared == item or (item.endswith("/*") and declared.startswith(item[:-1])) for item in allowed)
