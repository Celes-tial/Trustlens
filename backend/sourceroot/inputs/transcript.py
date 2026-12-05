"""Transcript cleanup and the unified speech/on-screen-text timeline.

Cleanup is conservative on purpose. A transcript is evidence of what a recording appears to say, and
the claim we later investigate is quoted from it, so this module only does things that cannot change
what a person is saying:

* collapse whitespace;
* drop segments that hold no speech (empty, punctuation only, ``[Music]``, an engine's own
  no-speech guess when it is also unsure of the words);
* remove non-lexical fillers (``um``, ``uh``, ``hmm``) and immediate stutter repeats of a function word;
* drop a segment that repeats the previous one word for word.

It never paraphrases, reorders, "corrects" a number or a name, or fills a gap. A segment whose words
were changed keeps the engine's original in ``raw_text``. Timestamps are never touched except that a
dropped segment's span simply disappears.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sourceroot.inputs.video_services import TranscriptSegment

# --- thresholds (Whisper's own "this window is probably silence" rule) -----------------------------------
NO_SPEECH_PROB = 0.6
NOISE_CONFIDENCE = 0.37          # exp(-1.0), Whisper's default log-prob threshold
LOW_CONFIDENCE = 0.5             # below this a segment is flagged as poorly heard
ADJACENT_GAP_S = 2.5             # a repeat further apart than this is a new utterance
# Flags that exclude a segment from claim discovery (see ``asr_guard.EXCLUDING_FLAGS``).
_GUARD_FLAGS = frozenset({"LOW_CONFIDENCE", "NOISE_LIKELY", "REPETITION_LOOP", "LANGUAGE_UNCERTAIN"})

_FILLER = re.compile(r"(?<![\w'-])(?:um+|uh+|uhm+|erm+|hmm+|hm+|mm+|mhm)(?![\w'-])[,.]?\s*", re.IGNORECASE)
_STUTTER_WORDS = frozenset({
    "the", "a", "an", "and", "to", "of", "in", "i", "we", "it", "is", "but", "that's", "it's", "i'm",
})
_SOUND_TAG = re.compile(r"^\s*[\[(♪*].*[\])♪*]\s*$")
_ALNUM = re.compile(r"[^\W_]", re.UNICODE)
_SENTENCE_END = re.compile(r"[.!?…][\"')\]]*$")


@dataclass
class CleanupReport:
    segments: list[TranscriptSegment]
    dropped_empty: int = 0
    dropped_noise: int = 0
    dropped_duplicates: int = 0
    edited: int = 0                      # segments whose words (not just spacing) changed
    flagged: int = 0                     # segments kept untouched because the ASR guard distrusts them
    low_confidence: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.dropped_empty or self.dropped_noise or self.dropped_duplicates or self.edited)


def _normalize_spaces(text: str) -> str:
    return " ".join(str(text or "").split())


def _tidy_punctuation(text: str) -> str:
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"([,;:])\s*([.!?])", r"\2", text)
    text = re.sub(r"^[,;:]\s*", "", text)
    text = re.sub(r"([,;:])\s*\1+", r"\1", text)
    return _normalize_spaces(text)


def _strip_fillers(text: str) -> str:
    return _tidy_punctuation(_FILLER.sub(" ", text))


def _collapse_stutters(text: str) -> str:
    """``the the flood`` -> ``the flood``. Only function words, and only immediate repeats."""
    words = text.split()
    out: list[str] = []
    for word in words:
        bare = re.sub(r"^\W+|\W+$", "", word).lower()
        if out and bare and bare in _STUTTER_WORDS:
            previous = re.sub(r"^\W+|\W+$", "", out[-1]).lower()
            if previous == bare and out[-1][-1:].isalnum():      # no punctuation between them
                continue
        out.append(word)
    return " ".join(out)


def _key(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.lower(), flags=re.UNICODE))


def clean_segments(segments: list[TranscriptSegment]) -> CleanupReport:
    report = CleanupReport(segments=[])
    kept: list[TranscriptSegment] = []
    previous_key = ""
    previous_end: float | None = None
    for seg in segments:
        original = seg.text or ""
        spaced = _normalize_spaces(original)
        if not spaced or not _ALNUM.search(spaced) or _SOUND_TAG.match(spaced):
            report.dropped_empty += 1
            continue
        if any(flag in _GUARD_FLAGS for flag in seg.asr_flags):
            # The reliability guard distrusts this segment. It is kept exactly as heard, for the trace
            # (and never edited, deduplicated or dropped), and the adapter keeps it out of the claim text.
            report.flagged += 1
            if seg.confidence is not None and seg.confidence < LOW_CONFIDENCE:
                report.low_confidence += 1
            kept.append(seg)
            previous_key, previous_end = "", None
            continue
        if (
            seg.no_speech_prob is not None and seg.confidence is not None
            and seg.no_speech_prob > NO_SPEECH_PROB and seg.confidence < NOISE_CONFIDENCE
        ):
            report.dropped_noise += 1
            continue
        text = _collapse_stutters(_strip_fillers(spaced))
        if text and text[0].islower() and spaced[0].isupper():
            text = text[0].upper() + text[1:]           # "Um, more than" -> "More than": only the case of a letter
        if not text or not _ALNUM.search(text):
            report.dropped_empty += 1
            continue
        key = _key(text)
        if (
            key and key == previous_key and previous_end is not None
            and seg.start_seconds - previous_end <= ADJACENT_GAP_S
        ):
            report.dropped_duplicates += 1
            continue
        updates: dict[str, Any] = {}
        if text != original:
            updates["text"] = text
            if _key(text) != _key(original) or text != spaced:
                updates["raw_text"] = seg.raw_text or original
                report.edited += 1
        out = seg.model_copy(update=updates) if updates else seg
        if seg.confidence is not None and seg.confidence < LOW_CONFIDENCE:
            report.low_confidence += 1
        kept.append(out)
        previous_key, previous_end = key, seg.end_seconds
    report.segments = kept
    if report.dropped_noise:
        report.warnings.append(f"{report.dropped_noise} segment(s) dropped as non-speech noise")
    if report.dropped_duplicates:
        report.warnings.append(f"{report.dropped_duplicates} repeated segment(s) dropped")
    return report


def compose_text(segments: list[TranscriptSegment]) -> str:
    """One line per finished sentence run; a segment that stops mid-sentence continues on the same line.

    The claim pipeline reads line by line and uses neighbouring lines as context, so a spoken
    "Flooding hit Nepal." / "Five hundred died." arrives as two adjacent lines with their own timings.
    """
    out = ""
    for seg in segments:
        text = _normalize_spaces(seg.text)
        if not text:
            continue
        if not out:
            out = text
        elif _SENTENCE_END.search(out.rsplit("\n", 1)[-1]):
            out = f"{out}\n{text}"
        else:
            out = f"{out} {text}"
    return out


def weighted_confidence(segments: list[TranscriptSegment]) -> float | None:
    """Duration-weighted mean of the engine's segment confidences. ``None`` when it reported none."""
    total = weight = 0.0
    for seg in segments:
        if seg.confidence is None:
            continue
        span = max(seg.end_seconds - seg.start_seconds, 0.2)
        total += seg.confidence * span
        weight += span
    return round(total / weight, 4) if weight else None


