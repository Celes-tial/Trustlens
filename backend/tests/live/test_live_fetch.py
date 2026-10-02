"""Opt-in live acquisition tests: `pytest -m live_fetch`. Deselected by default (pyproject addopts).

Two stable public documents; assertions are structural only (no exact long text).
"""

from __future__ import annotations

import pytest

from sourceroot.config import load_settings
from sourceroot.parsing import ParsedDocument, parse
from sourceroot.services.blobstore import BlobStore
from sourceroot.services.fetch import Fetcher

pytestmark = pytest.mark.live_fetch

# IETF RFC pages are plain server-rendered HTML with stable URLs and no JavaScript requirement.
LIVE_HTML = "https://www.rfc-editor.org/rfc/rfc9110.html"
# W3C's canonical "dummy.pdf"-style sample is tiny and stable; used widely as a public PDF probe.
LIVE_PDF = "https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf"


@pytest.fixture
def fetcher(tmp_path):
    return Fetcher(load_settings(), store=BlobStore(tmp_path / "blobs"))


def test_live_public_html_page_is_acquired_and_parsed(fetcher):
    r = fetcher.fetch(LIVE_HTML)
    assert r.ok, (r.reason_code, r.error)
    assert r.detected_type == "html"
    assert r.sha256 and r.blob_path
    parsed = parse(r, isolate=False)
    assert isinstance(parsed, ParsedDocument), parsed
    assert parsed.title and len(parsed.blocks) > 20


def test_live_public_pdf_is_acquired_and_parsed(fetcher):
    r = fetcher.fetch(LIVE_PDF)
    assert r.ok, (r.reason_code, r.error)
    assert r.detected_type == "pdf"
    parsed = parse(r, isolate=False)
    # The sample PDF is one near-empty page; either a document or a typed scanned_no_text is acceptable.
    if isinstance(parsed, ParsedDocument):
        assert parsed.page_count >= 1
    else:
        assert parsed.reason_code.startswith("source_parse_failed:")


def test_live_redirect_chain_is_recorded(fetcher):
    r = fetcher.fetch("http://www.rfc-editor.org/rfc/rfc9110.html")       # http -> https redirect
    assert r.ok, (r.reason_code, r.error)
    assert len(r.redirect_chain) >= 2
    assert r.final_url.startswith("https://")
