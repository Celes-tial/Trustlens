"""Builds the media authenticity service from settings. The composition root (runtime.py) calls this."""

from __future__ import annotations

from typing import Any

from sourceroot.authenticity.aiornot import AIOrNotProvider
from sourceroot.authenticity.circuit import CircuitBreaker, shared_breaker
from sourceroot.authenticity.clip import ClipExtractor
from sourceroot.authenticity.provider import MediaAuthenticityProvider, Transport
from sourceroot.authenticity.service import FaceDetector, MediaAuthenticityService
from sourceroot.cache.artifacts import ArtifactCache, FileArtifactStore


def build_provider(settings: Any, transport: Transport | None = None) -> MediaAuthenticityProvider:
    name = getattr(settings, "media_authenticity_provider", "aiornot")
    if name != "aiornot":
        raise ValueError(f"unsupported media authenticity provider: {name!r}")
    # The key comes from the settings, which read it from the environment. Nowhere else.
    return AIOrNotProvider(
        getattr(settings, "aiornot_api_key", None),
        timeout_s=getattr(settings, "media_authenticity_timeout_s", 120.0),
        transport=transport,
    )


def build_authenticity_cache(settings: Any) -> ArtifactCache:
    """Its own cache, on only when MEDIA_AUTHENTICITY_CACHE_TTL_S > 0: a paid call must be remembered whether
    or not the evidence-side artifact cache is on. Same store, own namespace, no user data."""
    ttl = int(getattr(settings, "media_authenticity_cache_ttl_s", 0))
    return ArtifactCache(FileArtifactStore(getattr(settings, "artifact_cache_dir", "data/artifacts")), enabled=ttl > 0)


def build_media_authenticity_service(
    settings: Any,
    *,
    transport: Transport | None = None,
    cache: ArtifactCache | None = None,
    breaker: CircuitBreaker | None = None,
    clip_extractor: ClipExtractor | None = None,
    face_detector: FaceDetector | None = None,
) -> MediaAuthenticityService | None:
    """None when the feature is off, so nothing downstream does any work or sees any difference."""
    if not getattr(settings, "media_authenticity_enabled", False):
        return None
    provider = build_provider(settings, transport)
    return MediaAuthenticityService(
        provider,
        cache=cache if cache is not None else build_authenticity_cache(settings),
        cache_ttl_s=getattr(settings, "media_authenticity_cache_ttl_s", 604_800),
        deepfake_enabled=getattr(settings, "media_deepfake_enabled", False),
        breaker=breaker or shared_breaker(
            provider.name, cooldown_s=getattr(settings, "media_authenticity_circuit_cooldown_s", 600.0),
        ),
        clip_extractor=clip_extractor,
        face_detector=face_detector,
        full_video_max_s=getattr(settings, "media_authenticity_full_video_max_s", 30.0),
        window_s=getattr(settings, "media_authenticity_window_s", 30.0),
    )
