"""Bounded HTML link discovery — parsing, bounds, safety; no network."""

from __future__ import annotations

from sourceroot.config import Settings
from sourceroot.services.linkdiscovery import (
    LinkDiscoverer,
    LinkDiscoveryError,
    extract_links,
)
from sourceroot.services.urlsafe import UnsafeURLError
from tests.fakes import FakePageFetcher, fake_link_discoverer, public_resolver

PAGE = """
<html><body>
  <nav><a href="/">Home</a> <a href="/about">About</a></nav>
  <p>Livestock accounts for 14.5% of emissions, according to the
     <a href="/3/i3437e/i3437e.pdf">full report (PDF)</a> and a
     <a href="https://doi.org/10.1000/xyz" rel="nofollow">peer-reviewed study</a>.</p>
  <a href="#top">Back to top</a>
  <a href="javascript:void(0)">menu</a>
  <a href="mailto:a@b.c">email</a>
  <a href="https://twitter.com/share?u=x">Share</a>
  <a href="/3/i3437e/i3437e.pdf">Download</a>
  <a>no href</a>
</body></html>
"""


def test_extract_links_resolves_relative_dedupes_and_drops_non_http():
    links = extract_links(PAGE, "https://www.fao.org/news/story/")
    hrefs = [l.href for l in links]
    assert "https://www.fao.org/" in hrefs
    assert "https://www.fao.org/3/i3437e/i3437e.pdf" in hrefs
    assert hrefs.count("https://www.fao.org/3/i3437e/i3437e.pdf") == 1          # dedupe by href
    assert "https://doi.org/10.1000/xyz" in hrefs
    assert not any(h.startswith(("javascript:", "mailto:", "#")) for h in hrefs)
    assert not any("#top" in h for h in hrefs)
    pdf = next(l for l in links if l.href.endswith(".pdf"))
    assert pdf.text == "full report (PDF)"                                       # first anchor wins
    study = next(l for l in links if "doi.org" in l.href)
    assert study.text == "peer-reviewed study" and study.rel == "nofollow"


def test_extract_links_survives_malformed_html():
    assert extract_links("<a href='https://x.org/a'>ok<div><a href=https://x.org/b", "https://x.org")[0].href == "https://x.org/a"
    assert extract_links("", "https://x.org") == []
    assert extract_links("<<<>>>", "https://x.org") == []


def test_discoverer_returns_links_and_bounds_metadata():
    disc, fetcher = fake_link_discoverer({"https://www.fao.org/news/": PAGE})
    result = disc.discover("https://www.fao.org/news/")
    assert result.ok
    assert result.final_url == "https://www.fao.org/news/"
    assert any(l.href.endswith(".pdf") for l in result.links)
    assert result.bytes_read == len(PAGE.encode()) and not result.truncated
    assert result.latency_ms is not None
    assert fetcher.calls == ["https://www.fao.org/news/"]


def test_discoverer_truncates_at_max_bytes():
    big = "<html>" + "<a href='https://x.org/a'>a</a>" * 5000 + "</html>"
    disc, _ = fake_link_discoverer({"https://x.org/": big}, settings=Settings(link_discovery_max_bytes=10_000))
    result = disc.discover("https://x.org/")
    assert result.ok and result.truncated and result.bytes_read == 10_000
    assert result.links and result.links[0].href == "https://x.org/a"


def test_discoverer_blocks_unsafe_urls_before_fetching():
    disc, fetcher = fake_link_discoverer({"http://localhost/": PAGE})
    for url, reason in [
        ("http://localhost/", "blocked_host"),
        ("http://127.0.0.1/", "private_ip"),
        ("http://10.1.2.3/", "private_ip"),
        ("http://169.254.169.254/", "private_ip"),
        ("file:///etc/hosts", "scheme"),
        ("https://user:pw@example.org/", "credentials"),
        ("https://reports.internal-example.org/", "private_ip"),         # resolves to 10.0.0.5
    ]:
        result = disc.discover(url)
        assert result.blocked_reason == reason, url
        assert not result.ok and result.links == []
    assert fetcher.calls == []


def test_discoverer_reports_fetch_errors_as_data():
    disc, _ = fake_link_discoverer({
        "https://x.org/timeout": LinkDiscoveryError("timeout", "slow"),
        "https://x.org/redirect-private": UnsafeURLError("private_ip", "http://10.0.0.1/"),
    })
    assert disc.discover("https://x.org/missing").error.startswith("http_error")
    assert disc.discover("https://x.org/timeout").error.startswith("timeout")
    assert disc.discover("https://x.org/redirect-private").blocked_reason == "private_ip"


def test_discoverer_passes_configured_bounds_to_fetcher():
    seen = {}

    def fetcher(url, *, timeout_s, max_bytes, resolver=None):
        seen.update(timeout_s=timeout_s, max_bytes=max_bytes)
        from sourceroot.services.linkdiscovery import FetchedPage
        return FetchedPage(url, "text/html", "", 0, False)

    disc = LinkDiscoverer(settings=Settings(link_discovery_timeout_s=3.5, link_discovery_max_bytes=20_000),
                          fetcher=fetcher, resolver=public_resolver)
    assert disc.discover("https://x.org/").ok
    assert seen == {"timeout_s": 3.5, "max_bytes": 20_000}


def test_fake_fetcher_is_a_page_fetcher():
    f = FakePageFetcher({"https://x.org/": "<a href='/a'>a</a>"})
    page = f("https://x.org/", timeout_s=1, max_bytes=100)
    assert page.text.startswith("<a")
