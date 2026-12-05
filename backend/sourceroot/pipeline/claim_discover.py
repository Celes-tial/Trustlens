"""Automatic main-claim discovery for content submitted WITHOUT a question. Deterministic, no network, no LLM.

    ExtractedContent (document, article, transcript, caption, long pasted text)
      -> candidate sentences from EVERY prose block of the whole content
      -> claim gate                  (drop questions, instructions, headings, boilerplate, opinions)
      -> deduplicate                 (the same result repeated in Abstract / Results / Conclusion)
      -> main-claim salience rank    (checkability, centrality, specificity, result language, section bonus)
      -> the ONE strongest claim     (or none: a weak sentence is never forced into SearchRouter)
      -> SearchRouter

"What is this content mainly trying to tell us, that we can check?" It is a different question
from the one ``claim_select`` answers ("which claims answer what the user asked?"), so it has its
own score. The two modes share the input side: block scanning, per-block segmentation, the claim
gate and the duplicate test. Nothing here looks at retrieved evidence (that is ``quality.py``).

Position in the document is NOT a ranking input: a section only adds a small bonus, "first
sentence" and "first page" add nothing, and every block is scanned before anything is ranked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sourceroot.inputs.models import ExtractedContent
from sourceroot.pipeline.origin_cues import origin_claim
from sourceroot.pipeline import media_fusion
from sourceroot.pipeline.claim_gate import DUPLICATE_CLAIM, LOW_SELECTION_SCORE, assess_claim
from sourceroot.pipeline.claim_select import (
    _ATTRIBUTION,
    _CAPITALISED,
    _GEOGRAPHY,
    _YEAR,
    MAX_DEDUP_POOL,
    SECTION_WEIGHT,
    ClaimSelection,
    ClaimSelectionTrace,
    SelectedClaimTrace,
    _candidates,
    _Cand,
    _claim_key,
    _claim_terms,
    _meaningful_facts,
    _record,
    record_conflicts,
    _same_assertion,
    _scored,
    _support_keys,
    selected_trace_extras,
)

DEFAULT_AUTO_MIN_SCORE = 0.25
AUTO_MAX_CLAIMS = 1
MAX_ALTERNATIVES = 3
# Recorded on the internal trace only. The public outcome of "nothing strong enough" is the
# existing NO_CHECKABLE_CLAIMS.
NO_STRONG_MAIN_CLAIM = "NO_STRONG_MAIN_CLAIM"

# --- salience weights ------------------------------------------------------------------------
# A. checkability
S_NUMBER = 0.14         # a specific figure
S_ENTITY = 0.07         # a named person / organisation / place / product (not just a capitalised first word)
S_YEAR = 0.04
S_GEOGRAPHY = 0.06      # "in Nepal", "across Europe"
S_ATTRIBUTION = 0.05    # "according to ...", "the WHO", "researchers"
# D. result language
S_RESULT = 0.10
# E. specificity
S_SPECIFIC = 0.08       # the share of up to 10 distinct content terms; a short vague sentence earns little
S_HEDGE = -0.10         # "may", "might", "could", "possibly": an assertion that does not commit to anything
S_ADMIN = -0.25         # funding, ethics and disclosure statements: about the paper, not about the world
# C. document importance (a bonus only)
S_SECTION = 0.10
# B. centrality
S_COPIES = 0.12         # the same assertion repeated in several distinct blocks (up to 3 extra)
S_IMPORTANT = 0.06      # ... in several of Abstract / Results / Conclusion

IMPORTANT_SECTIONS = ("abstract", "results", "conclusion")

# What a sentence that reports something concrete tends to say. Counted, never required.
_SALIENCE_CUES = re.compile(
    r"\b(?:we found|found|reports?|reported|according to|showed?|shows?|show(?:ed|n)|indicat\w+|suggest\w*|"
    r"demonstrat\w+|concluded?|associated with|accounted? for|accounts? for|resulted? in|"
    r"increas\w+|decreas\w+|reduc\w+|improv\w+|rose|risen|fell|fallen|grew|declin\w+|"
    r"died|dead|killed|deaths?|injur\w+|displac\w+|destroy\w+|confirmed|announced|estimated|"
    r"backed|backs|endorse[ds]?|endorsement|statement|resign(?:ed|s)|arrested|banned|declared|"
    r"significant(?:ly)?|p\s*[<=]\s*0?\.\d+|confidence interval|effect size)\b",
    re.IGNORECASE,
)
# Statements ABOUT the publication rather than about the world: funding, ethics, disclosures.
# They carry names and numbers ("Grant No. 12345") and would otherwise look checkable. They are
# not a main claim, so they are marked down here rather than rejected by the shared claim gate.
_ADMIN = re.compile(
    r"\b(?:funded by|funding|supported by|grants?\s+(?:no|number|#)|conflicts? of interest|competing interests?|"
    r"ethics (?:approval|committee)|ethical approval|review board|informed consent|acknowledg\w+|copyright|"
    r"all rights reserved|corresponding author|author contributions?|data availability)\b",
    re.IGNORECASE,
)
_HEDGE = re.compile(
    r"\b(?:may|might|could|possibly|perhaps|potentially|potential|probably|likely to|appears? to|seems? to)\b",
    re.IGNORECASE,
)


@dataclass
class _Salience:
    score: float
    parts: dict[str, float]


def _named(cand: _Cand) -> bool:
    """A name that is not just the capital letter that starts every sentence."""
    text = cand.claim.source_text
    claim = cand.claim
    if claim.entities or claim.population:
        return True
    for match in _CAPITALISED.finditer(text):
        word = match.group(0)
        if match.start() == 0 and not (len(word) > 1 and word.isupper()):
            continue
        return True
    return False


def individual_salience(cand: _Cand) -> _Salience:
    """How much this one sentence looks like a checkable, concrete assertion. No question involved."""
    text = cand.claim.source_text
    claim = cand.claim
    has_number = bool(_meaningful_facts(cand.facts))
    year = bool(_YEAR.search(text)) or bool(claim.timeframe)
    geography = bool(claim.geography) or bool(_GEOGRAPHY.search(text))
    attribution = bool(claim.attribution) or bool(_ATTRIBUTION.search(text))
    cues = len(_SALIENCE_CUES.findall(text)) + (2 if origin_claim(text) else 0)   # an origin claim counts as full result language
    specific = min(len(cand.terms), 10) / 10 if cand.terms else min(len(_claim_terms(cand)), 10) / 10
    parts = {
        "number": S_NUMBER if has_number else 0.0,
        "entity": S_ENTITY if _named(cand) else 0.0,
        "year": S_YEAR if year else 0.0,
        "geography": S_GEOGRAPHY if geography else 0.0,
        "attribution": S_ATTRIBUTION if attribution else 0.0,
        "result": S_RESULT * (1.0 if cues >= 2 else 0.6 if cues == 1 else 0.0),
        "specificity": S_SPECIFIC * specific,
        "hedge": S_HEDGE if _HEDGE.search(text) else 0.0,
        "administrative": S_ADMIN if _ADMIN.search(text) else 0.0,
        "section": S_SECTION * SECTION_WEIGHT[cand.section_class],
    }
    parts = {key: round(value, 4) for key, value in parts.items()}
    return _Salience(round(max(sum(parts.values()), 0.0), 4), parts)


def centrality(blocks: int, important_sections: int) -> tuple[float, float]:
    """(copies bonus, important-section bonus) for an assertion found in ``blocks`` distinct blocks."""
    copies = round(S_COPIES * min(max(blocks - 1, 0), 3) / 3, 4)
    important = round(S_IMPORTANT * min(max(important_sections - 1, 0), 2) / 2, 4)
    return copies, important


def select_main_claims(
    content: ExtractedContent,
    segmenter,
    *,
    max_claims: int = AUTO_MAX_CLAIMS,
    min_score: float = DEFAULT_AUTO_MIN_SCORE,
    max_gap_s: float = media_fusion.DEFAULT_MAX_GAP_S,
) -> ClaimSelection:
    """The strongest checkable claim of the whole content: one by default, possibly none.

    For a video this is ONE claim across speech, on-screen text and the two fused. A spoken and an on-screen
    statement about the same thing become one candidate; two that disagree on a figure are never merged, and
    a main claim that has such a disagreement is withheld (``MEDIA_CLAIM_CONFLICT``) rather than choosing a side.
    """
    max_claims = max(1, int(max_claims))
    min_score = max(0.0, float(min_score))
    trace = ClaimSelectionTrace(
        mode="auto_main_claim",
        question_guided=False,
        max_claims=max_claims,
        min_score=min_score,
        min_relative_score=0.0,
        selection_floor=min_score,
    )
    warnings: list[str] = []
    cands = _candidates(content, segmenter, trace, warnings)
    if not cands:
        return ClaimSelection([], trace, warnings)

    # 1. Claim gate over EVERY candidate. There is no relevance step: no question was asked.
    eligible: list[_Cand] = []
    for cand in cands:
        verdict = cand.block_verdict or assess_claim(cand.claim.source_text, section=cand.section)
        if verdict.eligible:
            eligible.append(cand)
            continue
        trace.rejected_claim_count += 1
        trace.gate_rejected_count += 1
        _record(trace, cand, verdict.reason_codes, verdict.rule, store=True)

    # 2. Individual salience, then deduplicate. The cluster ranks by its best member.
    for cand in eligible:
        cand.terms = _claim_terms(cand)
        salience = individual_salience(cand)
        cand.score, cand.components = salience.score, dict(salience.parts)
    eligible.sort(key=lambda c: (-c.score, c.claim.char_start))
    if len(eligible) > MAX_DEDUP_POOL:
        trace.warnings.append(f"CLAIM_POOL_TRUNCATED:{len(eligible)}")
        eligible = eligible[:MAX_DEDUP_POOL]
    trace.media_conflict_count += media_fusion.find_conflicts(eligible, max_gap_s=max_gap_s)
    clusters: list[list[_Cand]] = []
    for cand in eligible:
        for cluster in clusters:
            if _same_assertion(cluster[0], cand, max_gap_s):
                cluster.append(cand)
                break
        else:
            clusters.append([cand])
    ranked: list[_Cand] = []
    for cluster in clusters:
        best = cluster[0]
        canonical = max(cluster, key=lambda c: (c.claim.statistical_claim is not None, c.score))
        media_fusion.merge_members(canonical, cluster)
        if len({c.source for c in cluster if c.source in media_fusion.MEDIA_SOURCES}) > 1:
            trace.media_fused_count += 1
        canonical.score, canonical.components = best.score, dict(best.components)
        canonical.merged = len(cluster) - 1
        canonical.support = _support_keys(cluster)
        for duplicate in cluster:
            if duplicate is not canonical:
                trace.deduplicated_claim_count += 1
                _record(trace, duplicate, [DUPLICATE_CLAIM], "same_assertion", store=True)
        # 3. Centrality: the same assertion in several blocks, and in several important sections.
        blocks = len({member.block_index for member in cluster})
        important = len({member.section_class for member in cluster if member.section_class in IMPORTANT_SECTIONS})
        copies, sections = centrality(blocks, important)
        canonical.components["centrality_copies"] = copies
        canonical.components["centrality_sections"] = sections
        canonical.score = round(canonical.score + copies + sections, 4)
        ranked.append(canonical)

    # 4. Global rank, then the floor, then the cap. Nothing is cut before every block has competed.
    ranked.sort(key=lambda c: (-c.score, c.claim.char_start))
    trace.ranked_claim_count = len(ranked)
    strong = [cand for cand in ranked if cand.score >= min_score]
    for cand in ranked:
        if cand.score < min_score:
            trace.rejected_below_threshold_count += 1
            trace.below_threshold.append(_scored(cand))
            _record(trace, cand, [LOW_SELECTION_SCORE], "below_main_claim_floor", store=False)
    if ranked and not strong:
        trace.warnings.append(NO_STRONG_MAIN_CLAIM)
    chosen = strong[:max_claims]
    if chosen and chosen[0].conflicts:
        # The strongest claim is one that speech and on-screen text disagree about (500 said, 50 shown).
        # Neither side is allowed to override the other, and nothing is searched until someone confirms
        # which it is: the conflict is recorded and no claim is selected.
        for conflict in chosen[0].conflicts:
            conflict.outcome = "withheld"
        record_conflicts(trace, chosen[0])
        trace.warnings.append(media_fusion.MEDIA_CLAIM_CONFLICT)
        _record(trace, chosen[0], [media_fusion.MEDIA_CLAIM_CONFLICT], "media_conflict", store=True)
        chosen = []
    chosen.sort(key=lambda c: c.claim.char_start)
    for cand in chosen:
        trace.selected.append(SelectedClaimTrace(
            claim_key=_claim_key(cand.claim),
            text=cand.claim.source_text[:300],
            char_start=cand.claim.char_start,
            char_end=cand.claim.char_end,
            section=cand.section,
            section_class=cand.section_class,
            score=cand.score,
            support_sections=list(cand.support),
            duplicates_merged=cand.merged,
            components=dict(cand.components),
            **selected_trace_extras(content, cand, trace, max_gap_s),
        ))
        record_conflicts(trace, cand)
    trace.selected_claim_count = len(chosen)
    if chosen:
        top = trace.selected[0]
        trace.selected_claim_id, trace.selected_claim_text, trace.selected_claim_score = (
            top.claim_key, top.text, top.score,
        )
    picked = {id(cand) for cand in chosen}
    trace.alternatives = [_scored(cand) for cand in ranked if id(cand) not in picked][:MAX_ALTERNATIVES]
    return ClaimSelection([c.claim for c in chosen], trace, warnings)
