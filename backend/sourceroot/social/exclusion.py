"""Keep the pages that reconstructed a post OUT of the evidence for its claim.

Recovery answers "what did the post say?". Verification asks "is that supported by independent evidence?". If a
page found while recovering the post (a copy of it, an aggregator, a news article quoting it) could also show up as
a verification source, one chain would be counted as several confirmations: the post, the article quoting the post,
the blog copying the article. This module is the guard.

``RecoveryExclusions.reason(candidate)`` says why a SEARCH CANDIDATE found during verification is not independent of
the post, or ``None`` when it may be used:

* ``recovery_source``  its URL is one of the pages recovery used, or the post's own URL (any alias host);
* ``the_post_itself``  it is a post URL on the platform with the post's own id;
* ``mentions_post_id`` the post id is in its URL or its title/snippet (an archive or aggregator of THIS post);
* ``repeats_the_post`` its title or snippet repeats a long verbatim run of the post's own words (a copy or a quote).

Government, military, intergovernmental and academic hosts are exempt from the last rule only: an official document
may legitimately quote a post's words and is still an independent origin (it is classified by the existing
source-role logic). Nothing here removes a source for being unfavourable to the claim; it removes only sources that
are the post or a copy of it.

The echo test is applied to what a search result shows (title and snippet). A page that quotes the post only deep in
its body is handled by the existing provenance/independence analysis, which treats quotation and attribution as
dependence rather than independent confirmation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from sourceroot.services.urlsafe import canonical_url
from sourceroot.social.platform import SocialPlatform, detect_social_platform

ECHO_MIN_WORDS = 8
_SHORT_POST_WORDS = 12
_INSTITUTIONAL = frozenset({"gov", "gouv", "mil", "int", "govt", "edu", "ac"})
_WORD = re.compile(r"[\w$%’'-]+", re.UNICODE)
_URL = re.compile(r"https?://\S+", re.IGNORECASE)


def _words(text: str | None) -> list[str]:
    return _WORD.findall(_URL.sub(" ", text or "").lower())


def _institutional(host: str | None) -> bool:
    labels = (host or "").lower().split(".")
    return bool(labels) and (labels[-1] in _INSTITUTIONAL or (len(labels) >= 2 and labels[-2] in _INSTITUTIONAL))


@dataclass(frozen=True)
class RecoveryExclusions:
    platform: SocialPlatform
    post_id: str | None
    urls: frozenset[str]                 # canonical URLs of the post and of every recovery source
    post_words: tuple[str, ...]

    def _echo_run(self) -> int:
        n = len(self.post_words)
        return ECHO_MIN_WORDS if n >= _SHORT_POST_WORDS else max(5, int(n * 0.8))

    def reason(self, candidate: Any) -> str | None:
        document = candidate.document
        for url in (document.url, getattr(document, "landing_url", None), getattr(document, "oa_url", None)):
            if not url:
                continue
            canon = canonical_url(url)
            if canon and canon in self.urls:
                return "recovery_source"
            seen = detect_social_platform(url)
            if seen.platform is self.platform and seen.is_post and seen.post_id == self.post_id:
                return "the_post_itself"
            if self.post_id and self.post_id in url:
                return "mentions_post_id"
        blob = f"{document.title or ''} {candidate.abstract or ''}"
        if self.post_id and re.search(rf"(?<!\d){re.escape(self.post_id)}(?!\d)", blob):
            return "mentions_post_id"
        if len(self.post_words) >= 5 and not _institutional(getattr(candidate, "source_name", None)):
            words = _words(blob)
            if words:
                match = SequenceMatcher(None, list(self.post_words), words, autojunk=False).find_longest_match(
                    0, len(self.post_words), 0, len(words),
                )
                if match.size >= self._echo_run():
                    return "repeats_the_post"
        return None

    def __call__(self, candidate: Any) -> str | None:
        return self.reason(candidate)


def exclusions_for(content: Any) -> RecoveryExclusions | None:
    """The guard for an ExtractedContent that came from a recovered social post, else None."""
    from sourceroot.social.models import RecoveredSocialContent

    raw = (getattr(content, "metadata", None) or {}).get("social_source")
    if not isinstance(raw, dict):
        return None
    try:
        social = RecoveredSocialContent.model_validate(raw)
    except Exception:                                                       # noqa: BLE001
        return None
    urls: set[str] = set()
    for url in [social.canonical_url, *(source.url for source in social.recovery_sources)]:
        canon = canonical_url(url) if url else None
        if canon:
            urls.add(canon)
    return RecoveryExclusions(
        platform=social.platform, post_id=social.post_id, urls=frozenset(urls),
        post_words=tuple(_words(social.text)),
    )
