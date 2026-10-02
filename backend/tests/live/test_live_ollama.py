"""Opt-in live tests against a real local Ollama.

Run explicitly:   uv run pytest -m live_llm -v
Excluded from the ordinary suite by `addopts = -m 'not live_llm'`.

Infrastructure checks (reachable? model installed?) are separate tests from
extraction-quality checks, and quality tests SKIP (not fail) when infrastructure
is missing, so the two failure classes are never confused.
"""

from __future__ import annotations

import pytest

from sourceroot.contracts import Claim, ExtractionFailure
from sourceroot.services import (
    LLMError,
    LLMModelMissingError,
    LLMUnavailableError,
    OllamaClient,
    extract_claim_with_trace,
)

pytestmark = pytest.mark.live_llm


@pytest.fixture(scope="module")
def client() -> OllamaClient:
    return OllamaClient()


@pytest.fixture(scope="module")
def ready_client(client: OllamaClient) -> OllamaClient:
    """Skip quality tests when the infrastructure is not there."""
    try:
        client.ensure_model_available()
    except LLMUnavailableError as exc:
        pytest.skip(f"INFRASTRUCTURE: Ollama unreachable — {exc}")
    except LLMModelMissingError as exc:
        pytest.skip(f"INFRASTRUCTURE: {exc}")
    return client


# --- infrastructure ----------------------------------------------------------


def test_ollama_reachable(client: OllamaClient):
    try:
        models = client.list_models()
    except LLMUnavailableError as exc:
        pytest.fail(f"Ollama not reachable at {client.settings.ollama_base_url}: {exc}")
    assert isinstance(models, list)


def test_configured_model_installed(client: OllamaClient):
    try:
        client.ensure_model_available()
    except LLMError as exc:
        pytest.fail(str(exc))


# --- request + structured output ---------------------------------------------


def test_request_succeeds_with_valid_structured_output(ready_client: OllamaClient):
    trace = extract_claim_with_trace("93% of bottled water contains microplastics.", ready_client)
    assert trace.attempts_used >= 1
    assert trace.attempts[-1].accepted, trace.attempts[-1].error
    assert isinstance(trace.result, Claim)
    assert trace.result.target.number.value == 93.0
    assert trace.result.target.number.kind == "percent"


def test_non_statistical_input_is_a_failure_contract(ready_client: OllamaClient):
    result = extract_claim_with_trace("Coffee is good for you.", ready_client).result
    assert isinstance(result, ExtractionFailure)
    assert result.reason_code in ("extraction_no_statistic", "claim_not_checkable")
