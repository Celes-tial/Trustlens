"""Question-guided claim selection. Deterministic, no network, no LLM.

    ExtractedContent + user question
      -> candidate sentences from EVERY prose block of the whole document
      -> question relevance          (drop sentences that are not about the question)
      -> claim gate                  (drop questions, instructions, headings, boilerplate, opinions)
      -> deduplicate                 (the same result repeated in Abstract / Results / Conclusion)
      -> global rank                 (relevance, checkability, result status, section bonus, repeats)
      -> top 1..N claims             (N is applied only here, after ranking)
      -> SearchRouter

The cap is never "the first N claims found": every block is scanned before anything is ranked,
and document position is not a ranking input. A section only adds a bonus.

This is the INPUT side. ``quality.py`` guards the retrieved EVIDENCE after search and is not used
to rank anything here; ``claim_gate`` is the input-side guard. Relevance uses the same lexical
building blocks as localization (``tokenize``, ``content_terms``, ``extract_numeric_facts``,
``match_numbers``) plus inverse-document-frequency weights, so a word that appears in every
sentence of the paper ("results", "improvement") cannot make a sentence relevant on its own.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.claims import AtomicClaim, extract_atomic_claims
from sourceroot.contracts import NumericFact, NumericValue
from sourceroot.inputs.models import ExtractedContent, InputType
from sourceroot.inputs.ocr_text import OCR_EXCLUDING_FLAGS
from sourceroot.localization.terms import tokenize
from sourceroot.numbers import extract_numeric_facts, match_numbers
from sourceroot.pipeline.origin_cues import origin_claim
from sourceroot.pipeline.claim_gate import (
    DUPLICATE_CLAIM,
    LOW_QUESTION_RELEVANCE,
    LOW_SELECTION_SCORE,
    ClaimGateResult,
    assess_block,
    assess_claim,
)
from sourceroot.pipeline import media_fusion
from sourceroot.pipeline.claim_context import (
    LOW_ASR_NUMBER_CONFIDENCE,  # noqa: F401  (re-exported: the reason code lives with the segment check)
    LOW_OCR_NUMBER_CONFIDENCE,  # noqa: F401  (re-exported, like the ASR one)
    ClaimSearchContext,
    asr_number_block,
    build_claim_context,
    locate_asr_confidence,
    locate_timestamp,
    ocr_number_block,
)
from sourceroot.pipeline.media_fusion import MediaMember, MediaProvenance
from sourceroot.pipeline.query import content_terms

DEFAULT_MAX_CLAIMS = 3
# Words that ask "is it right?" or name the kind of content, not what it is about. A question made only of these
# ("is this photo real?") cannot pick a claim, so the content's main claim is checked instead (see runner).
GENERIC_QUESTION_TERMS = frozenset({
    "real", "fake", "true", "false", "accurate", "correct", "right", "wrong", "legit", "legitimate", "authentic", "genuine",
    "reliable", "trustworthy", "credible", "verified", "factual", "fact", "facts", "fun", "post", "photo", "picture", "image",
    "screenshot", "video", "clip", "article", "story", "news", "claim", "claims", "statement", "content", "info", "information",
    "ai", "ai-generated", "generated", "edited", "photoshopped", "doctored", "misinformation", "hoax", "scam", "rumor", "rumour",
    "check", "thing", "stuff", "something", "anything", "reddit", "tweet", "text", "caption", "page", "site", "website", "link",
})
# Score floor. Chosen from the observed score distribution (relevant sentences with no figure, no
# attribution and no result wording, i.e. "filler about the topic", score 0.17-0.34; real claims
# with a figure or an attribution score 0.47-0.70). The absolute floor removes filler when it is
# alone or next to a modest top claim; the relative floor stops a long tail from riding on a
# very strong top claim. 0.50 of the top keeps a legitimate second claim (0.57 vs 0.70 is 0.81;
# even 0.50 against a 0.95 top claim passes).
DEFAULT_MIN_SCORE = 0.35
DEFAULT_MIN_RELATIVE_SCORE = 0.50
# Warning on an investigation that asked a question and found no claim that answers it.
NO_QUESTION_RELEVANT_CLAIMS = "NO_QUESTION_RELEVANT_CLAIMS"
MAX_RECORDED_REJECTIONS = 25
MAX_DEDUP_POOL = 300            # bounds the pairwise duplicate check on very long documents

# --- relevance weights (sum may exceed 1; the score is capped) -------------------------------
W_TOPIC = 0.60          # idf-weighted share of the question's topic terms found in the sentence
W_BLOCK = 0.12          # ... found anywhere in its paragraph (short paragraphs only)
W_CONTEXT = 0.12        # ... found in its section heading
W_ENTITY = 0.15         # named entities from the question
W_NUMBER = 0.35         # a meaningful number from the question appears in the sentence
W_YEAR = 0.05
MIN_QUESTION_RELEVANCE = 0.25
BLOCK_CONTEXT_MAX_CHARS = 1200

# --- ranking weights -------------------------------------------------------------------------
R_RELEVANCE = 0.40
R_NUMBER = 0.10
R_ENTITY = 0.05
R_YEAR = 0.04
R_GEOGRAPHY = 0.03
R_ATTRIBUTION = 0.05
R_RESULT = 0.10
R_SECTION = 0.12
R_REPEAT = 0.08          # at most, for support in several distinct sections

# Position in the paper is a bonus only. A strong sentence in an Introduction still outranks a
# weak one in Results: the largest possible section gap is 0.12 * (1.0 - 0.1).
SECTION_WEIGHT: dict[str, float] = {
    "results": 1.0, "conclusion": 0.9, "abstract": 0.8, "discussion": 0.6,
    "introduction": 0.35, "methods": 0.1, "unknown": 0.4,
}

# Words that frame a question without naming what it is about. They stay out of the topic terms
# so that "Is the reported memory improvement supported?" is about memory, not about "reported".
_META = frozenset("""
    did does do done come comes came originally original originate originates source sources
    statistic statistics figure figures number numbers data claim claims statement statements
    speaker speakers say says said saying actually really true false accurate accurately correct
    supported support supports evidence article articles paper papers document documents pdf video
    new newer latest recent recently previous previously prior earlier different differ differs
    differently result results reported reporting reports study studies research find finds found
    check verify whether tell please mean means know exactly truly valid reliable misleading
    anything something way
