"""Attribution wording in a passage: deterministic, no model, no network.

A passage that says "according to the WHO" or "Reuters reported" relays a claim from
somewhere else. That is the textual signal the stance classifier must not mistake for
independent evidence. This module only finds the wording; it never decides a stance,
source independence, or a verdict. ``pipeline/intelligence.py`` keeps its own, narrower
pattern for the independence analysis and is not touched by this module.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_SOURCE = (
    r"(?:officials|researchers|scientists|authorities|analysts|experts|police|spokespeople|"
    r"(?:the )?(?:\w+\s+){0,3}(?:report|study|survey|analysis|agency|ministry|department|spokesperson|"
    r"minister|office|organi[sz]ation|newspaper|outlet|network))"
)
_VERB = (
    r"(?:said|says|stated|states|reported|reports|found|finds|showed|shows|claimed|claims|"
    r"estimated|estimates|announced|confirmed)"
)
_PATTERN = re.compile(
    r"\b(?:according to|as reported by|reported by|reports? (?:from|by)|citing|cited by|"
    rf"{_SOURCE} {_VERB}|"
    r"(?:was|were|is|are) (?:reported|said|claimed|alleged) (?:by|to)|"
    r"(?:said|stated|announced) (?:on|in) (?:a )?(?:statement|report|briefing))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AttributionCue:
    phrase: str
    start: int
    end: int


def find_attribution(text: str) -> list[AttributionCue]:
    """Every attribution cue in ``text``, in order."""
    return [AttributionCue(m.group(0), m.start(), m.end()) for m in _PATTERN.finditer(text or "")]


def has_attribution(text: str) -> bool:
    return bool(_PATTERN.search(text or ""))


def sentence_around(text: str, start: int, end: int) -> str:
    """The sentence of ``text`` containing the span [start, end)."""
    left = max(text.rfind(". ", 0, start), text.rfind("\n", 0, start))
    right_candidates = [i for i in (text.find(". ", end), text.find("\n", end)) if i != -1]
    right = min(right_candidates) + 1 if right_candidates else len(text)
    return text[left + 2 if left != -1 and text[left] == "." else left + 1 if left != -1 else 0:right].strip()
