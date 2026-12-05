"""LLM claim segmenter: text -> checkable atomic claims, for ``claims.extract_atomic_claims``.

    ExtractedContent.text
     ↓  chunks of at most ``CHUNK_CHARS``           (the model never sees more than it can hold)
     ↓  OllamaClient.chat_json                       (schema-constrained, temperature 0)
    LLMSegmentation                                  (Pydantic; language fields only)
     ↓  span recovery                                (a span the model re-spaced is mapped back to the
                                                      exact original text; anything else stays as proposed
                                                      and is rejected by extract_atomic_claims)
    list[ClaimCandidate]

The segmenter proposes. ``extract_atomic_claims`` decides: it re-checks that every span is
copied from the content, that a rewrite adds no facts, and it parses numbers through
``numbers.py`` only. The model never judges truth and never sees retrieved documents.

Retry policy matches extraction: one attempt plus one structured repair per chunk. A chunk that
is still invalid raises ``ClaimSegmentationFailed``; model-infrastructure errors (``LLMError``)
propagate. A failed chunk never produces invented claims.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from sourceroot.claims import ClaimCandidate, ClaimKind
from sourceroot.services.llm import OllamaClient
from sourceroot.services.prompts import (
    SEGMENT_REPAIR_TEMPLATE,
    SEGMENT_SYSTEM_PROMPT,
    SEGMENT_USER_TEMPLATE,
)

CHUNK_CHARS = 3000
MAX_CLAIMS_PER_CHUNK = 6
MAX_CLAIMS_TOTAL = 20
DOCUMENT_CLAIMS_PER_CHUNK = 3   # a whole-page read keeps each reply short: output length is the latency
MAX_DOCUMENT_CHUNKS = 6         # a whole-page read stops after ~18,000 characters (6 model calls at most)
SEGMENT_NUM_PREDICT = 1600

NotCheckableReason = Literal["opinion", "prediction", "vague", "command_or_question", "boilerplate", "other"]


class ClaimSegmentationFailed(RuntimeError):
    """The model's output stayed invalid after the bounded repair. Not an empty document."""


class LLMSegmentClaim(BaseModel):
    """One proposed claim. No numeric value is allowed here: numbers.py parses statistic_text."""

    source_span: str = Field(min_length=1, max_length=1200)
    normalized_text: str = Field(min_length=1, max_length=600)
    claim_type: ClaimKind
    checkable: bool
    not_checkable_reason: NotCheckableReason | None = None
    statistic_text: str | None = Field(default=None, max_length=120)
    phenomenon: str | None = Field(default=None, max_length=300)
    population: str | None = Field(default=None, max_length=300)
    geography: str | None = Field(default=None, max_length=200)
    timeframe: str | None = Field(default=None, max_length=200)
    qualifier: str | None = Field(default=None, max_length=120)
    attribution: str | None = Field(default=None, max_length=200)
    quoted_speaker: str | None = Field(default=None, max_length=200)
    comparison_target: str | None = Field(default=None, max_length=300)
    entities: list[str] = Field(default_factory=list, max_length=12)


class LLMSegmentation(BaseModel):
    claims: list[LLMSegmentClaim] = Field(default_factory=list, max_length=12)


def _schema() -> dict[str, Any]:
    schema = LLMSegmentation.model_json_schema()
    item = schema["$defs"]["LLMSegmentClaim"]
    # Every field costs output tokens even when null, and output length is the latency. These are always
    # required; the rest may be omitted when the text does not state them (omitted means null).
    item["required"] = ["source_span", "normalized_text", "claim_type", "checkable", "statistic_text"]
    return schema


LLM_SEGMENT_SCHEMA: dict[str, Any] = _schema()


def schema_for(wanted: int) -> dict[str, Any]:
    """The reply schema with the list capped at ``wanted`` claims. Ollama enforces the schema while the model
    writes, so the cap stops it after that many claims; the prompt's "at most N" alone is not obeyed, and a
    reply that runs on past ``SEGMENT_NUM_PREDICT`` tokens is cut off mid-JSON and has to be asked again."""
    schema = json.loads(json.dumps(LLM_SEGMENT_SCHEMA))
    schema["properties"]["claims"]["maxItems"] = max(1, min(wanted, schema["properties"]["claims"].get("maxItems", wanted)))
    return schema

_WS = re.compile(r"\s+")


