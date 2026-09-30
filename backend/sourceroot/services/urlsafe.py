"""SSRF-safe URL validation, shared by link discovery now and document fetching next.

    validate_url(url)          -> normalized URL string, or raises UnsafeURLError
    canonical_url(url)         -> stable key for deduplication (no validation)

Policy (all rejections carry a stable `reason` for traces):
  scheme        only http / https
  credentials   user:pass@host is never followed
  malformed     unparsable, empty host, bad port
  blocked_host  localhost, *.localhost, *.local, *.internal, *.onion
  private_ip    loopback / RFC1918 / link-local / multicast / reserved / unspecified,
                for literal IPs AND for every address the hostname resolves to
  dns_failed    hostname does not resolve (we cannot prove it is public)

String checks alone are not enough because a public-looking hostname may resolve
to 10.0.0.1: when `resolve=True` (the default, and mandatory on the real request
path) every resolved address is checked. Callers doing the actual HTTP request
must validate immediately before connecting and re-validate every redirect hop.
Residual DNS-rebinding risk between validation and connect is documented here
and accepted for v1 link discovery (read-only, size- and time-bounded).
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})

_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal", ".onion")
_BLOCKED_HOSTS: frozenset[str] = frozenset({"localhost", "0.0.0.0", "broadcasthost"})

_DEFAULT_PORTS = {"http": 80, "https": 443}

# Tracking parameters removed from canonical keys only (never from the fetched URL).
_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAMS = frozenset({"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "source"})

Resolver = Callable[[str], list[str]]


class UnsafeURLError(ValueError):
    """Raised for any URL SourceRoot must not contact. `reason` is stable for traces."""

    def __init__(self, reason: str, url: str, detail: str = ""):
        self.reason = reason
        self.url = url
        msg = f"unsafe url ({reason}): {url}"
        super().__init__(f"{msg} — {detail}" if detail else msg)


def default_resolver(host: str) -> list[str]:
    """All IPv4/IPv6 addresses for `host` via the system resolver."""
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    return sorted({info[4][0] for info in infos})


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    )


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def validate_url(url: str, *, resolve: bool = True, resolver: Resolver | None = None) -> str:
    """Return the normalized URL if it is safe to contact; raise UnsafeURLError otherwise.

    resolve=False skips DNS (useful for cheap pre-filtering of many links); the
    request path MUST call with resolve=True.
    """
    if not isinstance(url, str) or not url.strip():
        raise UnsafeURLError("malformed", str(url), "empty")
    url = url.strip()
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise UnsafeURLError("malformed", url, str(exc)) from exc

    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UnsafeURLError("scheme", url, f"{scheme or '<none>'} is not http/https")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UnsafeURLError("credentials", url)
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise UnsafeURLError("malformed", url, "no host")
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeURLError("malformed", url, "bad port") from exc

    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise UnsafeURLError("blocked_host", url)

    literal = _literal_ip(host)
    if literal is not None:
        if not _ip_is_public(literal):
            raise UnsafeURLError("private_ip", url, str(literal))
    elif resolve:
        try:
            addresses = (resolver or default_resolver)(host)
        except (socket.gaierror, OSError) as exc:
            raise UnsafeURLError("dns_failed", url, str(exc)) from exc
        if not addresses:
            raise UnsafeURLError("dns_failed", url, "no addresses")
        for addr in addresses:
            ip = _literal_ip(addr)
            if ip is None or not _ip_is_public(ip):
                raise UnsafeURLError("private_ip", url, f"{host} -> {addr}")

    netloc = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def is_safe_url(url: str, *, resolve: bool = False, resolver: Resolver | None = None) -> bool:
    try:
        validate_url(url, resolve=resolve, resolver=resolver)
        return True
    except UnsafeURLError:
        return False


def canonical_url(url: str) -> str | None:
    """Deduplication key: lowercase scheme/host, drop 'www.', default port, fragment,
    tracking params, and trailing slash. Does NOT validate. None if unparsable."""
    try:
        parts = urlsplit(url.strip())
    except (ValueError, AttributeError):
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    if not scheme or not host:
        return None
    if host.startswith("www."):
        host = host[4:]
    try:
        port = parts.port
    except ValueError:
        return None
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{port}"
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES) and k.lower() not in _TRACKING_PARAMS
    ]
    return urlunsplit((scheme, host, path, urlencode(sorted(query)), ""))


def is_pdf_url_path(url: str | None) -> bool:
    """True when the URL path (ignoring query/fragment) ends in .pdf."""
    if not url:
        return False
    path = url.split("?", 1)[0].split("#", 1)[0].lower()
    return path.endswith(".pdf")


def url_domain(url: str) -> str | None:
    """Registrable-ish host without 'www.' (no PSL; good enough for a retrieval hint)."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    return host[4:] if host.startswith("www.") else (host or None)
