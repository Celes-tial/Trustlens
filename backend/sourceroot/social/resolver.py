"""The provider-neutral social resolver abstraction.

``SocialURLResolver`` turns one recognised social post URL into a ``RecoveredSocialContent``: what the post said, how
it was obtained, how sure we are, and which pages helped. A resolver answers "what did the post say?" and never "is
it true?". The investigation runner never sees a platform name; it calls the input adapter, which picks a resolver
here.

Only X is implemented in this phase. YouTube, TikTok, Instagram and Facebook have resolvers that say honestly that
the platform is not supported yet, so the adapter falls back to the ordinary web path for them and a failure there
is typed ``SOCIAL_PLATFORM_UNSUPPORTED`` rather than a bare fetch error. Official APIs are pluggable through
``OfficialPostSource``; none ships, and none is required.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol, runtime_checkable

from sourceroot.social.http import PublicHttp
from sourceroot.social.metrics import METRICS, SocialMetrics
from sourceroot.social.models import (
    PLATFORM_UNSUPPORTED,
    RecoveredSocialContent,
)
from sourceroot.social.platform import SocialPlatform, SocialUrl
from sourceroot.social.recovery import SearchRecovery


@runtime_checkable
class OfficialPostSource(Protocol):
    """A configured official API client. Optional; no paid API is ever required and none ships."""

    def fetch_post(self, target: SocialUrl) -> RecoveredSocialContent | None: ...


@dataclass
class ResolverContext:
    fetcher: Any                                   # services.fetch.Fetcher (or anything with .fetch(url) -> FetchResult)
    settings: Any
    http: PublicHttp | None = None
    search: SearchRecovery | None = None
    official: OfficialPostSource | None = None
    metrics: SocialMetrics = field(default_factory=lambda: METRICS)
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(timezone.utc))


@runtime_checkable
class SocialURLResolver(Protocol):
    platform: SocialPlatform

    def resolve(self, target: SocialUrl, ctx: ResolverContext) -> RecoveredSocialContent: ...


class UnsupportedResolver:
    """A recognised platform with no recovery implemented yet. Says so; never guesses."""

    def __init__(self, platform: SocialPlatform) -> None:
        self.platform = platform

    def resolve(self, target: SocialUrl, ctx: ResolverContext) -> RecoveredSocialContent:
        return RecoveredSocialContent(
            platform=target.platform, canonical_url=target.canonical_url, post_id=target.post_id,
            author_handle=target.handle, status=PLATFORM_UNSUPPORTED,
            warnings=[f"{target.platform.value.lower()}_recovery_not_implemented"], resolved_at=ctx.clock(),
        )


class YouTubeResolver(UnsupportedResolver):
    def __init__(self) -> None:
        super().__init__(SocialPlatform.YOUTUBE)


class TikTokResolver(UnsupportedResolver):
    def __init__(self) -> None:
        super().__init__(SocialPlatform.TIKTOK)


class InstagramResolver(UnsupportedResolver):
    def __init__(self) -> None:
        super().__init__(SocialPlatform.INSTAGRAM)


class FacebookResolver(UnsupportedResolver):
    def __init__(self) -> None:
        super().__init__(SocialPlatform.FACEBOOK)


class GenericWebResolver(UnsupportedResolver):
    """An ordinary web page is read by the existing ``UrlInputAdapter``; this exists so the registry is total."""

    def __init__(self) -> None:
        super().__init__(SocialPlatform.GENERIC)


def default_resolvers() -> dict[SocialPlatform, SocialURLResolver]:
    from sourceroot.social.x import XResolver

    return {
        SocialPlatform.X: XResolver(),
        SocialPlatform.YOUTUBE: YouTubeResolver(),
        SocialPlatform.TIKTOK: TikTokResolver(),
        SocialPlatform.INSTAGRAM: InstagramResolver(),
        SocialPlatform.FACEBOOK: FacebookResolver(),
        SocialPlatform.GENERIC: GenericWebResolver(),
    }
