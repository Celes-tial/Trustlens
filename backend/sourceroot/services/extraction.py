"""Structured claim extraction: LLM for language, numbers.py for numbers.

    text
     ↓  OllamaClient.chat_json  (schema-constrained, temperature 0)
    LLMClaimExtraction          (validated by Pydantic; language fields only)
     ↓  deterministic checks    (statistic grounded in text, exactly one number)
    numbers.normalize_number    (value / unit / comparator — never from the LLM)
     ↓
    Claim | ExtractionFailure

Retry policy: at most `Settings.llm_max_attempts` (default 2) model calls — one
attempt plus one structured repair. Infrastructure errors (LLMError) propagate;
they are not extraction failures.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from sourceroot.contracts import (
    Claim,
    ClaimTarget,
    Direction,
    ExtractionFailure,
    NumericValue,
)
from sourceroot.numbers import extract_numeric_facts, normalize_number
from sourceroot.services.llm import OllamaClient
from sourceroot.services.prompts import (
    EXTRACTION_SYSTEM_PROMPT,
    EXTRACTION_USER_TEMPLATE,
    REPAIR_USER_TEMPLATE,
)

# --- LLM output schema (internal; NOT a SourceRoot contract) -----------------

NotCheckableReason = Literal["no_statistic", "opinion_or_motive", "other"]


class LLMClaimExtraction(BaseModel):
    """What the model is allowed to say. Language fields only — no numeric values."""

    checkable: bool
    not_checkable_reason: NotCheckableReason | None = None
    claim_text: str | None = None
    statistic_text: str | None = None
    population: str | None = None
    phenomenon: str | None = None
    qualifier: str | None = None
    geography: str | None = None
    time_period: str | None = None


LLM_OUTPUT_SCHEMA: dict[str, Any] = LLMClaimExtraction.model_json_schema()

# --- trace -------------------------------------------------------------------


@dataclass(frozen=True)
class AttemptRecord:
    latency_ms: float
    accepted: bool
    error: str | None
    raw_output: str


@dataclass
class ExtractionTrace:
    """Everything the eval harness and StageEvent need about one extraction."""

    text: str
    model: str
    result: Claim | ExtractionFailure
    llm_output: LLMClaimExtraction | None = None
    attempts: list[AttemptRecord] = field(default_factory=list)

    @property
    def attempts_used(self) -> int:
        return len(self.attempts)

    @property
    def total_latency_ms(self) -> float:
        return sum(a.latency_ms for a in self.attempts)


# --- deterministic helpers ---------------------------------------------------

_WS = re.compile(r"\s+")

_DECREASE_WORDS = re.compile(
    r"\b(reduc\w*|lower\w*|decreas\w*|cuts?|drop\w*|fell|falls?|declin\w*|suppress\w*|"
    r"fewer|less likely|shorter|slower)\b",
    re.IGNORECASE,
)
_INCREASE_WORDS = re.compile(
    # NB: explicit rise forms — a bare "ris\w*" would also match "risk".
    r"\b(increas\w*|rais\w*|higher|more likely|rise|rises|rising|risen|rose|grow\w*|"
    r"boost\w*|faster|longer|more productive|times (?:more|faster|higher|greater))\b",
    re.IGNORECASE,
)


def _norm(s: str) -> str:
    return _WS.sub(" ", s).strip().lower()


def _is_grounded(statistic_text: str, text: str) -> bool:
    """The statistic must be copied from the text, not paraphrased or invented."""
    return _norm(statistic_text) in _norm(text)


def infer_direction(text: str) -> Direction:
    """Deterministic direction cue from the claim wording; 'none' when unclear or mixed."""
    dec = bool(_DECREASE_WORDS.search(text))
    inc = bool(_INCREASE_WORDS.search(text))
    if dec and not inc:
        return "decrease"
    if inc and not dec:
        return "increase"
    return "none"


def _validate_output(raw: str, text: str) -> tuple[LLMClaimExtraction | None, str | None]:
    """Parse + schema-validate + ground-check one model output.

    Returns (accepted_output, None) or (schema_valid_output_or_None, error).
    A schema-valid but semantically rejected output is returned alongside its
    error so the caller can decide on a deterministic fallback.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc.msg}"
    if not isinstance(data, dict):
        return None, "JSON must be an object"
    try:
        out = LLMClaimExtraction.model_validate(data)
    except ValidationError as exc:
        errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:3])
        return None, f"schema violation: {errs}"

    if not out.checkable:
        return out, None

    if not out.statistic_text or not out.statistic_text.strip():
        return out, "checkable=true requires statistic_text"
    if not _is_grounded(out.statistic_text, text):
        return out, "statistic_text must be copied verbatim from the text"
    if normalize_number(out.statistic_text) is None:
        return out, "statistic_text must contain exactly one number as written in the text"
    return out, None


