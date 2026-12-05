"""On-screen text: from per-frame OCR readings to timed, reliability-checked text segments.

    frame readings (lines, confidences, boxes)
      -> text blocks            lines that clearly belong together are joined (geometry says so)
      -> temporal tracks        the same caption on several frames becomes ONE segment (first/last seen)
      -> cleanup                whitespace only; the engine's words are never changed
      -> reliability guard      OCR_RELIABLE | OCR_LOW_CONFIDENCE | OCR_GARBAGE | OCR_UNSTABLE | OCR_OVERLAY,
                                plus OCR_NUMBER_UNCERTAIN (blocks numeric claims only)

The rules are the same in spirit as ``asr_guard``: use only signals the engine really reported, never turn a
doubtful reading into a claim, never delete one from the trace. A segment the guard distrusts is kept in
``metadata["ocr_segments"]`` with its flags; only trusted text reaches claim discovery.

Nothing here rewrites what the screen said. A number is never "fixed", a name is never corrected from
outside knowledge, and a missing word is never filled in. The engine's own text for the most common
reading of a caption is what is kept, and the other readings stay in ``variants``.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Literal

from pydantic import BaseModel, Field

from sourceroot.config import Settings
from sourceroot.inputs.image_services import OCRLine, OCRResult

OCR_RELIABLE = "OCR_RELIABLE"
OCR_LOW_CONFIDENCE = "OCR_LOW_CONFIDENCE"
OCR_GARBAGE = "OCR_GARBAGE"
OCR_UNSTABLE = "OCR_UNSTABLE"
OCR_OVERLAY = "OCR_OVERLAY"                  # a platform watermark or account handle, not a statement
OCR_NUMBER_UNCERTAIN = "OCR_NUMBER_UNCERTAIN"
# Flags that keep a segment out of claim text. OCR_NUMBER_UNCERTAIN only blocks claims that rest on a number.
OCR_EXCLUDING_FLAGS = frozenset({OCR_LOW_CONFIDENCE, OCR_GARBAGE, OCR_UNSTABLE, OCR_OVERLAY})
LOW_OCR_NUMBER_CONFIDENCE = "LOW_OCR_NUMBER_CONFIDENCE"

MAX_SEEN_STAMPS = 32
_MAX_MISSED = 1                              # a caption may drop out of one reading (an OCR miss) and stay one segment
_DIGIT = re.compile(r"\d")
_ALNUM = re.compile(r"[^\W_]", re.UNICODE)
_SENTENCE_END = re.compile(r"[.!?…:][\"')\]]*$")
_SPELLED_NUMBER = re.compile(
    r"^(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
    r"seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|"
    r"billion|trillion|dozen)$",
    re.IGNORECASE,
)
_VOWELS = frozenset("aeiouyàáâäãåæèéêëìíîïòóôöõøùúûüýœ")
_OVERLAY = re.compile(
    r"^(?:@[\w.]+|tiktok|instagram|reels?|youtube|shorts|facebook|twitter|follow(?:\s+(?:me|us))?|subscribe|"
    r"like|share|comment|link\s+in\s+bio|[\W_])+$",
    re.IGNORECASE,
)


# --- the models (stored with the investigation; internal only) ---------------------------------------------

class OcrSegment(BaseModel):
    """One piece of on-screen text and the stretch of the video it was seen in."""

    index: int
    start_seconds: float | None = None       # first seen
    end_seconds: float | None = None         # last seen
    text: str                                # the canonical reading, whitespace-normalised
    raw_text: str | None = None              # what the engine said, when that differs from `text`
    confidence: float | None = None          # mean engine confidence over its readings; None if it gave none
    number_confidence: float | None = None   # lowest engine confidence among words holding a number
    name_confidence: float | None = None     # lowest among capitalised words (recorded only)
    observation_count: int = 1
    frame_indices: list[int] = Field(default_factory=list)
    seen_at: list[float] = Field(default_factory=list)
    variants: list[str] = Field(default_factory=list)      # other readings of the same caption (empty = stable)
    box: list[float] | None = None           # [x0, y0, x1, y1] of the canonical reading, when the engine gave boxes
    provider: str = "unknown"
    source: Literal["ocr"] = "ocr"
    flags: list[str] = Field(default_factory=list)


@dataclass
class OcrObservation:
    """What the engine read on one frame (or on the one image)."""

    frame_index: int
    timestamp_s: float | None
    lines: list[OCRLine]
    provider: str = "unknown"
    reused: bool = False                      # an unchanged frame: the earlier reading was carried over
    ocr_ms: float | None = None


@dataclass(frozen=True)
class OcrThresholds:
    min_confidence: float = 0.6
    min_number_confidence: float = 0.8
    merge_similarity: float = 0.85

    @classmethod
    def from_settings(cls, settings: Settings) -> "OcrThresholds":
        return cls(
            min_confidence=float(getattr(settings, "ocr_min_confidence", cls.min_confidence)),
            min_number_confidence=float(getattr(settings, "ocr_min_number_confidence", cls.min_number_confidence)),
            merge_similarity=float(getattr(settings, "ocr_merge_similarity", cls.merge_similarity)),
        )


@dataclass
class OcrSummary:
    observations: int = 0                     # readings that found text
    segments: int = 0
    reliable: int = 0
    excluded: int = 0
    number_uncertain: int = 0
    flag_counts: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "observation_count": self.observations,
            "segment_count": self.segments,
            "reliable_segment_count": self.reliable,
            "excluded_segment_count": self.excluded,
            "number_uncertain_count": self.number_uncertain,
            "flags": dict(self.flag_counts),
        }


# --- results to lines --------------------------------------------------------------------------------------

def result_lines(result: OCRResult) -> list[OCRLine]:
    """The engine's lines. A service that returned only ``text`` gets one line per text line.

    With no per-line data the result's own confidence (if it gave one) is all the signal there is, so each
    line carries it; with none, the lines carry none and nothing is flagged for want of a number.
    """
    if result.lines:
        return list(result.lines)
    return [
        OCRLine(text=" ".join(raw.split()), confidence=result.confidence)
        for raw in (result.text or "").splitlines() if raw.strip()
    ]


# --- geometry: which lines are one block of text -----------------------------------------------------------

def _extent(box: list[list[float]] | None) -> tuple[float, float, float, float] | None:
    if not box:
        return None
    xs, ys = [p[0] for p in box], [p[1] for p in box]
    return min(xs), min(ys), max(xs), max(ys)


def _same_block(a: OCRLine, b: OCRLine) -> bool:
    """Vertically stacked, alike in size, horizontally overlapping, and the first does not end a sentence."""
    ea, eb = _extent(a.box), _extent(b.box)
    if ea is None or eb is None or _SENTENCE_END.search(a.text.strip()):
        return False
    ha, hb = ea[3] - ea[1], eb[3] - eb[1]
    if ha <= 0 or hb <= 0 or max(ha, hb) / min(ha, hb) > 1.6:
        return False
    gap = eb[1] - ea[3]
    if gap > 0.9 * (ha + hb) / 2 or gap < -0.5 * min(ha, hb):
        return False
    overlap = min(ea[2], eb[2]) - max(ea[0], eb[0])
    return overlap >= 0.5 * min(ea[2] - ea[0], eb[2] - eb[0])


@dataclass
class _Block:
    text: str
    raw_lines: list[str]
    confidence: float | None
    number_confidence: float | None
    name_confidence: float | None
    box: list[float] | None


def _is_number_word(text: str) -> bool:
    return bool(_DIGIT.search(text)) or bool(_SPELLED_NUMBER.match(text.strip(".,;:!?'\"()")))


def _is_name_word(text: str, first: bool) -> bool:
    """A capitalised word inside a line. In an all-capitals caption nothing marks a name, so nothing is one."""
    bare = text.strip(".,;:!?'\"()")
    return not first and len(bare) >= 3 and bare[:1].isupper() and not bare.isupper()


def blocks_from_lines(lines: list[OCRLine]) -> list[_Block]:
    """Group stacked lines into text blocks. Without boxes nothing is joined: a line is a block."""
    groups: list[list[OCRLine]] = []
    for line in lines:
        if not line.text.strip():
            continue
        if groups and _same_block(groups[-1][-1], line):
            groups[-1].append(line)
        else:
            groups.append([line])
    out: list[_Block] = []
    for group in groups:
        text = " ".join(" ".join(line.text.split()) for line in group)
        total = weight = 0.0
        for line in group:
            if line.confidence is not None:
                span = max(len(line.text), 1)
                total += line.confidence * span
                weight += span
        number_scores: list[float] = []
        name_scores: list[float] = []
        for line in group:
            if line.words:
                for position, word in enumerate(line.words):
                    if word.confidence is None:
                        continue
                    if _is_number_word(word.text):
                        number_scores.append(word.confidence)
                    if _is_name_word(word.text, position == 0 and line is group[0]):
                        name_scores.append(word.confidence)
            elif line.confidence is not None and any(_is_number_word(token) for token in line.text.split()):
                number_scores.append(line.confidence)          # no word detail: the line's own score is the signal
        extents = [e for e in (_extent(line.box) for line in group) if e is not None]
        box = (
            [min(e[0] for e in extents), min(e[1] for e in extents), max(e[2] for e in extents), max(e[3] for e in extents)]
            if len(extents) == len(group) else None
        )
        out.append(_Block(
            text=text,
            raw_lines=[" ".join(line.text.split()) for line in group],
            confidence=round(total / weight, 4) if weight else None,
            number_confidence=min(number_scores) if number_scores else None,
            name_confidence=min(name_scores) if name_scores else None,
            box=box,
        ))
    return out


# --- comparing readings ------------------------------------------------------------------------------------

def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower(), flags=re.UNICODE)


def _is_figure(token: str) -> bool:
    """A figure ("500", "70", "2b"), not a word with a misread letter ("fl00ds": a third of it is digits)."""
    digits = sum(1 for c in token if c.isdigit())
    return digits > 0 and digits / len(token) >= 0.5


def _digit_tokens(text: str) -> list[str]:
    return sorted(t for t in _tokens(text) if _is_figure(t))


def _same_caption(a: str, b: str, threshold: float) -> tuple[bool, bool]:
    """``(same caption, its numbers disagree)``. Prefix growth (a caption typed out word by word) is the same."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False, False
    if ta == tb:
        return True, False
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if long_[: len(short)] == short:
        return True, False
    ratio = SequenceMatcher(None, " ".join(ta), " ".join(tb), autojunk=False).ratio()
    if _digit_tokens(a) == _digit_tokens(b):
        return ratio >= threshold, False
    # A different figure on otherwise near-identical text ("500 DEAD" / "50 DEAD") is the same caption read
    # inconsistently, or a changing counter. Either way it must not be trusted: it joins the track, unstable.
    non_a = [t for t in ta if not _is_figure(t)]
    non_b = [t for t in tb if not _is_figure(t)]
    return (non_a == non_b and ratio >= 0.7), True


