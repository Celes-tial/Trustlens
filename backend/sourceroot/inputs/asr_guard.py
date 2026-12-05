"""ASR reliability guard: which transcribed segments may become an investigation claim.

Speech recognition can produce fluent sentences nobody said (Whisper on music or noise does this
reliably: "Thank you for watching.", "Now it's starting to get dark."). If such a sentence becomes the
claim that is sent to evidence search, the product investigates something that does not exist. So
every segment is assessed *before* it can reach claim discovery::

    transcript segment -> assess_segments -> RELIABLE            -> claim discovery
                                           -> NUMBER_UNCERTAIN   -> claim discovery, but a claim that
                                                                    rests on the number is not searched
                                           -> excluded flags     -> kept in the trace, never investigated

Only signals the engine already produced are used (no invented confidence): the mean word
probability (``confidence``), the lowest number-word probability (``number_confidence``),
``no_speech_prob``, ``compression_ratio`` (Whisper's own repetition indicator), the detected-language
probability, and literal repetition in the text. A segment with none of those signals (another
engine, a hand-built fixture) is left unflagged: absence of evidence is not evidence of unreliability.

The thresholds are settings (``ASR_*``); the defaults are Whisper's own cut-offs, checked against the
validation clips in the Phase 4.1 report. They are conservative on purpose: wrongly excluding a
segment costs a missed claim that stays visible in the trace; wrongly keeping one costs a search for
a sentence nobody said.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from sourceroot.inputs.video_services import TranscriptSegment

# Categories (they follow the reason-code naming of the claim pipeline).
RELIABLE = "RELIABLE"
LOW_CONFIDENCE = "LOW_CONFIDENCE"
NOISE_LIKELY = "NOISE_LIKELY"
REPETITION_LOOP = "REPETITION_LOOP"
LANGUAGE_UNCERTAIN = "LANGUAGE_UNCERTAIN"
NUMBER_UNCERTAIN = "NUMBER_UNCERTAIN"

#: Flags that remove a segment from automatic claim discovery.
EXCLUDING_FLAGS = frozenset({LOW_CONFIDENCE, NOISE_LIKELY, REPETITION_LOOP, LANGUAGE_UNCERTAIN})

LOOP_COMPRESSION_RATIO = 2.4       # Whisper's own repetition-loop threshold
CONFIDENT = 0.8                    # a segment this sure is not flagged for a low-grade doubt alone
NOISE_MAX_CONFIDENCE = 0.7         # "probably not speech" only matters when the words are also shaky
MIN_LOOP_REPEATS = 3               # the same line this many times across a transcript
NAME_LOW_CONFIDENCE = 0.5          # a capitalised mid-sentence word heard below this is counted, not blocked on
_NGRAM_RUN = 4                     # an n-gram repeated back to back this many times inside a segment


@dataclass(frozen=True)
class GuardThresholds:
    min_confidence: float = 0.5
    min_number_confidence: float = 0.6
    noise_no_speech_prob: float = 0.6
    min_language_probability: float = 0.5

    @classmethod
    def from_settings(cls, settings: Any) -> GuardThresholds:
        return cls(
            min_confidence=float(getattr(settings, "asr_min_confidence", cls.min_confidence)),
            min_number_confidence=float(getattr(settings, "asr_min_number_confidence", cls.min_number_confidence)),
            noise_no_speech_prob=float(getattr(settings, "asr_noise_no_speech_prob", cls.noise_no_speech_prob)),
            min_language_probability=float(
                getattr(settings, "asr_min_language_probability", cls.min_language_probability)),
        )


@dataclass
class GuardSummary:
    total: int = 0
    reliable: int = 0                  # usable for claim discovery (NUMBER_UNCERTAIN segments count here)
    excluded: int = 0
    number_uncertain: int = 0
    name_uncertain: int = 0            # informational only: names/places are recorded, never blocked on
    flag_counts: dict[str, int] = field(default_factory=dict)
    language_probability: float | None = None
    language_uncertain: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "segment_count": self.total,
            "reliable_segment_count": self.reliable,
            "excluded_segment_count": self.excluded,
            "number_uncertain_count": self.number_uncertain,
            "name_uncertain_count": self.name_uncertain,
            "flags": dict(sorted(self.flag_counts.items())),
            "language_probability": self.language_probability,
            "language_uncertain": self.language_uncertain,
        }


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", str(text).lower(), flags=re.UNICODE)


def has_ngram_loop(text: str) -> bool:
    """The same phrase repeated back to back (``thank you thank you thank you thank you``).

    Either a 1-6 word phrase four times in a row, or one whole sentence three times in the segment.
    """
    sentences = [" ".join(_tokens(part)) for part in re.split(r"[.!?]+", str(text))]
    sentences = [s for s in sentences if len(s.split()) >= 2]
    if sentences and max(Counter(sentences).values()) >= MIN_LOOP_REPEATS:
        return True
    tokens = _tokens(text)
    for n in range(1, 7):
        needed = _NGRAM_RUN + 1 if n == 1 else _NGRAM_RUN
        if len(tokens) < n * needed:
            continue
        for start in range(0, len(tokens) - n * needed + 1):
            gram = tokens[start:start + n]
            if all(tokens[start + k * n:start + (k + 1) * n] == gram for k in range(1, needed)):
                return True
    return False


def is_excluded(segment: TranscriptSegment) -> bool:
    return any(flag in EXCLUDING_FLAGS for flag in segment.asr_flags)


def is_number_uncertain(segment: TranscriptSegment) -> bool:
    return NUMBER_UNCERTAIN in segment.asr_flags


def flags_for(
    segment: TranscriptSegment, *, language_probability: float | None, thresholds: GuardThresholds,
    repeated_line: bool = False,
) -> list[str]:
    """The deterministic flags of one segment, sorted. Empty means reliable."""
    flags: set[str] = set()
    confidence = segment.confidence
    shaky = confidence is None or confidence < CONFIDENT

    if confidence is not None and confidence < thresholds.min_confidence:
        flags.add(LOW_CONFIDENCE)
    if (
        segment.no_speech_prob is not None and segment.no_speech_prob > thresholds.noise_no_speech_prob
        and (confidence is None or confidence < NOISE_MAX_CONFIDENCE)
    ):
        flags.add(NOISE_LIKELY)
    if (
        (segment.compression_ratio is not None and segment.compression_ratio > LOOP_COMPRESSION_RATIO and shaky)
        or has_ngram_loop(segment.text)
        or (repeated_line and shaky)
    ):
        flags.add(REPETITION_LOOP)
    if (
        language_probability is not None and language_probability < thresholds.min_language_probability and shaky
    ):
        flags.add(LANGUAGE_UNCERTAIN)
    if segment.number_confidence is not None and segment.number_confidence < thresholds.min_number_confidence:
        flags.add(NUMBER_UNCERTAIN)
    return sorted(flags)


def assess_segments(
    segments: list[TranscriptSegment], *, language_probability: float | None = None,
    thresholds: GuardThresholds | None = None,
) -> tuple[list[TranscriptSegment], GuardSummary]:
    """Flag every segment (a copy; the input is untouched) and summarise. Nothing is dropped."""
    th = thresholds or GuardThresholds()
    keys = [" ".join(_tokens(seg.text)) for seg in segments]
    counts = Counter(key for key in keys if len(key.split()) >= 2)

    out: list[TranscriptSegment] = []
    summary = GuardSummary(language_probability=language_probability)
    for seg, key in zip(segments, keys):
        repeated = bool(key) and counts.get(key, 0) >= MIN_LOOP_REPEATS
        flags = flags_for(seg, language_probability=language_probability, thresholds=th, repeated_line=repeated)
        # An empty list is the default and means "reliable (or not assessable)": only real flags are
        # written, so an engine's own fields are all a clean segment's record carries.
        out.append(seg.model_copy(update={"asr_flags": flags}) if flags else seg)
        summary.total += 1
        for flag in flags:
            summary.flag_counts[flag] = summary.flag_counts.get(flag, 0) + 1
        if any(flag in EXCLUDING_FLAGS for flag in flags):
            summary.excluded += 1
        else:
            summary.reliable += 1
        if NUMBER_UNCERTAIN in flags:
            summary.number_uncertain += 1
        if seg.name_confidence is not None and seg.name_confidence < NAME_LOW_CONFIDENCE:
            summary.name_uncertain += 1
    summary.language_uncertain = (
        language_probability is not None and language_probability < th.min_language_probability
    )
    return out, summary


def usable_segments(segments: list[TranscriptSegment]) -> list[TranscriptSegment]:
    """The segments that may feed claim discovery."""
    return [seg for seg in segments if not is_excluded(seg)]