# --- the unified timeline (speech + on-screen text) --------------------------------------------------------

def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", str(text).lower(), flags=re.UNICODE)


def same_words(a: str, b: str) -> bool:
    """True when ``a`` and ``b`` say the same thing: one contains the other, or they overlap almost fully."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    ja, jb = " ".join(ta), " ".join(tb)
    if ja in jb or jb in ja:
        return True
    sa, sb = set(ta), set(tb)
    return len(sa & sb) / max(1, min(len(sa), len(sb))) >= 0.85 and min(len(sa), len(sb)) >= 3


def unify_media_segments(
    transcript_segments: list[TranscriptSegment], ocr_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Speech and on-screen text on one timeline, each entry tagged with its ``source``.

    An on-screen line that repeats something that is spoken is marked ``duplicate_of`` (the index of the
    speech entry) instead of being offered as a second, independent claim. This is a literal
    word-overlap check, not semantic matching; see docs in the Phase 4 report for the follow-up.
    """
    entries: list[dict[str, Any]] = []
    for seg in transcript_segments:
        entries.append({
            "source": "speech",
            "start_seconds": seg.start_seconds,
            "end_seconds": seg.end_seconds,
            "text": seg.text,
            "confidence": seg.confidence,
            "language": seg.language,
            "duplicate_of": None,
            **({"asr_flags": list(seg.asr_flags)} if seg.asr_flags else {}),
        })
    speech_count = len(entries)
    seen_screen: list[int] = []
    for row in ocr_rows:
        stamp = row.get("timestamp_s")
        for line in str(row.get("text") or "").splitlines():
            line = _normalize_spaces(line)
            if not line:
                continue
            duplicate: int | None = None
            for idx in range(speech_count):
                if same_words(line, entries[idx]["text"]):
                    duplicate = idx
                    break
            if duplicate is None:
                for idx in seen_screen:
                    if same_words(line, entries[idx]["text"]):
                        duplicate = idx
                        break
            entries.append({
                "source": "ocr",
                "start_seconds": stamp if isinstance(stamp, (int, float)) else None,
                "end_seconds": None,
                "text": line,
                "confidence": row.get("confidence"),
                "language": None,
                "duplicate_of": duplicate,
            })
            if duplicate is None:
                seen_screen.append(len(entries) - 1)
    return entries