# --- garbage and overlays ----------------------------------------------------------------------------------

def garbage_reason(text: str) -> str | None:
    """Why this is not text a person wrote, by fixed rules; ``None`` when it could be."""
    squeezed = "".join(text.split())
    alnum = [c for c in squeezed if _ALNUM.match(c)]
    if not alnum:
        return "no_alphanumeric"
    if len(alnum) < 3:
        return "too_short"
    if len(alnum) / max(len(squeezed), 1) < 0.5:
        return "mostly_symbols"
    if re.search(r"(.)\1{4,}", squeezed):
        return "repeated_characters"
    words = [t for t in re.findall(r"\S+", text) if _ALNUM.search(t)]
    if re.search(r"[^\w\s]{4,}", text) and len(words) < 3:
        return "repeated_punctuation"
    if words and sum(1 for w in words if len(re.sub(r"[^\w]", "", w)) == 1) / len(words) >= 0.6 and len(words) >= 3:
        return "fragmented"
    for word in words:
        bare = re.sub(r"[^A-Za-z]", "", word)
        if len(bare) >= 7 and not any(c.lower() in _VOWELS for c in bare):
            return "impossible_letters"
        if len(bare) >= 5 and sum(1 for x, y in zip(bare, bare[1:]) if x.islower() != y.islower()) >= 4:
            return "mixed_case_noise"
    return None


