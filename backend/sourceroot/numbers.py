"""SourceRoot v1 numeric engine.

Number-aware normalization, extraction, and matching. This is deterministic
code with no LLM, network, database, or environment access:

    input Python values -> deterministic numeric logic -> output Python values

Design rule (evidence layer): when it is uncertain whether two numbers denote
the same statistic, return an explicit non-match rather than invent equivalence.

Owner: M3 (contracts/numbers).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Callable

from pydantic import BaseModel, Field

from sourceroot.contracts import (
    Comparator,
    Direction,
    NumberKind,
    NumericFact,
    NumericMatchKind,
    NumericValue,
)
from sourceroot.reason_codes import (
    RATIO_FAMILY_CONFLATED,
    SOURCE_IS_RANGE,
    UNIT_KIND_MISMATCH_PP_VS_PCT,
)

# --- constants ---------------------------------------------------------------

# Relative tolerance for "within_tolerance" numeric matches (2%).
TOLERANCE_REL: float = 0.02
# Floating-point equality tolerance ("exact" after normalization).
_EXACT_REL: float = 1e-9
_EXACT_ABS: float = 1e-9

PERCENT_UNIT = "%"
PERCENTAGE_POINTS_UNIT = "pp"
_PERCENT_SCALE = 100.0

# Transform names — must be members of reason_codes.TRANSFORMS.
RATIO_TO_PCT_DECREASE = "ratio_to_pct_decrease"
RATIO_TO_PCT_INCREASE = "ratio_to_pct_increase"
MULTIPLIER_TO_RATIO = "multiplier_to_ratio"
FRACTION_TO_PCT = "fraction_to_pct"

_MAGNITUDES: dict[str, float] = {
    "thousand": 1e3,
    "million": 1e6,
    "billion": 1e9,
    "trillion": 1e12,
}

_WORD_NUMBERS: dict[str, float] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
}

_MULTIPLIER_WORDS: dict[str, float] = {"twice": 2.0, "thrice": 3.0}

# Qualifier phrase (lowercase) -> Comparator. Longest phrases are tried first.
_COMPARATOR_PHRASES: dict[str, Comparator] = {
    "about": "approx", "approximately": "approx", "approx": "approx", "approx.": "approx",
    "roughly": "approx", "nearly": "approx", "almost": "approx", "around": "approx",
    "circa": "approx", "~": "approx",
    "more than": "gt", "greater than": "gt", "over": "gt", "above": "gt",
    "at least": "gte", "no less than": "gte", "not less than": "gte",
    "less than": "lt", "fewer than": "lt", "under": "lt", "below": "lt",
    "at most": "lte", "no more than": "lte", "not more than": "lte",
    "up to": "up_to", "as much as": "up_to", "as many as": "up_to", "as high as": "up_to",
}

# Words accepted as a unit immediately after a plain count ("428 students").
# Unknown trailing words are NOT invented as units.
_COUNT_UNIT_WORDS: frozenset[str] = frozenset(
    {
        # people / events
        "people", "persons", "adults", "children", "kids", "teens", "teenagers",
        "students", "participants", "patients", "respondents", "subjects", "women",
        "men", "users", "workers", "employees", "households", "cases", "deaths",
        "births", "infections", "hospitalizations", "visits",
        # time
        "second", "seconds", "minute", "minutes", "hour", "hours", "day", "days",
        "week", "weeks", "month", "months", "year", "years",
        # mass / volume / length
        "g", "gram", "grams", "mg", "milligrams", "kg", "kilograms", "lb", "lbs",
        "pounds", "oz", "ounces", "ml", "milliliters", "liters", "litres", "cups",
        "servings", "mm", "cm", "meters", "metres", "km", "kilometers", "kilometres",
        "miles", "feet", "ft", "inches",
        # misc quantities
        "steps", "calories", "kcal", "dollars", "cents", "cigarettes", "drinks",
    }
)

# --- regex building blocks ---------------------------------------------------

# A numeric token: "1,000" | "1,500,000.5" | "70" | "14.5" | ".5"
# Guarded so we never match a digit run that is the tail of a larger token.
_NUM = r"(?<![\d.,])(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)(?!\d|[.,]\d)"
# Optional leading minus (ASCII or U+2212), only when not glued to a word/paren
# (so "COVID-19" and "30-40" do not yield negative numbers).
_SIGN = r"(?:(?<![\w)])[-\u2212])?"
_WORDNUM = r"\b(?:" + "|".join(sorted(_WORD_NUMBERS, key=len, reverse=True)) + r")\b"
_NUM_OR_WORD = rf"(?:{_NUM}|{_WORDNUM})"
_DASH = r"[-\u2013\u2014]"
_PCT_WORD = r"(?:%|percent\b|per cent\b|pct\b)"

_I = re.IGNORECASE

_RE_BETWEEN = re.compile(
    rf"\bbetween\s+(?P<lo>{_NUM})\s*(?P<u1>%)?\s+and\s+(?P<hi>{_NUM})\s*(?P<u2>{_PCT_WORD})?", _I
)
_RE_DASH_RANGE = re.compile(
    rf"(?P<lo>{_NUM})\s*(?P<u1>%)?\s*{_DASH}\s*(?P<hi>{_NUM})\s*(?P<u2>{_PCT_WORD})?", _I
)
# Case-sensitive on purpose: lowercase "or" is an ordinary English word.
_RE_RATIO = re.compile(
    rf"(?<![A-Za-z])a?(?P<label>HR|RR|OR)(?![A-Za-z])\s*(?:=|:|of)?\s*(?P<v>{_NUM})"
)
_RE_PCT_POINTS = re.compile(rf"(?P<v>{_SIGN}{_NUM})\s*(?:percentage[ -]points?|pp)\b", _I)
_RE_PERCENT = re.compile(rf"(?P<v>{_SIGN}{_NUM})\s*{_PCT_WORD}", _I)
_RE_FRACTION_SLASH = re.compile(r"(?<![\d.,/])(?P<n>\d+)\s*/\s*(?P<d>\d+)(?![\d/])")
_RE_FRACTION_IN = re.compile(
    rf"(?P<n>{_NUM_OR_WORD})\s+(?:in|out of)\s+(?P<d>{_NUM_OR_WORD})", _I
)
_RE_MAGNITUDE = re.compile(
    rf"(?P<v>{_SIGN}{_NUM})\s*(?P<mag>" + "|".join(_MAGNITUDES) + r")\b", _I
)
_RE_MULT_WORD = re.compile(r"\b(?P<w>" + "|".join(_MULTIPLIER_WORDS) + r")\b", _I)
_RE_MULT_TIMES = re.compile(rf"(?P<v>{_NUM_OR_WORD})[ -]?(?:times|fold)\b", _I)
_RE_MULT_X = re.compile(rf"(?P<v>{_NUM})x\b", _I)
_RE_COUNT = re.compile(rf"(?P<v>{_SIGN}{_NUM})")

_RE_UNIT_AFTER = re.compile(r"\s+([A-Za-z]+)")
_RE_COMPARATOR_BEFORE = re.compile(
    r"(?<![A-Za-z])(?P<q>"
    + "|".join(re.escape(p) for p in sorted(_COMPARATOR_PHRASES, key=len, reverse=True))
    + r")\s*$",
    _I,
)

# --- internal candidate model ------------------------------------------------


@dataclass(frozen=True)
class _Candidate:
    """A numeric span found in text. value=None marks a malformed span that must
    suppress any smaller numbers inside it (e.g. "1/0", reversed ranges)."""

    start: int
    end: int
    value: float | None
    kind: NumberKind
    unit: str | None = None
    range_low: float | None = None
    range_high: float | None = None
    comparator: Comparator = "eq"


_Builder = Callable[[re.Match[str], str], "_Candidate | None"]


def _to_float(token: str) -> float | None:
    """Convert a digit token or number word to float; None if not convertible."""
    word = token.strip().lower()
    if word in _WORD_NUMBERS:
        return _WORD_NUMBERS[word]
    try:
        return float(word.replace(",", "").replace("\u2212", "-"))
    except ValueError:
        return None


def _poisoned(m: re.Match[str]) -> _Candidate:
    return _Candidate(m.start(), m.end(), None, "other")


def _range_candidate(m: re.Match[str], lo: float | None, hi: float | None, is_pct: bool) -> _Candidate:
    if lo is None or hi is None or lo > hi:
        return _poisoned(m)  # reversed/partial range: refuse rather than guess
    kind: NumberKind = "percent" if is_pct else "count"
    unit = PERCENT_UNIT if is_pct else None
    return _Candidate(m.start(), m.end(), (lo + hi) / 2, kind, unit, lo, hi)


def _build_between(m: re.Match[str], _text: str) -> _Candidate | None:
    is_pct = bool(m.group("u1") or m.group("u2"))
    return _range_candidate(m, _to_float(m.group("lo")), _to_float(m.group("hi")), is_pct)


def _build_dash_range(m: re.Match[str], text: str) -> _Candidate | None:
    is_pct = bool(m.group("u1") or m.group("u2"))
    cand = _range_candidate(m, _to_float(m.group("lo")), _to_float(m.group("hi")), is_pct)
    if cand.value is not None and not is_pct:
        unit, end = _unit_after(text, cand.end)
        cand = replace(cand, unit=unit, end=end)
    return cand


def _build_ratio(m: re.Match[str], _text: str) -> _Candidate | None:
    value = _to_float(m.group("v"))
    if value is None:
        return _poisoned(m)
    return _Candidate(m.start(), m.end(), value, "ratio", m.group("label").upper())


def _build_pct_points(m: re.Match[str], _text: str) -> _Candidate | None:
    value = _to_float(m.group("v"))
    return _Candidate(m.start(), m.end(), value, "percent", PERCENTAGE_POINTS_UNIT)


def _build_percent(m: re.Match[str], _text: str) -> _Candidate | None:
    value = _to_float(m.group("v"))
    return _Candidate(m.start(), m.end(), value, "percent", PERCENT_UNIT)


def _fraction(m: re.Match[str], num: float | None, den: float | None) -> _Candidate:
    if num is None or den is None or den == 0:
        return _poisoned(m)  # zero denominator: refuse, do not invent a value
    return _Candidate(m.start(), m.end(), num / den, "fraction")


def _build_fraction_slash(m: re.Match[str], _text: str) -> _Candidate | None:
    return _fraction(m, _to_float(m.group("n")), _to_float(m.group("d")))


def _build_fraction_in(m: re.Match[str], _text: str) -> _Candidate | None:
    return _fraction(m, _to_float(m.group("n")), _to_float(m.group("d")))


def _build_magnitude(m: re.Match[str], _text: str) -> _Candidate | None:
    base = _to_float(m.group("v"))
    if base is None:
        return _poisoned(m)
    return _Candidate(m.start(), m.end(), base * _MAGNITUDES[m.group("mag").lower()], "count")


def _build_mult_word(m: re.Match[str], _text: str) -> _Candidate | None:
    return _Candidate(m.start(), m.end(), _MULTIPLIER_WORDS[m.group("w").lower()], "multiplier")


def _build_multiplier(m: re.Match[str], _text: str) -> _Candidate | None:
    value = _to_float(m.group("v"))
    if value is None:
        return _poisoned(m)
    return _Candidate(m.start(), m.end(), value, "multiplier")


def _build_count(m: re.Match[str], text: str) -> _Candidate | None:
    token = m.group("v")
    value = _to_float(token)
    if value is None:
        return _poisoned(m)
    # A bare decimal in [0, 1) such as "0.70" is a proportion, not a count.
    if "." in token and 0 <= value < 1:
        return _Candidate(m.start(), m.end(), value, "fraction")
    unit, end = _unit_after(text, m.end())
    return _Candidate(m.start(), end, value, "count", unit)


def _unit_after(text: str, end: int) -> tuple[str | None, int]:
    """Attach the next word as a unit only if it is a known count unit."""
    m = _RE_UNIT_AFTER.match(text, end)
    if m and m.group(1).lower() in _COUNT_UNIT_WORDS:
        return m.group(1).lower(), m.end()
    return None, end


_PATTERNS: tuple[tuple[re.Pattern[str], _Builder], ...] = (
    (_RE_BETWEEN, _build_between),
    (_RE_DASH_RANGE, _build_dash_range),
    (_RE_RATIO, _build_ratio),
    (_RE_PCT_POINTS, _build_pct_points),
    (_RE_PERCENT, _build_percent),
    (_RE_FRACTION_SLASH, _build_fraction_slash),
    (_RE_FRACTION_IN, _build_fraction_in),
    (_RE_MAGNITUDE, _build_magnitude),
    (_RE_MULT_WORD, _build_mult_word),
    (_RE_MULT_TIMES, _build_multiplier),
    (_RE_MULT_X, _build_multiplier),
    (_RE_COUNT, _build_count),
)


def _apply_comparator(text: str, cand: _Candidate, floor: int) -> _Candidate:
    """Absorb a qualifier phrase immediately preceding the span ("more than 1,000")."""
    m = _RE_COMPARATOR_BEFORE.search(text, floor, cand.start)
    if not m:
        return cand
    phrase = " ".join(m.group("q").lower().split())
    return replace(cand, start=m.start(), comparator=_COMPARATOR_PHRASES[phrase])


def _scan(text: str) -> list[_Candidate]:
    """All numeric spans in `text`, left-to-right, leftmost-longest, non-overlapping.

    Malformed spans (value=None) are kept so they suppress inner digits; callers
    filter them out.
    """
    hits: list[tuple[int, _Candidate]] = []
    for idx, (pattern, build) in enumerate(_PATTERNS):
        for m in pattern.finditer(text):
            cand = build(m, text)
            if cand is not None:
                hits.append((idx, cand))
    hits.sort(key=lambda h: (h[1].start, -(h[1].end - h[1].start), h[0]))

    chosen: list[_Candidate] = []
    last_end = 0
    for _, cand in hits:
        if cand.start < last_end:
            continue  # overlaps a longer/earlier span
        cand = _apply_comparator(text, cand, last_end)
        chosen.append(cand)
        last_end = cand.end
    return chosen


def _to_numeric_value(cand: _Candidate, raw: str) -> NumericValue:
    assert cand.value is not None
    return NumericValue(
        raw=raw,
        value=cand.value,
        kind=cand.kind,
        unit=cand.unit,
        comparator=cand.comparator,
        range_low=cand.range_low,
        range_high=cand.range_high,
    )


# --- public: result type -----------------------------------------------------


class NumberMatch(BaseModel):
    """Result of comparing a claim number against a source number."""

    kind: NumericMatchKind
    transform_applied: str | None = None
    flags: list[str] = Field(default_factory=list)


# --- public: parsing ---------------------------------------------------------


def parse_comparator(phrase: str) -> Comparator:
    """Map a qualifier phrase to a Comparator; unknown or empty phrases are "eq".

      ""                              -> "eq"
      "more than" / "over"            -> "gt"
      "at least"                      -> "gte"
      "less than" / "under"           -> "lt"
      "at most"                       -> "lte"
      "about" / "roughly" / "nearly"  -> "approx"
      "up to" / "as much as"          -> "up_to"
    """
    key = " ".join(phrase.lower().split())
    return _COMPARATOR_PHRASES.get(key, "eq")


def normalize_number(raw: str) -> NumericValue | None:
    """Parse ONE numeric phrase into a normalized NumericValue.

    Percent (unit="%"): "70%", "70 percent", "-12%", qualifiers such as
      "about|roughly|nearly 70%" (approx), "up to|as much as 70%" (up_to),
      "at least" (gte), "at most" (lte), "more than|over" (gt), "less than|under" (lt).
      "70 percentage points" -> unit="pp" (never "%").
    Fraction: "0.70" -> 0.70 ; "1/5" / "one in five" / "20 out of 100" -> 0.2
    Count (unit=None unless a known unit word follows): "1,000", "10,000",
      "1.5 million", "more than 1,000", "less than 5"
    Range (value=midpoint): "30-40%", "30–40%", "between 30% and 40%"
    Ratio (unit in {"HR","RR","OR"}): "HR 0.30", "RR 1.26", "OR 0.75"
    Multiplier: "twice" -> 2.0, "six times" -> 6.0

    Returns None when the phrase has no number, is "NaN"-like, has a zero
    denominator ("1/0"), is a reversed range ("40-30%"), or contains MORE THAN
    ONE numeric expression (ambiguous: use extract_numeric_facts instead).
    `raw` is preserved verbatim.
    """
    if not raw or not raw.strip():
        return None
    candidates = _scan(raw)
    if len(candidates) != 1 or candidates[0].value is None:
        return None
    return _to_numeric_value(candidates[0], raw)


def extract_numeric_facts(text: str) -> list[NumericFact]:
    """Return every well-formed numeric fact in `text` with its character span.

    Facts are non-overlapping, ordered by char_start, and resolve overlaps to the
    longest span (so "HR 0.30" is one ratio fact, not a bare "0.30"). Each
    fact's `raw` is the exact matched substring. Malformed spans are skipped.
    """
    if not text or not text.strip():
        return []
    return [
        NumericFact(
            number=_to_numeric_value(c, text[c.start : c.end]),
            char_start=c.start,
            char_end=c.end,
        )
        for c in _scan(text)
        if c.value is not None
    ]


# --- public: matching --------------------------------------------------------


def _is_exact(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=_EXACT_REL, abs_tol=_EXACT_ABS)


def _decimals(value: float) -> int:
    """Number of significant decimal places in `value` (70.0 -> 0, 14.5 -> 1)."""
    exponent = Decimal(str(value)).normalize().as_tuple().exponent
    return max(0, -exponent) if isinstance(exponent, int) else 0


def _is_rounded(claim: float, source: float) -> bool:
    """True when the source equals the claim once rounded to the claim's precision."""
    return _is_exact(round(source, _decimals(claim)), claim)


