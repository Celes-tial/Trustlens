"""Search context for a selected claim: what the claim's NEIGHBOURS say about where and what it is about.

A selected sentence is often not self-contained:

    "Heavy rainfall has caused severe flooding in Nepal."
    "More than 500 people have died according to posts circulating online."      <- selected

Searching only the second sentence loses Nepal and the flood. This module reads a small, fixed
window of the same source (the same paragraph, one block either side, the section heading, the
document title; for a transcript the segments either side) and returns the retrieval context
the window supports. It never writes into the claim.

Rules, all deterministic and offline:

* The claim text is never changed. The context is a separate object, used only to build search
  queries. Evidence comparison, stance, verdict and the report keep reading the original claim.
* Every value is copied from text that is really in the window (or from the section heading /
  title metadata), with where it came from. Nothing is inferred: a city is not turned into a
  country, a flood is not given a date, a model is never asked.
* A claim keeps what it already says. If it names its own place, population, time or event,
  nothing is inherited for that category.
* A neighbour only contributes when it is compatible with the claim: it is in the same
  paragraph, or it shares a content word with the claim, or the claim reports an impact
  ("died", "injured") and the neighbour names the event. A sentence about something else is
  ignored.
* Values that disagree ("Nepal" in one neighbour, "India" in the other) are not attached; the
  disagreement is recorded as a conflict.
* The window never grows: two sentences before, two after (same paragraph), the last two
  sentences of the previous block, the first sentence of the next, then the heading and title.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from pydantic import BaseModel, Field

from sourceroot.claims import _SENTENCE_BREAK
from sourceroot.numbers import extract_numeric_facts
from sourceroot.pipeline.claim_gate import assess_block
from sourceroot.pipeline.media_fusion import MediaAlignment, MediaPartner, _recase
from sourceroot.pipeline.query import content_terms

# --- bounds ----------------------------------------------------------------------------------------
SAME_BLOCK_RADIUS = 2          # sentences either side of the claim, inside its own block
PREVIOUS_BLOCK_SENTENCES = 2   # last sentences of the previous block
NEXT_BLOCK_SENTENCES = 1       # first sentence of the next block
MAX_SOURCE_CHARS = 400
MAX_QUERY_TERMS = 6
MAX_TOPIC_TERMS_PER_SOURCE = 2
MAX_TOPIC_TERMS = 4
MAX_ENTITIES = 3

SOURCE_SAME_BLOCK = "same_block"
SOURCE_PREVIOUS = "previous_block"
SOURCE_NEXT = "next_block"
SOURCE_HEADING = "section_heading"
SOURCE_TITLE = "document_title"
SOURCE_SCREEN = "on_screen_text"       # a video's on-screen text, offered as context to a spoken claim
SOURCE_SPOKEN = "speech"               # a video's speech, offered as context to an on-screen claim
SOURCE_ALIGNED = "speech_screen_alignment"
_PARTNER_KINDS = (SOURCE_SCREEN, SOURCE_SPOKEN)


# --- the result ------------------------------------------------------------------------------------

class ContextValue(BaseModel):
    """One inherited value and exactly where in the source it was read."""

    value: str
    source: str
    block_index: int | None = None
    page: int | None = None
    section: str | None = None
    timestamp_start_s: float | None = None
    timestamp_end_s: float | None = None


class ContextConflict(BaseModel):
    category: str
    values: list[str]
    outcome: str = "omitted"


class ClaimSearchContext(BaseModel):
    """Internal. Everything a search needs beyond the claim's own words. Never part of the claim."""

    claim_text: str
    claim_block_index: int | None = None
    claim_page: int | None = None
    claim_section: str | None = None
    claim_timestamp_start_s: float | None = None
    claim_timestamp_end_s: float | None = None
    geography: list[ContextValue] = Field(default_factory=list)
    phenomenon: list[ContextValue] = Field(default_factory=list)
    population: list[ContextValue] = Field(default_factory=list)
    time: list[ContextValue] = Field(default_factory=list)
    attribution: list[ContextValue] = Field(default_factory=list)
    entities: list[ContextValue] = Field(default_factory=list)
    conflicts: list[ContextConflict] = Field(default_factory=list)
    # The bounded, ordered terms the query builder may add to a claim's own terms.
    query_terms: list[str] = Field(default_factory=list)
    # The subset of query_terms that is a place, event, population or date (decides query priority).
    strong_terms: list[str] = Field(default_factory=list)
    # Filled after the search: which of those terms actually appeared in an executed query.
    terms_used_in_queries: list[str] = Field(default_factory=list)
    # Video: the other-source statements (what was said / what was shown) that supplied search-only context,
    # and any spoken name the screen spells differently. The claim text and the transcript are not changed.
    media_partners: list[MediaPartner] = Field(default_factory=list)
    alignments: list[MediaAlignment] = Field(default_factory=list)

    @property
    def inherited(self) -> bool:
        return bool(self.query_terms)