def is_overlay(text: str) -> bool:
    """A watermark or an account handle: only platform words, handles and punctuation, with some real word."""
    cleaned = " ".join(text.split())
    return bool(_ALNUM.search(cleaned)) and bool(_OVERLAY.match(cleaned))


# --- tracks to segments ------------------------------------------------------------------------------------

@dataclass
class _Reading:
    obs_index: int
    frame_index: int
    timestamp_s: float | None
    block: _Block


@dataclass
class _Track:
    readings: list[_Reading] = field(default_factory=list)
    last_obs: int = -1
    unstable_digits: bool = False


def _canonical(readings: list[_Reading]) -> tuple[_Reading, list[str]]:
    """The most common reading (the longest wins a caption that grew); the other readings, for the trace."""
    keys = [" ".join(_tokens(r.block.text)) for r in readings]
    longest = max(keys, key=lambda k: len(k.split()))
    if all(longest.split()[: len(k.split())] == k.split() for k in keys):
        chosen = next(r for r, k in zip(readings, keys) if k == longest)              # a caption typed out in steps
        return chosen, []
    counts = Counter(keys)
    best_key = max(counts, key=lambda k: (counts[k], max(
        (r.block.confidence or 0.0) for r, kk in zip(readings, keys) if kk == k
    ), -keys.index(k)))
    chosen = next(r for r, k in zip(readings, keys) if k == best_key)
    seen: list[str] = []
    for r, k in zip(readings, keys):
        if k != best_key and r.block.text not in seen:
            seen.append(r.block.text)
    return chosen, seen