""".split())

_PROVENANCE = re.compile(
    r"\b(?:where|who)\b.*\b(?:come|came|from|originat\w*|first\s+(?:report|publish|state|claim)\w*)\b|"
    r"\b(?:original|primary|earliest|underlying|ultimate)\s+(?:source|study|research|publication|origin|report|paper)\b|"
    r"\bsource\s+(?:of|behind|for)\b|\borigin(?:s|al|ally)?\b|\btrace\b|"
    r"\bwho\s+(?:first\s+)?(?:reported|published|said|claimed|coined|measured)\b|\bcited\b",
    re.IGNORECASE,
)
_VERIFICATION = re.compile(
    r"\b(?:is|are|was|were|does|do|did)\b.*\b(?:true|accurate|correct|supported|valid|reliable|right|false|"
    r"misleading|backed|justified|substantiated)\b|\bfact[- ]?check\b|\bverify\b|\bevidence\b|"
    r"\bsupport(?:ed|s)?\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<![\d.])(?:1[89]\d\d|20\d\d)(?![\d%])")
_CAPITALISED = re.compile(r"\b[A-Z][A-Za-z0-9-]*\b")
_GEOGRAPHY = re.compile(r"\b(?:in|across|within|throughout)\s+(?:the\s+)?[A-Z][a-z]+")
_ATTRIBUTION = re.compile(
    r"\b(?:according to|reported by|published in|survey|trial|studies|study|meta-analysis|researchers|"
    r"authors|investigators|et al\.?|(?:the\s+)?(?:WHO|CDC|IPCC|FAO|UN|NIH|OECD)\b)",
    re.IGNORECASE,
)
_RESULT_CUES = re.compile(
    r"\b(?:we found|results?\s+(?:show|showed|indicate|indicated|suggest|suggested|demonstrate[sd]?)|"
    r"significant(?:ly)?|improv\w+|increas\w+|decreas\w+|reduc\w+|associated with|concluded?|"
    r"conclusions?|demonstrate[sd]?|p\s*[<=]\s*0?\.\d+|confidence interval|effect size)\b",
    re.IGNORECASE,
)
_SECTION_CLASSES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("abstract", re.compile(r"\babstract\b|\bsummary\b", re.IGNORECASE)),
    ("conclusion", re.compile(r"\bconclusions?\b|\bconcluding\b|\bimplications?\b", re.IGNORECASE)),
    ("results", re.compile(r"\bresults?\b|\bfindings?\b", re.IGNORECASE)),
    ("discussion", re.compile(r"\bdiscussion\b", re.IGNORECASE)),
    ("introduction", re.compile(r"\bintroduction\b|\bbackground\b|\bliterature\b|\boverview\b", re.IGNORECASE)),
    ("methods", re.compile(
        r"\bmethods?\b|\bmaterials?\b|\bparticipants?\b|\bprocedures?\b|\bdesign\b|\bstatistical analysis\b",
        re.IGNORECASE,
    )),
)
_LINE_HEADING = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:abstract|summary|introduction|background|methods?|materials and methods|"
    r"results?(?: and discussion)?|findings|discussion|conclusions?|references|acknowledg(?:e)?ments?)\s*:?$",
    re.IGNORECASE,
)


def section_class(section: str | None) -> str:
    if section:
        for name, pattern in _SECTION_CLASSES:
            if pattern.search(section):
                return name
    return "unknown"


# --- light stemming (input side only; localization's matching rules are untouched) ---------

def _stem(term: str) -> str:
    t = term
    if len(t) > 3 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
        t = t[:-1]
    for suffix in ("ment", "ing", "ed", "ion"):
        if t.endswith(suffix) and len(t) - len(suffix) >= 4:
            t = t[: -len(suffix)]
            break
    if t.endswith("e") and len(t) > 4:
        t = t[:-1]
    return t


def _stems(text: str) -> frozenset[str]:
    out: set[str] = set()
    for token in tokenize(text):
        out.add(_stem(token.text))
        if "-" in token.text:
            parts = token.text.split("-")
            out.update(_stem(p) for p in parts if p)
            out.add(_stem("".join(parts)))
    return frozenset(out)


def _term_hit(term: str, stems: frozenset[str]) -> bool:
    if "-" in term:
        parts = [p for p in term.split("-") if p]
        return (
            _stem(term) in stems
            or _stem("".join(parts)) in stems
            or all(_stem(p) in stems for p in parts)
        )
    return _stem(term) in stems


# --- the question --------------------------------------------------------------------------

Intent = Literal["provenance", "verification", "both", "unspecified"]


@dataclass(frozen=True)
class QuestionProfile:
    text: str
    intent: Intent
    terms: tuple[str, ...]
    numbers: tuple[NumericValue, ...]
    years: tuple[str, ...]
    entities: tuple[str, ...]

    @property
    def topical(self) -> bool:
        """False for "Is this accurate?": there is nothing in it to localize with."""
        return bool(self.terms or self.numbers or self.entities or self.years)


def _meaningful_number(number: NumericValue) -> bool:
    if number.kind == "count" and number.unit is None:
        return abs(number.value) >= 100 and not _YEAR.fullmatch(number.raw.strip())
    return True


def question_profile(question: str) -> QuestionProfile:
    text = " ".join((question or "").split())
    has_provenance = bool(_PROVENANCE.search(text))
    has_verification = bool(_VERIFICATION.search(text))
    intent: Intent = (
        "both" if has_provenance and has_verification
        else "provenance" if has_provenance
        else "verification" if has_verification
        else "unspecified"
    )
    terms: list[str] = []
    for term in content_terms(text):
        if term in _META or (term.isalpha() and len(term) <= 2):
            continue
        if _stem(term) not in {_stem(t) for t in terms}:
            terms.append(term)
    numbers = tuple(f.number for f in extract_numeric_facts(text) if _meaningful_number(f.number))
    years = tuple(dict.fromkeys(_YEAR.findall(text)))
    entities: list[str] = []
    for sentence in re.split(r"(?<=[.?!])\s+", text):
        for index, match in enumerate(_CAPITALISED.finditer(sentence)):
            word = match.group(0)
            acronym = len(word) >= 2 and word.isupper()
            if (index == 0 and not acronym) or word.lower() in _META or word.lower() in _GENERIC_CAPS:
                continue
            stem = _stem(word.lower())
            if stem not in entities:
                entities.append(stem)
    return QuestionProfile(
        text=text, intent=intent, terms=tuple(terms), numbers=numbers, years=years, entities=tuple(entities),
    )


_GENERIC_CAPS = frozenset({"is", "are", "was", "were", "what", "why", "how", "when", "where", "who", "which",
                           "does", "do", "did", "can", "could", "will", "would", "should", "i", "we"})


# --- trace models (internal; persisted on Investigation, never exposed by the HTTP view) -----

class ClaimRejection(BaseModel):
    text: str
    section: str | None = None
    reason_codes: list[str] = Field(default_factory=list)
    rule: str | None = None


class SelectedClaimTrace(BaseModel):
    claim_key: str
    text: str
    char_start: int
    char_end: int
    section: str | None = None
    section_class: str = "unknown"
    score: float = 0.0
    relevance: float = 0.0
    support_sections: list[str] = Field(default_factory=list)
    duplicates_merged: int = 0
    components: dict[str, float] = Field(default_factory=dict)
    # Where the claim was found. Filled when the input knows it; never guessed.
    block_index: int | None = None
    page: int | None = None
    document_type: str | None = None
    timestamp_start_s: float | None = None
    timestamp_end_s: float | None = None
    # Spoken claims only: the recogniser's own confidence in these words. Provenance for a reviewer,
    # never an input to ranking or to the verdict (a sure recogniser can still be wrong, and a
    # hesitant one right).
    asr_confidence: float | None = None
    # Internal retrieval context from the claim's neighbourhood (claim_context.py). It is search
    # input only; `text` above stays the exact source sentence.
    context: ClaimSearchContext | None = None
    # Video and image: which source the wording came from ("speech", "ocr") and, when speech and
    # on-screen text were fused or disagreed, every statement involved with its time and engine confidence.
    media_source: str | None = None
    media: MediaProvenance | None = None


class ScoredClaim(BaseModel):
    """A ranked claim that did not reach the score floor. Kept for the trace only."""

    text: str
    section: str | None = None
    score: float = 0.0
    relevance: float = 0.0


class ClaimSelectionTrace(BaseModel):
    # "question_guided": the user asked something. "auto_main_claim": no question, so the single
    # strongest claim of the content was chosen (see claim_discover.py).
    mode: Literal["question_guided", "auto_main_claim"] = "question_guided"
    question_guided: bool = True
    question_intent: Intent = "unspecified"
    question_terms: list[str] = Field(default_factory=list)
    question_topical: bool = True
    blocks_scanned: int = 0
    candidate_claim_count: int = 0          # grounded sentences from the whole document
    segmenter_rejected_count: int = 0       # proposed by the segmenter but dropped by claims.py
    rejected_claim_count: int = 0           # question relevance + claim gate (duplicates are counted apart)
    deduplicated_claim_count: int = 0
    ranked_claim_count: int = 0
    selected_claim_count: int = 0
    max_claims: int = DEFAULT_MAX_CLAIMS
    # The score floor: a ranked claim must reach max(min_score, min_relative_score * best score).
    min_score: float = DEFAULT_MIN_SCORE
    min_relative_score: float = DEFAULT_MIN_RELATIVE_SCORE
    selection_floor: float = 0.0
    rejected_below_threshold_count: int = 0
    below_threshold: list[ScoredClaim] = Field(default_factory=list)
    # Auto mode only: sentences the claim gate refused, and the best claims that were not chosen.
    gate_rejected_count: int = 0
    # Spoken claims kept out because the recogniser was unsure of a number in them (both modes).
    asr_rejected_count: int = 0
    # On-screen claims kept out because the OCR engine was unsure of a number in them.
    ocr_rejected_count: int = 0
    # Speech and on-screen statements merged into one candidate / found to disagree on a figure.
    media_fused_count: int = 0
    media_conflict_count: int = 0
    media_conflicts: list[media_fusion.MediaConflict] = Field(default_factory=list)
    selected_claim_id: str | None = None
    selected_claim_text: str | None = None
    selected_claim_score: float | None = None
    alternatives: list[ScoredClaim] = Field(default_factory=list)
    reason_counts: dict[str, int] = Field(default_factory=dict)
    rejected: list[ClaimRejection] = Field(default_factory=list)
    selected: list[SelectedClaimTrace] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


@dataclass
class ClaimSelection:
    claims: list[AtomicClaim]
    trace: ClaimSelectionTrace
    warnings: list[str] = field(default_factory=list)


# --- candidates ------------------------------------------------------------------------------

@dataclass
class _Block:
    text: str
    section: str | None
    start: int
    index: int = 0                  # position among the prose blocks that were scanned
    page: int | None = None         # 1-based PDF page when the parser knows it


@dataclass
class _Cand:
    claim: AtomicClaim
    section: str | None
    section_class: str
    block_len: int
    stems: frozenset[str]
    block_stems: frozenset[str]
    context_stems: frozenset[str]
    facts: list[NumericFact]
    relevance: float = 0.0
    score: float = 0.0
    components: dict[str, float] = field(default_factory=dict)
    terms: frozenset[str] = frozenset()
    support: list[str] = field(default_factory=list)
    merged: int = 0
    block_verdict: ClaimGateResult | None = None     # set when the whole paragraph is boilerplate
    block_index: int = 0
    page: int | None = None
    # Where the words came from: "speech" or "ocr" (a video or image), else "text". `member` carries the
    # time and engine confidence; `conflicts` the statements from the other source that disagree on a figure.
    source: str = "text"
    member: MediaMember | None = None
    conflicts: list[media_fusion.MediaConflict] = field(default_factory=list)
    provenance: MediaProvenance | None = None


def _blocks(content: ExtractedContent) -> list[_Block]:
    """Prose blocks with their offset in ``content.text``: parsed blocks when they locate exactly, else lines."""
    text = content.text or ""
    document = content.document
    if document is not None and document.blocks:
        located: list[_Block] = []
        cursor = 0
        for block in document.blocks:
            if block.kind not in ("paragraph", "list_item") or not block.text.strip():
                continue
            at = text.find(block.text, cursor)
            if at < 0:
                located = []
                break
            located.append(_Block(block.text, block.section, at, index=len(located), page=block.page))
            cursor = at + len(block.text)
        else:
            return located
    blocks: list[_Block] = []
    section: str | None = None
    for match in re.finditer(r"[^\n]+", text):
        line = match.group(0)
        stripped = line.strip()
        if not stripped:
            continue
        if _LINE_HEADING.match(stripped):
            section = stripped
            continue
        blocks.append(_Block(line, section, match.start(), index=len(blocks)))
    return blocks


def _meaningful_facts(facts: list[NumericFact]) -> list[NumericFact]:
    return [f for f in facts if _meaningful_number(f.number)]


CLAIM_CONTEXT_UNAVAILABLE = "CLAIM_CONTEXT_UNAVAILABLE"
# A selected spoken claim whose words the recogniser was unsure of. Trace warning only.
LOW_ASR_CONFIDENCE = "LOW_ASR_CONFIDENCE"
ASR_LOW_CONFIDENCE = 0.5


def selected_trace_extras(
    content: ExtractedContent, cand: _Cand, trace: ClaimSelectionTrace,
    max_gap_s: float = media_fusion.DEFAULT_MAX_GAP_S,
) -> dict:
    """Where the chosen claim sits in its source, and the search context its neighbours give it.

    Shared by both selectors. The context is an aid for retrieval: if building it fails the claim
    is still investigated, with its own words only, and the trace says so.
    """
    start_s, end_s = locate_timestamp(content, cand.claim.source_text)
    extras: dict = {
        "block_index": cand.block_index,
        "page": cand.page,
        "document_type": content.document.document_type if content.document is not None else None,
        "timestamp_start_s": start_s,
        "timestamp_end_s": end_s,
        "asr_confidence": locate_asr_confidence(content, cand.claim.source_text),
        "context": None,
    }
    provenance = media_fusion.provenance_of(cand)
    if extras["asr_confidence"] is not None and extras["asr_confidence"] < ASR_LOW_CONFIDENCE:
        if LOW_ASR_CONFIDENCE not in trace.warnings:
            trace.warnings.append(LOW_ASR_CONFIDENCE)
    try:
        partners: list[media_fusion.MediaPartner] = []
        alignments: list[media_fusion.MediaAlignment] = []
        if cand.source in media_fusion.MEDIA_SOURCES:
            # Other-source statements close in time and about the same thing: search-only context.
            found = media_fusion.context_partners(content, cand, max_gap_s=max_gap_s)
            partners = [partner for partner, _unit in found]
            alignments = media_fusion.alignments_for(cand, found)
            if provenance is not None:
                provenance, corroborated = media_fusion.corroborate(provenance, found)
                if corroborated:
                    trace.media_fused_count += 1
        extras["context"] = build_claim_context(
            content, _blocks(content), claim_text=cand.claim.source_text, char_start=cand.claim.char_start,
            block_index=cand.block_index, page=cand.page, partners=partners, alignments=alignments,
        )
    except Exception:                                   # a context is never worth failing a claim for
        if CLAIM_CONTEXT_UNAVAILABLE not in trace.warnings:
            trace.warnings.append(CLAIM_CONTEXT_UNAVAILABLE)
    if provenance is not None:
        extras["media_source"] = provenance.sources[0] if provenance.sources else cand.source
        extras["media"] = provenance
    return extras


class _Prepared:
    """A segmenter for one block whose claims were already read from the whole page."""

    def __init__(self, found: list | None = None, error: Exception | None = None) -> None:
        self._found = list(found or [])
        self._error = error
        self.last_warnings: list[str] = []

    def segment(self, text: str) -> list:   # noqa: ARG002 - the block's claims were found before
        if self._error is not None:
            raise self._error
        return self._found


def _presegment(text: str, blocks: list[_Block], segmenter, warnings: list[str]):
    """For a segmenter that reads a whole page at once (the local model), read it once and give each block
    the claims found inside it, instead of one model call per paragraph. Returns ``None`` for a segmenter that
    reads block by block (the sentence splitter), which keeps that path exactly as it was."""
    read_page = getattr(segmenter, "segment_document", None)
    if read_page is None or not blocks:
        return None
    try:
        found = read_page(text)
    except Exception as exc:                # surfaced by the first block, as a per-block failure was
        error, first = exc, blocks[0].index
        return lambda index: _Prepared(error=error) if index == first else _Prepared()
    for warning in getattr(segmenter, "last_warnings", None) or []:
        if warning not in warnings:
            warnings.append(warning)
    by_block: dict[int, list] = {}
    for cand in found:
        home = _home_block(cand.source_span or cand.text or "", text, blocks)
        if home is not None:
            by_block.setdefault(home, []).append(cand)
    return lambda index: _Prepared(by_block.get(index))


def _home_block(span: str, text: str, blocks: list[_Block]) -> int | None:
    """The block a claim's words sit in: by position in the page, else the first block that holds them."""
    if not span:
        return None
    at = text.find(span)
    if at >= 0:
        for block in blocks:
            if block.start <= at and at + len(span) <= block.start + len(block.text):
                return block.index
    for block in blocks:
        if span in block.text:
            return block.index
    return None             # spans two paragraphs or sits outside them: never read per block either


