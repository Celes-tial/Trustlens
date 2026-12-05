"""The report's SOCIAL SOURCE section: how the shared post was obtained, said honestly.

Built from a ``RecoveredSocialContent`` and nothing else. The wording of every line follows what actually happened:
a post that was reconstructed from indexed copies is never described as "opened", a paraphrase is never quoted as the
post's own words, and media that was not analysed is never reported as analysed.

The section is separate from claim, evidence and verdict. It never feeds the verdict (that is the verification
pipeline's job), and the sources listed in it (``recovery_sources``) are not evidence for the claim.
"""

from __future__ import annotations

from sourceroot.social.models import (
    DIRECT_FETCH_BLOCKED,
    PARTIALLY_RECOVERED,
    PLATFORM_UNSUPPORTED,
    DirectFetchStatus,
    MediaAccess,
    RecoveredSocialContent,
    RecoveryConfidence,
    RecoveryMethod,
    SocialSourceSection,
    WordingStatus,
)
from sourceroot.social.platform import SocialPlatform

_PLATFORM_NAME = {
    SocialPlatform.X: "X",
    SocialPlatform.YOUTUBE: "YouTube",
    SocialPlatform.TIKTOK: "TikTok",
    SocialPlatform.INSTAGRAM: "Instagram",
    SocialPlatform.FACEBOOK: "Facebook",
}
_RECOVERY_LINE = {
    RecoveryMethod.DIRECT_PUBLIC_FETCH: "Read from the platform's public page",
    RecoveryMethod.PLATFORM_METADATA: "Read from the platform's public embed",
    RecoveryMethod.OFFICIAL_API: "Read through the platform's official API",
    RecoveryMethod.SEARCH_EXACT_URL: "Recovered indirectly (the platform's own page, as indexed by a search engine)",
    RecoveryMethod.SEARCH_POST_ID: "Recovered indirectly (indexed public copies that name the post's id)",
    RecoveryMethod.SEARCH_QUOTED_COPY: "Recovered indirectly (indexed public copies found by a quoted fragment)",
    RecoveryMethod.INDEXED_COPY: "Recovered indirectly (indexed public copies that agree on the wording)",
    RecoveryMethod.NOT_RECOVERED: "Not recovered",
}
_DIRECT_LINE = {
    DirectFetchStatus.NOT_ATTEMPTED: "Not attempted",
    DirectFetchStatus.FETCHED: "Succeeded",
    DirectFetchStatus.NO_POST_CONTENT: "Blocked by platform (the page held no post: a script or login page)",
    DirectFetchStatus.BLOCKED: "Blocked by platform",
    DirectFetchStatus.NOT_FOUND: "Not found (the post may be deleted or not public)",
    DirectFetchStatus.UNAVAILABLE: "Unavailable",
}
_WORDING_LINE = {
    WordingStatus.EXACT_TEXT: "Exact text",
    WordingStatus.PARTIAL_TEXT: "Partial text (some of the original wording may be missing)",
    WordingStatus.PARAPHRASE: "Paraphrase (a description of the post, not its original wording)",
    WordingStatus.UNKNOWN: "Unknown",
}
_MEDIA_LINE = {
    MediaAccess.MEDIA_AVAILABLE: "Available and analysed",
    MediaAccess.MEDIA_UNAVAILABLE: "Present but could not be downloaded, so it was not analysed",
    MediaAccess.MEDIA_BLOCKED_BY_PLATFORM: "Present but blocked by the platform, so it was not analysed",
    MediaAccess.MEDIA_UNSUPPORTED: "Present but in an unsupported form or size, so it was not analysed",
    MediaAccess.MEDIA_NOT_PRESENT: "None found",
}


def platform_name(platform: SocialPlatform) -> str:
    return _PLATFORM_NAME.get(platform, platform.value.title())


def transparency_line(social: RecoveredSocialContent) -> str:
    """One plain sentence on how the text was obtained. Never claims the post was opened when it was not."""
    name = platform_name(social.platform)
    if social.status == PLATFORM_UNSUPPORTED:
        return f"TrustLens does not recover {name} posts yet."
    if not social.recovered:
        return (
            f"Direct access to the {name} post was unavailable and no reliable public copy of it could be found, "
            "so its wording could not be recovered and its claims were not checked."
        )
    if social.first_party:
        how = "public page" if social.recovery_method is RecoveryMethod.DIRECT_PUBLIC_FETCH else (
            "public embed" if social.recovery_method is RecoveryMethod.PLATFORM_METADATA else "official API"
        )
        return f"TrustLens read the post text from the {name} {how}."
    blocked = social.direct_fetch_status in (
        DirectFetchStatus.BLOCKED, DirectFetchStatus.NO_POST_CONTENT, DirectFetchStatus.UNAVAILABLE,
        DirectFetchStatus.NOT_FOUND,
    ) or DIRECT_FETCH_BLOCKED in social.warnings
    lead = f"Direct access to the {name} post was unavailable. " if blocked else ""
    if social.wording_status is WordingStatus.PARAPHRASE:
        return lead + "TrustLens found only a description of the post in indexed public copies, not its own words."
    return lead + "TrustLens recovered the post text from indexed public copies."


