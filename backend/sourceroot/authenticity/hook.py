"""The thin seam between an investigation and the authenticity service.

The runner calls ``start_authenticity`` once the claims are known and ``collect`` before it finishes. Nothing
else of authenticity is in the runner. The analysis runs on one background thread so a slow provider overlaps
claim verification instead of adding to it, and its result is attached to the reports AFTER the verdicts are
final: it is never an input to them.
"""

from __future__ import annotations

import concurrent.futures
from typing import Any

from sourceroot.authenticity import errors
from sourceroot.authenticity.models import MediaAuthenticityResult
from sourceroot.authenticity.service import MediaAuthenticityService, MediaRequest, failed_result
from sourceroot.inputs.models import ExtractedContent, InputArtifact, InputType

# Set by a future, explicit caller only (it is not an HTTP field): the user asked for a deepfake check.
DEEPFAKE_REQUESTED_KEY = "media_deepfake_requested"
_JOIN_GRACE_S = 15.0


def _loader(artifact: InputArtifact):
    def load() -> bytes:
        if artifact.payload is not None:
            return artifact.payload
        if artifact.blob_path:
            with open(artifact.blob_path, "rb") as handle:
                return handle.read()
        raise OSError("the media bytes are not available")

    return load


def request_for(artifact: InputArtifact, content: ExtractedContent, trace: Any = None) -> MediaRequest | None:
    """The authenticity request for an image or video, or None for anything else.

    The SHA-256 is the one the input stage already computed for these same bytes. A video container with a
    sound track and no picture is audio-only, so it is checked as audio. The selected claim's timestamp (from
    Whisper / OCR) bounds the segment of a long video; it is read, never changed."""
    if content.input_type is InputType.IMAGE:
        return MediaRequest(
            kind="image", load_bytes=_loader(artifact), sha256=content.sha256,
            request_deepfake=artifact.metadata.get(DEEPFAKE_REQUESTED_KEY) is True,
        )
    if content.input_type is not InputType.VIDEO:
        return None
    video = content.metadata.get("video") or {}
    has_audio = video.get("has_audio")
    picture = bool(video.get("video_codec"))
    claim_start = claim_end = None
    selected = list(getattr(trace, "selected", None) or [])
    if selected:
        claim_start = getattr(selected[0], "timestamp_start_s", None)
        claim_end = getattr(selected[0], "timestamp_end_s", None)
    return MediaRequest(
        kind="video" if picture or has_audio is None else "audio" if has_audio else "video",
        load_bytes=_loader(artifact),
        sha256=content.sha256,
        container=str(video.get("container") or "mp4"),
        duration_s=video.get("duration_s") if isinstance(video.get("duration_s"), (int, float)) else None,
        has_audio=has_audio if isinstance(has_audio, bool) else None,
        claim_start_s=claim_start,
        claim_end_s=claim_end,
        request_deepfake=artifact.metadata.get(DEEPFAKE_REQUESTED_KEY) is True,
    )


class AuthenticityJob:
    """One in-flight analysis. ``result`` always returns a result (a typed failure if it must)."""

    def __init__(self, service: MediaAuthenticityService, request: MediaRequest) -> None:
        self._service = service
        self._kind = request.kind
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="authenticity")
        self._future = self._pool.submit(service.analyze, request)
        self._pool.shutdown(wait=False)

    def result(self, timeout_s: float) -> MediaAuthenticityResult | None:
        try:
            return self._future.result(timeout=max(0.0, timeout_s) + _JOIN_GRACE_S)
        except concurrent.futures.TimeoutError:
            return failed_result(self._service.provider.name, self._kind, errors.ProviderTimeout())
        except Exception:                                    # noqa: BLE001 - never fails the investigation
            return failed_result(self._service.provider.name, self._kind, errors.ProviderUnavailable())


def start_authenticity(
    service: MediaAuthenticityService | None, artifact: InputArtifact, content: ExtractedContent, trace: Any = None,
) -> AuthenticityJob | None:
    """Begin the check, or None when the feature is off or the input is not an image or video."""
    if service is None or not service.enabled:
        return None
    request = request_for(artifact, content, trace)
    if request is None:
        return None
    return AuthenticityJob(service, request)
