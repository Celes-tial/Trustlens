"""Read a post out of what a platform publicly serves: page metadata and the public embed (oEmbed) answer.

Both parsers are tolerant and bounded, never execute anything, and refuse to invent. A page that is only a script
shell, a login wall or an error page yields NO post (``None``), so it can never be mistaken for the post's text.
They return plain values; deciding what to do with them stays in the resolver.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser

MAX_HTML_BYTES = 600_000

# What an unauthenticated visit to a platform often returns instead of the post.
_SHELL = re.compile(
    r"(?:javascript (?:is )?(?:not available|disabled)|enable javascript|please enable|log ?in to|sign ?in to|"
    r"sign up|create an account|something went wrong|try again|(?:this )?(?:account|page) (?:doesn.t|does not) exist|"
    r"this post is unavailable|these posts are protected|you(?:'| a)?re (?:being )?rate limited|"
    r"verify (?:that )?you are (?:a )?human|access denied|just a moment)",
    re.IGNORECASE,
)
_PIC = re.compile(r"\s*\bpic\.(?:twitter|x)\.com/\S+", re.IGNORECASE)
_STATUS_ID = re.compile(r"/status(?:es)?/(\d{1,20})")


@dataclass
class PostMeta:
    text: str | None = None
    author_name: str | None = None
    handle: str | None = None
    published: datetime | None = None
    image_urls: list[str] = field(default_factory=list)
    video_urls: list[str] = field(default_factory=list)
    media_hints: int = 0                       # media the text says exist (a "pic.x.com" link) even with no URL
    links: list[str] = field(default_factory=list)
    post_id: str | None = None                 # the id the page itself names, when it names one


def clean_text(value: str | None) -> str | None:
    """Unescape, strip the platform's display wrapper quotes and collapse whitespace. ``None`` if nothing is left."""
    if not value:
        return None
    text = " ".join(html.unescape(value).split())
    for left, right in (("“", "”"), ('"', '"'), ("‘", "’")):
        if len(text) > 1 and text.startswith(left) and text.endswith(right):
            text = text[1:-1].strip()
            break
    return text or None


def looks_like_shell(text: str | None) -> bool:
    """True for a login wall / script shell / error message offered in place of a post."""
    if not text:
        return True
    return bool(_SHELL.search(text)) and len(text) < 200


# --- HTML metadata -------------------------------------------------------------------------------------------------


class _MetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, list[str]] = {}
        self.canonical: str | None = None
        self.title: str | None = None
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (values.get("property") or values.get("name") or "").strip().lower()
            content = values.get("content", "")
            if key and content:
                self.meta.setdefault(key, []).append(content)
        elif tag == "link" and values.get("rel", "").lower() == "canonical" and values.get("href"):
            self.canonical = values["href"]
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title = (self.title or "") + data


def _first(meta: dict[str, list[str]], *keys: str) -> str | None:
    for key in keys:
        for value in meta.get(key, []):
            if value.strip():
                return value
    return None


_TITLE_HANDLE = re.compile(r"^(?P<name>.+?)\s*\(@(?P<handle>[A-Za-z0-9_]{1,15})\)\s+on\s+(?:X|Twitter)\b", re.IGNORECASE)
_TITLE_PLAIN = re.compile(r"^(?P<name>.+?)\s+on\s+(?:X|Twitter)\b", re.IGNORECASE)


