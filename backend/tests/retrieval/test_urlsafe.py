"""URL security policy â€” the same validator the document fetcher will reuse. Offline."""

from __future__ import annotations

import pytest

from sourceroot.services.urlsafe import (
    UnsafeURLError,
    canonical_url,
    is_safe_url,
    url_domain,
    validate_url,
)
from tests.fakes import public_resolver


def reason(url: str, **kw) -> str:
    with pytest.raises(UnsafeURLError) as info:
        validate_url(url, **kw)
    return info.value.reason


# --- rejected ------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/admin",
        "http://localhost:8080/search",
        "http://LOCALHOST/",
        "http://foo.localhost/",
        "http://printer.local/",
        "http://db.internal/",
    ],
)
def test_localhost_and_internal_hostnames_blocked(url):
    assert reason(url, resolve=False) == "blocked_host"


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://127.0.0.1:8000/x", "http://[::1]/", "http://0.0.0.0/"])
def test_loopback_blocked(url):
    assert reason(url, resolve=False) in {"private_ip", "blocked_host"}


@pytest.mark.parametrize(
    "url",
    ["http://10.0.0.1/", "http://10.255.255.254/x", "http://172.16.0.1/", "http://172.31.255.1/", "http://192.168.1.10/"],
)
def test_rfc1918_private_blocked(url):
    assert reason(url, resolve=False) == "private_ip"


@pytest.mark.parametrize("url", ["http://169.254.169.254/latest/meta-data", "http://[fe80::1]/"])
def test_link_local_blocked(url):
    assert reason(url, resolve=False) == "private_ip"


def test_ipv4_mapped_ipv6_private_blocked():
    assert reason("http://[::ffff:10.0.0.1]/", resolve=False) == "private_ip"


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://ftp.example.org/pub", "gopher://x", "javascript:alert(1)", "data:text/html,hi"])
def test_non_http_schemes_blocked(url):
    assert reason(url, resolve=False) == "scheme"


@pytest.mark.parametrize("url", ["https://user:pass@example.org/", "https://user@example.org/", "https://a:b@10.0.0.1/"])
def test_credential_bearing_urls_blocked(url):
    assert reason(url, resolve=False) == "credentials"


@pytest.mark.parametrize("url", ["", "   ", "https://", "https:///path", "http://example.org:99999/", "not a url"])
def test_malformed_urls_blocked(url):
    assert reason(url, resolve=False) in {"malformed", "scheme"}


def test_hostname_resolving_to_private_ip_is_blocked_even_when_it_looks_public():
    # String checks alone would accept this; DNS resolution is what catches it.
    assert reason("https://reports.internal-example.org/x.pdf", resolver=public_resolver) == "private_ip"
    assert reason("https://ok.example.org/", resolver=lambda h: ["93.184.216.35", "192.168.0.9"]) == "private_ip"


def test_dns_failure_is_rejected_not_assumed_public():
    import socket

    def failing(host):
        raise socket.gaierror("no such host")

    assert reason("https://nope.example.org/", resolver=failing) == "dns_failed"
    assert reason("https://nope.example.org/", resolver=lambda h: []) == "dns_failed"


# --- accepted --------------------------------------------------------------------


def test_ordinary_https_url_accepted_and_normalized():
    out = validate_url("HTTPS://WWW.FAO.ORG:443/3/i3437e/i3437e.pdf#page=2", resolver=public_resolver)
    assert out == "https://www.fao.org/3/i3437e/i3437e.pdf"


def test_public_literal_ip_accepted():
    assert validate_url("http://93.184.216.34/report", resolve=False) == "http://93.184.216.34/report"


def test_resolve_false_skips_dns_but_keeps_string_policy():
    assert is_safe_url("https://reports.internal-example.org/")             # no DNS -> passes strings
    assert not is_safe_url("https://reports.internal-example.org/", resolve=True, resolver=public_resolver)
    assert not is_safe_url("http://localhost/")


def test_error_carries_reason_and_url_for_traces():
    with pytest.raises(UnsafeURLError) as info:
        validate_url("file:///x")
    assert info.value.reason == "scheme"
    assert info.value.url == "file:///x"


# --- canonical url (dedupe key) -----------------------------------------------------


def test_canonical_url_normalizes_host_case_www_port_fragment_tracking_and_slash():
    a = canonical_url("HTTPS://WWW.Example.org:443/Report/?utm_source=x&b=2&a=1#top")
    b = canonical_url("https://example.org/Report?a=1&b=2")
    assert a == b == "https://example.org/Report?a=1&b=2"


def test_canonical_url_keeps_meaningful_differences():
    assert canonical_url("https://example.org/a") != canonical_url("https://example.org/b")
    assert canonical_url("https://example.org/a?id=1") != canonical_url("https://example.org/a?id=2")
    assert canonical_url("http://example.org/a") != canonical_url("https://example.org/a")
    assert canonical_url("https://example.org:8443/a") != canonical_url("https://example.org/a")


def test_canonical_url_unparsable_returns_none():
    assert canonical_url("") is None
    assert canonical_url("not a url") is None
    assert canonical_url("http://example.org:bad/") is None


def test_url_domain_strips_www():
    assert url_domain("https://www.fao.org/x") == "fao.org"
    assert url_domain("https://data.gov.uk/x") == "data.gov.uk"
    assert url_domain("nope") is None
