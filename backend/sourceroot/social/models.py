"""Neutral models for shared social content.

Two jobs are kept apart on purpose:

* SOCIAL CONTENT RECOVERY: "what did the shared post actually say?"  (this package)
* CLAIM VERIFICATION:      "is what it says supported by independent evidence?"  (the existing pipeline)

``RecoveredSocialContent`` is the answer to the first question and nothing more. Every page that helped
reconstruct the post is listed as a ``RecoverySource`` and is never evidence for the claim.

``SocialSourceSection`` is the public, report-facing view of the same facts. It is additive and optional on the
report and carries no credential, cookie or raw provider payload (none is ever collected).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.social.platform import SocialPlatform

# Bumped when recovery or the shape of its output changes. Part of the social cache key.
SOCIAL_RESOLUTION_VERSION = "1"


class RecoveryMethod(str, Enum):
    DIRECT_PUBLIC_FETCH = "DIRECT_PUBLIC_FETCH"   # the platform's own public page, fetched safely
    PLATFORM_METADATA = "PLATFORM_METADATA"       # the platform's public embed (oEmbed) endpoint
    OFFICIAL_API = "OFFICIAL_API"                 # a configured official API client (none ships; pluggable)
    SEARCH_EXACT_URL = "SEARCH_EXACT_URL"         # the platform's own page, as an indexed search result
    SEARCH_POST_ID = "SEARCH_POST_ID"             # copies anchored by the post id
    SEARCH_QUOTED_COPY = "SEARCH_QUOTED_COPY"     # copies found by a quoted fragment of the text
    INDEXED_COPY = "INDEXED_COPY"                 # copies agreeing on the wording with no id anchor
    NOT_RECOVERED = "NOT_RECOVERED"


#: Methods in which the PLATFORM itself supplied the text.
FIRST_PARTY_METHODS = frozenset({
    RecoveryMethod.DIRECT_PUBLIC_FETCH, RecoveryMethod.PLATFORM_METADATA, RecoveryMethod.OFFICIAL_API,
})


class RecoveryConfidence(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNRECOVERED = "UNRECOVERED"


class WordingStatus(str, Enum):
    EXACT_TEXT = "EXACT_TEXT"
    PARTIAL_TEXT = "PARTIAL_TEXT"
    PARAPHRASE = "PARAPHRASE"
    UNKNOWN = "UNKNOWN"


class DirectFetchStatus(str, Enum):
    NOT_ATTEMPTED = "NOT_ATTEMPTED"
    FETCHED = "FETCHED"                       # a page came back and the post could be read from it
    NO_POST_CONTENT = "NO_POST_CONTENT"       # a page came back (a script shell, a login wall) with no post in it
    BLOCKED = "BLOCKED"                       # 401 / 403 / 429 / 451, or refused by URL safety
    NOT_FOUND = "NOT_FOUND"                   # 404 / 410: deleted, or never public
    UNAVAILABLE = "UNAVAILABLE"               # timeout, 5xx, a non-page answer


class MediaAccess(str, Enum):
    MEDIA_AVAILABLE = "MEDIA_AVAILABLE"
    MEDIA_UNAVAILABLE = "MEDIA_UNAVAILABLE"
    MEDIA_BLOCKED_BY_PLATFORM = "MEDIA_BLOCKED_BY_PLATFORM"
    MEDIA_NOT_PRESENT = "MEDIA_NOT_PRESENT"
    MEDIA_UNSUPPORTED = "MEDIA_UNSUPPORTED"


# --- typed outcomes -------------------------------------------------------------------------------------------------
# Overall ``status`` of a resolution.
RECOVERED = "SOCIAL_CONTENT_RECOVERED"                         # the platform itself supplied the text
RECOVERED_INDIRECTLY = "SOCIAL_CONTENT_RECOVERED_INDIRECTLY"   # exact wording from indexed public copies
PARTIALLY_RECOVERED = "SOCIAL_CONTENT_PARTIALLY_RECOVERED"     # partial wording, a paraphrase, or low confidence
NOT_RECOVERED = "SOCIAL_CONTENT_NOT_RECOVERED"
PLATFORM_UNSUPPORTED = "SOCIAL_PLATFORM_UNSUPPORTED"

# Warning codes (they join ``investigation.warnings``; they never fail an investigation by themselves).
DIRECT_FETCH_BLOCKED = "SOCIAL_DIRECT_FETCH_BLOCKED"
MEDIA_UNAVAILABLE_WARNING = "SOCIAL_MEDIA_UNAVAILABLE"
OUTCOME_CODES: tuple[str, ...] = (
    RECOVERED, RECOVERED_INDIRECTLY, PARTIALLY_RECOVERED, NOT_RECOVERED, PLATFORM_UNSUPPORTED,
)
WARNING_CODES: tuple[str, ...] = (
    DIRECT_FETCH_BLOCKED, RECOVERED_INDIRECTLY, PARTIALLY_RECOVERED, MEDIA_UNAVAILABLE_WARNING,
)
#: Typed failure codes an investigation can end with because of the social step.
FAILURE_CODES: tuple[str, ...] = (NOT_RECOVERED, PLATFORM_UNSUPPORTED)

PostKind = Literal["original", "reply", "quote", "repost"]
SourceRole = Literal["platform_page", "indexed_copy", "news_quote", "search_snippet"]
TextOrigin = Literal["post", "quoted_post", "reposted_post"]


class RecoverySource(BaseModel):
    """A page that helped reconstruct the POST. It is not evidence for the claim."""

    url: str
    domain: str | None = None
    title: str | None = None
    role: SourceRole = "search_snippet"
    signals: list[str] = Field(default_factory=list)     # e.g. exact_url, post_id, handle, quoted_text
    agrees_with_text: bool = False
    used_for: Literal["recovery"] = "recovery"


class SocialMediaRef(BaseModel):
    kind: Literal["image", "video"]
    url: str
    access: MediaAccess = MediaAccess.MEDIA_UNAVAILABLE
    reason: str | None = None                  # short code: blocked, too_large, unsupported_type, download_failed ...
    analyzed: bool = False                     # True only when the bytes really went through the media pipeline
    sha256: str | None = None


class QuotedPost(BaseModel):
    """A post the shared post quotes. Its words belong to ITS author, never to the sharer."""

    post_id: str | None = None
    author_handle: str | None = None
    author_display_name: str | None = None
    text: str | None = None
    url: str | None = None


class ReplyContext(BaseModel):
    in_reply_to_post_id: str | None = None
    in_reply_to_handle: str | None = None


class LinkFinding(BaseModel):
    """What a URL inside the post LOOKS like. The URL is never opened."""

    url: str
    host: str | None = None
    flags: list[str] = Field(default_factory=list)
    risk: Literal["NONE", "LOW", "ELEVATED"] = "NONE"


class RecoveredSocialContent(BaseModel):
    platform: SocialPlatform
    canonical_url: str | None = None
    post_id: str | None = None
    author_handle: str | None = None
    author_display_name: str | None = None
    text: str | None = None
    # Whose words ``text`` is: the shared post, or the post it quotes. The claim is attributed accordingly.
    text_origin: TextOrigin = "post"
    text_author_handle: str | None = None
    post_kind: PostKind = "original"
    published_at: datetime | None = None
    published_at_basis: Literal["platform_metadata", "derived_from_post_id", "indexed_copy"] | None = None
    media: list[SocialMediaRef] = Field(default_factory=list)
    # Media the post says it has (a "pic.x.com" link) whose address the platform did not expose.
    media_hints: int = 0
    quoted_post: QuotedPost | None = None
    reply_context: ReplyContext | None = None
    recovery_method: RecoveryMethod = RecoveryMethod.NOT_RECOVERED
    recovery_confidence: RecoveryConfidence = RecoveryConfidence.UNRECOVERED
    wording_status: WordingStatus = WordingStatus.UNKNOWN
    status: str = NOT_RECOVERED
    recovery_sources: list[RecoverySource] = Field(default_factory=list)
    direct_fetch_status: DirectFetchStatus = DirectFetchStatus.NOT_ATTEMPTED
    direct_fetch_http_status: int | None = None
    links: list[str] = Field(default_factory=list)
    link_findings: list[LinkFinding] = Field(default_factory=list)
    recovery_queries: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    resolver_version: str = SOCIAL_RESOLUTION_VERSION
    resolved_at: datetime | None = None
    cached: bool = False

    @property
    def recovered(self) -> bool:
        return bool(self.text and self.text.strip())

    @property
    def first_party(self) -> bool:
        return self.recovery_method in FIRST_PARTY_METHODS

    @property
    def reconstructed(self) -> bool:
        """True when the wording is a reconstruction rather than something the platform supplied."""
        return self.recovered and not self.first_party

    def media_access(self) -> MediaAccess:
        """One honest word for the post's media. Never AVAILABLE unless the bytes really went through analysis."""
        if any(ref.analyzed for ref in self.media):
            return MediaAccess.MEDIA_AVAILABLE
        if self.media:
            order = (
                MediaAccess.MEDIA_BLOCKED_BY_PLATFORM, MediaAccess.MEDIA_UNSUPPORTED, MediaAccess.MEDIA_UNAVAILABLE,
            )
            present = {ref.access for ref in self.media}
            return next((item for item in order if item in present), MediaAccess.MEDIA_UNAVAILABLE)
        if self.media_hints:
            blocked = self.direct_fetch_status in (DirectFetchStatus.BLOCKED, DirectFetchStatus.NO_POST_CONTENT)
            return MediaAccess.MEDIA_BLOCKED_BY_PLATFORM if blocked else MediaAccess.MEDIA_UNAVAILABLE
        return MediaAccess.MEDIA_NOT_PRESENT


