"""When is the evidence already enough to stop reading? Deterministic rules, no model.

The analysis loop asks this after every stance. It may stop early only through one of three rules, and only when
nothing it has not read could plausibly change the outcome:

A. ``A_primary_support``       a primary-class source (PRIMARY, OFFICIAL, ORIGINAL_RESEARCH, DATASET), independent,
                               states the claim in a clean passage, and nothing read contradicts it.
B. ``B_independent_agreement`` two credible sources from DIFFERENT origin clusters each state the claim in a clean
                               passage, and nothing read contradicts them.
C. ``C_primary_contradiction`` a primary-class, independent source contradicts the claim in a clean passage and no
                               primary-class source supports it (weaker or repeated support does not outweigh it).

Never enough, whatever the model said: one weak secondary source, a blog, a source whose independence is unknown,
a mirror or repost, or a passage with a changed scope, low confidence, or attribution wording. Two copies of one
report are one origin (the provenance graph decides that; the model never does).

Even when a rule is met the loop keeps going while something unread could overturn it: another primary-class source
among those selected, the challenge source a neutral query found, or a localized passage whose figure differs
on the same metric. Stopping early means the REMAINING evidence cannot change the outcome, not that the first
source looked good.

``clean`` means: the label is supports or contradicts, an exact quote verified it, confidence is not low, the scope
check found no change, and no attribution wording was flagged. These rules say when to stop reading. They are not
a verdict: ``verdict.decide_verdict`` still decides from whatever was read.
"""

from __future__ import annotations

from dataclasses import dataclass

from sourceroot.pipeline.intelligence import analyze_source_independence
from sourceroot.pipeline.source_role import CREDIBLE, PRIMARY_CLASS, RoleAssessment
from sourceroot.pipeline.stance import LOW_CONFIDENCE, EvidenceStance

RULE_A = "A_primary_support"
RULE_B = "B_independent_agreement"
RULE_C = "C_primary_contradiction"


@dataclass(frozen=True)
class Sufficiency:
    sufficient: bool
    rule: str | None
    reason: str


def is_clean(row: EvidenceStance) -> bool:
    if row.stance not in ("supports", "contradicts"):
        return False
    if not (row.evidence_quote or "").strip() or row.confidence < LOW_CONFIDENCE:
        return False
    if row.scope_changes:
        return False
    return not {"low_confidence", "attribution_wording_with_supports"} & set(row.review_flags)


def assess_stop(
    rows: list[EvidenceStance],
    *,
    graph=None,
    roles: dict[str, RoleAssessment],
    pending_primary: int = 0,
    pending_challenge: int = 0,
    pending_contradiction_signals: int = 0,
) -> Sufficiency:
    """Whether the stances read so far are enough, under rules A, B, C. See the module docstring."""
    if not rows:
        return Sufficiency(False, None, "no stance yet")
    if pending_primary:
        return Sufficiency(False, None, "a primary-class source selected for this claim is not read yet")
    if pending_challenge:
        return Sufficiency(False, None, "the source a neutral query found is not read yet")
    if pending_contradiction_signals:
        return Sufficiency(False, None, "a localized passage has a different figure for the same metric")

    status: dict[str, tuple[str, str]] = {}                 # source_id -> (independence, origin cluster)
    if graph is not None:
        summary = analyze_source_independence(graph, rows)
        status = {s.source_id: (s.independence_status, s.origin_cluster_id) for s in summary.sources}

    def independent(source_id: str) -> bool:
        role = roles.get(source_id)
        if role is not None and role.role in ("MIRROR", "REPOST"):
            return False
        if graph is None:
            return True
        return status.get(source_id, ("unknown", ""))[0] == "independent"

    def origin(source_id: str) -> str:
        return status.get(source_id, ("", source_id))[1] or source_id

    def primary(source_id: str) -> bool:
        """Strong primary: a primary-class role. A PRIMARY role that rests only on "an organisation's domain with a
        report-shaped URL" is credible (rule B) but is too weak to stop the analysis alone (rules A and C)."""
        role = roles.get(source_id)
        if role is None or role.role not in PRIMARY_CLASS:
            return False
        return not (role.role == "PRIMARY" and tuple(role.signals) == ("institutional_publication",))

    def credible(source_id: str) -> bool:
        role = roles.get(source_id)
        return role is not None and role.role in CREDIBLE

    clean_support = [r for r in rows if r.stance == "supports" and is_clean(r) and independent(r.source_id)]
    clean_contra = [r for r in rows if r.stance == "contradicts" and is_clean(r) and independent(r.source_id)]
    any_contra = any(r.stance == "contradicts" for r in rows)
    any_context = any(r.stance == "contextual" for r in rows)

    primary_contra = [r for r in clean_contra if primary(r.source_id)]
    primary_support = [r for r in clean_support if primary(r.source_id)]
    if primary_contra and not primary_support:
        return Sufficiency(True, RULE_C, "an independent primary-class source contradicts the claim")
    if any_contra:
        return Sufficiency(False, None, "the sources read disagree; every selected source is read")
    if any_context:
        return Sufficiency(False, None, "a passage changes the claim's scope; more evidence is read")
    if primary_support:
        return Sufficiency(True, RULE_A, "an independent primary-class source states the claim; nothing read contradicts it")
    origins = {origin(r.source_id) for r in clean_support if credible(r.source_id)}
    if len(origins) >= 2:
        return Sufficiency(True, RULE_B, "two credible sources from different origins state the claim")
    return Sufficiency(False, None, "one non-primary source is not enough")
