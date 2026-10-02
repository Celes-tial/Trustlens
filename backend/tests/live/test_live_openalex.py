"""Opt-in live tests against the real OpenAlex API.

Run explicitly:   uv run pytest -m live_retrieval -v
Excluded from the ordinary suite by `addopts` in pyproject.toml.

Infrastructure checks (reachable? schema parses?) are separate from the
quality check (a frozen claim returns candidates), and the quality check SKIPS
when the infrastructure is missing. External indexes change: we assert
presence and shape, never exact ranking.
"""

from __future__ import annotations

import pytest

from sourceroot.contracts import ClaimTarget
from sourceroot.numbers import normalize_number
from sourceroot.pipeline import retrieve_candidates_with_trace
from sourceroot.services.openalex import OpenAlexClient
from sourceroot.services.search import SearchError, SearchUnavailableError

pytestmark = pytest.mark.live_retrieval

LIVESTOCK = ClaimTarget(
    number=normalize_number("14.5%"),  # type: ignore[arg-type]
    phenomenon="livestock greenhouse gas emissions",
    population="human-caused greenhouse gas emissions",
)


@pytest.fixture(scope="module")
def client() -> OpenAlexClient:
    return OpenAlexClient()


@pytest.fixture(scope="module")
def ready_client(client: OpenAlexClient) -> OpenAlexClient:
    try:
        client.search_works("livestock emissions", limit=1)
    except SearchUnavailableError as exc:
        pytest.skip(f"INFRASTRUCTURE: OpenAlex unreachable — {exc}")
    return client


def test_openalex_reachable(client: OpenAlexClient):
    try:
        result = client.search_works("livestock greenhouse gas emissions", limit=3)
    except SearchError as exc:
        pytest.fail(f"OpenAlex not reachable at {client.settings.openalex_base_url}: {exc}")
    assert result.raw_count >= 1


def test_real_schema_parses_into_candidates(ready_client: OpenAlexClient):
    result = ready_client.search_works("livestock greenhouse gas emissions", limit=5)
    assert result.candidates, "no candidates normalized from a real response"
    c = result.candidates[0]
    assert c.provider == "openalex"
    assert c.external_id and c.external_id.startswith("https://openalex.org/W")
    assert c.document.title
    assert c.document.url.startswith("http")
    assert c.document.canonical_key.startswith(("doi:", "url:"))
    assert c.document.fetch_status == "not_fetched"
    # at least one of the five should have a plain-text abstract
    assert any(x.abstract for x in result.candidates)


def test_frozen_livestock_claim_returns_candidates(ready_client: OpenAlexClient):
    run = retrieve_candidates_with_trace(LIVESTOCK, provider=ready_client)
    assert run.candidates, run.trace
    assert run.trace.reason_code is None
    assert run.trace.raw_candidate_count >= run.trace.deduplicated_count >= run.trace.ranked_count
    assert all(t.error is None for t in run.trace.query_traces), run.trace.query_traces
    # Not fragile ranking — just that relevance signal exists somewhere in the top results.
    assert any(c.score_terms.get("phenomenon_overlap", 0) > 0 for c in run.candidates)
