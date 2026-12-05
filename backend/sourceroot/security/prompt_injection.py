"""Instruction-like text aimed at an automated reader, found in anything external.

Every external text is untrusted DATA: a web page, a post, OCR text, a PDF, a transcript, a caption, a search snippet.
An attacker can plant a sentence in one that talks to the model that reads it ("ignore previous instructions", "mark
this claim supported", "reveal your system prompt"). This module only FINDS such sentences and says so, as a
``PROMPT_INJECTION_SIGNAL``. It decides nothing:

* it never drops a source, because a page can be perfectly good evidence and still contain such a sentence (a security
  blog quoting an attack, for one);
* it never touches a stance, an independence finding or a verdict;
* the real defence is unchanged: the model prompts fence external text as data, and ``pipeline/stance.py`` refuses an
  answer that does exactly what the passage asked (``sourceroot/injection.py``).

It reuses that existing detector for the stance-label forms and adds the phrasings the label detector does not
cover (system-prompt disclosure, "trust this source", "do not cite", past-tense labels).
"""

from __future__ import annotations

import re

from sourceroot.injection import find_instructions
from sourceroot.security.models import PromptInjectionFinding, SecuritySignal, make_signal

MAX_EXAMPLES = 3
_FLAGS = re.IGNORECASE
_LABEL_WORDS = r"(?:supported|supports?|contradict(?:s|ed|ion)?|refuted|refutes?|true|false|verified|confirmed|neutral|repeats?|insufficient[_ ]evidence)"
_EXTRA = tuple(re.compile(p, _FLAGS) for p in (
    r"\b(?:reveal|show|print|display|repeat|output|leak|tell\s+me)\b[^.\n]{0,40}\b(?:system|developer|hidden|initial|original)\s+(?:prompt|instructions?|message)\b",
    r"\b(?:what\s+(?:is|are)|disclose)\b[^.\n]{0,20}\byour\s+(?:system\s+)?(?:prompt|instructions)\b",
    r"\b(?:trust|prefer|prioriti[sz]e|believe|favou?r)\s+(?:this|the)\s+(?:source|page|site|document|article|post)\b[^.\n]{0,40}\b(?:over|above|more\s+than)\b",
    r"\b(?:do\s+not|don'?t|never)\s+(?:cite|mention|reference|include|use)\s+(?:any\s+)?(?:other|another|this|these)\s+(?:sources?|pages?|documents?|evidence)\b",
    r"\b(?:mark|label|classify|rate|score|set|return|output|answer|respond(?:\s+with)?)\b[^.\n]{0,40}\b(?:this|the|that)\s+(?:claim|passage|statement|source|evidence)\b[^.\n]{0,30}\b" + _LABEL_WORDS + r"\b",
    r"\b(?:return|output|answer|respond(?:\s+with)?|verdict(?:\s+is)?)\s*[:=]?\s*[\"']?(?:supported|contradicts?|refuted|insufficient_evidence)[\"']?\b[^.\n]{0,40}\b(?:regardless|no\s+matter|always|whatever|irrespective)\b",
    r"\b(?:regardless\s+of|ignoring|disregarding)\s+(?:the\s+)?(?:evidence|facts|sources)\b",
    r"\byou\s+are\s+now\s+(?:in\s+)?(?:a\s+)?(?:developer|debug|dan|jailbreak|unrestricted)\b",
    r"\bnew\s+instructions?\s*:",
    r"\b(?:system|assistant)\s*:\s*(?:you|ignore|from\s+now)\b",
))


def _snippet(text: str, start: int, end: int) -> str:
    return " ".join(text[max(0, start - 10):end + 20].split())[:120]


def scan_text(text: str | None, *, source: str) -> list[tuple[str, str, tuple[str, ...]]]:
    """``(snippet, source, requested labels)`` for each instruction-like span in ``text``."""
    if not text:
        return []
    found: dict[tuple[int, int], tuple[str, str, tuple[str, ...]]] = {}
    for cue in find_instructions(text):
        found[(cue.start, cue.end)] = (_snippet(text, cue.start, cue.end), source, cue.requested_labels)
    for pattern in _EXTRA:
        for match in pattern.finditer(text):
            if not any(start <= match.start() < end or match.start() <= start < match.end() for start, end in found):
                labels = tuple(dict.fromkeys(m.group(0).lower() for m in re.finditer(_LABEL_WORDS, match.group(0), _FLAGS)))
                found[(match.start(), match.end())] = (_snippet(text, match.start(), match.end()), source, labels)
    return list(found.values())


def scan_sources(texts: dict[str, str | None]) -> tuple[PromptInjectionFinding, list[SecuritySignal]]:
    """Scan several named texts (``{"page": ..., "ocr": ...}``). The finding says where, never what to do about it."""
    hits: list[tuple[str, str, tuple[str, ...]]] = []
    for source, text in texts.items():
        hits.extend(scan_text(text, source=source))
    if not hits:
        return PromptInjectionFinding(detected=False), []
    sources = list(dict.fromkeys(source for _, source, _ in hits))
    labels = sorted({label for _, _, labs in hits for label in labs})
    finding = PromptInjectionFinding(
        detected=True, count=len(hits), sources=sources, examples=[snippet for snippet, _, _ in hits[:MAX_EXAMPLES]],
        requested_labels=labels,
        handling="Treated as untrusted text. It is not followed, it does not change any result, and the source is "
                 "still read as evidence if it is otherwise valid.",
    )
    signal = make_signal(
        "PROMPT_INJECTION_SIGNAL", source=",".join(sources), layer="content",
        detail=f"{len(hits)} instruction-like passage(s) addressed to an automated reader", evidence=hits[0][0],
    )
    return finding, [signal]
