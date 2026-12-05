"""X (formerly Twitter) post resolver.

A bounded ladder, each rung stopping the ladder as soon as the post's text is in hand:

1. VALIDATE      The URL is canonicalized and goes through the existing SSRF validation (inside the fetcher).
2. DIRECT FETCH  One safe, unauthenticated GET of the post's public page through the existing ``Fetcher``. X usually
                 answers with a script shell or a refusal; that is recorded (``BLOCKED`` / ``NO_POST_CONTENT``), not
                 hidden, and not worked around.
3. METADATA      A configured official client (``OfficialPostSource``; none ships), else X's PUBLIC embed endpoint
                 (``publish.twitter.com/oembed``): a documented, unauthenticated, free endpoint meant for exactly this.
4. SEARCH        Recovery by search through the router's web provider: the exact URL, the post id, handle + id, then
                 a distinctive quoted fragment. Scored deterministically (``scoring.py``); a page that only mentions
                 the same person is ignored.

It never logs in, never uses or stores cookies, never solves or evades an anti-bot check, never reads a protected
post, and never calls a paid API. If the post cannot be recovered, the answer says so (``NOT_RECOVERED``).

What the resolver returns is the POST's content. The pages that helped are ``recovery_sources`` and are never
verification evidence.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from sourceroot.social.links import assess_links, urls_in_post
from sourceroot.social.models import (
    DIRECT_FETCH_BLOCKED,
    DirectFetchStatus,
    NOT_RECOVERED,
    PARTIALLY_RECOVERED,
    RECOVERED,
    RECOVERED_INDIRECTLY,
    RecoveredSocialContent,
    RecoveryConfidence,
    RecoveryMethod,
    ReplyContext,
    SocialMediaRef,
    WordingStatus,
)
from sourceroot.social.page import PostMeta, parse_oembed, parse_post_page
from sourceroot.social.platform import SocialPlatform, SocialUrl, x_post_time_ms
from sourceroot.social.resolver import ResolverContext

OEMBED_URL = "https://publish.twitter.com/oembed"
OEMBED_HOSTS = frozenset({"publish.twitter.com"})
#: The only hosts X's own media is served from. A media URL anywhere else is never downloaded.
MEDIA_HOSTS = frozenset({"twimg.com"})
_OEMBED_MAX_BYTES = 200_000

_RETWEET = re.compile(r"^RT @(?P<handle>[A-Za-z0-9_]{1,15}):\s*(?P<rest>.+)$", re.DOTALL)
_REPLY = re.compile(r"^(?P<mentions>(?:@[A-Za-z0-9_]{1,15}\s+)+)(?P<rest>.+)$", re.DOTALL)
_ELLIPSIS = re.compile(r"(?:…|\.{3})\s*$")
_AVATAR = ("/profile_images/", "/profile_banners/", "/emoji/", "/card_img/")


class XResolver:
    platform = SocialPlatform.X

    def resolve(self, target: SocialUrl, ctx: ResolverContext) -> RecoveredSocialContent:
        out = RecoveredSocialContent(
            platform=SocialPlatform.X, canonical_url=target.canonical_url, post_id=target.post_id,
            author_handle=target.handle, resolved_at=ctx.clock(),
        )
        millis = x_post_time_ms(target.post_id)
        if millis:
            out.published_at = datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
            out.published_at_basis = "derived_from_post_id"
        settings = ctx.settings

        meta: PostMeta | None = None
        method = RecoveryMethod.NOT_RECOVERED
        if getattr(settings, "social_direct_fetch_enabled", True):
            meta = self._direct(target, ctx, out)
            method = RecoveryMethod.DIRECT_PUBLIC_FETCH
        if meta is None:
            meta, method = self._metadata(target, ctx, out)
        if meta is not None:
            self._first_party(out, meta, method)
        elif getattr(settings, "social_search_recovery_enabled", True) and ctx.search is not None:
            self._indirect(target, ctx, out)

        self._finish(out, ctx)
        return out

    # -- 2. direct public fetch ------------------------------------------------------------------------------------

    def _direct(self, target: SocialUrl, ctx: ResolverContext, out: RecoveredSocialContent) -> PostMeta | None:
        result = ctx.fetcher.fetch(target.canonical_url)
        out.direct_fetch_http_status = getattr(result, "http_status", None)
        if not result.ok:
            status = result.http_status
            reason = (result.reason_code or "").rsplit(":", 1)[-1]
            if status in (401, 403, 429, 451) or reason == "ssrf_blocked":
                out.direct_fetch_status = DirectFetchStatus.BLOCKED
                out.warnings.append(DIRECT_FETCH_BLOCKED)
                ctx.metrics.add("social_direct_fetch_blocked")
            elif status in (404, 410):
                out.direct_fetch_status = DirectFetchStatus.NOT_FOUND
                out.warnings.append("post_not_found_may_be_deleted_or_private")
            else:
                out.direct_fetch_status = DirectFetchStatus.UNAVAILABLE
            return None
        try:
            data = Path(result.blob_path).read_bytes() if result.blob_path else b""
        except OSError:
            data = b""
        meta = parse_post_page(data)
        if meta is None or (meta.post_id and meta.post_id != target.post_id):
            # A page came back, but it is a script shell, a login wall or another post: no content, and blocked.
            out.direct_fetch_status = DirectFetchStatus.NO_POST_CONTENT
            out.warnings.append(DIRECT_FETCH_BLOCKED)
            ctx.metrics.add("social_direct_fetch_blocked")
            return None
        out.direct_fetch_status = DirectFetchStatus.FETCHED
        ctx.metrics.add("social_direct_fetch_success")
        return meta

    # -- 3. official / public platform metadata ----------------------------------------------------------------------

    def _metadata(
        self, target: SocialUrl, ctx: ResolverContext, out: RecoveredSocialContent,
    ) -> tuple[PostMeta | None, RecoveryMethod]:
        if ctx.official is not None:
            try:
                official = ctx.official.fetch_post(target)
            except Exception:                                  # noqa: BLE001 - a client bug is "no answer"
                official = None
            if official is not None and official.recovered:
                self._adopt_official(out, official)
                return PostMeta(text=official.text), RecoveryMethod.OFFICIAL_API
        if not getattr(ctx.settings, "social_oembed_enabled", True) or ctx.http is None:
            return None, RecoveryMethod.NOT_RECOVERED
        handle = target.handle or "i"
        embed = f"{OEMBED_URL}?" + urlencode({
            "url": f"https://twitter.com/{handle}/status/{target.post_id}", "omit_script": "1", "dnt": "true",
        })
        outcome = ctx.http.get(
            embed, allowed_hosts=OEMBED_HOSTS, max_bytes=_OEMBED_MAX_BYTES, accept="application/json",
            content_types=("application/json", "text/javascript", "text/plain"),
        )
        if not outcome.ok:
            out.warnings.append(f"platform_metadata_{outcome.label}")
            return None, RecoveryMethod.NOT_RECOVERED
        meta = parse_oembed(outcome.body)
        if meta is None or (meta.post_id and meta.post_id != target.post_id):
            out.warnings.append("platform_metadata_no_post")
            return None, RecoveryMethod.NOT_RECOVERED
        return meta, RecoveryMethod.PLATFORM_METADATA

    @staticmethod
    def _adopt_official(out: RecoveredSocialContent, official: RecoveredSocialContent) -> None:
        for name in ("author_handle", "author_display_name", "quoted_post", "reply_context", "post_kind",
                     "media", "text_author_handle", "text_origin"):
            value = getattr(official, name)
            if value:
                setattr(out, name, value)
        out.published_at = official.published_at or out.published_at
        out.published_at_basis = official.published_at_basis or out.published_at_basis
        out.media_hints = official.media_hints

    # -- first-party text ------------------------------------------------------------------------------------------

    def _first_party(self, out: RecoveredSocialContent, meta: PostMeta, method: RecoveryMethod) -> None:
        text = (meta.text or "").strip()
        out.recovery_method = method
        out.recovery_confidence = RecoveryConfidence.HIGH
        out.status = RECOVERED
        if meta.handle:
            out.author_handle = meta.handle
        out.author_display_name = meta.author_name or out.author_display_name
        if meta.published and out.published_at is None:
            out.published_at = meta.published
            out.published_at_basis = "platform_metadata"
        out.links = list(dict.fromkeys([*urls_in_post(text), *meta.links]))
        out.media_hints = max(out.media_hints, meta.media_hints)
        if not out.media:
            out.media = _media_refs(meta)
        self._classify(out, text)
        if out.wording_status is WordingStatus.PARTIAL_TEXT:
            out.status = PARTIALLY_RECOVERED

    def _classify(self, out: RecoveredSocialContent, text: str) -> None:
        """Repost / reply from the text's own form; quoted wording is attributed to ITS author, never the sharer's."""
        retweet = _RETWEET.match(text)
        if retweet:
            out.post_kind = "repost"
            out.text_origin = "reposted_post"
            out.text_author_handle = retweet.group("handle").lower()
            text = retweet.group("rest").strip()
        else:
            reply = _REPLY.match(text)
            if reply and out.post_kind == "original":
                out.post_kind = "reply"
                first = reply.group("mentions").split()[0].lstrip("@").lower()
                out.reply_context = out.reply_context or ReplyContext(in_reply_to_handle=first)
        quoted = out.quoted_post
        if quoted is not None and quoted.text and len(text.split()) < 3:
            # The sharer added (almost) nothing; the claim, if any, is the quoted post's, and says so.
            out.post_kind = "quote"
            out.text_origin = "quoted_post"
            out.text_author_handle = quoted.author_handle
            text = quoted.text
        elif quoted is not None and out.post_kind == "original":
            out.post_kind = "quote"
        truncated = bool(_ELLIPSIS.search(text))
        out.text = text
        out.wording_status = WordingStatus.PARTIAL_TEXT if truncated else WordingStatus.EXACT_TEXT
        if truncated:
            out.warnings.append("text_may_be_truncated")

    # -- 4. search recovery ----------------------------------------------------------------------------------------

    def _indirect(self, target: SocialUrl, ctx: ResolverContext, out: RecoveredSocialContent) -> None:
        ctx.metrics.add("social_search_recovery_attempts")
        outcome = ctx.search.recover(target)                   # type: ignore[union-attr]
        score = outcome.score
        out.recovery_queries = list(outcome.queries)
        out.recovery_sources = list(score.sources)
        out.warnings.extend(w for w in score.warnings if w not in out.warnings)
        if outcome.unavailable:
            out.warnings.append("recovery_search_unavailable")
        if not score.text:
            return
        out.recovery_method = score.method
        out.recovery_confidence = score.confidence
        out.wording_status = score.wording
        out.text = score.text
        out.text_origin = "post"
        out.links = urls_in_post(score.text)
        if score.wording is WordingStatus.EXACT_TEXT and score.confidence in (
            RecoveryConfidence.HIGH, RecoveryConfidence.MEDIUM,
        ):
            out.status = RECOVERED_INDIRECTLY
        else:
            out.status = PARTIALLY_RECOVERED

    # -- close out -------------------------------------------------------------------------------------------------

    def _finish(self, out: RecoveredSocialContent, ctx: ResolverContext) -> None:
        if out.recovered:
            out.link_findings = assess_links(out.links)
            if out.status == RECOVERED_INDIRECTLY or out.status == RECOVERED:
                ctx.metrics.add("social_recovery_success")
            else:
                ctx.metrics.add("social_recovery_partial")
            return
        out.status = NOT_RECOVERED
        out.recovery_method = RecoveryMethod.NOT_RECOVERED
        out.recovery_confidence = RecoveryConfidence.UNRECOVERED
        out.wording_status = WordingStatus.UNKNOWN
        ctx.metrics.add("social_recovery_failed")


def _media_refs(meta: PostMeta) -> list[SocialMediaRef]:
    refs: list[SocialMediaRef] = []
    for url in meta.video_urls:
        refs.append(SocialMediaRef(kind="video", url=url))
    for url in meta.image_urls:
        if any(marker in url for marker in _AVATAR):
            continue                                          # an avatar is not the post's media
        if "_video_thumb" in url:
            if not meta.video_urls:                           # a video exists, but its address was not exposed
                refs.append(SocialMediaRef(kind="video", url=url, reason="video_not_exposed"))
            continue
        refs.append(SocialMediaRef(kind="image", url=url))
    return refs[:4]