def _candidates(
    content: ExtractedContent, segmenter, trace: ClaimSelectionTrace, warnings: list[str],
) -> list[_Cand]:
    out: list[_Cand] = []
    blocks = _blocks(content)
    trace.blocks_scanned = len(blocks)
    screen = _screen_segments(content)
    spoken = content.input_type is InputType.VIDEO and bool((content.metadata or {}).get("transcript_segments"))
    per_block = _presegment(content.text or "", blocks, segmenter, warnings)
    for block in blocks:
        segment = screen.get(_norm(block.text))
        source = "ocr" if segment is not None else ("speech" if spoken else "text")
        block_segmenter = per_block(block.index) if per_block is not None else segmenter
        extraction = extract_atomic_claims(content.model_copy(update={"text": block.text}), block_segmenter)
        for warning in extraction.warnings:
            if warning not in warnings:
                warnings.append(warning)
        if not extraction.claims and extraction.warnings:
            break                                   # segmenter unavailable or crashing: say so once
        trace.segmenter_rejected_count += len(extraction.rejected)
        block_stems = _stems(block.text) if len(block.text) <= BLOCK_CONTEXT_MAX_CHARS else frozenset()
        context_stems = _stems(block.section) if block.section else frozenset()
        block_check = assess_block(block.text, section=block.section)
        block_verdict = block_check if block_check.rejected else None
        for claim in extraction.claims:
            shifted = claim.model_copy(update={
                "char_start": claim.char_start + block.start,
                "char_end": claim.char_end + block.start,
            })
            member = _member(content, source, segment, claim.source_text)
            ocr_reason = ocr_number_block(segment, claim.source_text)
            if ocr_reason is not None:
                # An on-screen number the OCR engine was unsure of ("500" read as "50"): the same rule as for
                # a spoken one. Kept in the trace with its reason; never ranked, selected or searched.
                trace.ocr_rejected_count += 1
                _record(trace, _Cand(
                    claim=shifted, section=block.section, section_class=section_class(block.section),
                    block_len=len(block.text), block_index=block.index, page=block.page,
                    stems=frozenset(), block_stems=frozenset(), context_stems=frozenset(), facts=[],
                    block_verdict=None, source=source, member=member,
                ), [ocr_reason], "ocr_guard", store=True)
                continue
            asr_reason = asr_number_block(content, claim.source_text)
            if asr_reason is not None:
                # A spoken number the recogniser was unsure of ("500" heard as "50"): the claim stays in
                # the trace, flagged, and is never ranked, selected or searched. Both modes pass here.
                trace.asr_rejected_count += 1
                _record(trace, _Cand(
                    claim=shifted, section=block.section, section_class=section_class(block.section),
                    block_len=len(block.text), block_index=block.index, page=block.page,
                    stems=frozenset(), block_stems=frozenset(), context_stems=frozenset(), facts=[],
                    block_verdict=None,
                ), [asr_reason], "asr_guard", store=True)
                continue
            out.append(_Cand(
                claim=shifted,
                section=block.section,
                section_class=section_class(block.section),
                block_len=len(block.text),
                block_index=block.index,
                page=block.page,
                stems=_stems(claim.source_text),
                block_stems=block_stems,
                context_stems=context_stems,
                facts=extract_numeric_facts(claim.source_text),
                block_verdict=block_verdict,
                source=source,
                member=member,
            ))
    trace.candidate_claim_count = len(out)
    return out


