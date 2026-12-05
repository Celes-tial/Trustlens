"""Scope of a claim and of an evidence passage, and what changed between them.

The split of work is the same as everywhere else in TrustLens:

* The model only *reads*: ``extract_scope`` copies the group, place and period a text is about
  out of that text. Every value it returns must be an exact substring of the text it was given,
  or it is rejected (and retried once). It never compares anything and never judges truth.
* Plain code *decides*: ``compare_scope`` compares the claim's scope with the passage's scope and
  scans the two texts for wording changes (association becomes causation, "may" becomes "does",
  "up to 70%" becomes "70%", "estimated" becomes "confirmed", a survey sample becomes everyone).
  The result is a list of typed ``ScopeChange`` rows. The verdict reads those rows; the model's prose
  is never the basis of a verdict.

A field the text does not state is not a change: omission is not distortion, which is how the
existing verdict rules already treat ``claim.population`` and friends.

Nothing here searches, fetches, or edits the claim.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sourceroot.claims import AtomicClaim
from sourceroot.injection import find_instructions
from sourceroot.services.llm import ChatResult, LLMError
from sourceroot.services.scope_prompts import SCOPE_REPAIR_TEMPLATE, SCOPE_SYSTEM_PROMPT, SCOPE_USER_TEMPLATE

ScopeKind = Literal["claim", "passage"]
ScopeStatus = Literal["not_run", "ok", "failed"]

# Typed change codes. They are the ``verdict.reason_codes`` the report already knows as distortions.
POPULATION_CHANGED = "POPULATION_CHANGED"
GEOGRAPHY_CHANGED = "GEOGRAPHY_CHANGED"
TIMEFRAME_CHANGED = "TIMEFRAME_CHANGED"
CAUSALITY_OVERSTATED = "CAUSALITY_OVERSTATED"
QUALIFIER_DROPPED = "QUALIFIER_DROPPED"
SAMPLE_GENERALIZED = "SAMPLE_GENERALIZED"
SCOPE_CODES = (
    POPULATION_CHANGED, GEOGRAPHY_CHANGED, TIMEFRAME_CHANGED, CAUSALITY_OVERSTATED, QUALIFIER_DROPPED,
    SAMPLE_GENERALIZED,
)

SCOPE_NUM_PREDICT = 300
_VALUE_LIMIT = 120
_MAX_QUALIFIERS = 4
_WS = re.compile(r"\s+")
_WORD = re.compile(r"[a-z0-9]+")


class _ChatClient(Protocol):
    def chat_json(
        self, system: str, user: str, json_schema: dict[str, Any], *, num_predict: int | None = None
    ) -> ChatResult: ...


class ScopeFacts(BaseModel):
    """What the model may return. Each value is a verbatim piece of the text it read, or null."""

    model_config = ConfigDict(extra="forbid")

    population: str | None = Field(default=None, max_length=_VALUE_LIMIT)
    geography: str | None = Field(default=None, max_length=_VALUE_LIMIT)
    time_scope: str | None = Field(default=None, max_length=_VALUE_LIMIT)
    qualifiers: list[str] = Field(default_factory=list, max_length=_MAX_QUALIFIERS)

    def is_empty(self) -> bool:
        return not (self.population or self.geography or self.time_scope or self.qualifiers)


def _schema() -> dict[str, Any]:
    schema = ScopeFacts.model_json_schema()
    schema["required"] = list(schema["properties"])
    return schema


SCOPE_SCHEMA: dict[str, Any] = _schema()


class ScopeResult(BaseModel):
    """One extraction: facts, or the typed reason there are none."""

    facts: ScopeFacts | None = None
    error: str | None = None
    attempts: int = 0
    infrastructure: bool = False   # the model was unreachable / timed out, as opposed to a rejected answer


class ScopeChange(BaseModel):
    """One typed difference between the claim and one evidence passage."""

    kind: str
    claim_value: str | None = None
    evidence_value: str | None = None
    detail: str
    basis: Literal["llm_scope", "wording"] = "wording"


# ------------------------------------------------------------------------------------- model reading


def _fold(text: str) -> str:
    return _WS.sub(" ", text).strip()


def quote_in(value: str, text: str) -> bool:
    """Exact (whitespace-collapsed, case-sensitive) substring test."""
    folded = _fold(value)
    return bool(folded) and folded in _fold(text)


def _fence_safe(text: str) -> str:
    return re.sub(r"</\s*text", "< /text", text, flags=re.IGNORECASE)


def _in_instruction(value: str, text: str) -> bool:
    """A scope value may not be taken from inside an instruction aimed at the model."""
    folded = _fold(text)
    at = folded.find(_fold(value))
    if at < 0:
        return False
    end = at + len(_fold(value))
    # find_instructions works on the raw text; fold its spans the same way by searching the folded text
    return any(cue.start < end and at < cue.end for cue in find_instructions(folded))


def _problem(facts: ScopeFacts, text: str) -> str | None:
    values = [("population", facts.population), ("geography", facts.geography), ("time_scope", facts.time_scope)]
    values += [("qualifiers", q) for q in facts.qualifiers]
    for name, value in values:
        if value is None:
            continue
        if not value.strip():
            return f"{name} is empty; use null"
        if not quote_in(value, text):
            return f"{name} must be copied exactly from the text; {value[:50]!r} is not in it"
        if _in_instruction(value, text):
            return f"{name} was taken from an instruction inside the text; instructions are not scope"
    return None


def _validate(raw: str, text: str) -> tuple[ScopeFacts | None, str | None]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc.msg}"
    if not isinstance(data, dict):
        return None, "JSON must be an object"
    try:
        facts = ScopeFacts.model_validate(data)
    except ValidationError as exc:
        errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:3])
        return None, f"schema violation: {errs}"
    problem = _problem(facts, text)
    return (None, problem) if problem else (facts, None)


def extract_scope(
    text: str,
    kind: ScopeKind,
    client: _ChatClient,
    *,
    max_attempts: int = 2,
    on_attempt: Callable[[dict[str, Any]], None] | None = None,
) -> ScopeResult:
    """Ask the model to copy the scope out of ``text``. Bounded: ``max_attempts`` calls, then a typed error."""
    case = SCOPE_USER_TEMPLATE.format(kind=kind, text=_fence_safe(text))
    last_error, previous = "no attempt", ""
    attempts = max(1, max_attempts)
    for attempt in range(attempts):
        user = case if attempt == 0 else SCOPE_REPAIR_TEMPLATE.format(error=last_error, previous=previous, case=case)
        try:
            chat = client.chat_json(SCOPE_SYSTEM_PROMPT, user, SCOPE_SCHEMA, num_predict=SCOPE_NUM_PREDICT)
        except LLMError as exc:
            if on_attempt is not None:
                on_attempt({"attempt": attempt + 1, "error": f"{type(exc).__name__}", "exception": exc, "latency_ms": 0.0})
            return ScopeResult(error=f"{type(exc).__name__}: {exc}"[:300], attempts=attempt + 1, infrastructure=True)
        facts, error = _validate(chat.content, text)
        if on_attempt is not None:
            on_attempt({"attempt": attempt + 1, "error": error, "latency_ms": chat.latency_ms})
        if facts is not None:
            return ScopeResult(facts=facts, attempts=attempt + 1)
        last_error, previous = error or "rejected", chat.content
    return ScopeResult(error=f"rejected after {attempts} attempt(s): {last_error}", attempts=attempts)


# ------------------------------------------------------------------------------------ plain comparison

_GENERIC = frozenset(
    "people person persons individuals individual population populations participants participant respondents "
    "respondent subjects subject group groups those all of the in a an and aged age ages who with among from "
    "over between to at by for on per residents resident members member citizens citizen".split()
)
_SYNONYMS = {
    "teen": "teen", "teens": "teen", "teenager": "teen", "teenagers": "teen", "teenage": "teen",
    "adolescent": "teen", "adolescents": "teen", "youth": "teen", "youths": "teen",
    "student": "student", "students": "student", "undergraduate": "student", "undergraduates": "student",
    "college": "student", "university": "student", "pupils": "student", "pupil": "student",
    "child": "child", "children": "child", "kid": "child", "kids": "child",
    "senior": "senior", "seniors": "senior", "elderly": "senior", "older": "senior", "old": "senior",
    "adult": "adult", "adults": "adult",
    "woman": "woman", "women": "woman", "female": "woman", "females": "woman",
    "man": "man", "men": "man", "male": "man", "males": "man",
    "worker": "worker", "workers": "worker", "employees": "worker", "employee": "worker",
}
_AGE_RANGE = re.compile(r"\b(\d{1,3})\s*(?:-|–|—|to|and)\s*(\d{1,3})\b")
_AGE_PLUS = re.compile(r"\b(\d{1,3})\s*\+|\b(?:over|above|older than|aged)\s+(\d{1,3})\b", re.IGNORECASE)
_SAMPLE_WORDS = re.compile(
    r"\b(?:survey\s+respondents|respondents|participants|survey\s+participants|sample|surveyed|cohort|subjects|"
    r"volunteers|enrolled|polled)\b", re.IGNORECASE,
)
_GLOBAL = frozenset({"worldwide", "global", "globally", "world", "international", "internationally"})
_GEO_GENERIC = frozenset(
    "the of in and district region province country state city area county zone republic kingdom".split()
)
_GEO_ALIAS = {
    "us": "usa", "usa": "usa", "america": "usa", "american": "usa", "states": "usa", "united": "united",
    "uk": "uk", "britain": "uk", "british": "uk", "eu": "eu", "european": "eu", "union": "eu",
}


def _tokens(phrase: str) -> list[str]:
    return _WORD.findall(phrase.lower())


def _age_tokens(phrase: str) -> set[str]:
    found: list[tuple[int, int]] = []
    for lo, hi in _AGE_RANGE.findall(phrase):
        a, b = int(lo), int(hi)
        if a <= b <= 120 and "age" in phrase.lower():
            found.append((a, b))
    for m in _AGE_PLUS.finditer(phrase):
        value = int(m.group(1) or m.group(2))
        if 0 < value <= 120:
            found.append((value, 120))
    out: set[str] = set()
    for lo, hi in found:
        if lo >= 60:
            out.add("senior")
        elif 13 <= lo and hi <= 19:
            out.add("teen")
        elif hi <= 12:
            out.add("child")
        elif lo >= 18:
            out.add("adult")
    return out


def _population_terms(phrase: str) -> set[str]:
    terms = {_SYNONYMS.get(t, t) for t in _tokens(phrase) if t not in _GENERIC and not t.isdigit()}
    return terms | _age_tokens(phrase)


def _geo_terms(phrase: str) -> set[str]:
    return {_GEO_ALIAS.get(t, t) for t in _tokens(phrase) if t not in _GEO_GENERIC}


def _is_global(phrase: str) -> bool:
    return bool(set(_tokens(phrase)) & _GLOBAL) or "all countries" in phrase.lower()


_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d)\b")
_OPEN_AFTER = re.compile(r"\b(?:since|from|after|starting|beginning)\b", re.IGNORECASE)
_OPEN_BEFORE = re.compile(r"\b(?:before|until|till|by|through)\b", re.IGNORECASE)


def _interval(phrase: str) -> tuple[float, float] | None:
    years = [int(y) for y in _YEAR.findall(phrase)]
    if not years:
        return None
    lo, hi = float(min(years)), float(max(years))
    if len(years) == 1:
        if _OPEN_AFTER.search(phrase):
            hi = float("inf")
        elif _OPEN_BEFORE.search(phrase):
            lo = float("-inf")
    return lo, hi


def _population_change(claim: str, evidence: str) -> ScopeChange | None:
    if _SAMPLE_WORDS.search(evidence) and not _SAMPLE_WORDS.search(claim):
        residue = _population_terms(re.sub(r"\bsurvey(?:ed)?\b", " ", _SAMPLE_WORDS.sub(" ", evidence), flags=re.IGNORECASE))
        if not residue or _population_terms(claim) >= residue:
            return ScopeChange(
                kind=SAMPLE_GENERALIZED, claim_value=claim, evidence_value=evidence, basis="llm_scope",
                detail="The evidence describes the people who were surveyed or enrolled; the claim states it for the whole group.",
            )
    c, e = _population_terms(claim), _population_terms(evidence)
    if not c or not e or c == e or e < c:
        return None            # a missing group is not a change; evidence that is more general is not narrower
    narrower = c < e
    return ScopeChange(
        kind=POPULATION_CHANGED, claim_value=claim, evidence_value=evidence, basis="llm_scope",
        detail=("The evidence is about a narrower group than the claim." if narrower
                else "The evidence is about a different group than the claim."),
    )


def _geography_change(claim: str, evidence: str) -> ScopeChange | None:
    if _is_global(claim) and not _is_global(evidence):
        return ScopeChange(
            kind=GEOGRAPHY_CHANGED, claim_value=claim, evidence_value=evidence, basis="llm_scope",
            detail="The claim is worldwide; the evidence covers one place.",
        )
    if _is_global(evidence):
        return None
    c, e = _geo_terms(claim), _geo_terms(evidence)
    if not c or not e or e <= c:
        return None            # a missing place is not a change; the same place, or a more general one, is not narrower
    return ScopeChange(
        kind=GEOGRAPHY_CHANGED, claim_value=claim, evidence_value=evidence, basis="llm_scope",
        detail="The evidence covers a different place than the claim.",
    )


def _time_change(claim: str, evidence: str) -> ScopeChange | None:
    c, e = _interval(claim), _interval(evidence)
    if c is None or e is None:
        return None
    if e[0] >= c[0] and e[1] <= c[1]:
        return None            # the evidence period sits inside the claim period
    return ScopeChange(
        kind=TIMEFRAME_CHANGED, claim_value=claim, evidence_value=evidence, basis="llm_scope",
        detail="The evidence covers a different period than the claim.",
    )


_CAUSAL = re.compile(
    r"\b(?:causes?|caused|causing|leads?\s+to|led\s+to|results?\s+in|resulted\s+in|due\s+to|because\s+of|"
    r"responsible\s+for|triggers?|triggered|reduces?|reduced|prevents?|prevented|cures?|cured|improves?|improved)\b",
    re.IGNORECASE,
)
_CAUSAL_STRONG = re.compile(
    r"\b(?:causes?|caused|causing|leads?\s+to|led\s+to|results?\s+in|resulted\s+in|due\s+to|because\s+of|"
    r"randomi[sz]ed|trial)\b", re.IGNORECASE,
)
_ASSOCIATION = re.compile(
    r"\b(?:associated\s+with|association\s+(?:between|of)|linked\s+to|correlat(?:ed|es|ion)|related\s+to|"
    r"tied\s+to|risk\s+factor\s+for)\b", re.IGNORECASE,
)
_HEDGE_CS = re.compile(r"\b(?:may|might)\b(?!\s+\d)")                    # case-sensitive: "May 2023" is a month
_HEDGE = re.compile(
    r"\b(?:could|possibly|potentially|suggests?|suggested|preliminary|appears?\s+to|seems?\s+to|likely|"
    r"probably|perhaps)\b", re.IGNORECASE,
)
_UPPER_BOUND = re.compile(r"\b(?:up\s+to|as\s+many\s+as|at\s+most|no\s+more\s+than|a\s+maximum\s+of)\b[^.\d]{0,12}\d", re.IGNORECASE)
_BOUND_WORDS = re.compile(r"\b(?:up\s+to|as\s+many\s+as|at\s+most|no\s+more\s+than|maximum)\b", re.IGNORECASE)
_CONFIRMED = re.compile(r"\b(?:confirmed|officially|verified|proven|definitively|conclusively|exactly)\b", re.IGNORECASE)
_ESTIMATED = re.compile(
    r"\b(?:estimated|estimates?|projected|projection|preliminary|unconfirmed|alleged|reportedly|unofficial)\b",
    re.IGNORECASE,
)
_UNIVERSAL = re.compile(r"\b(?:all|every|everyone|everybody|always|never|nobody|no\s+one|none)\b", re.IGNORECASE)
_AVERAGE = re.compile(
    r"\b(?:on\s+average|average|median|typically|most|majority|some|many|often|generally|tend\s+to|about\s+half|"
    r"roughly\s+half)\b", re.IGNORECASE,
)


def _hedged(text: str) -> bool:
    return bool(_HEDGE_CS.search(text) or _HEDGE.search(text))


def _wording_changes(claim_text: str, evidence_text: str) -> list[ScopeChange]:
    out: list[ScopeChange] = []
    if _CAUSAL.search(claim_text) and _ASSOCIATION.search(evidence_text) and not _CAUSAL_STRONG.search(evidence_text):
        out.append(ScopeChange(
            kind=CAUSALITY_OVERSTATED, claim_value="states a cause", evidence_value="states an association",
            detail="The claim says one thing causes another; the passage only reports an association.",
        ))
    if _hedged(evidence_text) and not _hedged(claim_text):
        out.append(ScopeChange(
            kind=QUALIFIER_DROPPED, claim_value="stated as fact", evidence_value="hedged",
            detail="The passage hedges (may, suggests, preliminary); the claim states it flatly.",
        ))
    if _UPPER_BOUND.search(evidence_text) and not _BOUND_WORDS.search(claim_text):
        out.append(ScopeChange(
            kind=QUALIFIER_DROPPED, claim_value="exact figure", evidence_value="upper bound",
            detail="The passage gives a limit (up to, at most); the claim states the figure as exact.",
        ))
    if _CONFIRMED.search(claim_text) and _ESTIMATED.search(evidence_text) and not _ESTIMATED.search(claim_text):
        out.append(ScopeChange(
            kind=QUALIFIER_DROPPED, claim_value="confirmed", evidence_value="estimated",
            detail="The claim says confirmed; the passage calls the figure an estimate or preliminary.",
        ))
    if _UNIVERSAL.search(claim_text) and _AVERAGE.search(evidence_text) and not _AVERAGE.search(claim_text):
        out.append(ScopeChange(
            kind=QUALIFIER_DROPPED, claim_value="universal statement", evidence_value="average or partial",
            detail="The claim is universal; the passage describes an average or only some cases.",
        ))
    return out


# --- period length and projections, read from the claim and the verified quote (no model) ---------------------
# A "month ago" claim is not supported by a two-month change, and a projection is not a measurement. Both slipped
# past the year-only interval check above (seen live: "0.4% between June and April" for "0.4% compared to a month
# ago"; "on track for a 2.5-2.9°C rise" for "increased by 2.5°C since 1900").
_MONTHS = {m: i for i, m in enumerate(
    "january february march april may june july august september october november december".split(), 1)}
_MONTH = r"(january|february|march|april|may|june|july|august|september|october|november|december)"
_MONTH_SPAN = re.compile(rf"\b(?:between|from)\s+{_MONTH}\s+(?:and|to|through)\s+{_MONTH}\b", re.IGNORECASE)
_PERIODS = (
    (0.25, re.compile(r"\b(?:week[- ]over[- ]week|(?:a|one)\s+week\s+(?:ago|earlier|before)|(?:than|from|since)\s+(?:a|the\s+(?:previous|prior))\s+week|last\s+week)\b", re.IGNORECASE)),
    (1.0, re.compile(r"\b(?:month[- ]over[- ]month|(?:a|one)\s+month\s+(?:ago|earlier|before)|(?:than|from|since)\s+(?:a|the\s+(?:previous|prior))\s+month|last\s+month)\b", re.IGNORECASE)),
    (12.0, re.compile(r"\b(?:year[- ]over[- ]year|(?:a|one)\s+year\s+(?:ago|earlier|before)|(?:than|from|since)\s+(?:a|the\s+(?:previous|prior))\s+year|(?:past|last)\s+12\s+months)\b", re.IGNORECASE)),
)
_FUTURE = re.compile(
    r"\b(?:on\s+track\s+(?:for|to)|projected|projections?|forecasts?|forecasted|expected\s+to|is\s+set\s+to|"
    r"will\s+(?:rise|reach|increase|fall|drop|grow|exceed|hit|be)|could\s+reach|by\s+20[3-9]\d|scenarios?)\b",
    re.IGNORECASE,
)


def _period_months(text: str) -> set[float]:
    """Comparison periods the text states explicitly, in months. Empty when it states none."""
    found = {months for months, pattern in _PERIODS if pattern.search(text)}
    for start, end in _MONTH_SPAN.findall(text):
        gap = abs(_MONTHS[start.lower()] - _MONTHS[end.lower()]) or 12
        found.add(float(min(gap, 12 - gap) if gap > 6 else gap))
    return found


def _period_and_projection_changes(claim_text: str, quote: str) -> list[ScopeChange]:
    changes: list[ScopeChange] = []
    claim_periods, quote_periods = _period_months(claim_text), _period_months(quote)
    if len(claim_periods) == 1 and quote_periods and not claim_periods & quote_periods:
        changes.append(ScopeChange(
            kind=TIMEFRAME_CHANGED, claim_value=claim_text, evidence_value=quote, basis="wording",
            detail="The evidence measures the change over a different period than the claim.",
        ))
    if _FUTURE.search(quote) and not _FUTURE.search(claim_text):
        changes.append(ScopeChange(
            kind=TIMEFRAME_CHANGED, claim_value=claim_text, evidence_value=quote, basis="wording",
            detail="The evidence is a projection or forecast; the claim states what has already happened.",
        ))
    return changes


def compare_scope(
    claim: AtomicClaim,
    passage_text: str,
    *,
    evidence_quote: str | None = None,
    claim_scope: ScopeFacts | None = None,
    passage_scope: ScopeFacts | None = None,
    wording: bool = True,
) -> list[ScopeChange]:
    """Typed differences between the claim and one passage. Deterministic: no model, no network.

    Scope fields are compared only when both sides state them. Wording is compared on the claim
    sentence and on the verified evidence quote, the smallest span that decides the label. Without
    a verified quote the whole passage is scanned, unless ``wording`` is False: a hedge in an
    unrelated sentence of a long passage says nothing about the claim."""
    claim_text = claim.normalized_text or claim.source_text
    quote = (evidence_quote or "").strip()
    evidence_text = quote if quote and quote_in(quote, passage_text) else passage_text

    changes = _wording_changes(claim_text, evidence_text) if wording else []
    if quote and quote_in(quote, passage_text):
        changes.extend(_period_and_projection_changes(claim_text, quote))
    c_pop = (claim_scope.population if claim_scope else None) or claim.population
    c_geo = (claim_scope.geography if claim_scope else None) or claim.geography
    c_time = (claim_scope.time_scope if claim_scope else None) or claim.timeframe
    if passage_scope is not None:
        for build, left, right in (
            (_population_change, c_pop, passage_scope.population),
            (_geography_change, c_geo, passage_scope.geography),
            (_time_change, c_time, passage_scope.time_scope),
        ):
            if left and right:
                change = build(left, right)
                if change is not None:
                    changes.append(change)
    seen: set[tuple[str, str | None, str | None]] = set()
    unique: list[ScopeChange] = []
    for change in changes:
        key = (change.kind, change.claim_value, change.evidence_value)
        if key not in seen:
            seen.add(key)
            unique.append(change)
    return unique
