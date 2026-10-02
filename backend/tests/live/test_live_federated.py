"""Opt-in live smoke for federated_search.

Normal pytest does not run this. SearXNG is not started. A successful run is
partial: OpenAlex and Crossref may answer, and the unregistered web provider
stays on the plan as unavailable.

    py -3.14 -m pytest tests/live/test_live_federated.py -o addopts= -m live_federated
"""

from __future__ import annotations

import pytest

from sourceroot.pipeline.federated import federated_search
from sourceroot.pipeline.router import SearchRouter
from sourceroot.services.crossref import CrossrefClient
from sourceroot.services.openalex import OpenAlexClient
from tests.retrieval.test_federated import livestock_claim

pytestmark = pytest.mark.live_federated


def test_live_federated_smoke_is_partial_without_searxng():
    openalex = OpenAlexClient()
    router = SearchRouter(
        {"openalex": openalex, "crossref": CrossrefClient()},
        max_queries=1,
        per_query_limit=2,
        max_results=5,
    )
    result = federated_search(
        router,
        claim=livestock_claim(),
        reference_provider=openalex,
        expansion_max_parents=1,
    )
    scholarly = [item for item in result.provider_executions if item.provider in {"openalex", "crossref"}]
    if result.status == "failed" or not any(item.status == "success" for item in scholarly):
        detail = "; ".join(f"{item.provider} {item.failure_code}" for item in scholarly)
        pytest.skip(f"OpenAlex and Crossref did not answer: {detail}")
    web = next(item for item in result.provider_executions if item.provider == "searxng")
    assert web.status == "unavailable"
    assert result.status == "partial"
    assert result.counts.final_unique_sources >= 1
    assert result.expansion is None or result.expansion.max_depth == 1