def _norm(text: str) -> str:
    return " ".join((text or "").lower().split())


def _screen_segments(content: ExtractedContent) -> dict[str, dict]:
    """The on-screen text segments that were allowed into ``content.text``, by their normalised wording."""
    found: dict[str, dict] = {}
    for segment in (content.metadata or {}).get("ocr_segments") or []:
        if isinstance(segment, dict) and segment.get("text") and not (
            OCR_EXCLUDING_FLAGS & set(segment.get("flags") or ())
        ):
            found.setdefault(_norm(str(segment["text"])), segment)
    return found


def _member(content: ExtractedContent, source: str, segment: dict | None, text: str) -> MediaMember | None:
    """Where a sentence came from, with its real time. ``None`` for text that is not speech or on-screen."""
    if source not in media_fusion.MEDIA_SOURCES:
        return None
    start, end = locate_timestamp(content, text)
    if segment is not None:
        start = segment.get("start_seconds") if isinstance(segment.get("start_seconds"), (int, float)) else start
        end = segment.get("end_seconds") if isinstance(segment.get("end_seconds"), (int, float)) else end
    confidence = segment.get("confidence") if segment is not None else locate_asr_confidence(content, text)
    return MediaMember(
        source=source, text=text[:300], start_seconds=start, end_seconds=end,
        ocr_index=segment.get("index") if segment is not None else None,
        confidence=confidence if isinstance(confidence, (int, float)) else None,
    )


