"""Deterministic investigation fingerprint. This is not an authentication token."""

from __future__ import annotations

import hashlib

from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.services.blobstore import sha256_hex
from sourceroot.services.urlsafe import canonical_url
from sourceroot.social.platform import detect_social_platform


# Bumped only when what an IMAGE or VIDEO yields changes (not the global pipeline version, which would also
# throw away valid text, URL and document results). "2": on-screen text (OCR) and speech/screen fusion.
MEDIA_PROCESSING_VERSION = "2"


def investigation_fingerprint(artifact: InputArtifact, pipeline_version: str) -> str:
    """SHA-256 of the canonical input plus the cache compatibility version.

    Text keeps its case. Whitespace is collapsed. A URL uses the existing
    canonical URL. A document, image, or video uses the SHA-256 of its bytes.
    """
    if artifact.input_type is InputType.TEXT:
        identity = " ".join((artifact.original_text or "").split())
        material = f"text\n{identity}"
    elif artifact.input_type is InputType.URL:
        identity = canonical_url(artifact.source_url or "") or (artifact.source_url or "").strip()
        # Every spelling of one social post (x.com / twitter.com / mobile., with or without tracking
        # parameters) is the same submission.
        social = detect_social_platform(artifact.source_url or "")
        if social.is_post and social.canonical_url:
            identity = social.canonical_url
        material = f"url\n{identity}"
    else:
        material = f"{artifact.input_type.value}\n{sha256_hex(artifact.payload or b'')}"
        if artifact.input_type in (InputType.IMAGE, InputType.VIDEO):
            material = f"{material}\nmedia\n{MEDIA_PROCESSING_VERSION}"
    if artifact.question:
        # The same file asked two different questions investigates different claims. Without a
        # question the material is unchanged, so existing fingerprints stay valid.
        material = f"{material}\nquestion\n{artifact.question.casefold()}"
    payload = f"{pipeline_version}\n{material}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def owner_fingerprint(owner_id: str, fingerprint: str) -> str:
    """Scope a fingerprint to one user, so result reuse and the active-job lock never cross users."""
    return hashlib.sha256(f"owner\n{owner_id}\n{fingerprint}".encode("utf-8")).hexdigest()


def owner_idempotency_key(owner_id: str, key: str) -> str:
    """Scope an Idempotency-Key to one user. The same key from two users is two different keys."""
    return f"owner\n{owner_id}\nkey\n{key}"


def idempotency_digest(key: str) -> str:
    """Hash an Idempotency-Key before it is used as a Redis or database lookup."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
