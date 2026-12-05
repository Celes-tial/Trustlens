"""Turn a shared social URL into ``ExtractedContent`` the existing claim pipeline can read.

``InputAdapterRegistry`` hands URL artifacts here first. For a recognised social POST this adapter:

    detect platform -> cache -> resolver (direct fetch -> public metadata -> search recovery) -> ExtractedContent

so the investigation runner stays platform-free and everything downstream (claim gate, discovery, selection, search,
evidence, provenance, verdict, report) is the existing code, fed the recovered text.

Anything that is not a recognised social post (an ordinary web page, a profile, a platform with no resolver yet) goes
down the unchanged ``UrlInputAdapter`` path. For a platform with no resolver, a failure there is typed
``SOCIAL_PLATFORM_UNSUPPORTED`` instead of a bare fetch error; success is exactly as before.

If the post's text cannot be recovered the adapter raises ``InputProcessingError`` with the typed code
``SOCIAL_CONTENT_NOT_RECOVERED`` and the social section attached, so the failure explains itself. If its media cannot
be downloaded, nothing fails: the media is marked not analysed and the text is still investigated.

Nothing here is verification. The recovered text becomes the content; the pages that helped reconstruct it are listed
as recovery sources and are excluded from verification evidence (``exclusion.py``).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID

from sourceroot.inputs.capabilities import capability_gaps
from sourceroot.inputs.convert import urls_in_text
from sourceroot.inputs.models import (
    ExtractedContent,
    InputArtifact,
    InputProcessingError,
    InputType,
)
from sourceroot.pipeline.timing import log_timing
from sourceroot.social.cache import SocialCache
from sourceroot.social.http import PublicHttp
from sourceroot.social.links import assess_links, urls_in_post
from sourceroot.social.media import Downloaded, SocialMediaDownloader
from sourceroot.social.metrics import METRICS, SocialMetrics
from sourceroot.social.models import (
    DIRECT_FETCH_BLOCKED,
    MEDIA_UNAVAILABLE_WARNING,
    NOT_RECOVERED,
    PARTIALLY_RECOVERED,
    PLATFORM_UNSUPPORTED,
    RECOVERED_INDIRECTLY,
    MediaAccess,
    RecoveredSocialContent,
    SocialMediaRef,
)
from sourceroot.social.platform import SocialPlatform, SocialUrl, detect_social_platform
from sourceroot.social.recovery import SearchRecovery
from sourceroot.social.resolver import OfficialPostSource, ResolverContext, SocialURLResolver, default_resolvers
from sourceroot.social.section import build_section, platform_name
from sourceroot.social.x import MEDIA_HOSTS as X_MEDIA_HOSTS

_MEDIA_HOSTS: dict[SocialPlatform, frozenset[str]] = {SocialPlatform.X: X_MEDIA_HOSTS}
_MAX_REGISTRY = 8
_IMAGE_MIME = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


@dataclass
class MediaBundle:
    """A post's downloaded media after the existing adapter read it. Held in memory only, for authenticity."""

    artifact: InputArtifact
    content: ExtractedContent
    kind: str