def _within_tolerance(claim: float, source: float) -> bool:
    if source == 0:
        return _is_exact(claim, source)
    return abs(claim - source) / abs(source) <= TOLERANCE_REL


def _equality_kind(claim: float, source: float) -> NumericMatchKind:
    if _is_exact(claim, source):
        return "exact"
    if _is_rounded(claim, source):
        return "rounded"
    if _within_tolerance(claim, source):
        return "within_tolerance"
    return "no_match"


def _is_range(nv: NumericValue) -> bool:
    return nv.range_low is not None and nv.range_high is not None


def _is_plain_percent(nv: NumericValue) -> bool:
    return nv.kind == "percent" and nv.unit in (None, PERCENT_UNIT)


def _is_pp_vs_pct(a: NumericValue, b: NumericValue) -> bool:
    return (
        a.kind == "percent"
        and b.kind == "percent"
        and {a.unit, b.unit} == {PERCENT_UNIT, PERCENTAGE_POINTS_UNIT}
    )


def _units_compatible(a: str | None, b: str | None) -> bool:
    # A missing unit is not evidence of a different unit.
    return a is None or b is None or a == b


def _comparable(claim: NumericValue, source: NumericValue) -> bool:
    """Same kind and compatible unit, so raw values may be compared directly."""
    if claim.kind != source.kind:
        return False
    if claim.kind == "ratio":
        return True  # HR vs RR compare on value; the family difference is flagged
    return _units_compatible(claim.unit, source.unit)