# --- vocabularies (lexical recognisers, not world knowledge about the claim) --------------------------

_COUNTRIES = """
Afghanistan Albania Algeria Andorra Angola Argentina Armenia Australia Austria Azerbaijan Bahamas Bahrain
Bangladesh Barbados Belarus Belgium Belize Benin Bhutan Bolivia Bosnia Botswana Brazil Brunei Bulgaria
Burkina Burundi Cambodia Cameroon Canada Chad Chile China Colombia Comoros Congo Croatia Cuba Cyprus
Czechia Denmark Djibouti Dominica Ecuador Egypt Eritrea Estonia Eswatini Ethiopia Fiji Finland France
Gabon Gambia Georgia Germany Ghana Greece Grenada Guatemala Guinea Guyana Haiti Honduras Hungary
Iceland India Indonesia Iran Iraq Ireland Israel Italy Jamaica Japan Jordan Kazakhstan Kenya Kiribati
Kosovo Kuwait Kyrgyzstan Laos Latvia Lebanon Lesotho Liberia Libya Liechtenstein Lithuania Luxembourg
Madagascar Malawi Malaysia Maldives Mali Malta Mauritania Mauritius Mexico Micronesia Moldova Monaco
Mongolia Montenegro Morocco Mozambique Myanmar Namibia Nauru Nepal Netherlands Nicaragua Niger Nigeria
Norway Oman Pakistan Palau Palestine Panama Paraguay Peru Philippines Poland Portugal Qatar Romania
Russia Rwanda Samoa Senegal Serbia Seychelles Singapore Slovakia Slovenia Somalia Spain Sudan Suriname
Sweden Switzerland Syria Taiwan Tajikistan Tanzania Thailand Togo Tonga Tunisia Turkey Turkmenistan
Tuvalu Uganda Ukraine Uruguay Uzbekistan Vanuatu Venezuela Vietnam Yemen Zambia Zimbabwe
Africa Asia Europe Antarctica Oceania Scotland Wales England Greenland
""".split()
_MULTI_WORD_PLACES = (
    "United States", "United Kingdom", "United Arab Emirates", "Saudi Arabia", "South Africa", "South Korea",
    "North Korea", "South Sudan", "New Zealand", "Sri Lanka", "Costa Rica", "El Salvador", "Dominican Republic",
    "Papua New Guinea", "Sierra Leone", "Ivory Coast", "Cape Verde", "Hong Kong", "Burkina Faso", "Central African Republic",
    "North America", "South America", "Latin America", "Middle East", "Southeast Asia", "East Asia", "West Africa",
    "East Africa", "Northern Ireland", "Puerto Rico", "New York", "New Delhi", "Los Angeles", "San Francisco",
)
_PLACE_ABBREVIATIONS = ("USA", "US", "UK", "UAE", "EU")
_GAZETTEER = re.compile(
    r"\b(" + "|".join(sorted((*_MULTI_WORD_PLACES, *_COUNTRIES, *_PLACE_ABBREVIATIONS), key=len, reverse=True)) + r")\b"
)
_NOT_A_PLACE = frozenset("""
    january february march april may june july august september october november december monday tuesday wednesday
    thursday friday saturday sunday table figure fig section appendix chapter phase step stage group model study
    trial results result methods method discussion introduction conclusion conclusions abstract supplementary
    online journal nature science lancet part week day days month year years fund funding supplement
    the this that these those a an we our
""".split())
_PLACE_PREPOSITION = re.compile(
    r"\b(?:in|across|within|throughout|near|around|from|outside|inside|over)\s+(?:the\s+)?"
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"
)
_PLACE_VERB = re.compile(
    r"\b(?:struck|hit|hits|devastated|ravaged|swept|rocked|battered|affected|affecting|engulfed)\s+(?:the\s+)?"
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"
)

