"""Cue phrases that mark a sentence as a claim about where something comes from or what it means. Shared by both claim scorers."""

from __future__ import annotations

import re

# What a claim about origin or meaning says: where a word, thing or practice comes from, what it is called or named after.
# These "fun fact" and explainer claims are as checkable as a figure but carry no number, so they are credited like result language.
ORIGIN_CUES = re.compile(
    r"\b(?:comes? from|came from|derived? from|derives? from|originat\w+|stems? from|stemmed from|named (?:after|for)|"
    r"(?:is|was|are|were) (?:called|known as|coined)|coined|invented|discovered|founded|first (?:used|recorded|appeared|built|made)|"
    r"dates? (?:back )?to|stands? for|short for|means|meaning of|no (?:relation|connection|link) to|unrelated to|"
    r"(?:is|was|are|were) (?:born|built|made|created|written|painted|designed) (?:in|by|at|on))\b",
    re.IGNORECASE,
)


def origin_claim(text: str) -> bool:
    """True when the sentence has a built-in origin cue, or one a person approved (sourceroot/learning)."""
    if ORIGIN_CUES.search(text):
        return True
    try:  # the learned cues are an extra: a problem reading them must never stop claim scoring
        from sourceroot.learning.store import learned_cue_pattern

        learned = learned_cue_pattern()
    except Exception:  # noqa: BLE001
        return False
    return bool(learned and learned.search(text))
