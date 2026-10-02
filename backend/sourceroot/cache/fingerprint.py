"""Deterministic investigation fingerprint. This is not an authentication token."""

from __future__ import annotations

import hashlib

from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.services.blobstore import sha256_hex
from sourceroot.services.urlsafe import canonical_url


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
        material = f"url\n{identity}"
    else:
        material = f"{artifact.input_type.value}\n{sha256_hex(artifact.payload or b'')}"
    payload = f"{pipeline_version}\n{material}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def idempotency_digest(key: str) -> str:
    """Hash an Idempotency-Key before it is used as a Redis or database lookup."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