# --- relevance -------------------------------------------------------------------------------

def _idf_weights(profile: QuestionProfile, cands: list[_Cand]) -> dict[str, float]:
    n = len(cands)
    weights: dict[str, float] = {}
    for term in profile.terms:
        df = sum(1 for c in cands if _term_hit(term, c.stems))
        weights[term] = 1.0 + math.log((n + 1) / (df + 1))
    return weights


def _weighted_overlap(terms: tuple[str, ...], stems: frozenset[str], weights: dict[str, float]) -> float:
    if not terms or not stems:
        return 0.0
    total = sum(weights[t] for t in terms)
    return sum(weights[t] for t in terms if _term_hit(t, stems)) / total if total else 0.0


def _relevance(profile: QuestionProfile, cand: _Cand, weights: dict[str, float]) -> tuple[float, dict[str, float]]:
    topic = _weighted_overlap(profile.terms, cand.stems, weights)
    block = _weighted_overlap(profile.terms, cand.block_stems, weights)
    context = _weighted_overlap(profile.terms, cand.context_stems, weights)
    entity = (
        sum(1 for e in profile.entities if e in cand.stems) / len(profile.entities) if profile.entities else 0.0
    )
    number = 0.0
    if profile.numbers and cand.facts:
        for wanted in profile.numbers:
            if any(match_numbers(wanted, f.number).kind != "no_match" for f in cand.facts):
                number = 1.0
                break
    year = 1.0 if profile.years and any(y in cand.claim.source_text for y in profile.years) else 0.0
    parts = {
        "topic": round(W_TOPIC * topic, 4),
        "block": round(W_BLOCK * block, 4),
        "context": round(W_CONTEXT * context, 4),
        "entity": round(W_ENTITY * entity, 4),
        "number": round(W_NUMBER * number, 4),
        "year": round(W_YEAR * year, 4),
    }
    return round(min(1.0, sum(parts.values())), 4), parts


