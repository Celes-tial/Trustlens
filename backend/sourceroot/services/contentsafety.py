"""The link checkpoint: adult sites are refused before anything is fetched.

    adult_link_reason(url)      -> a short reason string, or None when the link looks fine
    adult_page_reason(markup)   -> a reason when a fetched page labels itself adult, else None

This is a local, offline screen. It cannot know every adult site, so it works in three layers:
a list of well-known adult domains, a domain or path that is plainly named for adult content, and,
once a page has been fetched, the labels adult sites put in their own HTML (the RTA label and
rating meta tags). Nothing here calls out to another service. It is deliberately narrow: a word like
"sex" inside "Essex" or "Sussex" never matches, only whole words in a name do.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

CONTENT_NOT_ALLOWED = "CONTENT_NOT_ALLOWED"
USER_MESSAGE = "This link looks like adult content, so TrustLens will not open it."
IMAGE_MESSAGE = "This image looks like adult content, so TrustLens will not check it."

# Well-known adult sites. A host matches when it is one of these or a subdomain of one.
ADULT_DOMAINS: frozenset[str] = frozenset("""
pornhub.com pornhub.org xvideos.com xvideos2.com xnxx.com xnxx.tv xhamster.com xhamster.desi xhamster2.com xhamster3.com
redtube.com youporn.com tube8.com spankbang.com eporner.com porn.com sex.com beeg.com tnaflix.com txxx.com hclips.com
thumbzilla.com motherless.com porntrex.com pornone.com porndig.com fapello.com fapello.is erome.com 4tube.com
brazzers.com realitykings.com bangbros.com naughtyamerica.com mofos.com fakehub.com nubiles.com teamskeet.com
onlyfans.com fansly.com manyvids.com clips4sale.com pornpics.com sexvid.xxx rule34.xxx rule34.us rule34.paheal.net
e-hentai.org exhentai.org nhentai.net hentaihaven.xxx hanime.tv hentai2read.com hitomi.la gelbooru.com
chaturbate.com stripchat.com bongacams.com livejasmin.com camsoda.com cam4.com myfreecams.com flirt4free.com
adultfriendfinder.com ashleymadison.com pornmd.com daftsex.com xvideos.red xnxx.health literotica.com
sexstories.com nuvid.com drtuber.com sunporno.com vporn.com pornhat.com fuq.com xmoviesforyou.com
""".split())

# Top-level domains created for adult content.
ADULT_TLDS: frozenset[str] = frozenset({"xxx", "porn", "porno", "adult", "sex", "sexy"})

# Substrings that only ever appear in adult site names (long and specific, so ordinary words never match).
_NAME_PARTS = (
    "porn", "xvideos", "xnxx", "xhamster", "redtube", "youporn", "brazzers", "hentai", "onlyfans", "chaturbate",
    "stripchat", "livejasmin", "bongacams", "camsoda", "spankbang", "rule34", "nhentai", "fapello", "xxx",
)
# Whole words (between dots, dashes, underscores or slashes) that mark adult content but are too short to match inside words.
_WORDS = frozenset({"sexcam", "sexcams", "nsfw", "nude", "nudes", "erotic", "escort", "escorts", "camgirl", "camgirls", "fetish"})
_PATH_WORDS = frozenset({"porn", "porno", "nsfw", "xxx", "hentai", "onlyfans", "rule34", "nude", "nudes"})

_SPLIT = re.compile(r"[./\-_+=&?:]+")
_RTA_LABEL = re.compile(r"RTA-5042-1996-1400-1577-RTA", re.I)
_RATING_META = re.compile(
    r"""<meta[^>]+name=["']rating["'][^>]*content=["']\s*(adult|mature|rta-5042[^"']*)\s*["']""", re.I,
)
_RATING_META_REVERSED = re.compile(
    r"""<meta[^>]+content=["']\s*(adult|mature|rta-5042[^"']*)\s*["'][^>]*name=["']rating["']""", re.I,
)


def _host_and_path(url: str) -> tuple[str, str]:
    try:
        parts = urlsplit(url.strip())
    except (ValueError, AttributeError):
        return "", ""
    host = (parts.hostname or "").lower().rstrip(".")
    return host, f"{parts.path} {parts.query}".lower()


def adult_link_reason(url: str) -> str | None:
    """Why this address looks like adult content, or None. Looks only at the text of the address."""
    host, rest = _host_and_path(url)
    if not host:
        return None
    labels = host.split(".")
    if labels[-1] in ADULT_TLDS:
        return "adult_tld"
    for count in range(2, len(labels) + 1):
        if ".".join(labels[-count:]) in ADULT_DOMAINS:
            return "adult_domain"
    if any(part in host for part in _NAME_PARTS):
        return "adult_name"
    if any(word in _WORDS for label in labels for word in _SPLIT.split(label)):
        return "adult_name"
    if any(word in _PATH_WORDS for word in _SPLIT.split(rest) if word):
        return "adult_path"
    return None


def adult_page_reason(markup: bytes | str | None) -> str | None:
    """Why a fetched page calls itself adult (RTA label or rating meta tag), or None. Reads only the start of it."""
    if not markup:
        return None
    text = markup.decode("latin-1") if isinstance(markup, bytes) else markup
    head = text[:200_000]
    if _RTA_LABEL.search(head) or _RATING_META.search(head) or _RATING_META_REVERSED.search(head):
        return "adult_label"
    return None
