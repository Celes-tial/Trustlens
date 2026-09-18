"""Executable spec for sourceroot.numbers (>= 60 meaningful behavioral cases).

RED on purpose: numbers.py raises NotImplementedError. Going GREEN means
implementing parse_comparator / normalize_number / extract_numeric_facts /
match_numbers WITHOUT editing this file.

Cases marked with `@pytest.mark.xfail(reason="AMBIGUOUS: ...")` document behavior
that is NOT yet decided. Decide the rule (and unmark) before implementing — do
not silently invent math to make them pass.
"""

from __future__ import annotations

import math

import pytest

from sourceroot.contracts import NumericValue
from sourceroot.numbers import (
    NumberMatch,
    extract_numeric_facts,
    match_numbers,
    normalize_number,
    parse_comparator,
)


def _approx(a: float | None, b: float) -> bool:
    return a is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


# =============================================================================
# normalize_number — value / kind / comparator / unit / range
# (raw, value, kind, comparator, unit, range_low, range_high)
# =============================================================================

NORMALIZE_CASES = [
    # --- percent forms -------------------------------------------------------
    ("70%", 70.0, "percent", "eq", "%", None, None),
    ("70 percent", 70.0, "percent", "eq", "%", None, None),
    ("about 70%", 70.0, "percent", "approx", "%", None, None),
    ("roughly 70%", 70.0, "percent", "approx", "%", None, None),
    ("nearly 70%", 70.0, "percent", "approx", "%", None, None),
    ("around 70%", 70.0, "percent", "approx", "%", None, None),
    ("approximately 70%", 70.0, "percent", "approx", "%", None, None),
    ("up to 70%", 70.0, "percent", "up_to", "%", None, None),
    ("as much as 70%", 70.0, "percent", "up_to", "%", None, None),
    ("at least 70%", 70.0, "percent", "gte", "%", None, None),
    ("at most 70%", 70.0, "percent", "lte", "%", None, None),
    ("more than 70%", 70.0, "percent", "gt", "%", None, None),
    ("over 70%", 70.0, "percent", "gt", "%", None, None),
    ("less than 70%", 70.0, "percent", "lt", "%", None, None),
    ("under 70%", 70.0, "percent", "lt", "%", None, None),
    # --- decimal / signed ----------------------------------------------------
    ("0.70", 0.70, "fraction", "eq", None, None, None),
    ("14.5%", 14.5, "percent", "eq", "%", None, None),
    ("-12%", -12.0, "percent", "eq", "%", None, None),
    # --- counts --------------------------------------------------------------
    ("1,000", 1000.0, "count", "eq", None, None, None),
    ("10,000", 10000.0, "count", "eq", None, None, None),
    ("1.5 million", 1_500_000.0, "count", "eq", None, None, None),
    ("more than 1,000", 1000.0, "count", "gt", None, None, None),
    ("over 1,000", 1000.0, "count", "gt", None, None, None),
    ("at least 1,000", 1000.0, "count", "gte", None, None, None),
    ("less than 5", 5.0, "count", "lt", None, None, None),
    # --- fractions -----------------------------------------------------------
    ("1/5", 0.2, "fraction", "eq", None, None, None),
    ("one in five", 0.2, "fraction", "eq", None, None, None),
    ("20 out of 100", 0.2, "fraction", "eq", None, None, None),
    # --- ranges --------------------------------------------------------------
    ("30-40%", 35.0, "percent", "eq", "%", 30.0, 40.0),
    ("30\u201340%", 35.0, "percent", "eq", "%", 30.0, 40.0),  # en dash
    ("between 30% and 40%", 35.0, "percent", "eq", "%", 30.0, 40.0),
    # --- risk / statistical ratios ------------------------------------------
    ("HR 0.30", 0.30, "ratio", "eq", "HR", None, None),
    ("RR 1.26", 1.26, "ratio", "eq", "RR", None, None),
    ("OR 0.75", 0.75, "ratio", "eq", "OR", None, None),
    ("OR 2.1", 2.1, "ratio", "eq", "OR", None, None),
    # --- multipliers ---------------------------------------------------------
    ("twice", 2.0, "multiplier", "eq", None, None, None),
    ("twice the risk", 2.0, "multiplier", "eq", None, None, None),
    ("six times", 6.0, "multiplier", "eq", None, None, None),
    # --- percentage points (unit must be "pp", not "%") ----------------------
    ("70 percentage points", 70.0, "percent", "eq", "pp", None, None),
]


@pytest.mark.parametrize("raw,value,kind,comparator,unit,lo,hi", NORMALIZE_CASES)
def test_normalize_number(raw, value, kind, comparator, unit, lo, hi):
    nv = normalize_number(raw)
    assert nv is not None, f"{raw!r} should normalize"
    assert nv.raw == raw
    assert _approx(nv.value, value)
    assert nv.kind == kind
    assert nv.comparator == comparator
    assert nv.unit == unit
    if lo is None:
        assert nv.range_low is None and nv.range_high is None
    else:
        assert _approx(nv.range_low, lo) and _approx(nv.range_high, hi)