# --- deduplication ---------------------------------------------------------------------------

def _number_signature(facts: list[NumericFact]) -> frozenset[tuple[str, str | None, float]]:
    return frozenset(
        (f.number.kind, f.number.unit, round(f.number.value, 4)) for f in _meaningful_facts(facts)
    )


def _claim_terms(cand: _Cand) -> frozenset[str]:
    return frozenset(_stem(t) for t in content_terms(cand.claim.source_text) if t not in _META)


def _same_assertion(a: _Cand, b: _Cand, max_gap_s: float = media_fusion.DEFAULT_MAX_GAP_S) -> bool:
    """The same figure about the same subject, or near-identical wording. Numbers must agree.

    A spoken and an on-screen statement are compared by ``media_fusion`` instead (time overlap, the same
    figure, the same subject): they are rarely worded alike, and a different figure is never "the same".
    """
    if " ".join(a.claim.source_text.lower().split()) == " ".join(b.claim.source_text.lower().split()):
        return True
    crossed = media_fusion.are_equivalent(a, b, max_gap_s=max_gap_s)
    if crossed is not None:
        return crossed
    na, nb = _number_signature(a.facts), _number_signature(b.facts)
    if bool(na) != bool(nb):
        return False
    if na and not (na & nb):
        return False
    ta, tb = a.terms, b.terms
    shared = len(ta & tb)
    if not shared:
        return False
    jaccard = shared / len(ta | tb)
    containment = shared / min(len(ta), len(tb))
    if na:
        return jaccard >= 0.34 or (containment >= 0.6 and shared >= 3)
    return jaccard >= 0.6 or (containment >= 0.8 and shared >= 4)


