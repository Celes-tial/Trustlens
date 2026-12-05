"""YouTube links: the video's public title and description, clearly labelled as such.

A YouTube page is a script shell, so the generic page reader finds no text in it. The page does carry the
video's public title, channel and description as data, and that is all this reads. It does NOT read what is
said in the video: YouTube serves its captions only to its own player, and this app does not work around
that. The result says so in a warning and in its metadata, so a report is never taken for a check of the
spoken words. To check those, the user uploads the video file or pastes the transcript as text.

The page is fetched by the same SSRF-validated Fetcher as any other URL. Nothing here follows a link found
in the description.
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlparse

from sourceroot.inputs.convert import urls_in_text
from sourceroot.inputs.models import ExtractedContent, InputArtifact, InputProcessingError

MAX_DESCRIPTION_CHARS = 3000
MIN_TEXT_CHARS = 20
NOT_SPOKEN_WARNING = (
    "Only the video's public title and description were read. What is said in the video was not checked: "
    "upload the video file or paste its transcript as text to check that."
)

_ID = re.compile(r"^[\w-]{11}$")
_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}
_BLANKS = re.compile(r"\n{3,}")


def youtube_video_id(url: str | None) -> str | None:
    """The 11-character video id of a YouTube video link, or None for anything else."""
    try:
        parts = urlparse((url or "").strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host not in _HOSTS:
        return None
    if host.endswith("youtu.be"):
        candidate = parts.path.strip("/").split("/")[0]
    elif parts.path == "/watch":
        candidate = (parse_qs(parts.query).get("v") or [""])[0]
    else:
        pieces = [p for p in parts.path.split("/") if p]
        candidate = pieces[1] if len(pieces) >= 2 and pieces[0] in ("shorts", "embed", "live", "v") else ""
    return candidate if _ID.match(candidate) else None


def video_details(html: str) -> dict:
    """The page's `videoDetails` object (title, author, shortDescription), or {} when it is not there."""
    marker = html.find('"videoDetails":')
    if marker < 0:
        return {}
    start = html.find("{", marker)
    if start < 0:
        return {}
    try:
        details, _ = json.JSONDecoder().raw_decode(html[start:])
    except ValueError:
        return {}
    return details if isinstance(details, dict) else {}


def youtube_content(artifact: InputArtifact, fetched, html: str, video_id: str) -> ExtractedContent:
    """ExtractedContent from a fetched YouTube page. Raises when the page holds no usable title or description."""
    details = video_details(html)
    title = str(details.get("title") or "").strip()
    description = _BLANKS.sub("\n\n", str(details.get("shortDescription") or "").strip())[:MAX_DESCRIPTION_CHARS]
    text = "\n\n".join(part for part in (title, description) if part)
    if len(text) < MIN_TEXT_CHARS:
        raise InputProcessingError(
            "parse",
            "this YouTube link has no readable title or description; upload the video file or paste its transcript",
        )
    return ExtractedContent(
        artifact_id=artifact.artifact_id,
        input_type=artifact.input_type,
        title=title or None,
        text=text,
        source_url=artifact.source_url,
        final_url=fetched.final_url,
        extracted_urls=urls_in_text(text),
        warnings=[NOT_SPOKEN_WARNING],
        metadata={**dict(artifact.metadata), "youtube": {
            "video_id": video_id,
            "channel": str(details.get("author") or "") or None,
            "text_source": "title_and_description",
            "spoken_words_checked": False,
        }},
        mime_type=fetched.declared_content_type,
        sha256=fetched.sha256,
        redirect_chain=list(fetched.redirect_chain or []),
    )
