"""The provider-neutral media authenticity result, and the deterministic assessment built from it.

Nothing here knows a vendor. Confidence numbers are exactly what the provider reported (or None); they are
never invented, averaged or rescaled. Nothing here reads, or is read by, the factual verdict.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.authenticity import errors

ModalityStatus = Literal["AI_SIGNAL", "HUMAN_SIGNAL", "UNKNOWN", "UNAVAILABLE"]
DeepfakeStatus = Literal["DETECTED", "NOT_DETECTED", "NOT_CHECKED", "UNAVAILABLE"]
MediaKind = Literal["image", "video", "audio"]

AI_SIGNAL = "AI_SIGNAL"
HUMAN_SIGNAL = "HUMAN_SIGNAL"
UNKNOWN = "UNKNOWN"
UNAVAILABLE = "UNAVAILABLE"
DETECTED = "DETECTED"
NOT_DETECTED = "NOT_DETECTED"
DF_NOT_CHECKED = "NOT_CHECKED"

# Provider-neutral report names. A provider maps them to its own report types.
REPORT_VISUAL = "visual_ai"
REPORT_VOICE = "voice_ai"
REPORT_DEEPFAKE = "deepfake"

# The overall reading, from the visual / audio / deepfake signals only.
SYNTHETIC_AUDIOVISUAL = "SYNTHETIC_AUDIOVISUAL_SIGNAL"
AI_VISUAL = "AI_VISUAL_SIGNAL"
AI_VOICE = "AI_VOICE_SIGNAL"
MIXED_OR_MODIFIED = "POSSIBLE_MIXED_OR_MODIFIED_MEDIA"
NO_AI_SIGNAL = "NO_AI_SIGNAL"
INCONCLUSIVE = "INCONCLUSIVE"
NOT_ASSESSED = "NOT_ASSESSED"

ASSESSMENTS = (
    SYNTHETIC_AUDIOVISUAL, AI_VISUAL, AI_VOICE, MIXED_OR_MODIFIED, NO_AI_SIGNAL, INCONCLUSIVE, NOT_ASSESSED,
)

# A detection below this is not read as an AI signal (it is UNKNOWN). Applied to the AI side only: the
# provider's confidence for a "not detected" answer is passed through untouched.
AI_SIGNAL_MIN_CONFIDENCE = 0.5

PROVIDER_LABELS = {"aiornot": "AI or Not"}


class MediaAuthenticityResult(BaseModel):
    """One media authenticity check. Public-safe: no ids, no raw provider payload, no key."""

    provider: str
    # COMPLETED, NOT_CHECKED, or a typed MEDIA_AUTHENTICITY_* state.
    status: str
    # The overall reading of the signals below. NOT_ASSESSED when no signal came back.
    assessment: str = NOT_ASSESSED
    media_kind: MediaKind = "video"
    visual_status: ModalityStatus = UNAVAILABLE
    visual_confidence: float | None = None
    audio_status: ModalityStatus = UNAVAILABLE
    audio_confidence: float | None = None
    deepfake_status: DeepfakeStatus = DF_NOT_CHECKED
    deepfake_confidence: float | None = None
    cached: bool = False
    # False whenever only a segment (or an unknown amount) of the media was analyzed.
    full_media_analyzed: bool = False
    analyzed_start: float | None = None
    analyzed_end: float | None = None
    # The neutral report types that were asked for.
    reports_requested: list[str] = Field(default_factory=list)
    # Why the state is what it is, when it is not COMPLETED (a short code, never provider text).
    reason: str | None = None
    # Human-readable MEDIA AUTHENTICITY lines for the report section.
    summary: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ProviderReport(BaseModel):
    """What one provider call (or a cached copy of it) says. Cached as-is; carries nothing private."""

    provider: str
    media_kind: MediaKind
    visual_status: ModalityStatus = UNAVAILABLE
    visual_confidence: float | None = None
    audio_status: ModalityStatus = UNAVAILABLE
    audio_confidence: float | None = None
    deepfake_status: DeepfakeStatus = DF_NOT_CHECKED
    deepfake_confidence: float | None = None
    # Seconds the provider says it analyzed (video and audio), when it said.
    duration_analyzed_s: float | None = None
    # Requested report types the answer did not contain.
    missing: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def assess(
    kind: str, visual: str, audio: str, deepfake: str = DF_NOT_CHECKED,
) -> str:
    """The overall reading. Deterministic; reads only the signals; never says anything about the claim."""
    if kind == "image":
        if visual == AI_SIGNAL:
            return AI_VISUAL
        if visual == HUMAN_SIGNAL:
            return MIXED_OR_MODIFIED if deepfake == DETECTED else NO_AI_SIGNAL
        return INCONCLUSIVE if visual == UNKNOWN else NOT_ASSESSED
    if kind == "audio":
        if audio == AI_SIGNAL:
            return AI_VOICE
        if audio == HUMAN_SIGNAL:
            return NO_AI_SIGNAL
        return INCONCLUSIVE if audio == UNKNOWN else NOT_ASSESSED
    # video
    if visual == AI_SIGNAL and audio == AI_SIGNAL:
        return SYNTHETIC_AUDIOVISUAL
    if visual == AI_SIGNAL:
        return AI_VISUAL
    if audio == AI_SIGNAL:
        # Pictures with no strong AI signal and a synthetic voice: the pieces may not belong together.
        return MIXED_OR_MODIFIED if visual in (HUMAN_SIGNAL, UNKNOWN) else AI_VOICE
    if deepfake == DETECTED:
        return MIXED_OR_MODIFIED
    seen = [state for state in (visual, audio) if state != UNAVAILABLE]
    if not seen:
        return NOT_ASSESSED
    if all(state == HUMAN_SIGNAL for state in seen):
        return NO_AI_SIGNAL
    return INCONCLUSIVE


def is_suspicious(kind: str, visual: str, audio: str, assessment: str) -> bool:
    """The deterministic policy that may justify a deepfake check: a human-looking picture with a synthetic
    voice, or an image the provider could not call. It reads signals only, never the claim or the verdict."""
    if assessment == MIXED_OR_MODIFIED:
        return True
    return kind == "image" and visual == UNKNOWN


_ASSESSMENT_TEXT = {
    SYNTHETIC_AUDIOVISUAL: "Possible synthetic audiovisual media",
    AI_VISUAL: "Possible AI-generated visuals",
    AI_VOICE: "Possible synthetic voice",
    MIXED_OR_MODIFIED: "Possible mixed or modified media (the voice shows a synthetic signal; the visuals do not)",
    NO_AI_SIGNAL: "No AI-generation signal found by this check (this does not prove the media is authentic)",
    INCONCLUSIVE: "Inconclusive",
    NOT_ASSESSED: "Not assessed",
}


def _conf(value: float | None) -> str:
    return f", confidence {value:.2f}" if isinstance(value, (int, float)) else ""


def _modality_line(label: str, status: str, confidence: float | None, *, ai: str, human: str) -> str:
    if status == AI_SIGNAL:
        return f"{label}: {ai}{_conf(confidence)}"
    if status == HUMAN_SIGNAL:
        return f"{label}: {human}{_conf(confidence)}"
    if status == UNKNOWN:
        return f"{label}: Inconclusive"
    return f"{label}: Unavailable"


def summary_lines(result: MediaAuthenticityResult) -> list[str]:
    """The MEDIA AUTHENTICITY section as plain lines. Factual claim status is deliberately not mentioned."""
    lines: list[str] = []
    if result.status in errors.FAILURE_STATES and result.assessment == NOT_ASSESSED:
        lines.append(f"Media authenticity could not be checked ({(result.reason or 'unavailable').replace('_', ' ')})")
    else:
        if result.media_kind != "audio":
            lines.append(_modality_line(
                "Visual", result.visual_status, result.visual_confidence,
                ai="AI-generation signal detected", human="No strong AI-generation signal",
            ))
        if result.media_kind != "image":
            lines.append(_modality_line(
                "Audio", result.audio_status, result.audio_confidence,
                ai="Synthetic voice signal detected", human="No strong synthetic voice signal",
            ))
        if result.deepfake_status == DETECTED:
            lines.append(f"Deepfake: Detected{_conf(result.deepfake_confidence)}")
        elif result.deepfake_status == NOT_DETECTED:
            lines.append(f"Deepfake: Not detected{_conf(result.deepfake_confidence)}")
        elif result.deepfake_status == UNAVAILABLE:
            lines.append("Deepfake: Unavailable")
        else:
            lines.append("Deepfake: Not checked")
        lines.append(f"Assessment: {_ASSESSMENT_TEXT.get(result.assessment, 'Not assessed')}")
    if result.media_kind == "video" and not result.full_media_analyzed:
        if result.analyzed_start is not None and result.analyzed_end is not None:
            lines.append(
                f"Coverage: {result.analyzed_start:.1f}s to {result.analyzed_end:.1f}s of the video "
                "(not the whole video)"
            )
        else:
            lines.append("Coverage: part of the video (not the whole video)")
    lines.append(f"Provider: {PROVIDER_LABELS.get(result.provider, result.provider)}")
    lines.append("This check is separate from the verification of the claim.")
    return lines
