"""Speech/screen claim fusion for video. Deterministic, no network, no LLM.

A reel can say a claim, show it, or both, and the two are often worded differently:

    spoken:  "More than 500 people have died."
    on screen: "NEPAL FLOODS - 500+ DEAD"

Claim selection scores every statement from both sources. This module decides how a spoken statement and
an on-screen statement relate, so that ONE investigation comes out, not two, and so that two statements
that DISAGREE are never silently merged:

* ``equivalent``  the same figure about the same subject (or a strong paraphrase). They become one
  candidate: one real source supplies the canonical wording (the higher-scoring one, never a blend), and
  the other is kept as provenance.
* ``conflict``    the same subject with a different figure ("500" said, "50" shown). Not merged and neither
  overrides the other. Automatic selection withholds the claim (``MEDIA_CLAIM_CONFLICT``) rather than
  choosing a side.
* ``related``     about the same thing without being the same assertion. Not merged. It may still supply
  SEARCH-ONLY context ("NEPAL FLOODS" next to "500 people have died").
* ``unrelated``   nothing in common, or too far apart in time.

The tests are the ones the rest of the input side already uses: figures (``numbers``), content terms,
events and places (``claim_context``), time overlap. Nothing here generates words, and nothing edits the
transcript, the on-screen text or a claim.

ASR cross-check: a name the recogniser may have misheard ("Delaga") next to a close-sounding name on the
screen ("DOLAKHA") is recorded as an alignment. The screen spelling then becomes a search term. The claim
and the transcript keep exactly what was said.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Literal

from pydantic import BaseModel, Field

from sourceroot.contracts import NumericValue
from sourceroot.numbers import extract_numeric_facts, match_numbers

SOURCE_SPEECH = "speech"
SOURCE_OCR = "ocr"
SOURCE_TEXT = "text"                    # a document, article or pasted text: no media source
MEDIA_SOURCES = (SOURCE_SPEECH, SOURCE_OCR)

DEFAULT_MAX_GAP_S = 6.0
MEDIA_CLAIM_CONFLICT = "MEDIA_CLAIM_CONFLICT"
MAX_PARTNERS = 3
ALIGNMENT_MIN_SIMILARITY = 0.72

Relation = Literal["equivalent", "conflict", "related", "unrelated"]
FigureState = Literal["none", "one_sided", "agree", "compatible", "differ"]


# --- the trace models (internal; persisted on the investigation, never part of the public view) -----------

class MediaMember(BaseModel):
    """One statement and exactly where it came from."""

    source: str
    text: str
    start_seconds: float | None = None
    end_seconds: float | None = None
    ocr_index: int | None = None             # the on-screen segment it belongs to
    confidence: float | None = None          # the engine's own, when it gave one
    role: str = "canonical"                  # canonical | merged


class MediaConflict(BaseModel):
    category: str = "figure"
    a: MediaMember
    b: MediaMember
    figures_a: list[str] = Field(default_factory=list)
    figures_b: list[str] = Field(default_factory=list)
    outcome: str = "recorded"                # recorded | withheld


class MediaAlignment(BaseModel):
    """A spoken name and a close-sounding on-screen name. Search-only; nothing is rewritten."""

    speech_token: str
    screen_token: str
    similarity: float
    screen_text: str = ""


class MediaProvenance(BaseModel):
    sources: list[str] = Field(default_factory=list)       # e.g. ["speech", "ocr"]: the canonical one first
    members: list[MediaMember] = Field(default_factory=list)
    conflicts: list[MediaConflict] = Field(default_factory=list)


class MediaPartner(BaseModel):
    """An other-source statement used only as search context for a claim."""

    source: str
    text: str
    start_seconds: float | None = None
    end_seconds: float | None = None
    reason: str = "related"


# --- statements ----------------------------------------------------------------------------------------------

_YEAR_LIKE = re.compile(r"^(?:1[89]\d\d|20\d\d)$")
_THEMES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE))
    for name, pattern in (
        ("death", r"died|dead|deaths?|death toll|killed|kills|killing|fatalit\w+|perish\w*|lives lost|lost their lives"),
        ("injury", r"injur\w+|wounded|hurt"),
        ("displacement", r"displac\w+|evacuat\w+|homeless|stranded"),
        ("missing", r"missing"),
        ("destruction", r"destroy\w+|damag\w+|collaps\w+|washed away"),
    )
)


@dataclass(frozen=True)
class Statement:
    text: str
    source: str
    start: float | None
    end: float | None
    figures: tuple[NumericValue, ...]
    stems: frozenset[str]
    themes: frozenset[str]
    places: frozenset[str]


def _recase(text: str) -> str:
    """On-screen captions are usually capitals. Recognisers of places and events look for ordinary case."""
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= 4 and sum(1 for c in letters if c.isupper()) / len(letters) >= 0.8:
        return text.title()
    return text


def _figure(number: NumericValue) -> bool:
    """A figure two statements can be compared by: not a year, not a stray small count."""
    if number.kind == "count" and number.unit is None:
        raw = number.raw.strip()
        return not _YEAR_LIKE.match(raw) and abs(number.value) >= 10
    return True


def _themes_of(text: str) -> frozenset[str]:
    from sourceroot.pipeline.claim_context import _events

    themes = {name for name, pattern in _THEMES if pattern.search(text)}
    themes.update(f"event:{name}" for name, _ in _events(text))
    return frozenset(themes)


def statement_from(
    text: str, source: str, start: float | None = None, end: float | None = None, *,
    figures: list[NumericValue] | None = None,
) -> Statement:
    from sourceroot.pipeline.claim_context import _places, _stems

    cased = _recase(text)
    found = figures if figures is not None else [f.number for f in extract_numeric_facts(text)]
    return Statement(
        text=text, source=source, start=start, end=end if end is not None else start,
        figures=tuple(n for n in found if _figure(n)),
        stems=frozenset(_stems(cased)),
        themes=_themes_of(cased),
        places=frozenset(p.lower() for p in _places(cased, patterns=True)),
    )


# --- relations -------------------------------------------------------------------------------------------------

def _same_figure(a: NumericValue, b: NumericValue) -> bool:
    if a.kind != b.kind:
        return False
    if (a.unit or "") and (b.unit or "") and a.unit != b.unit and a.kind == "count":
        return False
    return abs(a.value - b.value) <= 1e-9 * max(1.0, abs(a.value))


def figure_state(a: tuple[NumericValue, ...], b: tuple[NumericValue, ...]) -> FigureState:
    """How the figures of two statements stand. "500+" and "more than 500" are the same figure: 500."""
    if not a and not b:
        return "none"
    if not a or not b:
        return "one_sided"
    if any(_same_figure(x, y) for x in a for y in b):
        return "agree"
    comparable = [(x, y) for x in a for y in b if x.kind == y.kind]
    if not comparable:
        return "one_sided"                      # a percentage and a count say nothing about each other
    for x, y in comparable:
        for left, right in ((x, y), (y, x)):
            if left.comparator != "eq" and match_numbers(left, right).kind == "comparator_satisfied":
                return "compatible"             # "more than 500" and 650: not a conflict, not the same figure
    return "differ"


def _gap(a: Statement, b: Statement) -> float | None:
    if a.start is None or b.start is None:
        return None
    a_end = a.end if a.end is not None else a.start
    b_end = b.end if b.end is not None else b.start
    return max(0.0, max(a.start, b.start) - min(a_end, b_end))


@dataclass(frozen=True)
class Link:
    kind: Relation
    figures: FigureState
    shared_themes: frozenset[str] = frozenset()
    shared_stems: int = 0
    gap_s: float | None = None
    reasons: tuple[str, ...] = field(default_factory=tuple)


def relate(a: Statement, b: Statement, *, max_gap_s: float = DEFAULT_MAX_GAP_S) -> Link:
    """How two statements from different sources relate. Pure and symmetric."""
    gap = _gap(a, b)
    figures = figure_state(a.figures, b.figures)
    if gap is not None and gap > max_gap_s:
        return Link("unrelated", figures, gap_s=gap, reasons=("too_far_apart_in_time",))
    shared_themes = a.themes & b.themes
    shared_stems = len(a.stems & b.stems)
    shared_places = bool(a.places & b.places)
    union = len(a.stems | b.stems) or 1
    aligned = bool(shared_themes) or shared_stems >= 2 or (shared_places and shared_stems >= 1)
    reasons: list[str] = []
    if shared_themes:
        reasons.append("shared_theme")
    if shared_stems:
        reasons.append("shared_terms")
    if figures == "agree":
        reasons.append("figures_agree")
        kind: Relation = "equivalent" if aligned else "related"
    elif figures == "differ":
        reasons.append("figures_differ")
        kind = "conflict" if aligned else "unrelated"
    elif figures == "compatible":
        kind = "related" if aligned else "unrelated"
    elif figures == "none":
        kind = "equivalent" if shared_stems >= 3 and shared_stems / union >= 0.5 else (
            "related" if aligned else "unrelated"
        )
    else:                                       # one side has a figure, the other does not
        kind = "equivalent" if shared_stems >= 3 and shared_stems / union >= 0.4 else (
            "related" if aligned else "unrelated"
        )
    return Link(kind, figures, shared_themes, shared_stems, gap, tuple(reasons))


# --- candidates (claim_select._Cand, read by attribute so there is no import cycle) ---------------------------

def cand_statement(cand: Any) -> Statement:
    cached = getattr(cand, "_media_statement", None)
    if cached is not None:
        return cached
    member: MediaMember | None = getattr(cand, "member", None)
    source = getattr(cand, "source", SOURCE_TEXT)
    statement = statement_from(
        cand.claim.source_text, source,
        member.start_seconds if member else None, member.end_seconds if member else None,
        figures=[f.number for f in getattr(cand, "facts", [])] or None,
    )
    cand._media_statement = statement
    return statement


def _cross_source(a: Any, b: Any) -> bool:
    return {getattr(a, "source", None), getattr(b, "source", None)} == {SOURCE_SPEECH, SOURCE_OCR}


def cross_relation(a: Any, b: Any, *, max_gap_s: float = DEFAULT_MAX_GAP_S) -> Link | None:
    """The relation of a spoken and an on-screen candidate, or ``None`` when they are not such a pair."""
    if not _cross_source(a, b):
        return None
    return relate(cand_statement(a), cand_statement(b), max_gap_s=max_gap_s)


def are_equivalent(a: Any, b: Any, *, max_gap_s: float = DEFAULT_MAX_GAP_S) -> bool | None:
    """``True``/``False`` for a speech/screen pair; ``None`` when the pair is not one (the caller decides)."""
    link = cross_relation(a, b, max_gap_s=max_gap_s)
    return None if link is None else link.kind == "equivalent"


def _figures_text(statement: Statement) -> list[str]:
    return [n.raw.strip() for n in statement.figures][:4]


def find_conflicts(cands: list[Any], *, max_gap_s: float = DEFAULT_MAX_GAP_S) -> int:
    """Mark candidates whose figures disagree with an other-source candidate on the same subject.

    Both sides are marked. Neither is changed, merged or demoted: the caller decides what to do with a claim
    that carries a conflict (automatic mode withholds it).
    """
    found = 0
    speech = [c for c in cands if getattr(c, "source", None) == SOURCE_SPEECH]
    screen = [c for c in cands if getattr(c, "source", None) == SOURCE_OCR]
    for a in speech:
        for b in screen:
            link = cross_relation(a, b, max_gap_s=max_gap_s)
            if link is None or link.kind != "conflict":
                continue
            sa, sb = cand_statement(a), cand_statement(b)
            ma, mb = a.member, b.member
            if ma is None or mb is None:
                continue
            conflict = MediaConflict(a=ma, b=mb, figures_a=_figures_text(sa), figures_b=_figures_text(sb))
            a.conflicts.append(conflict)
            b.conflicts.append(conflict)
            found += 1
    return found


def merge_members(canonical: Any, cluster: list[Any]) -> None:
    """The canonical candidate keeps its own wording; the others in the cluster become provenance."""
    members = [getattr(c, "member", None) for c in cluster]
    if not any(m is not None and m.source in MEDIA_SOURCES for m in members):
        return
    canon_member = getattr(canonical, "member", None)
    ordered: list[MediaMember] = []
    if canon_member is not None:
        ordered.append(canon_member.model_copy(update={"role": "canonical"}))
    for cand, member in zip(cluster, members):
        if cand is canonical or member is None:
            continue
        ordered.append(member.model_copy(update={"role": "merged"}))
    sources: list[str] = []
    for member in ordered:
        if member.source not in sources:
            sources.append(member.source)
    for cand in cluster:
        for conflict in getattr(cand, "conflicts", []):
            if conflict not in canonical.conflicts:
                canonical.conflicts.append(conflict)
    canonical.provenance = MediaProvenance(sources=sources, members=ordered[:6], conflicts=list(canonical.conflicts))


def provenance_of(cand: Any) -> MediaProvenance | None:
    """What a selected candidate was made of; ``None`` for text that is not from a video or image."""
    existing = getattr(cand, "provenance", None)
    if existing is not None:
        return existing
    member = getattr(cand, "member", None)
    if member is None or member.source not in MEDIA_SOURCES:
        return None
    return MediaProvenance(
        sources=[member.source],
        members=[member.model_copy(update={"role": "canonical"})],
        conflicts=list(getattr(cand, "conflicts", [])),
    )


# --- units: what was said and what was shown, whether or not it became a candidate -----------------------------

_EXCLUDING_ASR_FLAGS = frozenset({"LOW_CONFIDENCE", "NOISE_LIKELY", "REPETITION_LOOP", "LANGUAGE_UNCERTAIN"})


def media_units(content: Any) -> list[Statement]:
    """Reliable speech segments and reliable on-screen segments, each with its time. Read from metadata."""
    from sourceroot.inputs.ocr_text import OCR_EXCLUDING_FLAGS

    metadata = getattr(content, "metadata", None) or {}
    units: list[Statement] = []
    for seg in metadata.get("transcript_segments") or []:
        if not isinstance(seg, dict) or _EXCLUDING_ASR_FLAGS & set(seg.get("asr_flags") or ()):
            continue
        text = str(seg.get("text") or "").strip()
        if text:
            units.append(statement_from(text, SOURCE_SPEECH, _num(seg.get("start_seconds")), _num(seg.get("end_seconds"))))
    for seg in metadata.get("ocr_segments") or []:
        if not isinstance(seg, dict) or OCR_EXCLUDING_FLAGS & set(seg.get("flags") or ()):
            continue
        text = str(seg.get("text") or "").strip()
        if text:
            units.append(statement_from(text, SOURCE_OCR, _num(seg.get("start_seconds")), _num(seg.get("end_seconds"))))
    return units


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def context_partners(
    content: Any, cand: Any, *, max_gap_s: float = DEFAULT_MAX_GAP_S,
) -> list[tuple[MediaPartner, Statement]]:
    """Other-source statements that may add search-only context to this candidate's claim.

    Only statements close in time and about the same thing are used, and never one that disagrees with the
    claim's figure. Ordered by how directly they relate; at most ``MAX_PARTNERS``.
    """
    source = getattr(cand, "source", SOURCE_TEXT)
    if source not in MEDIA_SOURCES:
        return []
    own = cand_statement(cand)
    ranked: list[tuple[int, MediaPartner, Statement]] = []
    for unit in media_units(content):
        if unit.source == source or unit.text.strip().lower() == own.text.strip().lower():
            continue
        link = relate(own, unit, max_gap_s=max_gap_s)
        if link.kind == "conflict":
            continue
        # The existing context rule, across sources: an impact ("died") depends on an event named elsewhere.
        impact_needs_event = (
            any(not t.startswith("event:") for t in own.themes)
            and not any(t.startswith("event:") for t in own.themes)
            and any(t.startswith("event:") for t in unit.themes)
        )
        if link.kind == "unrelated" and not impact_needs_event:
            continue
        if link.gap_s is not None and link.gap_s > max_gap_s:
            continue
        strength = (3 if link.kind == "equivalent" else 2 if link.kind == "related" else 1) * 10 + min(link.shared_stems, 9)
        reason = link.kind if link.kind != "unrelated" else "event_for_impact"
        ranked.append((strength, MediaPartner(
            source=unit.source, text=unit.text[:300], start_seconds=unit.start, end_seconds=unit.end, reason=reason,
        ), unit))
    ranked.sort(key=lambda item: -item[0])
    return [(partner, unit) for _, partner, unit in ranked[:MAX_PARTNERS]]


# --- ASR cross-check -------------------------------------------------------------------------------------------

_NAME_TOKEN = re.compile(r"[A-Za-z][A-Za-z'\-]{3,}")
_GENERIC_WORDS = frozenset("""
    this that these those with from into over under after before about their there where which while would could
    should have been were what when then than also more most some many very only just even much well said says
    people district region area city town village province state country news live breaking today