def chunk_text(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Split on paragraph, then sentence, then hard boundaries. Every chunk is a substring of ``text``."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + limit, len(text))
        if end < len(text):
            window = text[start:end]
            cut = max(window.rfind("\n\n"), window.rfind("\n"))
            if cut < limit // 2:
                cut = max(window.rfind(". "), window.rfind("? "), window.rfind("! "))
            if cut >= limit // 2:
                end = start + cut + 1
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        start = end
    return chunks


def recover_span(span: str, text: str) -> str:
    """Map a span the model re-spaced or re-cased onto the exact original text; otherwise return it unchanged."""
    if span in text:
        return span
    tokens = span.split()
    if not tokens:
        return span
    pattern = r"\s+".join(re.escape(token) for token in tokens)
    found = re.search(pattern, text) or re.search(pattern, text, re.IGNORECASE)   # the returned span is always the original text
    return found.group(0) if found else span


_FIGURE_WORDS = re.compile(
    r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty|hundred|"
    r"thousand|million|billion|trillion|half|double|twice|triple|dozen)\b", re.IGNORECASE)


def clean_statistic(statistic: str | None, span: str) -> str | None:
    """A figure phrase must be written in the span and contain a number. The model sometimes returns the
    claim's key phrase ("leading cause of death") or re-cases the span's words; either made a grounded claim
    fail extraction. Re-case it to the span's own spelling, and drop it when it holds no number at all."""
    if not statistic or not statistic.strip():
        return None
    phrase = recover_span(statistic.strip(), span)
    return phrase if _FIGURE_WORDS.search(phrase) else None


def _validate(raw: str) -> tuple[LLMSegmentation | None, str | None]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc.msg}"
    if not isinstance(data, dict):
        return None, "JSON must be an object"
    try:
        return LLMSegmentation.model_validate(data), None
    except ValidationError as exc:
        errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:3])
        return None, f"schema violation: {errs}"


def _fence_safe(text: str) -> str:
    return re.sub(r"</\s*content", "< /content", text, flags=re.IGNORECASE)


# --- echoes: a claim that only repeats another one with its source or its subject cut off -------------------------
# "The ministry said 1,043 people died" must not also yield a bare "1,043 people died" (that would present a report as
# a fact), and "more than a thousand deaths" is a fragment of "The failure caused more than a thousand deaths".
# An embedded fact under a non-reporting verb ("The mayor knew the water was contaminated") is NOT an echo and stays.
_ECHO_WORD = re.compile(r"[a-z0-9][a-z0-9.,%']*")
_REPORTING = re.compile(
    r"\b(?:said|says|stated|states|told|announced|reported|reports|claimed|claims|according\s+to|shows?|showed|"
    r"found|finds|revealed|reveals|estimates?|estimated)\b", re.IGNORECASE,
)


def _echo_words(text: str) -> set[str]:
    return {w.strip(".,") for w in _ECHO_WORD.findall(text.lower()) if len(w.strip(".,")) > 2}


def drop_echoes(candidates: list[ClaimCandidate]) -> tuple[list[ClaimCandidate], int]:
    """Candidates minus echoes, and how many were dropped. Deterministic; the longer claim is always kept."""
    def sourced(c: ClaimCandidate) -> bool:
        return bool(c.attribution) or bool(_REPORTING.search(c.normalized_text or ""))

    kept: list[ClaimCandidate] = []
    for i, a in enumerate(candidates):
        a_text = a.normalized_text or ""
        a_words = _echo_words(a_text)
        echo = False
        for j, b in enumerate(candidates):
            if i == j or not a_words:
                continue
            b_words = _echo_words(b.normalized_text or "")
            if len(b_words) <= len(a_words) or len(a_words & b_words) / len(a_words) < 0.9:
                continue
            if (sourced(b) and not sourced(a)) or a_text[:1].islower():
                echo = True
                break
        if not echo:
            kept.append(a)
    return kept, len(candidates) - len(kept)


def _candidate(claim: LLMSegmentClaim, span: str, model: str) -> ClaimCandidate:
    return ClaimCandidate(
        text=span,
        source_span=span,
        normalized_text=_WS.sub(" ", claim.normalized_text).strip(),
        claim_type=claim.claim_type,
        checkable=claim.checkable,
        not_checkable_reason=claim.not_checkable_reason,
        statistic_text=clean_statistic(claim.statistic_text, span),
        phenomenon=claim.phenomenon,
        population=claim.population,
        geography=claim.geography,
        timeframe=claim.timeframe,
        qualifier=claim.qualifier,
        attribution=claim.attribution,
        quoted_speaker=claim.quoted_speaker,
        comparison_target=claim.comparison_target,
        entities=list(claim.entities),
        origin="llm",
        model=model,
    )


