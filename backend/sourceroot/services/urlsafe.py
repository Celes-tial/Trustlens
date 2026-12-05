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
  blocked_content  an adult site (see services/contentsafety); refused on every fetch path, redirects included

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

from sourceroot.services.contentsafety import adult_link_reason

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


# Cloud instance-metadata endpoints. They are link-local or shared-address space, so they are already refused;
# naming them lets a caller (the security layer) say WHY, not just "private".
_METADATA_IPS = frozenset(ipaddress.ip_address(a) for a in (
    "169.254.169.254",     # AWS, Azure, GCP, OpenStack, DigitalOcean
    "169.254.170.2",       # AWS ECS task metadata
    "100.100.100.200",     # Alibaba Cloud
    "192.0.0.192",         # Oracle Cloud
    "fd00:ec2::254",       # AWS IPv6
))
# RFC 6598 shared address space (carrier-grade NAT). Not "private" to the ipaddress module, but never a public site.
_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")


def classify_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    """One of: public, metadata, loopback, unspecified, link_local, multicast, private, shared, reserved.

    Everything except ``public`` is refused by :func:`validate_url`; the name is only for explanations."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip in _METADATA_IPS:
        return "metadata"
    if ip.is_loopback:
        return "loopback"
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_link_local:
        return "link_local"
    if ip.is_multicast:
        return "multicast"
    if ip.is_private or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local):
        return "private"
    if isinstance(ip, ipaddress.IPv4Address) and ip in _SHARED_ADDRESS_SPACE:
        return "shared"
    if ip.is_reserved:
        return "reserved"
    return "public"


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return classify_ip(ip) == "public"


def _legacy_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """The forms ``inet_aton`` accepts and browsers resolve: 2130706433, 0x7f000001, 017700000001, 127.1,
    0x7f.0.0.1. A resolver may turn these into 127.0.0.1, so a string check that only knows dotted quads is not
    enough."""
    parts = host.split(".")
    if not 1 <= len(parts) <= 4:
        return None
    numbers: list[int] = []
    for part in parts:
        lowered = part.lower()
        try:
            if lowered.startswith("0x"):
                numbers.append(int(lowered[2:] or "0", 16))
            elif len(lowered) > 1 and lowered.startswith("0"):
                numbers.append(int(lowered, 8))
            elif lowered.isdigit():
                numbers.append(int(lowered, 10))
            else:
                return None
        except ValueError:
            return None
    *head, last = numbers
    if any(n > 255 for n in head) or last >= 256 ** (5 - len(numbers)):
        return None
    value = 0
    for n in head:
        value = (value << 8) | n
    value = (value << (8 * (5 - len(numbers)))) | last
    return ipaddress.IPv4Address(value)


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    bare = host.strip("[]")
    try:
        return ipaddress.ip_address(bare)
    except ValueError:
        return _legacy_ipv4(bare) if "[" not in host and ":" not in bare else None


def parse_ip_host(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The IP a host string denotes (including legacy numeric forms), or None for a real hostname."""
    return _literal_ip(host)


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
    adult = adult_link_reason(url)
    if adult:
        raise UnsafeURLError("blocked_content", url, adult)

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
