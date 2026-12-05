"""Internal timing for retrieval. Stored with the investigation and logged; never part of the public API.

Everything is wall-clock from ``time.perf_counter()`` (monotonic). A provider's ``*_ms`` is the wall
time the provider was busy, so with concurrent queries it can be less than the sum of its requests.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from typing import Iterator

from pydantic import BaseModel, Field

LOG = logging.getLogger("sourceroot.timing")


class SearchTiming(BaseModel):
    search_total_ms: float = 0.0        # router + ranking + provenance, i.e. federated_search
    router_ms: float = 0.0              # provider calls and merging, before provenance
    openalex_ms: float = 0.0
    crossref_ms: float = 0.0
    searxng_ms: float = 0.0
    ranking_ms: float = 0.0             # dedupe + prescreen + rank, summed over every time they ran
    provenance_ms: float = 0.0
    provider_request_count: int = 0     # provider queries actually sent
    query_count_planned: int = 0        # queries the builders produced across the selected providers
    query_count: int = 0                # queries actually sent (== provider_request_count)
    candidate_count: int = 0            # merged unique candidates after the provider stage
    searxng_planned: bool = False
    searxng_used: bool = False
    searxng_skip_reason: str | None = None
    fanout_rounds: dict[str, int] = Field(default_factory=dict)    # provider -> rounds run
    early_stop_reason: str | None = None
    provenance_parents_inspected: int = 0
    provenance_parents_allowed: int = 0
    provider_concurrency: int = 1
    query_concurrency: int = 1
    adaptive: bool = False


class ComparisonTiming(BaseModel):
    wall_ms: float = 0.0
    fetch_total_ms: float = 0.0         # summed over sources (can exceed wall_ms when sources run concurrently)
    parse_total_ms: float = 0.0
    localize_total_ms: float = 0.0
    sources_selected: int = 0
    sources_fetched: int = 0            # fetched successfully
    concurrency: int = 1


@contextmanager
def stopwatch() -> Iterator[list[float]]:
    """``with stopwatch() as t: ...`` then ``t[0]`` is the elapsed milliseconds."""
    box = [0.0]
    started = time.perf_counter()
    try:
        yield box
    finally:
        box[0] = (time.perf_counter() - started) * 1000.0


def log_timing(event: str, **fields: object) -> None:
    """One JSON line on the ``sourceroot.timing`` logger. Never raises."""
    try:
        if not logging.getLogger().handlers and not LOG.handlers:
            # Same lazy setup as ``observe.log_event``; without it the first
            # timing lines of a fresh worker are dropped at the WARNING default.
            logging.basicConfig(level=logging.INFO)
        LOG.info(json.dumps({"event": event, **fields}, default=str, sort_keys=True))
    except Exception:  # noqa: BLE001 - observability must never fail a run
        pass
