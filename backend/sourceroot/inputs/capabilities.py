"""Typed media-capability codes and the gaps an extraction left behind.

An image or video adapter records what each capability did in
``ExtractedContent.metadata["capabilities"]``. This module turns that record into
named gaps. It does not run OCR, transcription, or ffmpeg, and it never invents
text for a capability that did not run.

These are investigation-level failure codes (like ``INPUT_FAILED``). They are not
claim reason codes, so the frozen registry in ``reason_codes.py`` is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sourceroot.inputs.models import ExtractedContent, InputType

MEDIA_UNSUPPORTED = "MEDIA_UNSUPPORTED"                # a format or container we do not accept
MEDIA_INVALID = "MEDIA_INVALID"                        # empty, corrupt, over a limit, or unreadable
MEDIA_TOOL_UNAVAILABLE = "MEDIA_TOOL_UNAVAILABLE"      # ffprobe / ffmpeg missing or cannot start
OCR_UNAVAILABLE = "OCR_UNAVAILABLE"                    # no OCR engine, or it failed
TRANSCRIPTION_UNAVAILABLE = "TRANSCRIPTION_UNAVAILABLE"  # no speech engine, or it failed
NO_USABLE_CONTENT = "NO_USABLE_CONTENT"                # extraction ran and found no text (warning)

MEDIA_FAILURE_CODES: frozenset[str] = frozenset({
    MEDIA_UNSUPPORTED,
    MEDIA_INVALID,
    MEDIA_TOOL_UNAVAILABLE,
    OCR_UNAVAILABLE,
    TRANSCRIPTION_UNAVAILABLE,
})

# Capability states an adapter may record.
OK = "ok"
UNAVAILABLE = "unavailable"          # not configured / binary missing
FAILED = "failed"                    # configured, ran, and errored
NOT_APPLICABLE = "not_applicable"    # e.g. transcription of a silent video
# Speech was heard and transcribed, but in a language the claim pipeline cannot read reliably. The
# words are kept in the metadata; they are not turned into claims and the capability is not "ok".
UNSUPPORTED_LANGUAGE = "unsupported_language"
_MISSING = frozenset({UNAVAILABLE, FAILED})

_MESSAGES = {
    MEDIA_TOOL_UNAVAILABLE: "video keyframes could not be extracted (ffmpeg unavailable or failed)",
    TRANSCRIPTION_UNAVAILABLE: "audio transcription is not available, so spoken content was not extracted",
    OCR_UNAVAILABLE: "OCR is not available, so on-screen or image text was not extracted",
}


@dataclass(frozen=True)
class CapabilityGap:
    capability: str
    code: str
    status: str
    message: str
    detail: dict[str, Any] = field(default_factory=dict)


def capability_gaps(content: ExtractedContent) -> list[CapabilityGap]:
    """Capabilities that should have contributed text and did not. QR is never a gap."""
    recorded = content.metadata.get("capabilities")
    if not isinstance(recorded, dict):
        return []
    gaps: list[CapabilityGap] = []

    def add(capability: str, code: str) -> None:
        status = recorded.get(capability)
        if status in _MISSING:
            gaps.append(CapabilityGap(
                capability=capability, code=code, status=str(status), message=_MESSAGES[code],
                detail={"capability": capability, "status": status},
            ))

    if content.input_type is InputType.VIDEO:
        add("keyframes", MEDIA_TOOL_UNAVAILABLE)
        add("transcription", TRANSCRIPTION_UNAVAILABLE)
        add("ocr", OCR_UNAVAILABLE)
    elif content.input_type is InputType.IMAGE:
        add("ocr", OCR_UNAVAILABLE)
    return gaps
