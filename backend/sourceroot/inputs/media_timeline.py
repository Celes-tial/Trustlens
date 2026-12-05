"""One timeline for everything a video says or shows.

Each entry keeps WHERE it came from (``source``), WHEN it was said or shown, and the signals that
source reported. Nothing is merged here: a caption that repeats the speech is marked ``duplicate_of``
and both entries stay. Deciding what is one claim and what is two is the fusion step
(``pipeline/media_fusion.py``), and it works from these entries, not from a flattened blob of text.

Sources are open-ended on purpose. Speech and on-screen text exist today; a platform caption, a post
title or a description would be added as further entries with their own ``source``, by whoever reads
them, without changing anything downstream.
"""

from __future__ import annotations

from typing import Any

from sourceroot.inputs.ocr_text import OcrSegment
from sourceroot.inputs.transcript import TranscriptSegment, same_words

SOURCE_SPEECH = "speech"
SOURCE_OCR = "ocr"
# Reserved for later sources (not produced today): a platform caption, a post title, a description.
SOURCE_CAPTION = "caption"
SOURCE_TITLE = "title"
SOURCE_DESCRIPTION = "description"
MEDIA_SOURCES = (SOURCE_SPEECH, SOURCE_OCR, SOURCE_CAPTION, SOURCE_TITLE, SOURCE_DESCRIPTION)


def timeline_entry(
    source: str, text: str, *, start_seconds: float | None = None, end_seconds: float | None = None,
    confidence: float | None = None, **fields: Any,
) -> dict[str, Any]:
    """One entry, the same shape for every source."""
    return {
        "source": source,
        "start_seconds": start_seconds,
        "end_seconds": end_seconds,
        "text": text,
        "confidence": confidence,
        "language": fields.pop("language", None),
        "duplicate_of": None,
        **fields,
    }


def _order(entry: dict[str, Any]) -> tuple[float, int]:
    start = entry.get("start_seconds")
    return (start if isinstance(start, (int, float)) else 1e9, 0 if entry["source"] == SOURCE_SPEECH else 1)


def build_timeline(
    speech: list[TranscriptSegment],
    screen: list[OcrSegment],
    *,
    extra: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Speech, on-screen text and any other source on one time axis, each entry tagged with its ``source``.

    ``duplicate_of`` is the index (in the returned list) of an earlier entry saying the same words. That
    is a literal word-overlap check, nothing semantic. A flagged segment is included, with its flags:
    the timeline is the record of what was heard and seen, not of what is trusted.
    """
    entries: list[dict[str, Any]] = []
    for seg in speech:
        entries.append(timeline_entry(
            SOURCE_SPEECH, seg.text, start_seconds=seg.start_seconds, end_seconds=seg.end_seconds,
            confidence=seg.confidence, language=seg.language,
            **({"asr_flags": list(seg.asr_flags)} if seg.asr_flags else {}),
        ))
    for segment in screen:
        entries.append(timeline_entry(
            SOURCE_OCR, segment.text, start_seconds=segment.start_seconds, end_seconds=segment.end_seconds,
            confidence=segment.confidence, flags=list(segment.flags), observation_count=segment.observation_count,
            ocr_index=segment.index,
        ))
    entries.extend(dict(item) for item in (extra or []))
    entries.sort(key=_order)
    for position, entry in enumerate(entries):
        entry["index"] = position
    for position, entry in enumerate(entries):
        if entry["source"] == SOURCE_SPEECH:
            continue
        # On-screen text repeating what is SAID points at the speech entry, wherever it falls in time; one
        # screen caption repeating an earlier screen caption points back at that one.
        for other in entries:
            if other["source"] == SOURCE_SPEECH and same_words(entry["text"], other["text"]):
                entry["duplicate_of"] = other["index"]
                break
        else:
            for earlier in entries[:position]:
                if earlier["source"] == entry["source"] and same_words(entry["text"], earlier["text"]):
                    entry["duplicate_of"] = earlier["index"]
                    break
    return entries


__all__ = [
    "MEDIA_SOURCES", "SOURCE_CAPTION", "SOURCE_DESCRIPTION", "SOURCE_OCR", "SOURCE_SPEECH", "SOURCE_TITLE",
    "build_timeline", "timeline_entry",
]
