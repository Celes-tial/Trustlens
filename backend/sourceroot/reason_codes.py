"""SourceRoot v1 reason-code registry.

FROZEN CONTRACT. The three user-facing verdicts never grow
(figure_confirmed / figure_mismatch / could_not_verify); all nuance is carried by
these internal reason codes (see the pre-implementation review, Part 5). The
templated explanation layer maps each code to a human sentence; that mapping
lives in the render stage, not here.

Two kinds of codes:
  * exact codes: the full string is fixed (e.g. "value_differs")
  * parametric codes: "<prefix>:<suffix>" where BOTH the prefix and the suffix
    come from an explicit registry. Suffixes are NOT free-form:
        source_fetch_failed:timeout   -> valid
        source_fetch_failed:timeuot   -> rejected (typo, not registered)
        source_fetch_failed:anything  -> rejected (not registered)
"""

from __future__ import annotations

# --- exact codes -------------------------------------------------------------

# claim / extraction
CLAIM_NOT_CHECKABLE = "claim_not_checkable"
EXTRACTION_FAILED = "extraction_failed"
EXTRACTION_NO_STATISTIC = "extraction_no_statistic"

# retrieval
RETRIEVAL_NO_CANDIDATES = "retrieval_no_candidates"
RETRIEVAL_AMBIGUOUS = "retrieval_ambiguous"
MULTIPLE_CANDIDATE_SOURCES = "multiple_candidate_sources"
SECONDARY_ONLY_REACHED = "secondary_only_reached"

# access / parsing
SOURCE_NOT_OPEN_ACCESS = "source_not_open_access"

# localization / comparison outcomes
TARGET_NOT_FOUND_IN_SOURCE = "target_not_found_in_source"
TARGET_IN_FIGURE_OR_SUPPLEMENT = "target_in_figure_or_supplement"
NUMBER_FORM_UNSUPPORTED = "number_form_unsupported"
VALUE_DIFFERS = "value_differs"
POPULATION_DIFFERS = "population_differs"
POPULATION_GENERALIZATION = "population_generalization"
POPULATION_UNCERTAIN = "population_uncertain"

# positive numeric-match codes
EXACT_MATCH = "exact_match"
ROUNDED_MATCH = "rounded_match"
TOLERANCE_MATCH = "tolerance_match"
RANGE_MATCH = "range_match"
COMPARATOR_SATISFIED = "comparator_satisfied"

# context flags (displayed, never flip a verdict in v1)
SOURCE_IS_RANGE = "source_is_range"
UNIT_KIND_MISMATCH_PP_VS_PCT = "unit_kind_mismatch_pp_vs_pct"
ABSOLUTE_VS_RELATIVE = "absolute_vs_relative"
RATIO_FAMILY_CONFLATED = "ratio_family_conflated"
GEOGRAPHY_DIFFERS = "geography_differs"
TIME_PERIOD_DIFFERS = "time_period_differs"
VERSION_UNCERTAIN = "version_uncertain"

# job-level
STALE_WORKER = "stale_worker"
DEADLINE_EXCEEDED = "deadline_exceeded"
INTERNAL_ERROR = "internal_error"

EXACT_CODES: frozenset[str] = frozenset(
    {
        CLAIM_NOT_CHECKABLE,
        EXTRACTION_FAILED,
        EXTRACTION_NO_STATISTIC,
        RETRIEVAL_NO_CANDIDATES,
        RETRIEVAL_AMBIGUOUS,
        MULTIPLE_CANDIDATE_SOURCES,
        SECONDARY_ONLY_REACHED,
        SOURCE_NOT_OPEN_ACCESS,
        TARGET_NOT_FOUND_IN_SOURCE,
        TARGET_IN_FIGURE_OR_SUPPLEMENT,
        NUMBER_FORM_UNSUPPORTED,
        VALUE_DIFFERS,
        POPULATION_DIFFERS,
        POPULATION_GENERALIZATION,
        POPULATION_UNCERTAIN,
        EXACT_MATCH,
        ROUNDED_MATCH,
        TOLERANCE_MATCH,
        RANGE_MATCH,
        COMPARATOR_SATISFIED,
        SOURCE_IS_RANGE,
        UNIT_KIND_MISMATCH_PP_VS_PCT,
        ABSOLUTE_VS_RELATIVE,
        RATIO_FAMILY_CONFLATED,
        GEOGRAPHY_DIFFERS,
        TIME_PERIOD_DIFFERS,
        VERSION_UNCERTAIN,
        STALE_WORKER,
        DEADLINE_EXCEEDED,
        INTERNAL_ERROR,
    }
)

# --- parametric code registries (STRICT) -------------------------------------

FETCH_FAILURES: frozenset[str] = frozenset(
    {
        "ssrf_blocked",
        "timeout",
        "too_large",
        "bad_mime",
        "http_error",
        "redirect_limit",
    }
)

PARSE_FAILURES: frozenset[str] = frozenset(
    {
        "scanned_no_text",
        "corrupt",
        "unsupported_format",
    }
)

TRANSFORMS: frozenset[str] = frozenset(
    {
        "ratio_to_pct_decrease",
        "ratio_to_pct_increase",
        "multiplier_to_ratio",
        "fraction_to_pct",
        "abs_to_rel",
    }
)

# prefix -> the ONLY suffixes allowed after "<prefix>:"
PARAMETRIC_SUFFIXES: dict[str, frozenset[str]] = {
    "source_fetch_failed": FETCH_FAILURES,
    "source_parse_failed": PARSE_FAILURES,
    "transformed": TRANSFORMS,
}


def is_valid_reason_code(code: str) -> bool:
    """True iff `code` is a known exact code OR a registered parametric code.

    Parametric codes must be "<prefix>:<suffix>" where the prefix is a known
    parametric prefix and the suffix is a member of that prefix's registry.
    Unknown prefixes, unknown suffixes, and empty suffixes are all rejected.
    """
    if code in EXACT_CODES:
        return True
    prefix, sep, suffix = code.partition(":")
    if not sep:
        return False
    allowed = PARAMETRIC_SUFFIXES.get(prefix)
    return allowed is not None and suffix in allowed