# --- ranking ---------------------------------------------------------------------------------

def _individual_score(profile: QuestionProfile, cand: _Cand) -> tuple[float, dict[str, float]]:
    text = cand.claim.source_text
    claim = cand.claim
    has_number = bool(_meaningful_facts(cand.facts))
    words = _CAPITALISED.findall(text)
    named = bool(claim.entities or claim.population) or len(words) > 1 or any(w.isupper() and len(w) > 1 for w in words)
    year = bool(_YEAR.search(text)) or bool(claim.timeframe)
    geography = bool(claim.geography) or bool(_GEOGRAPHY.search(text))
    attribution = bool(claim.attribution) or bool(_ATTRIBUTION.search(text))
    cues = len(_RESULT_CUES.findall(text)) + (2 if origin_claim(text) else 0)   # where something comes from reads as a result
    parts = {
        "relevance": R_RELEVANCE * cand.relevance if profile.topical else 0.0,
        "number": R_NUMBER if has_number else 0.0,
        "entity": R_ENTITY if named else 0.0,
        "year": R_YEAR if year else 0.0,
        "geography": R_GEOGRAPHY if geography else 0.0,
        "attribution": R_ATTRIBUTION if attribution else 0.0,
        "result": R_RESULT * (1.0 if cues >= 2 else 0.6 if cues == 1 else 0.0),
        "section": R_SECTION * SECTION_WEIGHT[cand.section_class],
    }
    parts = {key: round(value, 4) for key, value in parts.items()}
    return round(sum(parts.values()), 4), parts


def _support_keys(cands: list[_Cand]) -> list[str]:
    keys: list[str] = []
    for cand in cands:
        key = cand.section_class if cand.section_class != "unknown" else (cand.section or "unknown")
        if key not in keys:
            keys.append(key)
    return keys


def _claim_key(claim: AtomicClaim) -> str:
    return hashlib.sha1(" ".join(claim.source_text.lower().split()).encode("utf-8")).hexdigest()[:12]


def _scored(cand: _Cand) -> ScoredClaim:
    return ScoredClaim(
        text=cand.claim.source_text[:200], section=cand.section, score=cand.score, relevance=cand.relevance,
    )


def _record(trace: ClaimSelectionTrace, cand: _Cand, codes: list[str], rule: str | None, *, store: bool) -> None:
    for code in codes:
        trace.reason_counts[code] = trace.reason_counts.get(code, 0) + 1
    if store and len(trace.rejected) < MAX_RECORDED_REJECTIONS:
        trace.rejected.append(ClaimRejection(
            text=cand.claim.source_text[:120], section=cand.section, reason_codes=list(codes), rule=rule,
        ))


# --- the whole flow --------------------------------------------------------------------------