def _build_claim(
    text: str, out: LLMClaimExtraction, number: NumericValue, model: str, method: str
) -> Claim:
    target = ClaimTarget(
        number=number,
        phenomenon=(out.phenomenon or out.claim_text or text).strip(),
        population=out.population,
        geography=out.geography,
        time_period=out.time_period,
        qualifier_terms=[out.qualifier.strip()] if out.qualifier and out.qualifier.strip() else [],
        direction=infer_direction(text),
    )
    return Claim(
        raw_text=text,
        normalized_text=(out.claim_text or text).strip(),
        target=target,
        extraction_method=method,  # type: ignore[arg-type]
        extraction_model=model,
    )


def _not_checkable(text: str, out: LLMClaimExtraction) -> ExtractionFailure:
    facts = extract_numeric_facts(text)
    if out.not_checkable_reason == "no_statistic" and not facts:
        return ExtractionFailure(reason_code="extraction_no_statistic", detail=out.claim_text)
    # Opinion/motive, "other", or a contradictory "no statistic" when a number is present.
    detail = out.claim_text
    if out.not_checkable_reason == "no_statistic" and facts:
        detail = f"model reported no statistic but text contains {len(facts)} number(s)"
    return ExtractionFailure(reason_code="claim_not_checkable", detail=detail)


# --- public API --------------------------------------------------------------


def extract_claim_with_trace(text: str, client: OllamaClient | None = None) -> ExtractionTrace:
    """Extract one claim and return the full trace (attempts, latencies, raw outputs)."""
    text = (text or "").strip()
    client = client or OllamaClient()
    model = client.settings.ollama_model
    trace = ExtractionTrace(text=text, model=model, result=ExtractionFailure(
        reason_code="extraction_no_statistic", detail="empty input"))

    if not text:
        return trace  # nothing to send; no model call

    accepted: LLMClaimExtraction | None = None
    last_schema_valid: LLMClaimExtraction | None = None
    last_error: str | None = None
    previous_raw = ""

    for attempt in range(client.settings.llm_max_attempts):
        if attempt == 0:
            user = EXTRACTION_USER_TEMPLATE.format(text=text)
        else:
            user = REPAIR_USER_TEMPLATE.format(error=last_error, previous=previous_raw, text=text)

        chat = client.chat_json(EXTRACTION_SYSTEM_PROMPT, user, LLM_OUTPUT_SCHEMA)  # LLMError propagates
        out, error = _validate_output(chat.content, text)
        trace.attempts.append(
            AttemptRecord(latency_ms=chat.latency_ms, accepted=error is None,
                          error=error, raw_output=chat.content)
        )
        if out is not None:
            last_schema_valid = out
        if error is None:
            accepted = out
            break
        last_error, previous_raw = error, chat.content

    if accepted is not None:
        trace.llm_output = accepted
        if not accepted.checkable:
            trace.result = _not_checkable(text, accepted)
            return trace
        number = normalize_number(accepted.statistic_text or "")
        assert number is not None  # guaranteed by _validate_output
        trace.result = _build_claim(text, accepted, number, model, "llm")
        return trace

    # Deterministic fallback: the model produced valid language fields but a bad
    # statistic_text, and the text itself has exactly one number.
    if last_schema_valid is not None and last_schema_valid.checkable:
        facts = extract_numeric_facts(text)
        if len(facts) == 1:
            trace.llm_output = last_schema_valid
            trace.result = _build_claim(text, last_schema_valid, facts[0].number, model, "regex_fallback")
            return trace

    trace.result = ExtractionFailure(
        reason_code="extraction_failed",
        detail=f"model output rejected after {trace.attempts_used} attempt(s): {last_error}",
    )
    return trace


def extract_claim(text: str, client: OllamaClient | None = None) -> Claim | ExtractionFailure:
    """Convert a natural-language statistical claim into a Claim, or explain why not."""
    return extract_claim_with_trace(text, client).result