# (class, pattern). The class is what two mentions must share to be "the same event".
_EVENTS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(rf"\b({pattern})\b", re.IGNORECASE))
    for name, pattern in (
        ("flood", r"flood\w*"),
        ("earthquake", r"earthquakes?|quakes?|aftershocks?"),
        ("wildfire", r"wildfires?|bushfires?|forest fires?"),
        ("hurricane", r"hurricanes?|typhoons?|cyclones?|tornad(?:o|oes)"),
        ("storm", r"storms?|blizzards?|heat\s?waves?"),
        ("drought", r"droughts?|famines?"),
        ("tsunami", r"tsunamis?"),
        ("landslide", r"landslides?|mudslides?|avalanches?"),
        ("eruption", r"eruptions?|volcan\w+"),
        ("outbreak", r"outbreaks?|epidemics?|pandemics?"),
        ("explosion", r"explosions?|bombings?|blasts?"),
        ("crash", r"crash(?:es)?|collisions?|derailments?"),
        ("attack", r"attacks?|shootings?|massacres?"),
        ("conflict", r"war|wars|conflicts?|protests?|riots?|coup"),
        ("fire", r"fires?"),
    )
)
# A sentence that reports what happened to people or things, so it depends on an event named elsewhere.
_IMPACT = re.compile(
    r"\b(?:died|dead|deaths?|killed|kills|killing|fatalit\w+|casualt\w+|victims?|injured|injur\w+|wounded|missing|"
    r"displaced|evacuated|homeless|stranded|rescued|destroyed|damaged|collapsed|lost\s+their\s+lives)\b",
    re.IGNORECASE,
)
_RESULT_WORDS = re.compile(
    r"\b(?:improv\w+|increas\w+|decreas\w+|reduc\w+|rose|fell|declin\w+|grew|higher|lower|associated|"
    r"significant\w*|found|showed|reported|scores?|rates?)\b",
    re.IGNORECASE,
)

_POP_MODIFIER = (
    r"healthy|older|elderly|young|younger|middle-aged|overweight|obese|pregnant|female|male|sedentary|vegetarian|"
    r"vegan|hospitali[sz]ed|unvaccinated|vaccinated|low-income|rural|urban|school-aged|adult"
)
_POP_SPECIFIC_NOUN = (
    r"adults|children|teenagers|teens|adolescents|infants|toddlers|babies|women|patients|students|workers|volunteers|"
    r"veterans|athletes|smokers|farmers|residents|seniors|livestock|cattle|cows|pigs|chickens|mice|rats"
)
_POP_BARE_NOUN = r"people|men|participants|subjects|individuals|persons"
_AGE = r"(?:\s+(?:aged|age|between\s+the\s+ages\s+of)\s+\d{1,3}(?:\s*(?:[-\u2013\u2014]|to|and)\s*\d{1,3}|\s+(?:and|or)\s+(?:older|over|above|younger))?)?"
_POPULATION = re.compile(
    rf"\b((?:(?:{_POP_MODIFIER})\s+)+(?:{_POP_SPECIFIC_NOUN}|{_POP_BARE_NOUN})|(?:{_POP_SPECIFIC_NOUN})){_AGE}",
    re.IGNORECASE,
)

_YEAR = re.compile(r"(?<![\d.])(?:1[89]\d\d|20\d\d)(?![\d%])")
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_DATE = re.compile(
    rf"\b(?:\d{{1,2}}\s+)?(?:{_MONTHS})(?:\s+\d{{1,2}})?,?\s+(?:1[89]\d\d|20\d\d)\b"
)

_ATTRIBUTION_ACRONYM = re.compile(
    r"\b(WHO|CDC|FAO|IPCC|NIH|OECD|UN|UNICEF|NASA|NOAA|FDA|EPA|NHS|IMF|WTO|UNESCO|UNHCR|FEMA|BBC|Reuters)\b"
)
_ATTRIBUTION_ACCORDING = re.compile(
    r"\baccording to (?:the\s+)?((?:[A-Z][\w&.-]*)(?:\s+(?:of\s+)?[A-Z][\w&.-]*){0,3})"
)
_ATTRIBUTION_BODY = re.compile(
    r"\b((?:[A-Z][a-z]+\s+){1,3}(?:University|Institute|Ministry|Agency|Association|Foundation|Commission|Council|Department|Bureau))\b"
)
_ACRONYM = re.compile(r"\b[A-Z]{2,6}\b")
_NAME = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\b")
_NOT_AN_ENTITY = frozenset("""
    PDF HTML URL FAQ DOI OK TV AM PM ID CEO II III IV
""".split())

# Words that say nothing about WHICH claim two sentences share.
_GENERIC = frozenset("""
    people person persons year years percent study studies result results data report reports reported number
    numbers group groups time times new more many several other also than then some most such said says say
    according have has had been were was are will would could may might can first second third one two three
    over under about after before during since between among within into from with that this these those
    online posts circulating officials official
    week weeks month months today yesterday tonight tomorrow recently now currently monday tuesday wednesday
    thursday friday saturday sunday morning evening night late early
    also have still just very only even much well major large small high
""".split())
_RESEARCH_WORDS = frozenset("""
    randomised randomized controlled trial trials study studies review analysis systematic meta-analysis effect effects
    effectiveness impact role evidence versus using among between after cohort double-blind placebo-controlled
    clinical report case survey
""".split())