def assess_segment(
    segment: OcrSegment, *, unstable: bool, thresholds: OcrThresholds,
) -> OcrSegment:
    """Flag what the guard distrusts. A segment with no usable signal is never flagged for want of one."""
    flags: list[str] = []
    if garbage_reason(segment.text) is not None:
        flags.append(OCR_GARBAGE)
    if is_overlay(segment.text):
        flags.append(OCR_OVERLAY)
    if segment.confidence is not None and segment.confidence < thresholds.min_confidence:
        flags.append(OCR_LOW_CONFIDENCE)
    if unstable:
        flags.append(OCR_UNSTABLE)
    has_number = any(_is_number_word(token) for token in segment.text.split())
    if (
        has_number and segment.number_confidence is not None
        and segment.number_confidence < thresholds.min_number_confidence
    ):
        flags.append(OCR_NUMBER_UNCERTAIN)
    return segment.model_copy(update={"flags": flags}) if flags else segment


def build_segments(
    observations: list[OcrObservation], *, thresholds: OcrThresholds | None = None,
) -> tuple[list[OcrSegment], OcrSummary]:
    """Readings in frame order to segments. One caption on many frames is one segment."""
    limits = thresholds or OcrThresholds()
    tracks: list[_Track] = []
    summary = OcrSummary()
    for obs_index, observation in enumerate(observations):
        blocks = blocks_from_lines(observation.lines)
        if blocks:
            summary.observations += 1
        claimed: set[int] = set()
        for block in blocks:
            match: _Track | None = None
            digits_differ = False
            for track in tracks:
                if id(track) in claimed or obs_index - track.last_obs > _MAX_MISSED + 1:
                    continue
                same, differ = _same_caption(track.readings[-1].block.text, block.text, limits.merge_similarity)
                if same:
                    match, digits_differ = track, differ
                    break
            if match is None:
                match = _Track()
                tracks.append(match)
            claimed.add(id(match))
            match.readings.append(_Reading(obs_index, observation.frame_index, observation.timestamp_s, block))
            match.last_obs = obs_index
            match.unstable_digits = match.unstable_digits or digits_differ
    segments: list[OcrSegment] = []
    provider = next((o.provider for o in observations if o.provider), "unknown")
    for track in tracks:
        chosen, variants = _canonical(track.readings)
        stamps = [r.timestamp_s for r in track.readings if r.timestamp_s is not None]
        confidences = [r.block.confidence for r in track.readings if r.block.confidence is not None]
        number_scores = [r.block.number_confidence for r in track.readings if r.block.number_confidence is not None]
        name_scores = [r.block.name_confidence for r in track.readings if r.block.name_confidence is not None]
        text = chosen.block.text
        counts = Counter(" ".join(_tokens(r.block.text)) for r in track.readings)
        distinct = len(counts)
        instability = track.unstable_digits or (
            len(track.readings) >= 3 and distinct >= 3 and max(counts.values()) / len(track.readings) < 0.5
        )
        segment = OcrSegment(
            index=0,
            start_seconds=min(stamps) if stamps else None,
            end_seconds=max(stamps) if stamps else None,
            text=text,
            raw_text="\n".join(chosen.block.raw_lines) if len(chosen.block.raw_lines) > 1 else None,
            confidence=round(sum(confidences) / len(confidences), 4) if confidences else None,
            number_confidence=min(number_scores) if number_scores else None,
            name_confidence=min(name_scores) if name_scores else None,
            observation_count=len(track.readings),
            frame_indices=[r.frame_index for r in track.readings],
            seen_at=[round(s, 3) for s in stamps][:MAX_SEEN_STAMPS],
            variants=variants[:4],
            box=chosen.block.box,
            provider=provider,
        )
        segments.append(assess_segment(segment, unstable=instability, thresholds=limits))
    segments.sort(key=lambda s: (s.start_seconds if s.start_seconds is not None else -1.0,
                                 s.box[1] if s.box else 0.0))
    segments = [s.model_copy(update={"index": i}) for i, s in enumerate(segments)]
    summary.segments = len(segments)
    for segment in segments:
        if OCR_EXCLUDING_FLAGS & set(segment.flags):
            summary.excluded += 1
        else:
            summary.reliable += 1
        if OCR_NUMBER_UNCERTAIN in segment.flags:
            summary.number_uncertain += 1
        for flag in segment.flags:
            summary.flag_counts[flag] = summary.flag_counts.get(flag, 0) + 1
    return segments, summary