# --- public view ---------------------------------------------------------------------------------------------------


class SocialSourceSection(BaseModel):
    """The report's SOCIAL SOURCE section. Optional, additive, and separate from claim, evidence and verdict.

    ``recovery_sources`` answer "what did the post say?". ``verification_source_ids`` answer "is the claim
    supported?" and are filled from the report's own evidence sources. The two groups never overlap: a page
    that only reconstructed the post is excluded from verification (``recovery_sources_excluded``).
    """

    platform: str
    canonical_url: str | None = None
    post_id: str | None = None
    author_handle: str | None = None
    author_display_name: str | None = None
    published_at: datetime | None = None
    status: str
    recovery_method: str
    recovery_confidence: str
    wording_status: str
    direct_fetch_status: str
    text_origin: str = "post"
    text_author_handle: str | None = None
    post_kind: str = "original"
    recovered_text: str | None = None
    quoted_post: QuotedPost | None = None
    reply_context: ReplyContext | None = None
    recovery_sources: list[RecoverySource] = Field(default_factory=list)
    recovery_sources_excluded: int = 0
    verification_source_ids: list[str] = Field(default_factory=list)
    media: list[SocialMediaRef] = Field(default_factory=list)
    media_access: str = "MEDIA_NOT_PRESENT"
    claim_text_source: str | None = None       # post_text | image_text | video_text, when the claim's origin is known
    link_findings: list[LinkFinding] = Field(default_factory=list)
    cached: bool = False
    summary: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