def _inequality_holds(comparator: Comparator, claim: float, source: float) -> bool:
    if comparator == "gt":
        return source > claim
    if comparator == "gte":
        return source >= claim
    if comparator == "lt":
        return source < claim
    if comparator in ("lte", "up_to"):
        return source <= claim
    return False


def _transform_pairs(
    claim: NumericValue, source: NumericValue, direction: Direction
) -> list[tuple[str, float, float]]:
    """Legal cross-kind conversions as (name, claim_value, source_value) in a shared space.

    Ratios convert to percent change ONLY when the claim direction is explicit;
    a bare ratio is never silently read as a percentage.
    """
    pairs: list[tuple[str, float, float]] = []
    ck, sk = claim.kind, source.kind
    if _is_plain_percent(claim) and sk == "ratio":
        if direction == "decrease":
            pairs.append((RATIO_TO_PCT_DECREASE, claim.value, (1.0 - source.value) * _PERCENT_SCALE))
        elif direction == "increase":
            pairs.append((RATIO_TO_PCT_INCREASE, claim.value, (source.value - 1.0) * _PERCENT_SCALE))
    if (ck, sk) in (("multiplier", "ratio"), ("ratio", "multiplier")):
        pairs.append((MULTIPLIER_TO_RATIO, claim.value, source.value))
    if _is_plain_percent(claim) and sk == "fraction":
        pairs.append((FRACTION_TO_PCT, claim.value, source.value * _PERCENT_SCALE))
    if ck == "fraction" and _is_plain_percent(source):
        pairs.append((FRACTION_TO_PCT, claim.value * _PERCENT_SCALE, source.value))
    return pairs


