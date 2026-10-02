"""SourceRoot v1 data contracts.

FROZEN (finalized in the cleanup pass: fetch state, ExtractionFailure, and the
range_match numeric kind). Do not edit without four-member sign-off. Every
pipeline stage is a pure function over these types; the database persists
one-to-one sub-objects as JSONB. Fields here are the v1-required set from the
pre-implementation review (Part 4); speculative fields with no consumer were
deliberately removed.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator

from sourceroot.reason_codes import is_valid_reason_code


def _optional_reason_code(code: str | None) -> str | None:
    """Shared validator: optional reason-code fields must come from the registry."""
    if code is not None and not is_valid_reason_code(code):
        raise ValueError(f"unknown reason code: {code!r}")
    return code


# --- shared enums ------------------------------------------------------------

NumberKind = Literal["percent", "count", "ratio", "multiplier", "fraction", "other"]
Comparator = Literal["eq", "gt", "lt", "gte", "lte", "approx", "up_to"]
Direction = Literal["increase", "decrease", "level", "none"]

NumericMatchKind = Literal[
    "exact",
    "rounded",
    "within_tolerance",
    "range_match",
    "transformed",
    "comparator_satisfied",
    "no_match",
]
PopulationMatch = Literal["same", "different", "uncertain", "not_in_claim"]
DocType = Literal["journal_article", "preprint", "report", "web_page", "unknown"]
DocVersion = Literal["published", "accepted", "submitted", "unknown"]
# A Document starts life "not_fetched": we have a candidate reference but have not
# yet retrieved bytes. Never default to "ok" before a successful fetch.
FetchStatus = Literal["not_fetched", "ok", "not_oa", "fetch_failed", "parse_failed"]
Provider = Literal["openalex", "semantic_scholar", "web_search", "link_follow", "crossref"]
LocationKind = Literal["paragraph", "table_row", "caption", "abstract"]
Outcome = Literal["figure_confirmed", "figure_mismatch", "could_not_verify"]
JobStatus = Literal["queued", "running", "succeeded", "failed", "timed_out"]
Stage = Literal[
    "extract", "query", "search_scholarly", "search_web", "prescreen", "select",
    "resolve_oa", "fetch", "parse", "chunk", "localize", "compare", "verdict", "render",
]

# --- numeric primitives ------------------------------------------------------


class NumericValue(BaseModel):
    """A single normalized numeric quantity extracted from claim or source text.

    A range is represented by setting BOTH range_low and range_high; `value` then
    holds the midpoint for display/convenience only.
    """

    raw: str
    value: float
    kind: NumberKind
    unit: str | None = None
    comparator: Comparator = "eq"
    range_low: float | None = None
    range_high: float | None = None


class NumericFact(BaseModel):
    """A NumericValue located at a character span inside a passage."""

    number: NumericValue
    char_start: int
    char_end: int


# --- claim side --------------------------------------------------------------


class ClaimTarget(BaseModel):
    """The single statistic a Claim asserts. Non-checkable input never becomes a
    ClaimTarget — it is an ExtractionFailure instead."""

    number: NumericValue
    phenomenon: str
    population: str | None = None
    geography: str | None = None       # detected + flagged only in v1
    time_period: str | None = None     # detected + flagged only in v1
    qualifier_terms: list[str] = Field(default_factory=list)
    direction: Direction = "none"


class Claim(BaseModel):
    """A successfully extracted, checkable statistical claim.

    STRICT by design: a Claim always has exactly one target. Failure to extract a
    valid claim is NOT modeled by making fields optional here — it is a separate
    type, ExtractionFailure. See ExtractionResult.
    """

    raw_text: str
    normalized_text: str
    target: ClaimTarget                # exactly one target in v1
    extraction_method: Literal["llm", "regex_fallback"]
    extraction_model: str | None = None


ExtractionFailureReason = Literal[
    "extraction_failed",       # the extractor errored / produced invalid output
    "extraction_no_statistic", # well-formed text but contains no statistic
    "claim_not_checkable",     # opinion / motive / unsupported causation
]


class ExtractionFailure(BaseModel):
    """Returned by extract() when no valid, checkable statistical claim exists.

    Kept separate from Claim so the success model stays strict: extract() returns
    Claim | ExtractionFailure and never a half-populated Claim.
    """

    reason_code: ExtractionFailureReason
    detail: str | None = None


# Future extraction interface (LLM + regex fallback), implemented in a later pass:
#     def extract(text: str) -> ExtractionResult: ...
ExtractionResult = Claim | ExtractionFailure


# --- source side -------------------------------------------------------------


class Document(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    canonical_key: str                 # 'doi:10.x/y' | 'url:<sha256>' — the dedupe key
    doi: str | None = None
    url: str
    landing_url: str | None = None
    oa_url: str | None = None
    type: DocType = "unknown"
    title: str | None = None
    publisher: str | None = None
    published_date: date | None = None
    version: DocVersion = "unknown"
    content_hash: str | None = None
    text_ref: str | None = None
    fetch_status: FetchStatus = "not_fetched"   # never "ok" before a real fetch
    fetch_error_code: str | None = None

    @field_validator("fetch_error_code")
    @classmethod
    def _fetch_error_code_known(cls, code: str | None) -> str | None:
        return _optional_reason_code(code)


class Passage(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    document_id: UUID
    ordinal: int
    location_kind: LocationKind
    section: str | None = None
    page: int | None = None
    text: str
    numeric_facts: list[NumericFact] = Field(default_factory=list)
    embedding: list[float] | None = None   # optional; only if Stage-3 tie-break enabled


class RetrievalCandidate(BaseModel):
    document: Document
    provider: Provider
    rank_in_provider: int
    abstract_contains_target: bool | None = None
    linked_from_secondary: bool = False
    score: float = 0.0
    score_terms: dict[str, float] = Field(default_factory=dict)
    # ADDITIVE (retrieval pass): provider-neutral metadata the prescreen/ranking
    # stage reads without re-querying the provider. All optional; nothing above
    # changed. Provider-specific shapes (e.g. OpenAlex's inverted abstract) are
    # normalized inside the provider service and never appear here.
    external_id: str | None = None        # provider's stable work id (e.g. OpenAlex W…)
    authors: list[str] = Field(default_factory=list)
    publication_year: int | None = None
    abstract: str | None = None
    source_name: str | None = None        # journal / repository display name
    # ADDITIVE (Crossref): indexes that returned this candidate. A single-provider
    # hit lists only itself. Dedupe unions the list so the same DOI is one source
    # and still records every index that found it. Ranking does not read this.
    found_by: list[str] = Field(default_factory=list)
    reference_count: int | None = None    # cited-reference count when the provider sent one


# --- comparison / verdict ----------------------------------------------------


class Comparison(BaseModel):
    passage_id: UUID
    matched_fact: NumericFact | None = None
    numeric_match: NumericMatchKind
    transform_applied: str | None = None
    population_match: PopulationMatch
    population_source_text: str | None = None
    # e.g. "source_is_range" when numeric_match == "range_match" (see numbers.py)
    context_flags: list[str] = Field(default_factory=list)
    fidelity_score: float = 0.0


class Verdict(BaseModel):
    outcome: Outcome
    reason_codes: list[str]
    rule_trace: list[str] = Field(default_factory=list)

    @field_validator("reason_codes")
    @classmethod
    def _codes_known(cls, codes: list[str]) -> list[str]:
        bad = [c for c in codes if not is_valid_reason_code(c)]
        if bad:
            raise ValueError(f"unknown reason code(s): {bad}")
        return codes


# --- observability -----------------------------------------------------------


class StageEvent(BaseModel):
    stage: Stage
    status: Literal["ok", "skipped", "failed"]
    started_at: datetime
    duration_ms: int
    reason_code: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    model: str | None = None
    detail: str | None = None          # <=200 chars, never raw document text

    @field_validator("reason_code")
    @classmethod
    def _reason_code_known(cls, code: str | None) -> str | None:
        return _optional_reason_code(code)


# --- top-level state ---------------------------------------------------------


class Investigation(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    input_text: str
    input_hash: str
    pipeline_version: str

    # job lifecycle + lease (Postgres-backed queue, single worker)
    status: JobStatus = "queued"
    queued_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    locked_at: datetime | None = None
    locked_by: str | None = None
    attempt_count: int = 0
    last_error_code: str | None = None

    @field_validator("last_error_code")
    @classmethod
    def _last_error_code_known(cls, code: str | None) -> str | None:
        return _optional_reason_code(code)

    # pipeline outputs (nullable until produced)
    claim: Claim | None = None
    candidates: list[RetrievalCandidate] = Field(default_factory=list)
    selected_document_id: UUID | None = None
    selected_passage_id: UUID | None = None
    passage_ranking: list[dict] | None = None
    comparison: Comparison | None = None
    verdict: Verdict | None = None

    trace: list[StageEvent] = Field(default_factory=list)
    share_slug: str


class Report(BaseModel):
    """Rendered view assembled from an Investigation; not persisted separately."""

    headline: str
    verdict: Verdict
    claim: Claim
    selected_document: Document | None = None
    passage: Passage | None = None
    comparison: Comparison | None = None
    trail: list[Document] = Field(default_factory=list)   # [secondary?, primary]
    how_far_we_got: list[StageEvent] = Field(default_factory=list)