class SocialInputAdapter:
    def __init__(
        self,
        *,
        fetcher: Any,
        settings: Any,
        http: PublicHttp | None = None,
        search: SearchRecovery | None = None,
        cache: SocialCache | None = None,
        resolvers: dict[SocialPlatform, SocialURLResolver] | None = None,
        official: OfficialPostSource | None = None,
        metrics: SocialMetrics | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings
        self.metrics = metrics or METRICS
        self.cache = cache
        self.resolvers = resolvers or default_resolvers()
        self.ctx = ResolverContext(
            fetcher=fetcher, settings=settings, http=http, search=search, official=official, metrics=self.metrics,
            clock=clock or (lambda: datetime.now(timezone.utc)),
        )
        self._http = http
        self._media: dict[UUID, list[MediaBundle]] = {}
        self._lock = threading.Lock()

    # -- routing ------------------------------------------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "social_resolution_enabled", True))

    def handles(self, artifact: InputArtifact) -> bool:
        return (
            self.enabled and artifact.input_type is InputType.URL and bool(artifact.source_url)
            and detect_social_platform(artifact.source_url).is_social
        )

    def take_media(self, artifact_id: UUID) -> list[MediaBundle]:
        """The media a social post's extraction downloaded, handed over once (for media authenticity)."""
        with self._lock:
            return self._media.pop(artifact_id, [])

    # -- extraction ---------------------------------------------------------------------------------------------------

    def extract(self, artifact: InputArtifact, *, generic: Any, image: Any, video: Any) -> ExtractedContent:
        target = detect_social_platform(artifact.source_url)
        self.metrics.add("social_urls_seen")
        if not target.is_post:
            return self._fallback(artifact, target, generic, "not_a_post")
        started = time.perf_counter()
        social = self.cache.get(target) if self.cache is not None else None
        if social is not None:
            self.metrics.add("social_cache_hits")
        else:
            resolver = self.resolvers.get(target.platform)
            social = self._resolve(resolver, target)
            if social.status == PLATFORM_UNSUPPORTED:
                return self._fallback(artifact, target, generic, "no_resolver")
            if self.cache is not None:
                self.cache.put(target, social)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.metrics.add("social_resolution_ms", elapsed_ms)
        self._log(social, elapsed_ms)
        if not social.recovered:
            raise InputProcessingError(
                "fetch",
                "the shared post could not be recovered",
                code=NOT_RECOVERED,
                social=build_section(social),
            )
        social, bundles = self._media_step(social, artifact, image, video)
        if bundles:
            self._remember(artifact.artifact_id, bundles)
        return self._content(artifact, social, bundles)

    def _resolve(self, resolver: SocialURLResolver | None, target: SocialUrl) -> RecoveredSocialContent:
        if resolver is None:
            return RecoveredSocialContent(platform=target.platform, status=PLATFORM_UNSUPPORTED)
        try:
            return resolver.resolve(target, self.ctx)
        except Exception as exc:                                      # noqa: BLE001 - a resolver bug is "not recovered"
            self.metrics.add("social_recovery_failed")
            return RecoveredSocialContent(
                platform=target.platform, canonical_url=target.canonical_url, post_id=target.post_id,
                author_handle=target.handle, status=NOT_RECOVERED,
                warnings=[f"resolver_error:{type(exc).__name__}"], resolved_at=self.ctx.clock(),
            )

    def _fallback(self, artifact: InputArtifact, target: SocialUrl, generic: Any, reason: str) -> ExtractedContent:
        """The unchanged ordinary-web path. Success is as before; a failure is typed, not a bare fetch error."""
        try:
            content = generic.extract(artifact)
        except InputProcessingError as exc:
            if exc.kind not in ("fetch", "parse"):
                raise
            unsupported = RecoveredSocialContent(
                platform=target.platform, canonical_url=target.canonical_url, post_id=target.post_id,
                author_handle=target.handle, status=PLATFORM_UNSUPPORTED, resolved_at=self.ctx.clock(),
                warnings=[reason],
            )
            raise InputProcessingError(
                exc.kind, str(exc), reason_code=exc.reason_code, fetch=exc.fetch, parse_failure=exc.parse_failure,
                code=PLATFORM_UNSUPPORTED, social=build_section(unsupported),
            ) from exc
        return content.model_copy(update={"metadata": {**content.metadata, "social_platform": target.platform.value}})

    # -- media ------------------------------------------------------------------------------------------------------

    def _media_step(
        self, social: RecoveredSocialContent, artifact: InputArtifact, image: Any, video: Any,
    ) -> tuple[RecoveredSocialContent, list[MediaBundle]]:
        if not social.media or not getattr(self.settings, "social_media_enabled", True) or self._http is None:
            self._count_media(social)
            return social, []
        hosts = _MEDIA_HOSTS.get(social.platform)
        if hosts is None:
            self._count_media(social)
            return social, []
        downloader = SocialMediaDownloader(
            self._http, allowed_hosts=hosts,
            image_max_bytes=int(getattr(self.settings, "api_max_upload_bytes", 10 * 1024 * 1024)),
            video_max_bytes=int(getattr(self.settings, "video_max_bytes", 50 * 1024 * 1024)),
        )
        refs: list[SocialMediaRef] = []
        bundles: list[MediaBundle] = []
        for item in downloader.download(social.media):
            ref = item.ref
            if item.data is not None:
                ref, bundle = self._analyze(item, image if item.ref.kind == "image" else video)
                if bundle is not None:
                    bundles.append(bundle)
            refs.append(ref)
        updated = social.model_copy(update={"media": refs})
        self._count_media(updated)
        return updated, bundles

    @staticmethod
    def _analyze(item: Downloaded, adapter: Any) -> tuple[SocialMediaRef, MediaBundle | None]:
        ref = item.ref
        is_video = ref.kind == "video"
        extension = "mp4" if is_video else _IMAGE_MIME.get(item.content_type or "", "img")
        mime = "video/mp4" if is_video else item.content_type
        try:
            media_artifact = InputArtifact(
                input_type=InputType.VIDEO if is_video else InputType.IMAGE, payload=item.data,
                filename=f"social-media.{extension}", mime_type=mime, source_channel="shared_content",
            )
            extracted = adapter.extract(media_artifact)
        except InputProcessingError as exc:
            return ref.model_copy(update={
                "access": MediaAccess.MEDIA_UNSUPPORTED, "reason": (exc.code or exc.kind).lower(), "analyzed": False,
            }), None
        except Exception:                                             # noqa: BLE001 - media never fails the post
            return ref.model_copy(update={
                "access": MediaAccess.MEDIA_UNAVAILABLE, "reason": "analysis_failed", "analyzed": False,
            }), None
        gaps = capability_gaps(extracted)
        if gaps:
            # The picture was downloaded but the reader for it (OCR, speech, ffmpeg) is missing: it was NOT analysed.
            # The bundle is still returned, because an authenticity check needs only the bytes.
            return ref.model_copy(update={
                "access": MediaAccess.MEDIA_UNAVAILABLE, "reason": gaps[0].code.lower(), "analyzed": False,
            }), MediaBundle(media_artifact, extracted, ref.kind)
        analyzed = ref.model_copy(update={
            "access": MediaAccess.MEDIA_AVAILABLE, "reason": None, "analyzed": True, "sha256": extracted.sha256,
        })
        return analyzed, MediaBundle(media_artifact, extracted, ref.kind)

    def _count_media(self, social: RecoveredSocialContent) -> None:
        available = sum(1 for ref in social.media if ref.analyzed)
        unavailable = sum(1 for ref in social.media if not ref.analyzed) + (
            social.media_hints if not social.media else 0
        )
        if available:
            self.metrics.add("social_media_available", available)
        if unavailable:
            self.metrics.add("social_media_unavailable", unavailable)

    def _remember(self, artifact_id: UUID, bundles: list[MediaBundle]) -> None:
        with self._lock:
            while len(self._media) >= _MAX_REGISTRY:
                self._media.pop(next(iter(self._media)))
            self._media[artifact_id] = bundles

    # -- the content ------------------------------------------------------------------------------------------------

    def _content(
        self, artifact: InputArtifact, social: RecoveredSocialContent, bundles: list[MediaBundle],
    ) -> ExtractedContent:
        text = social.text or ""
        segments = [{"source": "post_text", "start": 0, "end": len(text)}]
        links = list(social.links)
        qr_payloads: list[str] = []
        warnings: list[str] = []
        if DIRECT_FETCH_BLOCKED in social.warnings:
            warnings.append(DIRECT_FETCH_BLOCKED)
        if social.status == RECOVERED_INDIRECTLY:
            warnings.append(RECOVERED_INDIRECTLY)
        elif social.status == PARTIALLY_RECOVERED:
            warnings.append(PARTIALLY_RECOVERED)
        for bundle in bundles:
            media_text = (bundle.content.text or "").strip()
            for payload in bundle.content.metadata.get("qr_payloads") or []:
                if str(payload) not in qr_payloads:
                    qr_payloads.append(str(payload))
            for url in [*bundle.content.extracted_urls, *urls_in_post(" ".join(
                str(item) for item in (bundle.content.metadata.get("qr_payloads") or [])
            ))]:
                if url not in links:
                    links.append(url)
            warnings.extend(w for w in bundle.content.warnings if w not in warnings)
            if media_text:
                start = len(text) + 2
                text = f"{text}\n\n{media_text}"
                segments.append({
                    "source": "video_text" if bundle.kind == "video" else "image_text",
                    "start": start, "end": len(text),
                })
        media_missing = (social.media_hints and not social.media) or any(not ref.analyzed for ref in social.media)
        if media_missing:
            warnings.append(MEDIA_UNAVAILABLE_WARNING)
        social = social.model_copy(update={
            "links": links[:20], "link_findings": assess_links(links),
        })
        handle = social.author_handle
        title = f"Post by @{handle}" if handle else f"Post on {platform_name(social.platform)}"
        return ExtractedContent(
            artifact_id=artifact.artifact_id,
            input_type=InputType.URL,
            title=title,
            text=text,
            source_url=social.canonical_url or artifact.source_url,
            extracted_urls=list(dict.fromkeys([*links, *urls_in_text(text)]))[:50],
            warnings=list(dict.fromkeys(warnings)),
            metadata={
                "social_source": social.model_dump(mode="json"),
                "social_text_segments": segments,
                "social_platform": social.platform.value,
                # QR codes read from the post's own pictures, as decoded TEXT (never opened); the security layer
                # classifies them.
                "qr_payloads": qr_payloads,
            },
        )

    def _log(self, social: RecoveredSocialContent, elapsed_ms: float) -> None:
        log_timing(
            "social_resolution",
            platform=social.platform.value, status=social.status, method=social.recovery_method.value,
            confidence=social.recovery_confidence.value, wording=social.wording_status.value,
            direct_fetch=social.direct_fetch_status.value, cached=social.cached,
            recovery_queries=len(social.recovery_queries), recovery_sources=len(social.recovery_sources),
            resolution_ms=round(elapsed_ms, 1),
        )