""".split())


def phonetic_key(word: str) -> str:
    """A coarse sound-alike key: first letter, then consonants with g/k/c/q folded together and h dropped."""
    letters = re.sub(r"[^a-z]", "", word.lower())
    if not letters:
        return ""
    letters = letters.replace("ph", "f").replace("ck", "k")
    out = [letters[0]]
    for char in letters[1:]:
        if char in "aeiouyh":
            continue
        char = "k" if char in "gcq" else char
        if out[-1] != char:
            out.append(char)
    return "".join(out)


def name_similarity(spoken: str, shown: str) -> float:
    """0..1: how alike two spellings of one name are by sound. 0 when the first letters differ."""
    a, b = spoken.lower(), shown.lower()
    if not a or not b or a[0] != b[0] or min(len(a), len(b)) / max(len(a), len(b)) < 0.6:
        return 0.0
    keys = SequenceMatcher(None, phonetic_key(a), phonetic_key(b), autojunk=False).ratio()
    raw = SequenceMatcher(None, a, b, autojunk=False).ratio()
    return round(keys, 3) if raw >= 0.5 else 0.0


def align_names(speech_text: str, screen_text: str) -> list[MediaAlignment]:
    """A name in the speech that the screen spells differently, but similarly. Record only; change nothing."""
    spoken = [
        m.group(0) for index, m in enumerate(_NAME_TOKEN.finditer(speech_text))
        if m.group(0)[0].isupper() and not (index == 0 and m.start() == 0) and m.group(0).lower() not in _GENERIC_WORDS
    ]
    shown_words = [m.group(0) for m in _NAME_TOKEN.finditer(screen_text)]
    shown_lower = {w.lower() for w in shown_words}
    out: list[MediaAlignment] = []
    for name in spoken:
        if name.lower() in shown_lower or any(a.speech_token == name for a in out):
            continue                            # the screen says the same word: nothing to cross-check
        best_word, best = "", 0.0
        for word in shown_words:
            if word.lower() in _GENERIC_WORDS or word.lower() in {s.lower() for s in spoken}:
                continue
            score = name_similarity(name, word)
            if score > best:
                best_word, best = word, score
        if best >= ALIGNMENT_MIN_SIMILARITY:
            out.append(MediaAlignment(
                speech_token=name, screen_token=best_word.capitalize() if best_word.isupper() else best_word,
                similarity=best, screen_text=screen_text[:200],
            ))
    return out


def corroborate(
    provenance: MediaProvenance, partners: list[tuple[MediaPartner, Statement]],
) -> tuple[MediaProvenance, bool]:
    """Record an other-source statement that says the same thing but never became a candidate of its own.

    A caption that repeats the speech word for word is dropped from the claim text so the sentence is not
    offered twice; it is still the same assertion seen on screen. The claim keeps its wording, and the
    provenance says the screen showed it too. Only a source not already in the provenance is added.
    """
    added = False
    members = list(provenance.members)
    sources = list(provenance.sources)
    for partner, _unit in partners:
        if partner.reason != "equivalent" or partner.source in sources:
            continue
        sources.append(partner.source)
        members.append(MediaMember(
            source=partner.source, text=partner.text[:300], start_seconds=partner.start_seconds,
            end_seconds=partner.end_seconds, role="merged",
        ))
        added = True
    if not added:
        return provenance, False
    return provenance.model_copy(update={"sources": sources, "members": members[:6]}), True


def alignments_for(
    cand: Any, partners: list[tuple[MediaPartner, Statement]],
) -> list[MediaAlignment]:
    """Cross-check a SPOKEN claim's names against the on-screen statements around it."""
    if getattr(cand, "source", None) != SOURCE_SPEECH:
        return []
    found: list[MediaAlignment] = []
    for partner, _unit in partners:
        if partner.source != SOURCE_OCR:
            continue
        for alignment in align_names(cand.claim.source_text, partner.text):
            if not any(a.speech_token == alignment.speech_token for a in found):
                found.append(alignment)
    return found


__all__ = [
    "ALIGNMENT_MIN_SIMILARITY", "DEFAULT_MAX_GAP_S", "Link", "MAX_PARTNERS", "MEDIA_CLAIM_CONFLICT", "MEDIA_SOURCES",
    "MediaAlignment", "MediaConflict", "MediaMember", "MediaPartner", "MediaProvenance", "SOURCE_OCR",
    "SOURCE_SPEECH", "SOURCE_TEXT", "Statement", "align_names", "alignments_for", "are_equivalent", "cand_statement",
    "context_partners", "corroborate", "cross_relation", "figure_state", "find_conflicts", "media_units", "merge_members",
    "name_similarity", "phonetic_key", "provenance_of", "relate", "statement_from",
]
