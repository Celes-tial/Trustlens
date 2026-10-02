"""The extraction ground truth must be consistent with the frozen claims and numbers.py.

Guards the dataset, not the model: every accepted statistic_text must appear
verbatim in its claim and normalize (via numbers.py) to the declared fields,
unless the item is explicitly flagged as a known numeric-engine gap.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from sourceroot.numbers import normalize_number

BACKEND = Path(__file__).resolve().parents[1]
CLAIMS = json.loads((BACKEND / "eval" / "data" / "feasibility_claims.json").read_text(encoding="utf-8"))
TRUTH = json.loads((BACKEND / "eval" / "extraction_ground_truth.json").read_text(encoding="utf-8"))
CLAIM_TEXT = {c["id"]: c["claim_text"] for c in CLAIMS["claims"]}
TRUTH_BY_ID = {t["id"]: t for t in TRUTH["claims"]}


def test_frozen_copy_is_the_frozen_dataset():
    assert CLAIMS["frozen"] is True
    assert len(CLAIMS["claims"]) == 20


def test_every_frozen_claim_has_exactly_one_label():
    assert set(CLAIM_TEXT) == set(TRUTH_BY_ID)


@pytest.mark.parametrize("claim_id", sorted(TRUTH_BY_ID))
def test_statistics_are_verbatim_and_normalize_as_labeled(claim_id):
    truth = TRUTH_BY_ID[claim_id]
    text = CLAIM_TEXT[claim_id].lower()
    assert truth["statistics"], "checkable claims need at least one accepted statistic"
    for stat in truth["statistics"]:
        assert stat["statistic_text"].lower() in text, f"{claim_id}: {stat['statistic_text']!r} not verbatim in claim"
        nv = normalize_number(stat["statistic_text"])
        assert nv is not None, f"{claim_id}: numbers.py cannot normalize {stat['statistic_text']!r}"
        assert math.isclose(nv.value, float(stat["value"]), rel_tol=1e-9), claim_id
        if truth.get("numbers_engine_known_gap"):
            continue  # documented engine limitation; only the value must agree
        assert nv.kind == stat["kind"], f"{claim_id}: kind {nv.kind} != {stat['kind']}"
        assert nv.unit == stat["unit"], f"{claim_id}: unit {nv.unit} != {stat['unit']}"
        assert nv.comparator == stat["comparator"], f"{claim_id}: comparator {nv.comparator} != {stat['comparator']}"


@pytest.mark.parametrize("claim_id", sorted(TRUTH_BY_ID))
def test_non_null_labels_are_grounded_in_the_claim(claim_id):
    truth = TRUTH_BY_ID[claim_id]
    text = CLAIM_TEXT[claim_id].lower()
    for field in ("qualifier", "geography", "time_period"):
        if truth[field] is not None:
            assert truth[field].lower() in text, f"{claim_id}: {field}={truth[field]!r} not in claim"
