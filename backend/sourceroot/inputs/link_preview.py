"""Link previews: the public title and description a site publishes about a page, for pages with no article text.

Social and video sites (TikTok, Instagram, Facebook, X, Threads, LinkedIn) serve a script shell, so the generic
page reader finds nothing. They do publish what a link preview shows (the caption or post text, the author) as
page data: Open Graph and Twitter tags, JSON-LD, and TikTok's embedded video record. That is all this reads.

It never reads what is said or shown in a video, never logs in, and never gets past a site's bot checks: a
page that is a challenge, a login wall or an error gives no preview, and the caller says so. The page is
fetched by the same SSRF-validated Fetcher as any other URL; links found in the text are not followed.
"""

from __future__ import annotations

import html as htmllib
import json
import re
from urllib.parse import urlparse

from sourceroot.inputs.convert import urls_in_text
from sourceroot.inputs.models import ExtractedContent, InputArtifact

MAX_TEXT_CHARS = 3000
MIN_TEXT_CHARS = 20

# Pages whose body text is not the post: read the preview first, the page second.
SOCIAL_HOSTS = (
    "tiktok.com", "instagram.com", "facebook.com", "fb.watch", "fb.com", "x.com", "twitter.com", "threads.net",
    "threads.com", "linkedin.com", "reddit.com", "redd.it",
)

_META = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_ATTR = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_LDJSON = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.IGNORECASE | re.DOTALL)
_TIKTOK = re.compile(r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', re.DOTALL)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_WALL = re.compile(
    r"\b(?:log in|sign in|sign up|create an account|join facebook|see more of|you must be logged in|enable javascript|"
    r"checking your browser|are you a robot|verify you are human)\b", re.IGNORECASE)
_BLANKS = re.compile(r"\n{3,}")
_GENERIC_TITLES = frozenset({"tiktok - make your day", "reddit", "facebook", "instagram", "x", "linkedin", "threads"})


def is_social(url: str | None) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in SOCIAL_HOSTS)


def _site(url: str | None) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def _meta_tags(page: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for tag in _META.findall(page):
        attrs = {k.lower(): htmllib.unescape(a or b).strip() for k, a, b in _ATTR.findall(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key and attrs.get("content"):
            found.setdefault(key, attrs["content"])
    return found


def _json_ld(page: str) -> list[dict]:
    items: list[dict] = []
    for raw in _LDJSON.findall(page):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        for entry in stack:
            if isinstance(entry, dict):
                items.extend(entry["@graph"] if isinstance(entry.get("@graph"), list) else [entry])
    return [i for i in items if isinstance(i, dict)]


def _tiktok(page: str) -> tuple[str, str] | None:
    """(caption, author) from TikTok's embedded video record, when the page is a video page."""
    match = _TIKTOK.search(page)
    if not match:
        return None
    try:
        scope = json.loads(match.group(1)).get("__DEFAULT_SCOPE__", {})
        item = scope["webapp.video-detail"]["itemInfo"]["itemStruct"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    caption = str(item.get("desc") or "").strip()
    author = item.get("author") if isinstance(item.get("author"), dict) else {}
    return (caption, str(author.get("nickname") or author.get("uniqueId") or "")) if caption else None


def preview_text(page: str) -> tuple[str, str | None, str]:
    """(text, author, source) read from a page. Empty text when the page holds nothing usable."""
    tiktok = _tiktok(page)
    if tiktok:
        return tiktok[0], tiktok[1] or None, "tiktok_video_caption"
    tags = _meta_tags(page)
    title = tags.get("og:title") or tags.get("twitter:title") or ""
    if not title:
        found = _TITLE.search(page)
        title = htmllib.unescape(found.group(1)).strip() if found else ""
    description = tags.get("og:description") or tags.get("twitter:description") or tags.get("description") or ""
    body = ""
    for entry in _json_ld(page):
        title = title or str(entry.get("headline") or entry.get("name") or "")
        description = description or str(entry.get("description") or "")
        body = body or str(entry.get("articleBody") or "")
    parts = [p.strip() for p in (title, description, body) if p and p.strip()]
    parts = [p for p in parts if p.casefold() not in _GENERIC_TITLES and not _WALL.search(p)]
    unique: list[str] = []
    for part in parts:
        if not any(part.casefold() in other.casefold() for other in unique):
            unique.append(part)
    return "\n\n".join(unique), None, "open_graph_and_json_ld"


def link_preview_content(artifact: InputArtifact, fetched, page: str) -> ExtractedContent | None:
    """ExtractedContent from a fetched page's preview data, or None when it has no usable text."""
    text, author, source = preview_text(page)
    text = _BLANKS.sub("\n\n", htmllib.unescape(text)).strip()[:MAX_TEXT_CHARS]
    if len(text) < MIN_TEXT_CHARS:
        return None
    site = _site(fetched.final_url or artifact.source_url)
    return ExtractedContent(
        artifact_id=artifact.artifact_id,
        input_type=artifact.input_type,
        title=text.split("\n", 1)[0][:200],
        text=text,
        source_url=artifact.source_url,
        final_url=fetched.final_url,
        extracted_urls=urls_in_text(text),
        warnings=[f"Only the link preview text that {site} publishes (title, caption or description) was read, "
                  "not the full page, the video's speech or its pictures. Upload the video, a screenshot or "
                  "the text to check more."],
        metadata={**dict(artifact.metadata), "link_preview": {"site": site, "author": author, "text_source": source}},
        mime_type=fetched.declared_content_type,
        sha256=fetched.sha256,
        redirect_chain=list(fetched.redirect_chain or []),
    )
