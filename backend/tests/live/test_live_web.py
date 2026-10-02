"""Opt-in live tests against a real SearXNG instance (general web retrieval).

Run explicitly:   uv run pytest -m live_web_retrieval -v
Excluded from the ordinary suite by `addopts` in pyproject.toml.

Requires SEARXNG_BASE_URL to point at an instance with JSON output enabled
(settings.yml -> search.formats: [html, json]). Infrastructure problems SKIP
with an explicit INFRASTRUCTURE message; they are never reported as passes.
External results change: we assert shape and presence, never exact ranking.
"""

from __future__ import annotations

import pytest

from sourceroot.contracts import ClaimTarget
from sourceroot.numbers import normalize_number
from sourceroot.pipeline import retrieve_sources_with_trace
from sourceroot.services.linkdiscovery import LinkDiscoverer
from sourceroot.services.search import SearchError
from sourceroot.services.searxng import SearXNGClient

pytestmark = pytest.mark.live_web_retrieval

LIVESTOCK = ClaimTarget(
    number=normalize_number("14.5%"),  # type: ignore[arg-type]
    phenomenon="livestock greenhouse gas emissions",
    population="human-caused greenhouse gas emissions",
)


@pytest.fixture(scope="module")
def client() -> SearXNGClient:
    c = SearXNGClient()
    if c.settings.web_search_provider != "searxng":
        pytest.skip("INFRASTRUCTURE: WEB_SEARCH_PROVIDER is not searxng")
    try:
        c.search("livestock emissions", limit=1)
    except SearchError as exc:
        pytest.skip(f"INFRASTRUCTURE: SearXNG unreachable/unusable at {c.settings.searxng_base_url} — {exc}")
    return c


def test_searxng_returns_normalized_web_candidates(client: SearXNGClient):
    result = client.search("livestock greenhouse gas emissions report", limit=5)
    assert result.raw_count >= 1, "SearXNG answered but returned no results"
    assert result.candidates
    c = result.candidates[0]
    assert c.provider == "web_search"
    assert c.document.url.startswith("http")
    assert c.document.canonical_key.startswith(("doi:", "url:"))
    assert c.document.fetch_status == "not_fetched"
    assert c.source_name


def test_frozen_livestock_claim_web_only(client: SearXNGClient):
    run = retrieve_sources_with_trace(LIVESTOCK, web=client)
    assert run.trace.web is not None and run.trace.web.failed is None, run.trace.web
    assert run.candidates, run.trace
    assert any(c.score_terms.get("phenomenon_overlap", 0) > 0 for c in run.candidates)


def test_livestock_combined_with_link_discovery_runs_end_to_end(client: SearXNGClient):
    """Scholarly + web + depth-1 links. Asserts the pipeline completes with a coherent
    trace, not that any specific document is found (that is the smoke CLI's job)."""
    from sourceroot.services.openalex import OpenAlexClient
    from sourceroot.services.search import SearchUnavailableError

    openalex = OpenAlexClient()
    try:
        openalex.search_works("livestock", limit=1)
    except SearchUnavailableError:
        openalex = None  # type: ignore[assignment]

    run = retrieve_sources_with_trace(
        LIVESTOCK,
        scholarly=openalex,
        web=client,
        reference_provider=openalex,
        link_discoverer=LinkDiscoverer(),
        expansion_max_parents=2,
    )
    assert run.candidates
    assert run.trace.final_count == len(run.candidates)
    if run.trace.expansion is not None:
        assert run.trace.expansion.max_depth == 1
        keys = {c.document.canonical_key for c in run.candidates}
        for link in run.provenance:
            assert link.parent_key in keys or link.child_key in keys
            assert link.parent_key != link.child_key
