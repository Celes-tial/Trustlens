"""Frozen localization eval set: labels were written before scoring weights were tuned."""

from __future__ import annotations

from eval.localization_eval import compute_metrics, run_eval


def test_frozen_eval_set_meets_development_goals():
    outcomes, metrics = run_eval()
    assert metrics.positives >= 8
    assert metrics.negatives >= 3
    assert metrics.top1 >= 0.70, f"Top-1 {metrics.top1:.0%} below 70%"
    assert metrics.top5 >= 0.90, f"Top-5 {metrics.top5:.0%} below 90%"
    assert metrics.neg_precision == 1.0
    assert metrics.false_accepts == 0
    # every labeled positive is in the top-5 of its own document
    missed = [o.case_id for o in outcomes if o.positive and not o.top5]
    assert missed == []


def test_negative_cases_never_accept_a_passage():
    outcomes, _ = run_eval()
    negatives = [o for o in outcomes if not o.positive]
    assert negatives
    assert all(o.result.top is None for o in negatives)
    assert all(o.outcome in {"no_relevant_passage", "no_numeric_candidates", "no_passages"} for o in negatives)
