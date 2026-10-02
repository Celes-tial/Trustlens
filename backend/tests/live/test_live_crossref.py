"""Opt-in live test against the real Crossref API.

Run explicitly:   py -3.14 -m pytest tests/live/test_live_crossref.py -o addopts= -m live_crossref
Excluded from the ordinary suite by `addopts` in pyproject.toml.
"""

from __future__ import annotations

import pytest

from sourceroot.services.crossref import CrossrefClient
from sourceroot.services.search import SearchError, SearchUnavailableError

pytestmark = pytest.mark.live_crossref

DOI = "10.1186/2041-7136-4-1"


def test_live_crossref_resolves_a_stable_doi():
    client = CrossrefClient()
    try:
        cand = client.lookup_doi(DOI)
    except SearchUnavailableError as exc:
        pytest.skip(f"INFRASTRUCTURE: Crossref unreachable — {exc}")
    except SearchError as exc:
        pytest.fail(f"Crossref DOI lookup failed: {exc}")
    assert cand is not None
    assert cand.provider == "crossref"
    assert cand.found_by == ["crossref"]
    assert cand.document.doi == DOI
    assert cand.document.canonical_key == f"doi:{DOI}"
    assert cand.document.title
    assert cand.document.url.startswith("http")