def _stem(term: str) -> str:
    t = term.lower()
    if t.endswith("ies") and len(t) > 4:
        return t[:-3] + "y"
    for suffix in ("ing", "ed", "es", "s"):
        if t.endswith(suffix) and len(t) - len(suffix) >= 4:
            return t[: -len(suffix)]
    return t


def _stems(text: str) -> set[str]:
    return {_stem(t) for t in content_terms(text) if t not in _GENERIC and t not in _RESEARCH_WORDS}


# --- sentence and source helpers ------------------------------------------------------------------------

def _spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    last = 0
    for match in _SENTENCE_BREAK.finditer(text):
        spans.append((last, match.start()))
        last = match.end()
    spans.append((last, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip()]


def _clean(text: str) -> str:
    return " ".join(text.split())[:MAX_SOURCE_CHARS]


#: Segment flags (set by ``inputs.asr_guard``) that keep a segment out of claim text.
_EXCLUDING_ASR_FLAGS = frozenset({"LOW_CONFIDENCE", "NOISE_LIKELY", "REPETITION_LOOP", "LANGUAGE_UNCERTAIN"})
LOW_ASR_NUMBER_CONFIDENCE = "LOW_ASR_NUMBER_CONFIDENCE"
_SPELLED_NUMBER = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|"
    r"thousand|million|billion|trillion|dozen)\b",
    re.IGNORECASE,
)


def _spoken_segments(content: Any) -> list[dict]:
    """The transcript segments whose words can be in the claim text (the guard's exclusions removed)."""
    metadata = getattr(content, "metadata", None) or {}
    return [
        s for s in (metadata.get("transcript_segments") or [])
        if isinstance(s, dict) and not (_EXCLUDING_ASR_FLAGS & set(s.get("asr_flags") or ()))
    ]


def asr_number_block(content: Any, text: str) -> str | None:
    """``LOW_ASR_NUMBER_CONFIDENCE`` when a spoken claim rests on a number the recogniser was unsure of.

    "500" heard as "50" turns a true claim into a false one, and nothing downstream can tell. So a
    claim that contains a number (digits or spelled out) and was spoken in a segment the ASR guard
    marked ``NUMBER_UNCERTAIN`` is not searched automatically. Only video speech carries those flags;
    text, PDF and image content never has them, so this returns ``None`` for them.
    """
    needle = " ".join((text or "").lower().split())
    if not needle:
        return None
    segments = _spoken_segments(content)
    if not any("NUMBER_UNCERTAIN" in (s.get("asr_flags") or ()) for s in segments):
        return None
    if not (any(ch.isdigit() for ch in needle) or _SPELLED_NUMBER.search(needle)):
        return None
    touched = _touching_segments(segments, needle)
    if any("NUMBER_UNCERTAIN" in (s.get("asr_flags") or ()) for s in touched):
        return LOW_ASR_NUMBER_CONFIDENCE
    return None


LOW_OCR_NUMBER_CONFIDENCE = "LOW_OCR_NUMBER_CONFIDENCE"


def ocr_number_block(segment: dict | None, text: str) -> str | None:
    """``LOW_OCR_NUMBER_CONFIDENCE`` when an on-screen claim rests on a number the OCR engine was unsure of.

    The twin of ``asr_number_block``: "500" read as "50" turns a true caption into a false one. The segment
    keeps its text and its flag in the trace; the claim is never ranked, selected or searched on its own.
    ``segment`` is the OCR segment the claim was read from (``None`` for text that is not on-screen text).
    """
    if not segment or "OCR_NUMBER_UNCERTAIN" not in (segment.get("flags") or ()):
        return None
    needle = " ".join((text or "").lower().split())
    if any(ch.isdigit() for ch in needle) or _SPELLED_NUMBER.search(needle):
        return LOW_OCR_NUMBER_CONFIDENCE
    return None


def _touching_segments(segments: list[dict], needle: str) -> list[dict]:
    """The transcript segments a sentence was spoken in: one, or several when recognition split it."""
    for segment in segments:
        if needle in " ".join(str(segment.get("text", "")).lower().split()):
            return [segment]
    return _segments_across(segments, needle)


def locate_asr_confidence(content: Any, text: str) -> float | None:
    """The engine's own certainty about the words of a spoken sentence (the lowest of its segments).

    For a sentence with digits that includes the segment's least certain number word.

    Provenance only. It says how sure the recogniser was, never whether the words are true.
    """
    needle = " ".join((text or "").lower().split())
    metadata = getattr(content, "metadata", None) or {}
    if not needle:
        return None
    segments = _spoken_segments(content)
    touched = _touching_segments(segments, needle)
    keys = ["confidence"] + (["number_confidence"] if any(ch.isdigit() for ch in needle) else [])
    values = [s.get(key) for s in touched for key in keys]
    values = [float(v) for v in values if isinstance(v, (int, float))]
    return min(values) if values else None


