"""Builds the social input adapter from settings. The composition root (``runtime.py``) calls this."""

from __future__ import annotations

from typing import Any

from sourceroot.services.fetch import StreamTransport
from sourceroot.services.urlsafe import Resolver
from sourceroot.social.adapter import SocialInputAdapter
from sourceroot.social.cache import SocialCache, build_social_cache
from sourceroot.social.http import PublicHttp
from sourceroot.social.recovery import SearchRecovery
from sourceroot.social.resolver import OfficialPostSource


def build_social_adapter(
    settings: Any,
    *,
    fetcher: Any,
    web_search: Any | None = None,
    http_transport: StreamTransport | None = None,
    resolver: Resolver | None = None,
    cache: SocialCache | None = None,
    official: OfficialPostSource | None = None,
) -> SocialInputAdapter | None:
    """None when SOCIAL_RESOLUTION_ENABLED is false, so a social URL then takes the ordinary web path.

    ``web_search`` is the provider the SearchRouter already registers for the general web (or None when none is
    configured, in which case recovery by search is simply not attempted).
    """
    if not getattr(settings, "social_resolution_enabled", True):
        return None
    search = None
    if web_search is not None and getattr(settings, "social_search_recovery_enabled", True):
        search = SearchRecovery(web_search, max_queries=getattr(settings, "social_recovery_max_queries", 6))
    return SocialInputAdapter(
        fetcher=fetcher,
        settings=settings,
        http=PublicHttp(settings, transport=http_transport, resolver=resolver),
        search=search,
        cache=cache if cache is not None else build_social_cache(settings),
        official=official,
    )
