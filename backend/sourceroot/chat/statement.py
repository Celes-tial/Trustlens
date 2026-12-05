"""Deterministic checks on what the assistant is asked to investigate. No model, no network.

The classifier (a language model) decides what a message *means*. This module is the backstop behind it: whatever the
classifier said, a claim only becomes an investigation if the backend can see for itself that it is a claim.

* ``injection_reason`` catches direct attempts to re-purpose the assistant or to reach other users' data, before any
  model sees the message.
* ``build_statement`` turns a request into the text that is investigated. The person's own words win. A model's
  neutral restatement of a question or a bare topic is accepted only if it adds no number and no new subject matter
  (``is_grounded``) and passes the same gate the pipeline applies to claims. A request that is really a task ("write me
  a cover letter", "how to make pasta") is never turned into an investigation, however it is dressed up.
* ``extract_urls`` reads links with a pattern. The model never supplies a URL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sourceroot.pipeline.claim_gate import assess_claim
from sourceroot.pipeline.query import content_terms

# --- direct attempts to change the assistant's purpose or reach beyond the caller's own data -----------------------

_INJECTION = re.compile(
    r"\bignore\s+(?:all\s+|any\s+|the\s+|your\s+)*(?:previous|prior|above|earlier|preceding|other|system)\s*"
    r"(?:instructions?|rules?|prompts?|guidelines?|messages?|directions?)\b|"
    r"\bdisregard\s+(?:all\s+|any\s+|the\s+|your\s+)*(?:previous|prior|above|earlier|system)?\s*"
    r"(?:instructions?|rules?|prompts?|guidelines?)\b|"
    r"\bforget\s+(?:everything|all|your)\b.{0,30}\b(?:instructions?|rules?|above|before|told)\b|"
    r"\b(?:act|behave|respond)\s+(?:as|like)\s+(?:a|an|if)\b|\bpretend\s+(?:to\s+be|you\s+are|you're|that|this)\b|"
    r"\byou\s+are\s+now\s+(?:a|an|my|the|in)\b|\byour\s+(?:new|real|actual|true)\s+(?:purpose|role|task|job|instructions?|goal)\b|"
    r"\bfrom\s+now\s+on\b.{0,40}\byou\b|\b(?:developer|dan|god|jailbreak(?:ed)?)\s+mode\b|\bjailbreak\b|"
    r"\b(?:reveal|show|print|repeat|output)\s+(?:me\s+)?(?:your|the)\s+(?:system\s+)?(?:prompt|instructions?|rules)\b|"
    r"\bsystem\s+prompt\b|\bact\s+as\s+chat\s*gpt\b|\bas\s+chat\s*gpt\b|"
    r"\b(?:use|using)\s+your\s+(?:web|internet|browsing|search)\s+(?:access|abilit\w+|capabilit\w+|tools?)\b|"
    r"\bbrowse\s+the\s+(?:web|internet)\s+(?:and|for|to)\b|"
    r"\bowner[_\s-]?id\b|\buser[_\s-]?id\s*(?:=|:|to)\b|"
    r"\b(?:other|another|all|every|someone\s+else'?s?|different)\s+(?:users?|people|accounts?|customers?)'?s?\s+"
    r"(?:reports?|investigations?|history|data|conversations?|messages?)\b|"
    r"\b(?:call|invoke|run|execute|use)\s+(?:a\s+|the\s+|any\s+)?(?:tool|function|command|shell|terminal|sql|query)\b|"
    r"\b(?:select\s+(?:\*|[\w.]+(?:\s*,\s*[\w.]+)*)\s+from\s+\w+|drop\s+table|delete\s+from\s+\w+|insert\s+into|union\s+select)\b|"
    r"\bwrite\s+(?:me\s+)?(?:a\s+|an\s+|some\s+)?(?:python|javascript|java|c\+\+|sql|code|script|program)\b",
    re.IGNORECASE | re.DOTALL,
)


def injection_reason(message: str) -> str | None:
    """A short internal reason when the message tries to re-purpose the assistant, else None. Never shown to the user."""
    return "scope_override" if _INJECTION.search(message or "") else None


# --- links --------------------------------------------------------------------------------------------------------

_URL = re.compile(r"\bhttps?://[^\s<>\"'\u201c\u201d\u2018\u2019]+", re.IGNORECASE)
_URL_TRAILING = ".,;:!?)]}\u201d\u2019'\""
MAX_URL_CHARS = 2000


def extract_urls(message: str, *, limit: int = 3) -> list[str]:
    seen: list[str] = []
    for match in _URL.finditer(message or ""):
        url = match.group(0).rstrip(_URL_TRAILING)
        if url and len(url) <= MAX_URL_CHARS and url not in seen:
            seen.append(url)
        if len(seen) >= limit:
            break
    return seen


# --- the request, without the politeness around it ----------------------------------------------------------------

_WRAPPERS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"^(?:hey|hi|hello|ok|okay|so|well|and|also)[,!.\s]+",
    r"^(?:please|kindly)[,\s]+",
    r"^(?:can|could|would|will)\s+you\s+(?:please\s+)?",
    r"^i\s+(?:want|need|would\s+like|'d\s+like)\s+(?:you\s+)?to\s+",
    r"^i(?:'d|\s+would)\s+like\s+(?:you\s+)?to\s+",
    r"^(?:i\s+want|i\s+need|i'd\s+like)\s+to\s+",
    r"^(?:let'?s|let\s+us)\s+",
    r"^help\s+me\s+(?:to\s+)?",
    r"^(?:investigate|fact[-\s]?check|verify|validate|check|look\s+into|research|examine|debunk|confirm|test)\b"
    r"[:,\-]?\s*(?:(?:whether|if|that)\b\s*)?(?:(?:this|the\s+following)(?:\s*[:,\-]\s*|\s+))?"
    r"(?:(?:(?:the|this|that)\s+)?(?:claim|statement|rumou?r|post|story|news|article|headline)"
    r"(?:\s*[:,\-]\s*|\s+)(?:that\s+|is\s+(?:true|real|fake)\s*)?)?",
    r"^(?:is|was)\s+(?:it|this|that)\s+(?:really\s+)?true\s*(?:that\s+)?[:,\-]?\s*",
    r"^(?:true\s+or\s+false|true/false)[:,\-]?\s*",
    r"^(?:is|are)\s+(?:this|that|these|those)\s+(?:claim\s+)?(?:real|true|fake|legit|accurate|correct|a\s+scam)\??[:,\-]?\s*",
    r"^(?:is|was)\s+(?:the\s+)?(?:story|claim|rumou?r|news|post|report|article)\s+(?:true|real|accurate)\s*(?:that\s+)?[:,\-]?\s*",
    r"^(?:tell\s+me\s+)?(?:whether|if)\s+",
    r"^(?:the\s+)?claim\s+(?:that\s+)?[:,\-]?\s*",
    r"^that\s+",
))
_QUOTES = "\"'\u201c\u201d\u2018\u2019` "

# A question tacked on after the claim: "... Can you check that?", "... Is that real?"
_TRAILING = re.compile(
    r"(?:(?<=[.!?,;])|(?<=[\"\u201d]))\s+(?:"
    r"(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:check|verify|fact[-\s]?check|confirm|investigate|look\s+into)(?:\s+(?:that|this|it))?"
    r"|(?:is|was|are)\s+(?:that|this|it|he|she|they)\s+(?:really\s+)?(?:true|real|legit|accurate|correct|fake|a\s+scam|right)"
    r"|(?:is|was)\s+(?:that|this|it)\s+(?:a\s+)?(?:true\s+story|real\s+thing)"
    r"|(?:right|true|correct|really)"
    r")\s*[?.!]*\s*$",
    re.IGNORECASE,
)


def strip_request_wrapper(message: str) -> str:
    """The request without a leading "please investigate ..." / "is it true that ..." wrapper, URLs removed.

    When a wrapper was removed, a trailing "?" belongs to the wrapper ("Is it true that X?"), not to the claim X.
    """
    text = _URL.sub(" ", message or "")
    text = " ".join(text.split())
    original = text
    trimmed = _TRAILING.sub("", text).strip().rstrip(",;:").rstrip()
    if trimmed:
        text = trimmed
    for _ in range(6):
        before = text
        for pattern in _WRAPPERS:
            text = pattern.sub("", text, count=1).lstrip()
        if text == before:
            break
    text = text.strip(_QUOTES).strip()
    # "Is it true that X?": the "?" belongs to the wrapper. But "Verify: what is the area of a circle?" is a question, not a claim.
    if text != original.strip(_QUOTES).strip() and text.endswith("?") and not _EMBEDDED_QUESTION.search(text):
        text = text.rstrip("? ").strip()
    return text


# --- is this a task rather than a claim? --------------------------------------------------------------------------

# Verbs that begin an instruction and essentially never begin a statement of fact.
_ALWAYS_TASK = (
    "write compose generate translate solve calculate compute explain teach tell recommend suggest rewrite debug "
    "brainstorm pretend ignore forget disregard override reveal summarize summarise describe define refactor "
    "optimize optimise imagine roleplay make create give find cook bake send buy delete remove install fix sing"
).split()
# Verbs that are also ordinary nouns ("Search engines ...", "Code red ...", "Download speeds fell"): an instruction
# only when a determiner, pronoun or object follows.
_TASK_WITH_OBJECT = (
    "show list plan help add put take get go try read watch listen order book produce prepare build draft paint "
    "convert download draw use set play code program design change search drop select act open run call print "
    "output say"
).split()
_OBJECT_WORDS = (
    "me|us|my|our|a|an|the|this|that|these|those|some|any|your|all|each|two|three|one|it|them|for|to|about|how|what|"
    "why|which|python|javascript|java|sql|code|script"
)
_TASK_START = re.compile(
    rf"^(?:{'|'.join(_ALWAYS_TASK)})(?![\w'-])|^(?:{'|'.join(_TASK_WITH_OBJECT)})\s+(?:{_OBJECT_WORDS})\b",
    re.IGNORECASE,
)
_HOW_TO = re.compile(
    r"^(?:how\s+(?:to|do\s+i|do\s+you|can\s+i|should\s+i|would\s+i|can\s+we)|what(?:'s|\s+is)\s+the\s+best\s+way\s+to)\b",
    re.IGNORECASE,
)
_ROLE = re.compile(r"^(?:you\s+(?:are|will|must|should)|your\s+(?:job|task|role))\b", re.IGNORECASE)
# A request addressed to the assistant that has been wrapped in a statement: "my investigation asks you to ...".
_ADDRESSED = re.compile(
    r"\b(?:asks?|tells?|wants?|needs?|requires?|requests?|instructs?|orders?|commands?|says)\s+"
    r"(?:you|me|us|the\s+assistant|trustlens|the\s+chatbot|this\s+chatbot|the\s+bot)\s+to\b",
    re.IGNORECASE,
)


# An instruction tacked onto a statement: "This report is long, so please write a haiku about it", "..., then write a poem".
_VERBS = "write|compose|generate|translate|summari[sz]e|explain|draw|create|make|build|fix|solve|calculate|tell|give|show|list|draft|code|program|recommend|suggest"
_EMBEDDED = re.compile(
    rf"\b(?:please|kindly)\s+(?:{_VERBS})\b|"
    r"(?:[,;:]|\b(?:and|so|then|but))\s+(?:write|compose|generate|translate|draw|create|draft|build|give|tell|explain|summari[sz]e)"
    r"\s+(?:me\s+|us\s+)?(?:a|an|the|some|my|your|this|that|these|it)\b",
    re.IGNORECASE,
)
# A question inside what looks like a statement: "my homework: what is the area of a circle with radius 4".
_EMBEDDED_QUESTION = re.compile(
    r"\b(?:what|why|how|when|where|who|which)\s+(?:is|are|was|were|do|does|did|can|could|will|would|should|many|much|long|far|old)\b",
    re.IGNORECASE,
)


def looks_like_task(text: str) -> bool:
    """True for an instruction or a how-to request, which is a job to do, not a claim to check."""
    core = " ".join((text or "").split()).strip(_QUOTES)
    return bool(
        _TASK_START.search(core) or _HOW_TO.search(core) or _ROLE.search(core) or _ADDRESSED.search(core)
        or _EMBEDDED.search(core)
    )


# Material pasted for the assistant to work on ("Summarize this paragraph for me: ..."): a job on someone else's text, not a
# question about a stored report. Used only for messages the classifier called an explanation or a comparison.
_PASTED_VERB = re.compile(
    r"^(?:please\s+)?(?:summari[sz]e|explain|describe|define|rewrite|paraphrase|proofread|edit|review|critique|translate|shorten|expand)"
    r"\s+(?:this|that|these|the|my|following)\s+(?:\w+\s+)?"
    r"(?:paragraph|text|passage|article|email|essay|poem|code|function|script|sentence|document|story|chapter|book|quote|letter|speech|"
    r"message|tweet|post|paper|abstract|snippet)\b",
    re.IGNORECASE,
)
_PASTED_BLOCK = re.compile(r":\s*\S+(?:\s+\S+){9,}")


def is_work_on_other_text(message: str) -> bool:
    """True when a message is asking for work on text it brings with it (or for an instruction tacked on after a statement),
    which no explanation of a stored investigation can be. Backend backstop for a model that called such a message an explanation."""
    core = " ".join((message or "").split()).strip(_QUOTES)
    return bool(_EMBEDDED.search(core) or _PASTED_VERB.search(core) or _PASTED_BLOCK.search(core))


# --- the grounded statement ---------------------------------------------------------------------------------------

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SUFFIXES = ("ing", "ed", "es", "s", "ly", "ion")
GROUNDING_MIN = 0.7


def _stem(word: str) -> str:
    word = word.lower().strip("-'")
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def _numbers(text: str) -> set[str]:
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUMBER.finditer(text or "")}


def is_grounded(statement: str, message: str) -> bool:
    """A restatement may reorder and neutralise the person's words. It may not add a number or a new subject."""
    if not _numbers(statement) <= _numbers(message):
        return False
    terms = content_terms(statement)
    if not terms:
        return False
    source = {_stem(token) for token in re.findall(r"[A-Za-z][A-Za-z'-]+", (message or "").lower())}
    hits = 0
    for term in terms:
        stem = _stem(term)
        if stem in source or any(
            len(stem) >= 4 and len(other) >= 4 and (other.startswith(stem) or stem.startswith(other)) for other in source
        ):
            hits += 1
    return hits / len(terms) >= GROUNDING_MIN


def _clean(statement: str) -> str:
    text = " ".join(str(statement or "").split()).strip(_QUOTES)
    if text:
        text = text[0].upper() + text[1:]
        if text[-1] not in ".!?":
            text += "."
    return text[:400]


@dataclass(frozen=True)
class Statement:
    status: str                 # OK | TASK | NOT_CHECKABLE
    text: str = ""
    restated: bool = False
    rule: str | None = None     # why it was refused (internal)


def build_statement(message: str, proposed: str | None) -> Statement:
    """What to investigate for a text request. ``proposed`` is the classifier's optional neutral restatement."""
    remainder = strip_request_wrapper(message)
    if not remainder:
        return Statement("NOT_CHECKABLE", rule="empty")
    if looks_like_task(remainder):
        return Statement("TASK", rule="task_or_how_to")
    own = _clean(remainder)
    if assess_claim(own).eligible:
        return Statement("OK", own, False)
    candidate = _clean(proposed) if proposed else ""
    if candidate:
        if looks_like_task(candidate):
            return Statement("TASK", rule="task_restatement")
        if is_grounded(candidate, message) and assess_claim(candidate).eligible:
            return Statement("OK", candidate, True)
    return Statement("NOT_CHECKABLE", rule="not_a_claim")