def _segments_across(segments: list[dict], needle: str) -> list[dict]:
    """A sentence that speech recognition split over two or more segments.

    The span is the first segment's start to the last segment's end: both are real recorded times, and
    the claim is only placed where its words really are. A sentence that is not wholly inside the
    transcript text is not placed at all.
    """
    pieces: list[tuple[int, int, dict]] = []
    joined = ""
    for segment in segments:
        words = " ".join(str(segment.get("text", "")).lower().split())
        if not words:
            continue
        start = len(joined) + (1 if joined else 0)
        joined = f"{joined} {words}" if joined else words
        pieces.append((start, len(joined), segment))
    at = joined.find(needle)
    if at < 0:
        return []
    stop = at + len(needle)
    return [seg for lo, hi, seg in pieces if lo < stop and hi > at]


def locate_timestamp(content: Any, text: str) -> tuple[float | None, float | None]:
    """Where a sentence was said, only when the transcript or the OCR rows say so. Never estimated."""
    needle = " ".join((text or "").lower().split())
    metadata = getattr(content, "metadata", None) or {}
    if not needle:
        return None, None
    segments = _spoken_segments(content)
    touched = _touching_segments(segments, needle)
    if touched:
        start, end = touched[0].get("start_seconds"), touched[-1].get("end_seconds")
        if isinstance(start, (int, float)) and isinstance(end, (int, float)):
            return float(start), float(end)
    # On-screen text: first and last time the caption was seen (the OCR segment), else the single frame.
    for seg in metadata.get("ocr_segments") or []:
        if isinstance(seg, dict) and needle in " ".join(str(seg.get("text", "")).lower().split()):
            start, end = seg.get("start_seconds"), seg.get("end_seconds")
            if isinstance(start, (int, float)):
                return float(start), float(end) if isinstance(end, (int, float)) else None
    for row in metadata.get("keyframe_ocr") or []:
        if isinstance(row, dict) and needle in " ".join(str(row.get("text", "")).lower().split()):
            stamp = row.get("timestamp_s")
            if isinstance(stamp, (int, float)):
                return float(stamp), None
    return None, None


@dataclass
class _Source:
    text: str
    kind: str
    block_index: int | None
    page: int | None
    section: str | None
    sid: str                               # which sentence (or heading / title) it is
    features: dict[str, list[str]] = field(default_factory=dict)
    overlap: int = 0
    timestamps: tuple[float | None, float | None] = (None, None)


# --- recognisers -----------------------------------------------------------------------------------------

def _places(text: str, *, patterns: bool) -> list[str]:
    found: list[str] = []

    def add(value: str) -> None:
        value = " ".join(value.split())
        words = value.lower().split()
        if not value or words[0] in _NOT_A_PLACE or value.lower() in _NOT_A_PLACE:
            return
        if not any(value.lower() == f.lower() for f in found):
            found.append(value)

    for match in _GAZETTEER.finditer(text):
        add(match.group(1))
    if patterns:
        for pattern in (_PLACE_PREPOSITION, _PLACE_VERB):
            for match in pattern.finditer(text):
                add(match.group(1))
    # "in Japan" is found twice (gazetteer, preposition); a longer place absorbs a shorter one it contains.
    return [v for v in found if not any(v != o and v.lower() in o.lower() for o in found)]


