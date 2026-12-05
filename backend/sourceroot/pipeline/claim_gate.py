"""Deterministic claim gate for INPUT sentences. No network, no LLM, no question needed.

    candidate sentence  -->  assess_claim()  -->  dedupe / rank  -->  SearchRouter

This protects the input side: a question, an exercise instruction, a heading, a citation line
or an opinion must never become an external investigation. It is a different guard from
``quality.py``, which judges retrieved EVIDENCE passages after search. Nothing here looks at
retrieved text, and nothing in ``quality.py`` depends on this module.

Rules are small and ordered; the first one that fires decides. Each is written to be
conservative: a legitimate factual sentence that merely contains "how" or "explain" in the
middle is kept. Only the START of a sentence marks it as a question or an instruction, plus the
unmistakable exercise markers ("choose the correct answer", "which of the following").

Reason codes follow the other pipeline modules: module-level string constants, one frozen set.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from sourceroot.numbers import extract_numeric_facts
from sourceroot.pipeline.quality import assess_text
from sourceroot.pipeline.query import content_terms

QUESTION_OR_INSTRUCTION = "QUESTION_OR_INSTRUCTION"
NON_CHECKABLE = "NON_CHECKABLE"
INPUT_BOILERPLATE = "INPUT_BOILERPLATE"
DUPLICATE_CLAIM = "DUPLICATE_CLAIM"
LOW_QUESTION_RELEVANCE = "LOW_QUESTION_RELEVANCE"
LOW_SELECTION_SCORE = "LOW_SELECTION_SCORE"      # ranked, but below the question-guided score floor

CLAIM_REASON_CODES = frozenset({
    LOW_SELECTION_SCORE,
    QUESTION_OR_INSTRUCTION,
    NON_CHECKABLE,
    INPUT_BOILERPLATE,
    DUPLICATE_CLAIM,
    LOW_QUESTION_RELEVANCE,
})

# A sentence needs at least this many content terms (or a number) to be a checkable assertion.
MIN_CONTENT_TERMS = 3
MIN_WORDS = 5


class ClaimGateResult(BaseModel):
    """Whether a sentence may be investigated as a claim. Says nothing about whether it is true."""

    eligible: bool
    reason_codes: list[str] = Field(default_factory=list)
    rule: str | None = None

    @property
    def rejected(self) -> bool:
        return not self.eligible


_OK = ClaimGateResult(eligible=True)

# --- vocabularies ---------------------------------------------------------------------------

_WH = frozenset({"what", "why", "when", "where", "who", "whom", "whose", "which", "how"})
_AUX = frozenset({
    "is", "are", "was", "were", "do", "does", "did", "can", "could", "will", "would", "should",
    "shall", "has", "have", "had", "may", "might", "must", "am",
})
# A sentence that opens with one of these is a yes/no question. "may", "might", "will" and "must"
# are left out: "May 2019 saw ...", a name, or a modal in a heading are not questions.
_INVERSION_AUX = frozenset({
    "is", "are", "was", "were", "do", "does", "did", "can", "could", "should", "would", "has", "have", "had",
})
# "What is clear is that ..." is a declarative, not a question.
_WH_DECLARATIVE_THIRD = frozenset({
    "clear", "known", "more", "less", "certain", "important", "striking", "notable", "surprising",
    "evident", "critical", "worrying", "interesting", "true", "needed", "unclear", "new", "perhaps",
    "remarkable", "noteworthy", "particularly", "also", "equally", "worse", "better", "left", "now",
})

# Imperatives that cannot start a declarative sentence.
_IMPERATIVE_STRONG = frozenset({
    "explain", "discuss", "describe", "compare", "contrast", "calculate", "justify", "outline",
    "evaluate", "analyse", "analyze", "summarise", "summarize", "critique", "illustrate", "identify",
    "define", "choose", "answer", "determine", "predict",
})
# Imperatives that are also ordinary words: counted only when a determiner or wh-word follows.
_IMPERATIVE_WEAK = frozenset({
    "select", "complete", "write", "consider", "assess", "circle", "tick", "match", "fill", "name",
    "give", "provide", "draw", "plot", "label", "mark", "list", "state",
})
_AFTER_IMPERATIVE = frozenset({
    "the", "a", "an", "each", "all", "these", "this", "those", "that", "your", "two", "three", "one",
    "following", "whether", "why", "how", "what", "which", "in", "on", "with", "between", "using",
    "briefly", "any", "both", "true", "at", "from", "up",
})

_LABEL = re.compile(
    r"^(?:question|questions|q|exercise|problem|task|assignment|activity|quiz|worksheet|"
    r"review question|discussion question|practice)\s*\.?\s*#?\d+[a-z]?\s*[:.)\-–]?$",
    re.IGNORECASE,
)
_LABEL_PREFIX = re.compile(
    r"^(?:question|q|exercise|problem|task|assignment|activity)\s*\.?\s*#?\d+[a-z]?\s*[:.)\-–]\s+",
    re.IGNORECASE,
)
_NUMBERING = re.compile(r"^(?:\(?[0-9]{1,2}[.)]|\(?[a-z][.)]|[-•*▪●])\s+")
_STRUCTURAL_HEADING = re.compile(
    r"^(?:learning (?:objectives?|outcomes?|goals?)|key (?:terms?|points?|takeaways?|concepts?)|"
    r"review questions?|discussion questions?|further reading|table of contents|contents|"
    r"chapter summary|chapter \d+|section \d+|abstract|introduction|background|methods?|"
    r"materials and methods|results?|discussion|conclusions?|references|bibliography|appendix|"
    r"acknowledg(?:e)?ments?|keywords?|summary|overview|objectives?)\s*[:.]?$",
    re.IGNORECASE,
)
_NAVIGATION = re.compile(
    r"^(?:click|tap|press|subscribe|sign up|sign in|log in|login|share this|download|read more|"
    r"skip to|follow us|see also|back to|view (?:all|more)|continue reading|related (?:articles?|posts?)|"
    r"advertisement|accept (?:all )?cookies)\b",
    re.IGNORECASE,
)
_EXERCISE = re.compile(
    r"\b(?:choose|select|pick|circle|tick)\s+(?:the\s+)?(?:correct|right|best|true|false)\b|"
    r"\bwhich\s+of\s+the\s+following\b|\btrue\s+or\s+false\b|\bfill\s+in\s+the\s+blanks?\b|"
    r"_{3,}|\b(?:\(a\)|a\))\s.+\b(?:\(b\)|b\))\s",
    re.IGNORECASE,
)
_POLITE = re.compile(r"^(?:please|kindly|do not|don't|let's|let us|remember to|make sure)\b", re.IGNORECASE)

_OBJECTIVE = re.compile(
    r"^(?:the\s+)?(?:aim|objective|purpose|goal)s?\s+of\s+(?:this|the|our|the present)\s+"
    r"(?:study|paper|article|work|review|research|trial|analysis|section|chapter)\b|"
    r"^(?:this|the present|our)\s+(?:study|paper|article|work|review|research|trial|analysis|section|chapter)\s+"
    r"(?:aims?|seeks?|sets? out|was designed|is designed|intends?|attempts?|will|would)\b|"
    r"^(?:we|i)\s+(?:aim|aimed|hypothesi[sz]e[d]?|propose[d]?|plan|planned|intend|intended|seek|sought|"
    r"wanted|will|would like|set out)\b",
    re.IGNORECASE,
)
_OPINION = re.compile(
    r"^(?:i|we)\s+(?:think|believe|feel|hope|suspect|guess|wonder)\b|"
    r"\bin\s+(?:my|our)\s+(?:opinion|view)\b|\bpersonally\b|\bit\s+seems\s+to\s+me\b|"
    r"\b(?:future|further|more)\s+(?:research|studies|work|investigation|trials)\s+"
    r"(?:should|could|must|is|are|will|would)\b",
    re.IGNORECASE,
)
_NORMATIVE = re.compile(r"\b(?:should|ought to)\b", re.IGNORECASE)
_TABLE_ROW = re.compile(r"\s\|\s")
_TRAILING_PUNCT = re.compile(r"[.!?;:\"”’)\]]$")
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]*")


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def _core(text: str) -> str:
    """Whitespace-normalised sentence with a leading list number or exercise label removed."""
    out = " ".join((text or "").split())
    out = _LABEL_PREFIX.sub("", out)
    return _NUMBERING.sub("", out).strip()


def _reject(code: str, rule: str) -> ClaimGateResult:
    return ClaimGateResult(eligible=False, reason_codes=[code], rule=rule)


def _heading_like(core: str, words: list[str]) -> bool:
    """A short unpunctuated label: all caps, or title-case, with no figure in it."""
    if _TRAILING_PUNCT.search(core) or any(ch.isdigit() for ch in core) or len(words) > 7:
        return False
    if len(words) <= 2:
        return True
    letters = [c for c in core if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        return True
    tokens = core.split()
    capitalised = sum(1 for t in tokens if t[:1].isupper())
    return capitalised / len(tokens) >= 0.6


def _is_question_like(core: str, words: list[str]) -> str | None:
    """Rule name when the sentence reads as a question, including one whose '?' was lost."""
    if re.search(r"\?[\"”’)\]]*$", core):
        return "question_mark"
    if words and words[0] in _INVERSION_AUX:
        return "yes_no_question"          # "Is the effect real" (a statement never opens with these)
    if not words or words[0] not in _WH:
        return None
    first, second = words[0], (words[1] if len(words) > 1 else "")
    third = words[2] if len(words) > 2 else ""
    if first == "how" and second == "to":
        return "how_to"
    if first == "which" and second == "of":
        return "which_of"
    if second in _AUX and third not in _WH_DECLARATIVE_THIRD:
        return "wh_aux"
    # Without an auxiliary the "?" must be missing: a real statement ends with punctuation.
    if not _TRAILING_PUNCT.search(core) and len(words) <= 20:
        return "wh_unpunctuated"
    return None


def _is_instruction(core: str, words: list[str]) -> str | None:
    if not words:
        return None
    if _POLITE.match(core):
        return "polite_command"
    first = words[0]
    second = words[1] if len(words) > 1 else ""
    if first in _IMPERATIVE_STRONG:
        return "imperative"
    if first in _IMPERATIVE_WEAK and second in _AFTER_IMPERATIVE:
        return "imperative"
    if _EXERCISE.search(core):
        return "exercise_marker"
    return None


def assess_block(text: str, *, section: str | None = None) -> ClaimGateResult:
    """A whole paragraph that is boilerplate (citation line, reference list, copyright notice).

    A citation line is cut into several "sentences" by any sentence splitter, and the pieces
    ("Creatine and working memory.") no longer look like boilerplate. Judging the paragraph first
    keeps every piece out.
    """
    quality = assess_text(text, section=section, passage_type="paragraph")
    if quality.eligible:
        return _OK
    return _reject(INPUT_BOILERPLATE, f"block:{(quality.reason_codes or ['unknown'])[0]}")


def assess_claim(text: str, *, section: str | None = None) -> ClaimGateResult:
    """Decide whether one sentence may be investigated as an external claim."""
    core = _core(text)
    if not core:
        return _reject(NON_CHECKABLE, "empty")
    words = _words(core)

    # 1. Structure that is not an assertion at all.
    if _LABEL.match(core):
        return _reject(QUESTION_OR_INSTRUCTION, "exercise_label")
    if _STRUCTURAL_HEADING.match(core):
        return _reject(INPUT_BOILERPLATE, "structural_heading")
    if _NAVIGATION.match(core):
        return _reject(INPUT_BOILERPLATE, "navigation")
    quality = assess_text(core, section=section, passage_type="paragraph")
    if not quality.eligible:
        return _reject(INPUT_BOILERPLATE, f"boilerplate:{(quality.reason_codes or ['unknown'])[0]}")

    # 2. Questions and instructions, including ones whose "?" was lost in extraction.
    question = _is_question_like(core, words)
    if question:
        return _reject(QUESTION_OR_INSTRUCTION, question)
    instruction = _is_instruction(core, words)
    if instruction:
        return _reject(QUESTION_OR_INSTRUCTION, instruction)

    # 3. Not a headline, not an instruction, but still nothing to check.
    if _heading_like(core, words):
        return _reject(INPUT_BOILERPLATE, "heading")
    has_number = bool(extract_numeric_facts(core))
    if _TABLE_ROW.search(core) and not core.rstrip().endswith("."):
        return _reject(NON_CHECKABLE, "table_row")
    if core.endswith(":"):
        return _reject(NON_CHECKABLE, "lead_in")
    if _OBJECTIVE.search(core):
        return _reject(NON_CHECKABLE, "study_objective")
    if _OPINION.search(core):
        return _reject(NON_CHECKABLE, "opinion_or_future_work")
    if _NORMATIVE.search(core) and not has_number:
        return _reject(NON_CHECKABLE, "normative")
    if len(words) < MIN_WORDS and not has_number:
        return _reject(NON_CHECKABLE, "too_short")
    if len(content_terms(core)) < MIN_CONTENT_TERMS and not has_number:
        return _reject(NON_CHECKABLE, "too_vague")
    return _OK