def parse_post_page(raw: bytes) -> PostMeta | None:
    """The post named by a public page's own metadata, or None when the page holds no post."""
    parser = _MetaParser()
    try:
        parser.feed(raw[:MAX_HTML_BYTES].decode("utf-8", "replace"))
        parser.close()
    except Exception:                                         # noqa: BLE001 - malformed markup is just "no post"
        return None
    text = clean_text(_first(parser.meta, "og:description", "twitter:description", "description"))
    if text is None or looks_like_shell(text):
        return None
    meta = PostMeta(text=_PIC.sub("", text).strip() or None)
    if meta.text is None:
        return None
    title = clean_text(_first(parser.meta, "og:title", "twitter:title")) or clean_text(parser.title)
    if title:
        match = _TITLE_HANDLE.match(title) or _TITLE_PLAIN.match(title)
        if match:
            meta.author_name = match.group("name").strip() or None
            if "handle" in match.groupdict():
                meta.handle = match.group("handle").lower()
    for url in (parser.canonical, _first(parser.meta, "og:url")):
        found = _STATUS_ID.search(url or "")
        if found:
            meta.post_id = found.group(1)
            break
    meta.image_urls = [u for u in parser.meta.get("og:image", []) + parser.meta.get("twitter:image", []) if u.strip()]
    meta.video_urls = [
        u for key in ("og:video:secure_url", "og:video:url", "og:video", "twitter:player:stream")
        for u in parser.meta.get(key, []) if u.strip()
    ]
    meta.image_urls = list(dict.fromkeys(meta.image_urls))
    meta.video_urls = list(dict.fromkeys(meta.video_urls))
    stamp = _first(parser.meta, "article:published_time", "og:published_time")
    if stamp:
        meta.published = _parse_iso(stamp)
    return meta


def _parse_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# --- oEmbed ---------------------------------------------------------------------------------------------------------


class _EmbedParser(HTMLParser):
    """Reads the blockquote an X embed returns: the post's paragraph, its links, and the byline."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paragraph: list[str] = []
        self.byline: list[str] = []
        self.links: list[str] = []
        self.byline_links: list[tuple[str, str]] = []
        self._depth_p = 0
        self._seen_p = False
        self._after_p = False
        self._href: str | None = None
        self._anchor_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k.lower(): (v or "") for k, v in attrs}
        if tag == "p" and not self._seen_p:
            self._depth_p += 1
        elif tag == "br" and self._depth_p:
            self.paragraph.append(" ")
        elif tag == "a":
            self._href = values.get("href", "")
            self._anchor_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "p" and self._depth_p:
            self._depth_p -= 1
            if self._depth_p == 0:
                self._seen_p = True
                self._after_p = True
        elif tag == "a" and self._href is not None:
            if self._depth_p and self._href:
                self.links.append(self._href)
            elif self._after_p and self._href:
                self.byline_links.append((self._href, "".join(self._anchor_text).strip()))
            self._href = None

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._anchor_text.append(data)
        if self._depth_p:
            self.paragraph.append(data)
        elif self._after_p:
            self.byline.append(data)


_BYLINE = re.compile(r"^\W*(?P<name>.+?)\s*\(@(?P<handle>[A-Za-z0-9_]{1,15})\)", re.DOTALL)


def parse_oembed(body: bytes) -> PostMeta | None:
    """The post inside an X oEmbed JSON answer, or None. ``html`` is parsed, never rendered or executed."""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("html"), str):
        return None
    parser = _EmbedParser()
    try:
        parser.feed(data["html"])
        parser.close()
    except Exception:                                         # noqa: BLE001
        return None
    raw_text = "".join(parser.paragraph)
    hints = len(re.findall(r"\bpic\.(?:twitter|x)\.com/", raw_text, flags=re.IGNORECASE))
    text = clean_text(_PIC.sub("", raw_text))
    if text is None or looks_like_shell(text):
        return None
    meta = PostMeta(text=text, media_hints=hints, links=[u for u in parser.links if u.startswith("http")])
    if isinstance(data.get("author_name"), str) and data["author_name"].strip():
        meta.author_name = " ".join(data["author_name"].split())
    byline = " ".join(" ".join(parser.byline).split())
    found = _BYLINE.match(byline)
    if found:
        meta.handle = found.group("handle").lower()
        meta.author_name = meta.author_name or found.group("name").strip()
    if not meta.handle and isinstance(data.get("author_url"), str):
        tail = data["author_url"].rstrip("/").rsplit("/", 1)[-1]
        if re.fullmatch(r"[A-Za-z0-9_]{1,15}", tail):
            meta.handle = tail.lower()
    for href, label in parser.byline_links:
        found_id = _STATUS_ID.search(href)
        if found_id:
            meta.post_id = found_id.group(1)
            meta.published = _parse_long_date(label)
            break
    return meta


def _parse_long_date(label: str) -> datetime | None:
    for pattern in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(label.strip(), pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None