# --- using the segments -------------------------------------------------------------------------------------

def is_excluded(segment: OcrSegment | dict) -> bool:
    flags = segment.flags if isinstance(segment, OcrSegment) else (segment.get("flags") or [])
    return bool(OCR_EXCLUDING_FLAGS & set(flags))


def usable_segments(segments: list[OcrSegment]) -> list[OcrSegment]:
    return [s for s in segments if not is_excluded(s)]


def claim_text(segments: list[OcrSegment]) -> str:
    """The on-screen text that may reach claim discovery: trusted segments only, one per line, in time order."""
    lines: list[str] = []
    for segment in usable_segments(segments):
        if segment.text and segment.text not in lines:
            lines.append(segment.text)
    return "\n".join(lines)


__all__ = [
    "LOW_OCR_NUMBER_CONFIDENCE", "OCR_EXCLUDING_FLAGS", "OCR_GARBAGE", "OCR_LOW_CONFIDENCE", "OCR_NUMBER_UNCERTAIN",
    "OCR_OVERLAY", "OCR_RELIABLE", "OCR_UNSTABLE", "OcrObservation", "OcrSegment", "OcrSummary", "OcrThresholds",
    "assess_segment", "blocks_from_lines", "build_segments", "claim_text", "garbage_reason", "is_excluded",
    "is_overlay", "result_lines", "usable_segments",
]
