"""Cache of recovered PUBLIC post content, in the shared artifact store under its own ``social`` namespace.

What is stored: the ``RecoveredSocialContent`` of one public post (its words, how they were obtained, confidence,
wording status, the recovery sources). Nothing else: no user id, no investigation id, no cookie or credential
(none is ever collected), and no media bytes.

Key: ``SOCIAL_RESOLUTION_VERSION`` + platform + post id (never the raw URL, so ``?s=20`` and an alias host share one
entry). A change of resolver version is a different key, so old reconstructions are never served by new code.

A social post can be edited, deleted, gain context or change visibility, so nothing is permanent:

* wording the platform itself supplied lives for the full TTL (``SOCIAL_CACHE_TTL_S``, 6 h by default);
* an indirect reconstruction lives half as long, a low-confidence one a quarter (they are the likeliest to be
  wrong, and the search index changes);
* a post that could not be recovered is NOT cached, so the next request tries again;
* anything flagged protected/private is never cached.
"""

from __future__ import annotations

from typing import Any

from sourceroot.cache.artifacts import ArtifactCache, FileArtifactStore, stable_key
from sourceroot.social.models import (
    FIRST_PARTY_METHODS,
    SOCIAL_RESOLUTION_VERSION,
    RecoveredSocialContent,
    RecoveryConfidence,
)
from sourceroot.social.platform import SocialUrl

NAMESPACE = "social"
_PRIVATE_MARKERS = ("protected", "private", "authenticated")


def social_cache_key(target: SocialUrl) -> str:
    return stable_key(
        "social", SOCIAL_RESOLUTION_VERSION, target.platform.value, target.post_id or target.canonical_url or "",
    )


def ttl_for(content: RecoveredSocialContent, base_ttl_s: float) -> float:
    if content.recovery_method in FIRST_PARTY_METHODS:
        return base_ttl_s
    if content.recovery_confidence is RecoveryConfidence.LOW:
        return base_ttl_s / 4
    return base_ttl_s / 2


class SocialCache:
    def __init__(self, cache: ArtifactCache | None, *, ttl_s: float) -> None:
        self.cache = cache
        self.ttl_s = float(ttl_s)

    @property
    def enabled(self) -> bool:
        return self.cache is not None and self.cache.enabled and self.ttl_s > 0

    def get(self, target: SocialUrl) -> RecoveredSocialContent | None:
        if not self.enabled or not target.post_id:
            return None
        value = self.cache.get(NAMESPACE, social_cache_key(target))          # type: ignore[union-attr]
        if not isinstance(value, dict):
            return None
        try:
            content = RecoveredSocialContent.model_validate(value)
        except Exception:                                                      # noqa: BLE001 - a bad entry is a miss
            return None
        if content.resolver_version != SOCIAL_RESOLUTION_VERSION or not content.recovered:
            return None
        return content.model_copy(update={"cached": True})

    def put(self, target: SocialUrl, content: RecoveredSocialContent) -> bool:
        """Store a recovered public post. Returns whether it was stored."""
        if not self.enabled or not target.post_id or not content.recovered:
            return False
        if any(marker in warning for warning in content.warnings for marker in _PRIVATE_MARKERS):
            return False
        # Stored BEFORE any media is touched: bytes are never cached, and access is recomputed on every run.
        clean = content.model_copy(update={
            "cached": False,
            "media": [ref.model_copy(update={"analyzed": False, "sha256": None}) for ref in content.media],
        })
        self.cache.put(                                                        # type: ignore[union-attr]
            NAMESPACE, social_cache_key(target), clean.model_dump(mode="json"), ttl_s=ttl_for(clean, self.ttl_s),
        )
        return True


def build_social_cache(settings: Any) -> SocialCache:
    """File-backed in the shared artifact directory. Off when the shared artifact cache is off or the TTL is 0."""
    ttl = int(getattr(settings, "social_cache_ttl_s", 0))
    if ttl <= 0 or not getattr(settings, "artifact_cache_enabled", False):
        return SocialCache(ArtifactCache(enabled=False), ttl_s=0)
    return SocialCache(ArtifactCache(FileArtifactStore(getattr(settings, "artifact_cache_dir", "data/artifacts"))), ttl_s=ttl)