@pytest.mark.parametrize(
    "raw",
    [
        "",                 # empty
        "   ",              # whitespace only
        "no numbers here",  # no digits
        "%%%",              # symbols only
        "NaN",              # NaN-like text
        "1/0",              # zero denominator -> refuse (do not invent a value)
    ],
)
def test_normalize_number_returns_none(raw):
    assert normalize_number(raw) is None


# --- Decided edge rules (formerly AMBIGUOUS markers) -------------------------
# Evidence-layer principle: when unsure, return an explicit None rather than
# invent a value. These encode the decisions made when implementing numbers.py.


def test_normalize_number_multiple_numbers_is_none():
    # normalize_number parses ONE phrase; two numeric expressions are ambiguous.
    # Multi-number text belongs to extract_numeric_facts.
    assert normalize_number("3 cats and 4 dogs") is None


def test_normalize_number_reversed_range_is_none():
    # "40-30%" is malformed; we refuse rather than silently swap the bounds.
    assert normalize_number("40-30%") is None


def test_normalize_number_unknown_trailing_word_is_count_without_unit():
    # Only known unit words are attached; an unknown word is never invented as a unit.
    nv = normalize_number("70 bananas")
    assert nv is not None
    assert nv.kind == "count"
    assert nv.unit is None
    assert nv.value == 70.0


def test_normalize_number_known_units_are_preserved():
    for raw, unit in (("15 minutes", "minutes"), ("5 grams", "grams"), ("50 mg", "mg"),
                      ("428 participants", "participants")):
        nv = normalize_number(raw)
        assert nv is not None and nv.kind == "count" and nv.unit == unit, raw


# =============================================================================
# parse_comparator
# =============================================================================


@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("", "eq"),
        ("more than", "gt"),
        ("over", "gt"),
        ("at least", "gte"),
        ("less than", "lt"),
        ("under", "lt"),
        ("at most", "lte"),
        ("about", "approx"),
        ("roughly", "approx"),
        ("nearly", "approx"),
        ("up to", "up_to"),
        ("as much as", "up_to"),
    ],
)
def test_parse_comparator(phrase, expected):
    assert parse_comparator(phrase) == expected


# =============================================================================
# extract_numeric_facts
# =============================================================================


def test_extract_numeric_facts_finds_all_with_spans():
    text = "The risk fell 70% (HR 0.30) among 428 students."
    facts = extract_numeric_facts(text)
    values = {round(f.number.value, 2) for f in facts}
    assert {70.0, 0.30, 428.0} <= values
    for f in facts:
        assert 0 <= f.char_start < f.char_end <= len(text)
    starts = [f.char_start for f in facts]
    assert starts == sorted(starts)


def test_extract_numeric_facts_prefers_longest_span():
    # "HR 0.30" must be one ratio fact, not a bare "0.30"
    facts = extract_numeric_facts("adjusted HR 0.30 overall")
    ratios = [f for f in facts if f.number.kind == "ratio"]
    assert any(_approx(f.number.value, 0.30) and f.number.unit == "HR" for f in ratios)


def test_extract_numeric_facts_multiple_numbers():
    facts = extract_numeric_facts("Sales rose from 12% to 24% over the period.")
    values = {round(f.number.value, 2) for f in facts}
    assert {12.0, 24.0} <= values
    assert len(facts) >= 2


def test_extract_numeric_facts_empty_text():
    assert extract_numeric_facts("no statistics in this sentence") == []


def test_extract_numeric_facts_percent_count_and_unit():
    text = "The study found 68% of 428 participants checked their phones within 15 minutes."
    facts = extract_numeric_facts(text)
    by_value = {round(f.number.value, 2): f.number for f in facts}
    assert by_value[68.0].kind == "percent" and by_value[68.0].unit == "%"
    assert by_value[428.0].kind == "count" and by_value[428.0].unit == "participants"
    assert by_value[15.0].kind == "count" and by_value[15.0].unit == "minutes"
    # no duplicate spans
    spans = [(f.char_start, f.char_end) for f in facts]
    assert len(spans) == len(set(spans))


def test_extract_numeric_facts_handles_malformed_text():
    # zero denominator + garbage must not raise and must not yield an invented fraction
    facts = extract_numeric_facts("ratio 1/0 and %%% and NaN")
    assert all(f.number.kind != "fraction" for f in facts)


# =============================================================================
# match_numbers
# =============================================================================


def _pct(v, comparator="eq", unit="%"):
    return NumericValue(raw=str(v), value=v, kind="percent", unit=unit, comparator=comparator)


def _count(v, comparator="eq"):
    return NumericValue(raw=str(v), value=v, kind="count", comparator=comparator)


def _ratio(v, unit):
    return NumericValue(raw=f"{unit} {v}", value=v, kind="ratio", unit=unit)


def _mult(v):
    return NumericValue(raw=f"{v}x", value=v, kind="multiplier")


