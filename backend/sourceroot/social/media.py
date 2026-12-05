"""Download the public media of a shared post, safely, so the EXISTING image/video pipeline can analyse it.

This module only fetches. OCR, speech, QR decoding and keyframes stay in ``inputs/image.py`` and
``inputs/video.py``; media authenticity stays in ``sourceroot/authenticity``. Here:

* only the platform's own media hosts are contacted (an allowlist per platform; any other host is refused);
* every hop goes through the existing SSRF validation (``PublicHttp``);
* only image/jpeg, image/png, image/webp and video/mp4 are accepted, within the same byte limits as an upload;
* a failure never fails the investigation: it becomes the media's own access state
  (``MEDIA_BLOCKED_BY_PLATFORM``, ``MEDIA_UNSUPPORTED``, ``MEDIA_UNAVAILABLE``), and the post text is still analysed.

A reference is only ever marked analysed by the adapter, after the existing pipeline really processed its bytes.
"""

from __future__ import annotations

from dataclasses import dataclass

from sourceroot.social import http as public_http
from sourceroot.social.http import PublicHttp
from sourceroot.social.models import MediaAccess, SocialMediaRef

IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp")
VIDEO_TYPES = ("video/mp4",)
MAX_IMAGES = 2
MAX_VIDEOS = 1


@dataclass
class Downloaded:
    ref: SocialMediaRef
    data: bytes | None = None
    content_type: str | None = None


def _failed(ref: SocialMediaRef, access: MediaAccess, reason: str) -> Downloaded:
    return Downloaded(ref.model_copy(update={"access": access, "reason": reason, "analyzed": False}))


class SocialMediaDownloader:
    def __init__(
        self,
        http: PublicHttp,
        *,
        allowed_hosts: frozenset[str],
        image_max_bytes: int,
        video_max_bytes: int,
    ) -> None:
        self.http = http
        self.allowed_hosts = allowed_hosts
        self.image_max_bytes = image_max_bytes
        self.video_max_bytes = video_max_bytes

    def download(self, refs: list[SocialMediaRef]) -> list[Downloaded]:
        results: list[Downloaded] = []
        taken = {"image": 0, "video": 0}
        limit = {"image": MAX_IMAGES, "video": MAX_VIDEOS}
        for ref in refs:
            if ref.reason == "video_not_exposed" or not ref.url:
                results.append(_failed(ref, MediaAccess.MEDIA_UNAVAILABLE, ref.reason or "no_address"))
                continue
            if taken[ref.kind] >= limit[ref.kind]:
                results.append(_failed(ref, MediaAccess.MEDIA_UNAVAILABLE, "not_downloaded_limit"))
                continue
            taken[ref.kind] += 1
            results.append(self._one(ref))
        return results

    def _one(self, ref: SocialMediaRef) -> Downloaded:
        is_video = ref.kind == "video"
        outcome = self.http.get(
            ref.url, allowed_hosts=self.allowed_hosts,
            max_bytes=self.video_max_bytes if is_video else self.image_max_bytes,
            accept="video/mp4" if is_video else "image/jpeg, image/png, image/webp",
            content_types=VIDEO_TYPES if is_video else IMAGE_TYPES,
        )
        if outcome.ok:
            available = ref.model_copy(update={"access": MediaAccess.MEDIA_AVAILABLE, "reason": None})
            return Downloaded(available, outcome.body, outcome.content_type)
        if outcome.label == public_http.BLOCKED:
            return _failed(ref, MediaAccess.MEDIA_BLOCKED_BY_PLATFORM, "blocked")
        if outcome.label in (public_http.UNSUPPORTED_TYPE, public_http.TOO_LARGE):
            return _failed(ref, MediaAccess.MEDIA_UNSUPPORTED, outcome.label)
        return _failed(ref, MediaAccess.MEDIA_UNAVAILABLE, outcome.label)