def _match_against_range(claim: NumericValue, source: NumericValue) -> NumberMatch:
    """Inclusive range semantics: range_low <= claim <= range_high -> range_match."""
    flags = [SOURCE_IS_RANGE]
    if _is_range(claim):
        same = _is_exact(claim.range_low, source.range_low) and _is_exact(  # type: ignore[arg-type]
            claim.range_high, source.range_high  # type: ignore[arg-type]
        )
        return NumberMatch(kind="exact" if same and _comparable(claim, source) else "no_match", flags=flags)
    if not _comparable(claim, source):
        return NumberMatch(kind="no_match", flags=flags)
    assert source.range_low is not None and source.range_high is not None
    inside = source.range_low <= claim.value <= source.range_high
    return NumberMatch(kind="range_match" if inside else "no_match", flags=flags)


def match_numbers(
    claim: NumericValue,
    source: NumericValue,
    *,
    direction: Direction = "none",
) -> NumberMatch:
    """Compare a claim number against a source number.

    Order of evaluation:
      0. percent "%" vs percentage-points "pp" -> no_match + "unit_kind_mismatch_pp_vs_pct"
      1. source is a range -> inclusive containment -> range_match (+ "source_is_range")
         or no_match. A claim-side range only matches an identical source range.
      2. claim.comparator == "eq":
           exact -> rounded (to claim precision) -> within_tolerance (2% rel.)
           -> transformed (ratio_to_pct_decrease / ratio_to_pct_increase with an
              explicit direction, multiplier_to_ratio, fraction_to_pct) -> no_match
         claim.comparator == "approx":
           within_tolerance if |Δ|/|source| <= 2%, else no_match
         gt / gte / lt / lte / up_to:
           comparator_satisfied when the source honors the inequality
           (up_to == "reaches at most"), else no_match

    Different kinds (e.g. 70% vs 70 people) never match without a legal transform.
    HR vs RR compare on value but carry the "ratio_family_conflated" flag.
    """
    if _is_pp_vs_pct(claim, source):
        return NumberMatch(kind="no_match", flags=[UNIT_KIND_MISMATCH_PP_VS_PCT])
    if _is_range(source):
        return _match_against_range(claim, source)
    if _is_range(claim):
        return NumberMatch(kind="no_match")  # claim ranges vs scalar sources: out of scope

    flags: list[str] = []
    if (
        claim.kind == "ratio"
        and source.kind == "ratio"
        and claim.unit
        and source.unit
        and claim.unit != source.unit
    ):
        flags.append(RATIO_FAMILY_CONFLATED)

    comparable = _comparable(claim, source)
    comparator = claim.comparator

    if comparator == "eq":
        if comparable:
            kind = _equality_kind(claim.value, source.value)
            if kind != "no_match":
                return NumberMatch(kind=kind, flags=flags)
        for name, c_val, s_val in _transform_pairs(claim, source, direction):
            if _equality_kind(c_val, s_val) != "no_match":
                return NumberMatch(kind="transformed", transform_applied=name, flags=flags)
        return NumberMatch(kind="no_match", flags=flags)

    if comparator == "approx":
        if comparable and _within_tolerance(claim.value, source.value):
            return NumberMatch(kind="within_tolerance", flags=flags)
        return NumberMatch(kind="no_match", flags=flags)

    if comparable and _inequality_holds(comparator, claim.value, source.value):
        return NumberMatch(kind="comparator_satisfied", flags=flags)
    return NumberMatch(kind="no_match", flags=flags)