def _frac(v):
    return NumericValue(raw=str(v), value=v, kind="fraction")


def _range(lo, hi, unit="%"):
    return NumericValue(
        raw=f"{lo}-{hi}", value=(lo + hi) / 2, kind="percent", unit=unit,
        range_low=lo, range_high=hi,
    )


# --- eq ladder ---------------------------------------------------------------


def test_match_exact():
    assert match_numbers(_pct(70), _pct(70)).kind == "exact"


def test_match_rounded():
    assert match_numbers(_pct(70), _pct(69.6)).kind == "rounded"


def test_match_within_tolerance():
    assert match_numbers(_pct(70), _pct(71)).kind == "within_tolerance"  # ~1.4%


def test_match_mismatch_far():
    assert match_numbers(_pct(70), _pct(17)).kind == "no_match"


def test_match_no_match_outside_tolerance():
    assert match_numbers(_pct(68), _pct(70)).kind == "no_match"  # ~2.9% > 2%
    assert match_numbers(_pct(70), _pct(75)).kind == "no_match"


# --- transforms --------------------------------------------------------------


def test_match_transformed_ratio_to_pct_decrease():
    m = match_numbers(_pct(70), _ratio(0.30, "HR"), direction="decrease")
    assert m.kind == "transformed"
    assert m.transform_applied == "ratio_to_pct_decrease"


def test_match_transformed_ratio_to_pct_increase():
    m = match_numbers(_pct(26), _ratio(1.26, "RR"), direction="increase")
    assert m.kind == "transformed"
    assert m.transform_applied == "ratio_to_pct_increase"


def test_match_transformed_multiplier_to_ratio():
    m = match_numbers(_mult(2.0), _ratio(2.0, "RR"), direction="increase")
    assert m.kind == "transformed"
    assert m.transform_applied == "multiplier_to_ratio"


def test_match_transformed_fraction_to_pct():
    m = match_numbers(_pct(20), _frac(0.2))
    assert m.kind == "transformed"
    assert m.transform_applied == "fraction_to_pct"


# --- comparator behavior -----------------------------------------------------


def test_match_comparator_gt_satisfied():
    assert match_numbers(_count(1000, "gt"), _count(1350)).kind == "comparator_satisfied"


def test_match_comparator_gt_not_satisfied():
    assert match_numbers(_count(1000, "gt"), _count(800)).kind == "no_match"


def test_match_comparator_gte_equal_satisfied():
    assert match_numbers(_count(1000, "gte"), _count(1000)).kind == "comparator_satisfied"


def test_match_comparator_lt_satisfied():
    assert match_numbers(_pct(70, "lt"), _pct(50)).kind == "comparator_satisfied"


def test_match_comparator_lte_equal_satisfied():
    assert match_numbers(_pct(70, "lte"), _pct(70)).kind == "comparator_satisfied"


def test_match_comparator_up_to_satisfied():
    assert match_numbers(_pct(70, "up_to"), _pct(70)).kind == "comparator_satisfied"


def test_match_comparator_approx_is_within_tolerance():
    assert match_numbers(_pct(70, "approx"), _pct(71)).kind == "within_tolerance"


def test_match_comparator_approx_out_of_tolerance():
    assert match_numbers(_pct(70, "approx"), _pct(80)).kind == "no_match"


# --- range semantics (Objective 7: inclusive boundaries) ---------------------


def test_match_range_inside():
    m = match_numbers(_pct(35), _range(30, 40))
    assert m.kind == "range_match"
    assert "source_is_range" in m.flags


def test_match_range_boundary_high_inclusive():
    assert match_numbers(_pct(40), _range(30, 40)).kind == "range_match"


def test_match_range_boundary_low_inclusive():
    assert match_numbers(_pct(30), _range(30, 40)).kind == "range_match"


def test_match_range_outside_is_no_match():
    assert match_numbers(_pct(45), _range(30, 40)).kind == "no_match"


# --- unit-kind guard ---------------------------------------------------------


def test_match_pp_vs_pct_is_no_match_with_flag():
    m = match_numbers(_pct(70, unit="%"), _pct(70, unit="pp"))
    assert m.kind == "no_match"
    assert "unit_kind_mismatch_pp_vs_pct" in m.flags


def test_match_percent_vs_count_same_value_is_no_match():
    # 70% vs "70 people": equal digits, different statistic.
    people = NumericValue(raw="70 people", value=70.0, kind="count", unit="people")
    assert match_numbers(_pct(70), people).kind == "no_match"


def test_match_ratio_without_direction_is_not_transformed():
    # A bare ratio is never silently read as a percentage.
    assert match_numbers(_pct(70), _ratio(0.30, "HR")).kind == "no_match"


def test_match_ratio_family_conflated_is_flagged():
    m = match_numbers(_ratio(0.30, "HR"), _ratio(0.30, "RR"))
    assert m.kind == "exact"
    assert "ratio_family_conflated" in m.flags


def test_match_returns_number_match_type():
    assert isinstance(match_numbers(_pct(70), _pct(70)), NumberMatch)
