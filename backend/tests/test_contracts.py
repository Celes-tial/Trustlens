"""Contract tests: the frozen data models must round-trip and enforce reason codes.

These are GREEN now — contracts.py is concrete. They guard against silent edits
to the frozen schema, the fetch-state default, the extraction success/failure
split, and the reason-code registry.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from sourceroot.contracts import (
    Claim,
    ClaimTarget,
    Document,
    ExtractionFailure,
    Investigation,
    NumericValue,
    Verdict,
)
from sourceroot.reason_codes import is_valid_reason_code


# --- model round-trips -------------------------------------------------------


def test_numeric_value_round_trips():
    nv = NumericValue(raw="70%", value=70.0, kind="percent", unit="%")
    assert NumericValue.model_validate(nv.model_dump()) == nv


def test_numeric_value_range_round_trips():
    nv = NumericValue(
        raw="30-40%", value=35.0, kind="percent", unit="%", range_low=30.0, range_high=40.0
    )
    assert NumericValue.model_validate(nv.model_dump()) == nv


def test_investigation_has_lease_fields():
    inv = Investigation(
        input_text="x",
        input_hash="h",
        pipeline_version="v1",
        queued_at=datetime.now(timezone.utc),
        share_slug="abc",
    )
    for field in (
        "status", "queued_at", "started_at", "finished_at",
        "locked_at", "locked_by", "attempt_count", "last_error_code",
    ):
        assert field in Investigation.model_fields
    assert inv.status == "queued"
    assert inv.attempt_count == 0


# --- Objective 2: fetch state must not default to "ok" -----------------------


def test_document_defaults_to_not_fetched():
    doc = Document(canonical_key="url:abc123", url="https://example.com/paper.pdf")
    assert doc.fetch_status == "not_fetched"


def test_document_rejects_unknown_fetch_status():
    with pytest.raises(ValidationError):
        Document(canonical_key="url:abc", url="https://example.com", fetch_status="downloaded")


# --- Objective 3 + 5: strict success claim, consistent fixture ---------------


def test_extraction_success_is_strict_and_fixture_is_consistent():
    # Objective 5: the raw_text number matches the target number (no misleading 68 vs 70).
    target = ClaimTarget(
        number=NumericValue(raw="70%", value=70.0, kind="percent", unit="%"),
        phenomenon="adults checking their phones within 15 minutes of waking",
        population="adults",
    )
    claim = Claim(
        raw_text="70% of adults check their phones within 15 minutes of waking",
        normalized_text="70% of adults check their phones within 15 minutes of waking",
        target=target,
        extraction_method="llm",
        extraction_model="qwen3:8b",
    )
    assert claim.target.number.value == 70.0
    assert "70%" in claim.raw_text


def test_extraction_failure_no_statistic():
    f = ExtractionFailure(
        reason_code="extraction_no_statistic",
        detail="'Coffee is good for you.' contains no statistic",
    )
    assert f.reason_code == "extraction_no_statistic"


def test_extraction_failure_not_checkable():
    f = ExtractionFailure(reason_code="claim_not_checkable")
    assert f.reason_code == "claim_not_checkable"
    assert f.detail is None


def test_extraction_failure_rejects_unknown_reason():
    with pytest.raises(ValidationError):
        ExtractionFailure(reason_code="totally_made_up")


# --- Phase 0.A: ClaimTarget carries no duplicate failure representation -------


def test_claim_target_has_no_checkability_fields():
    assert "is_checkable" not in ClaimTarget.model_fields
    assert "uncheckable_reason" not in ClaimTarget.model_fields


# --- Phase 0.B: every optional reason-code field uses the strict registry -----


def test_stage_event_rejects_typo_reason_code():
    from sourceroot.contracts import StageEvent

    ok = StageEvent(stage="fetch", status="failed", started_at=datetime.now(timezone.utc),
                    duration_ms=5, reason_code="source_fetch_failed:timeout")
    assert ok.reason_code == "source_fetch_failed:timeout"
    with pytest.raises(ValidationError):
        StageEvent(stage="fetch", status="failed", started_at=datetime.now(timezone.utc),
                   duration_ms=5, reason_code="source_fetch_failed:timeuot")


def test_investigation_rejects_unknown_last_error_code():
    kwargs = dict(input_text="x", input_hash="h", pipeline_version="v1",
                  queued_at=datetime.now(timezone.utc), share_slug="abc")
    assert Investigation(**kwargs, last_error_code="stale_worker").last_error_code == "stale_worker"
    assert Investigation(**kwargs, last_error_code=None).last_error_code is None
    with pytest.raises(ValidationError):
        Investigation(**kwargs, last_error_code="stale_wroker")


def test_document_rejects_unknown_fetch_error_code():
    assert Document(canonical_key="url:a", url="https://x", fetch_status="fetch_failed",
                    fetch_error_code="source_fetch_failed:too_large").fetch_error_code
    with pytest.raises(ValidationError):
        Document(canonical_key="url:a", url="https://x", fetch_error_code="source_fetch_failed:huge")


# --- Objective 4: strict reason codes ----------------------------------------


def test_verdict_accepts_known_reason_codes():
    v = Verdict(outcome="figure_confirmed", reason_codes=["exact_match", "source_is_range"])
    assert v.outcome == "figure_confirmed"


def test_verdict_accepts_valid_parametric_codes():
    v = Verdict(
        outcome="could_not_verify",
        reason_codes=["source_fetch_failed:timeout", "transformed:ratio_to_pct_decrease"],
    )
    assert len(v.reason_codes) == 2


def test_verdict_rejects_unknown_exact_code():
    with pytest.raises(ValidationError):
        Verdict(outcome="figure_mismatch", reason_codes=["totally_made_up"])


def test_verdict_rejects_unregistered_suffix():
    # Objective 4: typo'd / arbitrary suffixes must be rejected.
    with pytest.raises(ValidationError):
        Verdict(outcome="could_not_verify", reason_codes=["source_fetch_failed:timeuot"])
    with pytest.raises(ValidationError):
        Verdict(outcome="could_not_verify", reason_codes=["source_fetch_failed:anything"])


def test_verdict_rejects_empty_suffix():
    with pytest.raises(ValidationError):
        Verdict(outcome="could_not_verify", reason_codes=["source_fetch_failed:"])


@pytest.mark.parametrize(
    "code,ok",
    [
        ("exact_match", True),
        ("range_match", True),
        ("stale_worker", True),
        ("source_fetch_failed:ssrf_blocked", True),
        ("source_fetch_failed:timeout", True),
        ("source_parse_failed:corrupt", True),
        ("transformed:fraction_to_pct", True),
        ("nonsense", False),
        ("transformed", False),               # prefix without suffix
        ("transformed:not_a_transform", False),  # unregistered suffix
        ("source_fetch_failed:timeuot", False),   # typo
        ("source_fetch_failed:anything", False),  # arbitrary
        ("source_fetch_failed:", False),          # empty suffix
        ("unknown_prefix:timeout", False),        # unknown prefix
    ],
)
def test_reason_code_registry(code, ok):
    assert is_valid_reason_code(code) is ok