def summary_lines(social: RecoveredSocialContent, *, excluded: int = 0) -> list[str]:
    name = platform_name(social.platform)
    lines = [transparency_line(social), f"Platform: {name}"]
    if social.author_handle or social.author_display_name:
        author = f"@{social.author_handle}" if social.author_handle else ""
        if social.author_display_name:
            author = f"{author} ({social.author_display_name})".strip()
        lines.append(f"Author: {author}")
    if social.canonical_url:
        lines.append(f"Post: {social.canonical_url}")
    lines.append(f"Recovery: {_RECOVERY_LINE[social.recovery_method]}")
    lines.append(f"Direct fetch: {_DIRECT_LINE[social.direct_fetch_status]}")
    lines.append(f"Recovery confidence: {social.recovery_confidence.value}")
    if social.recovered:
        lines.append(f"Wording: {_WORDING_LINE[social.wording_status]}")
        if social.text_origin == "quoted_post" and social.text_author_handle:
            lines.append(f"The claim is the quoted post's, by @{social.text_author_handle}, not the sharer's.")
        elif social.text_origin == "reposted_post" and social.text_author_handle:
            lines.append(f"This is a repost; the words are @{social.text_author_handle}'s.")
        if social.recovery_confidence is RecoveryConfidence.LOW or social.wording_status is WordingStatus.PARAPHRASE:
            lines.append("Recovery confidence is low: the recovered text is not presented as the post's exact wording.")
    lines.append(f"Media: {_MEDIA_LINE[social.media_access()]}")
    if social.recovery_sources:
        lines.append(
            f"Recovery sources: {len(social.recovery_sources)} (used only to reconstruct the post; "
            "not evidence for the claim)"
        )
    if excluded:
        lines.append(f"Excluded from verification as copies of the post: {excluded}")
    risky = [item for item in social.link_findings if item.risk == "ELEVATED"]
    if risky:
        lines.append(f"Links in the post that look risky (not opened): {len(risky)}")
    return lines


def build_section(
    social: RecoveredSocialContent,
    *,
    excluded: int = 0,
    verification_source_ids: list[str] | None = None,
    claim_text_source: str | None = None,
) -> SocialSourceSection:
    return SocialSourceSection(
        platform=social.platform.value,
        canonical_url=social.canonical_url,
        post_id=social.post_id,
        author_handle=social.author_handle,
        author_display_name=social.author_display_name,
        published_at=social.published_at,
        status=social.status,
        recovery_method=social.recovery_method.value,
        recovery_confidence=social.recovery_confidence.value,
        wording_status=social.wording_status.value,
        direct_fetch_status=social.direct_fetch_status.value,
        text_origin=social.text_origin,
        text_author_handle=social.text_author_handle,
        post_kind=social.post_kind,
        recovered_text=social.text,
        quoted_post=social.quoted_post,
        reply_context=social.reply_context,
        recovery_sources=list(social.recovery_sources),
        recovery_sources_excluded=excluded,
        verification_source_ids=list(verification_source_ids or []),
        media=list(social.media),
        media_access=social.media_access().value,
        claim_text_source=claim_text_source,
        link_findings=list(social.link_findings),
        cached=social.cached,
        summary=summary_lines(social, excluded=excluded),
        warnings=list(social.warnings),
    )


def is_incomplete(social: RecoveredSocialContent) -> bool:
    """True when the text is only a partial or low-confidence reconstruction: the run must not finish COMPLETE."""
    return social.status == PARTIALLY_RECOVERED


def social_from_content(content: object) -> RecoveredSocialContent | None:
    """The recovered post an ExtractedContent carries (set by the social adapter), or None for any other input."""
    raw = (getattr(content, "metadata", None) or {}).get("social_source")
    if not isinstance(raw, dict):
        return None
    try:
        return RecoveredSocialContent.model_validate(raw)
    except Exception:                                                       # noqa: BLE001
        return None


def claim_text_source(content: object, span_start: int | None) -> str | None:
    """Where the claim text was read: ``post_text``, ``image_text`` or ``video_text``."""
    segments = (getattr(content, "metadata", None) or {}).get("social_text_segments") or []
    if span_start is None:
        return None
    for segment in segments:
        if segment.get("start", 0) <= span_start < segment.get("end", 0):
            return segment.get("source")
    return None