def _events(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for name, pattern in _EVENTS:
        match = pattern.search(text)
        if match and not any(name == existing for existing, _ in out):
            out.append((name, match.group(1).lower()))
    # "fire" inside "wildfire" is the wildfire, not a second event.
    classes = {name for name, _ in out}
    if "fire" in classes and "wildfire" in classes:
        out = [item for item in out if item[0] != "fire"]
    return out


def _populations(text: str) -> list[str]:
    values: list[str] = []
    for match in _POPULATION.finditer(text):
        value = " ".join(match.group(0).split()).lower()
        head = match.group(1).lower().split()
        if len(head) == 1 and head[0] in {w for w in _POP_BARE_NOUN.split("|")}:
            continue                       # bare "people" / "participants" says nothing
        if value not in values:
            values.append(value)
    return values


def _times(text: str) -> list[str]:
    out: list[str] = [" ".join(m.group(0).split()) for m in _DATE.finditer(text)]
    for match in _YEAR.finditer(text):
        if not any(match.group(0) in existing for existing in out):
            out.append(match.group(0))
    return out


def _attributions(text: str) -> list[str]:
    out: list[str] = []
    for pattern in (_ATTRIBUTION_ACRONYM, _ATTRIBUTION_ACCORDING, _ATTRIBUTION_BODY):
        for match in pattern.finditer(text):
            value = " ".join(match.group(1).split())
            if value.lower() not in {"posts", "reports", "officials"} and value not in out:
                out.append(value)
    return out


def _entities(text: str, exclude: Iterable[str]) -> list[str]:
    taken = {e.lower() for e in exclude}
    out: list[str] = []
    for pattern in (_NAME, _ACRONYM):
        for match in pattern.finditer(text):
            value = match.group(0)
            if match.start() == 0 and pattern is _NAME and len(value.split()) == 1:
                continue
            first = value.split()[0].lower()
            if value in _NOT_AN_ENTITY or first in _NOT_A_PLACE or value.lower() in taken:
                continue
            if value.lower() in {p.lower() for p in _MULTI_WORD_PLACES} or value in _COUNTRIES:
                continue
            if value not in out:
                out.append(value)
    return out


def _features(text: str, *, sentence: bool) -> dict[str, list[str]]:
    places = _places(text, patterns=sentence)
    return {
        "geography": places,
        "event": [f"{name}\0{surface}" for name, surface in _events(text)],
        "population": _populations(text),
        "time": _times(text),
        "attribution": _attributions(text) if sentence else [],
        "entities": _entities(text, places) if sentence else [],
    }


# --- building the window ----------------------------------------------------------------------------------

def _usable_block(block: Any) -> bool:
    return not assess_block(block.text, section=block.section).rejected


def _build_sources(content: Any, blocks: list[Any], block_index: int, claim_rel: int) -> tuple[list[_Source], str | None]:
    block = blocks[block_index]
    sources: list[_Source] = []

    def add_sentences(b: Any, index: int, kind: str, spans: list[tuple[int, int]]) -> None:
        for number, (a, z) in enumerate(spans):
            text = _clean(b.text[a:z])
            if text:
                sources.append(_Source(
                    text=text, kind=kind, block_index=index, page=getattr(b, "page", None),
                    section=b.section, sid=f"{index}:{number}",
                ))

    spans = _spans(block.text)
    here = next((i for i, (a, z) in enumerate(spans) if a <= claim_rel < max(z, a + 1)), None)
    if here is None:
        here = min(range(len(spans)), key=lambda i: abs(spans[i][0] - claim_rel), default=0) if spans else 0
    claim_sentence = _clean(block.text[spans[here][0]:spans[here][1]]) if spans else None
    near = [(a, z) for i, (a, z) in enumerate(spans) if i != here and abs(i - here) <= SAME_BLOCK_RADIUS]
    add_sentences(block, block_index, SOURCE_SAME_BLOCK, near)
    # Adjacent blocks only inside the same section: the end of the Methods is not about the Results.
    if block_index > 0:
        previous = blocks[block_index - 1]
        if previous.section == block.section and _usable_block(previous):
            prev_spans = _spans(previous.text)[-PREVIOUS_BLOCK_SENTENCES:]
            add_sentences(previous, block_index - 1, SOURCE_PREVIOUS, prev_spans)
    if block_index + 1 < len(blocks):
        following = blocks[block_index + 1]
        if following.section == block.section and _usable_block(following):
            add_sentences(following, block_index + 1, SOURCE_NEXT, _spans(following.text)[:NEXT_BLOCK_SENTENCES])
    if block.section:
        sources.append(_Source(_clean(block.section), SOURCE_HEADING, block_index, getattr(block, "page", None),
                               block.section, "heading"))
    title = getattr(content, "title", None) or getattr(getattr(content, "document", None), "title", None)
    if title and title.strip():
        sources.append(_Source(_clean(title), SOURCE_TITLE, None, None, None, "title"))
    return sources, claim_sentence


def _value(source: _Source, value: str) -> ContextValue:
    return ContextValue(
        value=value, source=source.kind, block_index=source.block_index, page=source.page, section=source.section,
        timestamp_start_s=source.timestamps[0], timestamp_end_s=source.timestamps[1],
    )


def _same(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    return a == b or a in b or b in a


def _resolve(
    category: str, items: list[tuple[str, _Source]], conflicts: list[ContextConflict], *, multi: bool = False,
) -> list[ContextValue]:
    """One value per category, or nothing and a recorded conflict. Never a guess."""
    if not items:
        return []
    groups: list[list[tuple[str, _Source]]] = []
    for value, source in items:
        for group in groups:
            if _same(group[0][0], value):
                group.append((value, source))
                break
        else:
            groups.append([(value, source)])

    def best(group: list[tuple[str, _Source]]) -> ContextValue:
        value, source = max(group, key=lambda item: (len(item[0]), item[1].kind == SOURCE_SAME_BLOCK))
        return _value(source, value)

    if len(groups) == 1:
        return [best(groups[0])]
    if multi and len({source.sid for _, source in items}) == 1:
        return [best(group) for group in groups[:2]]
    in_block = [g for g in groups if any(src.kind == SOURCE_SAME_BLOCK for _, src in g)]
    if len(in_block) == 1:
        return [best(in_block[0])]
    support = [len({src.sid for _, src in g}) for g in groups]
    top = max(support)
    if top >= 2 and support.count(top) == 1:
        return [best(groups[support.index(top)])]
    conflicts.append(ContextConflict(category=category, values=[best(g).value for g in groups]))
    return []


def _topic_terms(sources: list[_Source], claim_stems: set[str], skip: set[str]) -> list[tuple[str, _Source]]:
    out: list[tuple[str, _Source]] = []
    seen: set[str] = set(claim_stems) | skip
    for source in sources:
        if source.overlap <= 0 or source.kind == SOURCE_TITLE and not source.overlap:
            continue
        taken = 0
        words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]*", source.text)]
        usable = set(content_terms(source.text))
        for position, term in enumerate(words):
            stem = _stem(term)
            if term not in usable or (
                term in _GENERIC or term in _RESEARCH_WORDS or stem in seen or len(term) < 4
            ):
                continue
            # "working memory": a modifier glued to a word the claim already says adds nothing alone.
            if position + 1 < len(words) and _stem(words[position + 1]) in claim_stems:
                continue
            seen.add(stem)
            out.append((term, source))
            taken += 1
            if taken >= MAX_TOPIC_TERMS_PER_SOURCE:
                break
        if len(out) >= MAX_TOPIC_TERMS:
            break
    return out[:MAX_TOPIC_TERMS]


def _split_tokens(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        for token in re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", value.lower()):
            if token not in out and token not in {"the", "of", "and", "aged", "age", "in"}:
                out.append(token)
    return out


def build_claim_context(
    content: Any,
    blocks: list[Any],
    *,
    claim_text: str,
    char_start: int,
    block_index: int,
    page: int | None = None,
    partners: list[MediaPartner] | None = None,
    alignments: list[MediaAlignment] | None = None,
) -> ClaimSearchContext:
    """The retrieval context the claim's neighbourhood supports. Pure; the claim is only read.

    ``partners`` (video only) are other-source statements that fusion judged close in time and about the
    same thing. They join the neighbours as context sources and go through exactly the same rules, with
    the same conflict handling. ``alignments`` are spoken names the screen spells differently; the screen
    spelling is added as a search term, and the claim keeps the spoken one.
    """
    claim_ts = locate_timestamp(content, claim_text)
    block = blocks[block_index] if 0 <= block_index < len(blocks) else None
    context = ClaimSearchContext(
        claim_text=claim_text, claim_block_index=block_index if block is not None else None,
        claim_page=page if page is not None else getattr(block, "page", None),
        claim_section=getattr(block, "section", None),
        claim_timestamp_start_s=claim_ts[0], claim_timestamp_end_s=claim_ts[1],
    )
    if block is None:
        return context
    sources, _ = _build_sources(content, blocks, block_index, max(0, char_start - block.start))
    for number, partner in enumerate(partners or []):
        sources.append(_Source(
            text=_clean(partner.text), kind=SOURCE_SCREEN if partner.source == "ocr" else SOURCE_SPOKEN,
            block_index=None, page=None, section=None, sid=f"partner:{number}",
        ))
    context.media_partners = list(partners or [])

    # An image or a video's on-screen text is mostly capitals ("NEPAL FLOODS"); the recognisers of places and
    # events read ordinary case. Recasing is for recognition only: values come out of the recased text.
    media = str(getattr(getattr(content, "input_type", None), "value", "")) in ("image", "video")
    seen = _recase if media else (lambda value: value)
    own = _features(seen(claim_text), sentence=True)
    claim_stems = _stems(seen(claim_text))
    impact = bool(_IMPACT.search(claim_text))
    result_claim = bool(extract_numeric_facts(claim_text)) or bool(_RESULT_WORDS.search(claim_text))

    for source in sources:
        source.features = _features(seen(source.text), sentence=source.kind not in (SOURCE_HEADING, SOURCE_TITLE))
        source.overlap = len(claim_stems & _stems(seen(source.text)))
        source.timestamps = locate_timestamp(content, source.text)

    def event_sentence_ok(source: _Source) -> bool:
        if source.kind == SOURCE_SAME_BLOCK or source.overlap > 0 or source.kind in _PARTNER_KINDS:
            return True
        # An impact ("died", "injured") depends on an event named elsewhere, but only when the claim
        # does not already name its own event: "injured in the earthquake" is not about a wildfire.
        return impact and not own["event"] and bool(source.features["event"])

    def population_ok(source: _Source) -> bool:
        return source.kind == SOURCE_SAME_BLOCK or source.overlap > 0 or source.kind in _PARTNER_KINDS or (
            result_claim and source.kind in (SOURCE_PREVIOUS, SOURCE_NEXT)
        )

    # A claim keeps what it already says: no inheritance for a category it already names.
    if not own["geography"]:
        context.geography = _resolve("geography", [
            (value, s) for s in sources if event_sentence_ok(s) for value in s.features["geography"]
        ], context.conflicts)
    if not own["event"]:
        context.phenomenon = _resolve("phenomenon", [
            (surface, s) for s in sources if event_sentence_ok(s)
            for entry in s.features["event"] for _name, surface in [entry.split("\0")]
        ], context.conflicts, multi=True)
    if not own["population"]:
        context.population = _resolve("population", [
            (value, s) for s in sources if population_ok(s) for value in s.features["population"]
        ], context.conflicts)
    if not own["time"]:
        context.time = _resolve("time", [
            (value, s) for s in sources if event_sentence_ok(s) for value in s.features["time"]
        ], context.conflicts)
    context.attribution = [
        _value(s, value) for s in sources if s.kind == SOURCE_SAME_BLOCK
        for value in s.features["attribution"] if value not in own["attribution"]
    ][:1] if not own["attribution"] else []

    # A spoken name the screen spells differently ("Delaga" said, "DOLAKHA" shown): the claim keeps what was
    # said, and the screen spelling is added as a search term. A spoken PLACE gives a place term, any other
    # name gives an entity term. This is the one case where a claim that already names a place is given another.
    context.alignments = list(alignments or [])
    aligned_entities: list[ContextValue] = []
    for alignment in context.alignments:
        value = ContextValue(value=alignment.screen_token, source=SOURCE_ALIGNED)
        if any(_same(alignment.screen_token, existing.value) for existing in context.geography):
            continue
        if any(_same(alignment.speech_token, place) for place in own["geography"]):
            context.geography.append(value)
        else:
            aligned_entities.append(value)

    # Strong = a place, an event, a population or a date that the window supports. Topic words taken from
    # headings and titles, entities and attributions are weaker and never make a query lead.
    strong_tokens = _split_tokens([
        *(v.value for v in context.geography), *(v.value for v in context.phenomenon),
        *(v.value for v in context.population), *(v.value for v in context.time),
    ])
    # A place, population or date is never also a "topic word", even one that was refused as a conflict.
    seen_values = [v for s in sources for key in ("geography", "population", "time") for v in s.features[key]]
    skip = set(_stems(" ".join(seen_values))) | {_stem(t) for t in _split_tokens(seen_values)}
    topic = _topic_terms([s for s in sources], claim_stems, skip)
    seen_terms = {v.value.lower() for v in context.phenomenon}
    context.phenomenon.extend(_value(s, t) for t, s in topic if t not in seen_terms)
    entity_taken = [*own["entities"], *own["geography"], *[v.value for v in context.geography]]
    entities: list[ContextValue] = []
    for source in sources:
        if source.kind in (SOURCE_HEADING, SOURCE_TITLE) or not (source.kind == SOURCE_SAME_BLOCK or source.overlap > 0):
            continue
        for value in source.features["entities"]:
            if not any(_same(value, e) for e in entity_taken + [x.value for x in entities]):
                entities.append(_value(source, value))
    context.entities = [*aligned_entities, *entities][:MAX_ENTITIES]

    own_terms = set(content_terms(claim_text))
    ordered = _split_tokens([
        *(v.value for v in context.geography), *(v.value for v in context.phenomenon),
        *(v.value for v in context.population), *(v.value for v in context.time),
        *(v.value for v in context.entities), *(v.value for v in context.attribution),
    ])
    context.query_terms = [t for t in ordered if t not in own_terms][:MAX_QUERY_TERMS]
    context.strong_terms = [t for t in context.query_terms if t in strong_tokens]
    return context


def terms_used(context: ClaimSearchContext, queries: Iterable[str]) -> list[str]:
    """The context terms that actually appear in at least one executed query."""
    words: set[str] = set()
    for query in queries:
        words.update(re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", query.lower()))
    return [term for term in context.query_terms if term in words]