def select_question_guided_claims(
    content: ExtractedContent,
    question: str,
    segmenter,
    *,
    max_claims: int = DEFAULT_MAX_CLAIMS,
    min_score: float = DEFAULT_MIN_SCORE,
    min_relative_score: float = DEFAULT_MIN_RELATIVE_SCORE,
    max_gap_s: float = media_fusion.DEFAULT_MAX_GAP_S,
) -> ClaimSelection:
    """Pick up to ``max_claims`` strong claims that answer ``question``, from the whole content.

    Possibly fewer, possibly none: see the score floor in step 5.
    """
    max_claims = max(1, int(max_claims))
    min_score = max(0.0, float(min_score))
    min_relative_score = min(1.0, max(0.0, float(min_relative_score)))
    profile = question_profile(question)
    trace = ClaimSelectionTrace(
        question_intent=profile.intent,
        question_terms=list(profile.terms),
        question_topical=profile.topical,
        max_claims=max_claims,
    )
    warnings: list[str] = []
    cands = _candidates(content, segmenter, trace, warnings)
    if not cands:
        return ClaimSelection([], trace, warnings)
    if not profile.topical:
        trace.warnings.append("QUESTION_NOT_TOPICAL")

    # 1. Relevance to the question, over the whole document.
    weights = _idf_weights(profile, cands) if profile.topical else {}
    relevant: list[_Cand] = []
    for cand in cands:
        if profile.topical:
            cand.relevance, _ = _relevance(profile, cand, weights)
            if cand.relevance < MIN_QUESTION_RELEVANCE:
                trace.rejected_claim_count += 1
                _record(trace, cand, [LOW_QUESTION_RELEVANCE], "below_threshold", store=False)
                continue
        relevant.append(cand)

    # 2. Claim gate: only sentences that are about the question are worth the (more expensive) check.
    eligible: list[_Cand] = []
    for cand in relevant:
        verdict = cand.block_verdict or assess_claim(cand.claim.source_text, section=cand.section)
        if verdict.eligible:
            eligible.append(cand)
            continue
        trace.rejected_claim_count += 1
        _record(trace, cand, verdict.reason_codes, verdict.rule, store=True)

    # 3. Individual scores, then deduplicate. The best-scoring wording becomes the canonical claim.
    for cand in eligible:
        cand.score, cand.components = _individual_score(profile, cand)
        cand.terms = _claim_terms(cand)
    eligible.sort(key=lambda c: (-c.score, c.claim.char_start))
    if len(eligible) > MAX_DEDUP_POOL:
        trace.warnings.append(f"CLAIM_POOL_TRUNCATED:{len(eligible)}")
        eligible = eligible[:MAX_DEDUP_POOL]
    # Speech and on-screen statements that disagree on a figure are marked on both; they are never merged.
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
        # The assertion ranks by its strongest appearance, but is investigated as its best-formed
        # wording: a sentence with exactly one statistic carries a structured target the numeric
        # pipeline can localize, which "(95% CI 9 to 19, p < 0.01)" wording does not.
        best = cluster[0]
        canonical = max(cluster, key=lambda c: (c.claim.statistical_claim is not None, c.score))
        media_fusion.merge_members(canonical, cluster)
        if len({c.source for c in cluster if c.source in media_fusion.MEDIA_SOURCES}) > 1:
            trace.media_fused_count += 1
        canonical.score, canonical.components = best.score, dict(best.components)
        canonical.relevance = best.relevance
        canonical.merged = len(cluster) - 1
        canonical.support = _support_keys(cluster)
        for duplicate in cluster:
            if duplicate is not canonical:
                trace.deduplicated_claim_count += 1
                _record(trace, duplicate, [DUPLICATE_CLAIM], "same_assertion", store=True)
        ranked.append(canonical)

    # 4. Global rank. Repeated support across distinct sections is a bonus on the canonical claim.
    for cand in ranked:
        extra = min(max(len(cand.support) - 1, 0), 3)
        bonus = round(R_REPEAT * extra / 3, 4)
        cand.components["repeat_support"] = bonus
        cand.score = round(cand.score + bonus, 4)
    ranked.sort(key=lambda c: (-c.score, c.claim.char_start))
    trace.ranked_claim_count = len(ranked)

    # 5. The score floor, then the cap. "Up to N strong claims", never "fill N slots": a claim
    #    must clear BOTH an absolute minimum and a share of the best claim's score.
    top_score = ranked[0].score if ranked else 0.0
    # The absolute floor is set for a question with topic words. A question that can only localize
    # by an exact figure (or not at all) cannot earn the full relevance component, so the floor
    # is scaled by the share of the score that question can still earn (never to zero).
    attainable = 1.0 if profile.terms else (W_NUMBER if profile.topical else 0.0)
    absolute = min_score * (1.0 - R_RELEVANCE * (1.0 - attainable))
    floor = round(max(absolute, top_score * min_relative_score), 4)
    trace.min_score = min_score
    trace.min_relative_score = min_relative_score
    trace.selection_floor = floor
    strong = [cand for cand in ranked if cand.score >= floor]
    for cand in ranked:
        if cand.score < floor:
            trace.rejected_below_threshold_count += 1
            trace.below_threshold.append(_scored(cand))
            _record(trace, cand, [LOW_SELECTION_SCORE], "below_selection_floor", store=False)
    if ranked and not strong:
        trace.warnings.append("NO_CLAIM_ABOVE_SELECTION_FLOOR")
    chosen = strong[:max_claims]
    chosen.sort(key=lambda c: c.claim.char_start)        # report claims in reading order
    for cand in chosen:
        trace.selected.append(SelectedClaimTrace(
            claim_key=_claim_key(cand.claim),
            text=cand.claim.source_text[:300],
            char_start=cand.claim.char_start,
            char_end=cand.claim.char_end,
            section=cand.section,
            section_class=cand.section_class,
            score=cand.score,
            relevance=cand.relevance,
            support_sections=list(cand.support),
            duplicates_merged=cand.merged,
            components=dict(cand.components),
            **selected_trace_extras(content, cand, trace, max_gap_s),
        ))
        record_conflicts(trace, cand)
    trace.selected_claim_count = len(chosen)
    return ClaimSelection([c.claim for c in chosen], trace, warnings)


def record_conflicts(trace: ClaimSelectionTrace, cand: _Cand) -> None:
    """Put a selected claim's speech/screen disagreements on the trace (once each)."""
    for conflict in cand.conflicts:
        if conflict not in trace.media_conflicts and len(trace.media_conflicts) < 6:
            trace.media_conflicts.append(conflict)