class LLMClaimSegmenter:
    """Implements ``claims.ClaimSegmenter`` with a local model. Holds no state between calls."""

    def __init__(self, client: OllamaClient | None = None):
        self.client = client or OllamaClient()
        self.last_warnings: list[str] = []
        configured = getattr(self.client.settings, "max_claims", MAX_CLAIMS_TOTAL)
        self.max_claims = max(1, min(MAX_CLAIMS_TOTAL, configured))

    def segment(self, text: str) -> list[ClaimCandidate]:
        self.last_warnings = []
        model = self.client.settings.ollama_model
        candidates: list[ClaimCandidate] = []
        for index, chunk in enumerate(chunk_text(text or "")):
            # Ask for no more claims than will be kept: every claim written and then dropped is paid for in
            # output tokens, and output length is the latency.
            wanted = max(1, min(MAX_CLAIMS_PER_CHUNK, self.max_claims - len(candidates)))
            out = self._segment_chunk(chunk, index, wanted)
            for claim in out.claims:
                span = recover_span(claim.source_span, text)
                candidates.append(_candidate(claim, span, model))
            candidates, dropped = drop_echoes(candidates)
            if dropped:
                self.last_warnings.append(f"{dropped} claim(s) that only repeated another without its source or subject were dropped")
            if len(candidates) >= self.max_claims:
                self.last_warnings.append(f"claim list capped at {self.max_claims}")
                return candidates[:self.max_claims]
        return candidates

    def segment_document(self, text: str) -> list[ClaimCandidate]:
        """Read a whole page in a few large chunks instead of one call per paragraph.

        Claim selection used to call ``segment`` once per paragraph, which on a news article meant dozens of
        model calls (about 20 s each on the local 9B). Here the page is read once, in ``CHUNK_CHARS`` pieces,
        up to ``MAX_DOCUMENT_CHUNKS`` of them; the caller hands each claim back to the paragraph it came from.
        Every chunk asks for ``DOCUMENT_CLAIMS_PER_CHUNK`` claims whatever the per-run cap, because selection
        ranks the whole pool. A chunk the model keeps getting wrong is skipped with a warning; only all chunks failing
        is a failure."""
        self.last_warnings = []
        model = self.client.settings.ollama_model
        chunks = chunk_text(text or "")
        if len(chunks) > MAX_DOCUMENT_CHUNKS:
            self.last_warnings.append(
                f"only the first {MAX_DOCUMENT_CHUNKS} of {len(chunks)} parts of the page were read for claims"
            )
            chunks = chunks[:MAX_DOCUMENT_CHUNKS]
        candidates: list[ClaimCandidate] = []
        failed: list[str] = []
        for index, chunk in enumerate(chunks):
            try:
                out = self._segment_chunk(chunk, index, DOCUMENT_CLAIMS_PER_CHUNK)
            except ClaimSegmentationFailed as exc:
                failed.append(str(exc))
                continue
            for claim in out.claims:
                span = recover_span(claim.source_span, text)
                candidates.append(_candidate(claim, span, model))
        if chunks and len(failed) == len(chunks):
            raise ClaimSegmentationFailed(failed[-1])
        if failed:
            self.last_warnings.append(f"{len(failed)} part(s) of the page could not be read for claims")
        candidates, dropped = drop_echoes(candidates)
        if dropped:
            self.last_warnings.append(f"{dropped} claim(s) that only repeated another without its source or subject were dropped")
        return candidates

    def _segment_chunk(self, chunk: str, index: int, wanted: int = MAX_CLAIMS_PER_CHUNK) -> LLMSegmentation:
        system = SEGMENT_SYSTEM_PROMPT.replace("{max_claims}", str(wanted))
        attempts = self.client.settings.llm_max_attempts
        last_error, previous = "no attempt", ""
        safe = _fence_safe(chunk)
        for attempt in range(attempts):
            user = (
                SEGMENT_USER_TEMPLATE.format(text=safe) if attempt == 0
                else SEGMENT_REPAIR_TEMPLATE.format(error=last_error, previous=previous, text=safe)
            )
            chat = self.client.chat_json(system, user, schema_for(wanted), num_predict=SEGMENT_NUM_PREDICT)
            out, error = _validate(chat.content)
            if error is None and out is not None:
                return out
            last_error, previous = error or "rejected", chat.content
        raise ClaimSegmentationFailed(
            f"segment {index + 1} rejected after {attempts} attempt(s): {last_error}"
        )
