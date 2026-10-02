"""Composition root for the worker. Routes do not import this module.

Clients are constructed here, when a job runs, not when the API module is imported.
"""

from __future__ import annotations

from sourceroot.claims import DeterministicClaimSegmenter
from sourceroot.config import Settings, load_settings
from sourceroot.investigation.runner import InvestigationRunner
from sourceroot.pipeline.router import SearchRouter
from sourceroot.services.crossref import CrossrefClient
from sourceroot.services.fetch import Fetcher
from sourceroot.services.llm import OllamaClient
from sourceroot.services.openalex import OpenAlexClient
from sourceroot.services.searxng import SearXNGClient


def build_runner(settings: Settings | None = None) -> InvestigationRunner:
    """Wire the existing pipeline. A missing provider stays out of the registry."""
    configured = settings if settings is not None else load_settings()
    openalex = OpenAlexClient(configured)
    providers: dict = {"openalex": openalex, "crossref": CrossrefClient(configured)}
    if configured.web_search_provider != "none":
        providers["searxng"] = SearXNGClient(configured)
    return InvestigationRunner(
        segmenter=DeterministicClaimSegmenter(),
        router=SearchRouter(providers),
        fetcher=Fetcher(configured),
        stance_client=OllamaClient(configured),
        reference_provider=openalex,
        settings=configured,
    )
