"""Social platform detection and URL canonicalization. Pure string work: no network, no DNS.

``detect_social_platform(url)`` says which platform a shared URL belongs to and, for a post, which post it is
(account, post id, one canonical URL). Tracking parameters (``?s=20``, ``?t=...``, ``utm_*``, ``igshid``) and
fragments are dropped from the canonical form; a post is identified by its platform and id, never by the
parameters a share button appended.

This module does not decide whether a URL is SAFE to fetch. That stays with ``services.urlsafe.validate_url``,
which every fetch in this package goes through.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import parse_qs, urlsplit


class SocialPlatform(str, Enum):
    X = "X"
    YOUTUBE = "YOUTUBE"
    TIKTOK = "TIKTOK"
    INSTAGRAM = "INSTAGRAM"
    FACEBOOK = "FACEBOOK"
    GENERIC = "GENERIC"       # an ordinary web page
    UNKNOWN = "UNKNOWN"       # not an http(s) URL we can read


@dataclass(frozen=True)
class SocialUrl:
    platform: SocialPlatform
    original: str
    canonical_url: str | None = None      # one stable URL for the post; None when it is not a post
    handle: str | None = None             # account, lower-case, without "@"
    post_id: str | None = None
    host: str | None = None

    @property
    def is_post(self) -> bool:
        return self.platform not in (SocialPlatform.GENERIC, SocialPlatform.UNKNOWN) and bool(self.post_id)

    @property
    def is_social(self) -> bool:
        return self.platform not in (SocialPlatform.GENERIC, SocialPlatform.UNKNOWN)


# --- hosts ---------------------------------------------------------------------------------------------------------

# X, its former name, and the link-preview front ends that serve the SAME post at the same path.
X_HOSTS = frozenset({
    "x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com",
})
YOUTUBE_HOSTS = frozenset({"youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "youtube-nocookie.com"})
TIKTOK_HOSTS = frozenset({"tiktok.com", "m.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"})
INSTAGRAM_HOSTS = frozenset({"instagram.com", "instagr.am"})
FACEBOOK_HOSTS = frozenset({"facebook.com", "m.facebook.com", "mbasic.facebook.com", "fb.com", "fb.watch"})

_HANDLE = r"[A-Za-z0-9_]{1,15}"
_X_STATUS = re.compile(rf"^/(?P<handle>{_HANDLE})/status(?:es)?/(?P<id>\d{{1,20}})(?:/.*)?$")
_X_STATUS_NO_HANDLE = re.compile(r"^/(?:i/(?:web/)?)status/(?P<id>\d{1,20})(?:/.*)?$")
_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_TIKTOK_VIDEO = re.compile(r"^/@(?P<handle>[A-Za-z0-9_.]{1,40})/video/(?P<id>\d{5,25})(?:/.*)?$")
_IG_POST = re.compile(r"^/(?:[A-Za-z0-9_.]{1,30}/)?(?P<kind>p|reel|reels|tv)/(?P<id>[A-Za-z0-9_-]{5,20})(?:/.*)?$")
_FB_POST = re.compile(r"^/(?P<handle>[A-Za-z0-9.\-]{1,80})/(?:posts|videos)/(?P<id>[A-Za-z0-9_\-:]{5,60})(?:/.*)?$")


def _host_matches(host: str, hosts: frozenset[str]) -> bool:
    return host in hosts or any(host.endswith("." + known) for known in hosts if "." in known and known.count(".") == 1)


def _normalized_host(host: str) -> str:
    host = host.lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def detect_social_platform(url: str | None) -> SocialUrl:
    """Which platform, and which post. Never raises; an unreadable URL is ``UNKNOWN``."""
    original = url if isinstance(url, str) else ""
    try:
        parts = urlsplit(original.strip())
        host = _normalized_host(parts.hostname or "")
    except ValueError:
        return SocialUrl(SocialPlatform.UNKNOWN, original)
    if parts.scheme.lower() not in ("http", "https") or not host:
        return SocialUrl(SocialPlatform.UNKNOWN, original)
    path = parts.path or "/"
    query = parse_qs(parts.query)

    if _host_matches(host, X_HOSTS):
        return _x(original, host, path)
    if _host_matches(host, YOUTUBE_HOSTS):
        return _youtube(original, host, path, query)
    if _host_matches(host, TIKTOK_HOSTS):
        return _tiktok(original, host, path)
    if _host_matches(host, INSTAGRAM_HOSTS):
        return _instagram(original, host, path)
    if _host_matches(host, FACEBOOK_HOSTS):
        return _facebook(original, host, path, query)
    return SocialUrl(SocialPlatform.GENERIC, original, host=host)


#: First path segments that are X routes, not account names (``/i/status/<id>`` has no handle).
_X_RESERVED = frozenset({"i", "intent", "share", "home", "explore", "search", "settings", "messages", "hashtag"})


def _x(original: str, host: str, path: str) -> SocialUrl:
    match = _X_STATUS.match(path)
    if match and match.group("handle").lower() not in _X_RESERVED:
        handle, post_id = match.group("handle").lower(), match.group("id")
        return SocialUrl(SocialPlatform.X, original, f"https://x.com/{handle}/status/{post_id}", handle, post_id, host)
    match = _X_STATUS_NO_HANDLE.match(path)
    if match:
        post_id = match.group("id")
        return SocialUrl(SocialPlatform.X, original, f"https://x.com/i/status/{post_id}", None, post_id, host)
    return SocialUrl(SocialPlatform.X, original, host=host)       # a profile, a list, the home page: not a post


def _youtube(original: str, host: str, path: str, query: dict[str, list[str]]) -> SocialUrl:
    video = None
    if host == "youtu.be":
        candidate = path.strip("/").split("/")[0]
        video = candidate if _YT_ID.match(candidate) else None
    elif path == "/watch":
        candidate = (query.get("v") or [""])[0]
        video = candidate if _YT_ID.match(candidate) else None
    else:
        match = re.match(r"^/(?:shorts|live|embed|v)/([A-Za-z0-9_-]{11})(?:/.*)?$", path)
        video = match.group(1) if match else None
    if not video:
        return SocialUrl(SocialPlatform.YOUTUBE, original, host=host)
    return SocialUrl(SocialPlatform.YOUTUBE, original, f"https://www.youtube.com/watch?v={video}", None, video, host)


def _tiktok(original: str, host: str, path: str) -> SocialUrl:
    match = _TIKTOK_VIDEO.match(path)
    if match:
        handle, post_id = match.group("handle").lower(), match.group("id")
        return SocialUrl(
            SocialPlatform.TIKTOK, original, f"https://www.tiktok.com/@{handle}/video/{post_id}", handle, post_id, host,
        )
    return SocialUrl(SocialPlatform.TIKTOK, original, host=host)  # short links (vm.tiktok.com/...) hide the id


def _instagram(original: str, host: str, path: str) -> SocialUrl:
    match = _IG_POST.match(path)
    if not match:
        return SocialUrl(SocialPlatform.INSTAGRAM, original, host=host)
    kind = "reel" if match.group("kind") in ("reel", "reels") else match.group("kind")
    post_id = match.group("id")
    return SocialUrl(
        SocialPlatform.INSTAGRAM, original, f"https://www.instagram.com/{kind}/{post_id}", None, post_id, host,
    )


def _facebook(original: str, host: str, path: str, query: dict[str, list[str]]) -> SocialUrl:
    match = _FB_POST.match(path)
    if match:
        handle, post_id = match.group("handle").lower(), match.group("id")
        return SocialUrl(
            SocialPlatform.FACEBOOK, original, f"https://www.facebook.com/{handle}/posts/{post_id}", handle, post_id,
            host,
        )
    if path in ("/permalink.php", "/story.php"):
        story = (query.get("story_fbid") or [""])[0]
        owner = (query.get("id") or [""])[0]
        if story.isdigit() and owner.isdigit():
            return SocialUrl(
                SocialPlatform.FACEBOOK, original,
                f"https://www.facebook.com/permalink.php?story_fbid={story}&id={owner}", None, story, host,
            )
    return SocialUrl(SocialPlatform.FACEBOOK, original, host=host)


# --- helpers shared with the recovery and exclusion code ----------------------------------------------------------

# Twitter's post ids are "snowflakes": the top bits are a millisecond timestamp. Deterministic and offline.
_SNOWFLAKE_EPOCH_MS = 1_288_834_974_657


def x_post_time_ms(post_id: str | None) -> int | None:
    """When an X post was created, from its id alone (None for an id that cannot be a modern snowflake)."""
    if not post_id or not post_id.isdigit():
        return None
    value = int(post_id)
    if value < 1 << 22:                       # pre-snowflake ids carry no time
        return None
    return (value >> 22) + _SNOWFLAKE_EPOCH_MS
