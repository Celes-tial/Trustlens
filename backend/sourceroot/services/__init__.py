"""SourceRoot services: the only layer allowed to talk to external processes.

Public entry point for claim extraction:

    from sourceroot.services import extract_claim
    result = extract_claim("70% of teenagers ...")   # -> Claim | ExtractionFailure
"""

from sourceroot.services.extraction import (
    ExtractionTrace,
    LLMClaimExtraction,
    extract_claim,
    extract_claim_with_trace,
)
from sourceroot.services.llm import (
    LLMError,
    LLMHTTPError,
    LLMModelMissingError,
    LLMTimeoutError,
    LLMUnavailableError,
    OllamaClient,
)

__all__ = [
    "ExtractionTrace",
    "LLMClaimExtraction",
    "LLMError",
    "LLMHTTPError",
    "LLMModelMissingError",
    "LLMTimeoutError",
    "LLMUnavailableError",
    "OllamaClient",
    "extract_claim",
    "extract_claim_with_trace",
]
