"""Headlines for the home screen: a short, region-aware list from a fixed set of established outlets.

Only the feeds listed here are ever fetched. A request chooses a country code, never a URL, so the
endpoint cannot be pointed at another server. Each article link must stay on the outlet's own
domain. Results are cached for a short while so the outlets are not asked on every page load.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import APIRouter, Depends, Query
from lxml import etree, html as lxml_html

from sourceroot.api.auth import AuthUser, current_user
from sourceroot.services.urlsafe import is_safe_url

_LOG = logging.getLogger(__name__)

CACHE_SECONDS = 900
FETCH_TIMEOUT = 8.0
MAX_FEED_BYTES = 2_000_000
PER_FEED = 6
RESULT_SIZE = 12
IMAGE_CACHE_SECONDS = 6 * 3600
PAGE_BYTES = 120_000            # enough of an article page to reach its <head>
PAGE_TIMEOUT = 4.0
PAGE_CONCURRENCY = 6
SUMMARY_CHARS = 240
MEDIA_NS = "http://search.yahoo.com/mrss/"
CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    domains: tuple[str, ...]   # an article link must be on one of these
    lang: str = "en"


FEEDS: dict[str, Feed] = {
    "npr": Feed("NPR", "https://feeds.npr.org/1001/rss.xml", ("npr.org",)),
    "pbs": Feed("PBS NewsHour", "https://www.pbs.org/newshour/feeds/rss/headlines", ("pbs.org",)),
    "bbc_us": Feed("BBC News", "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml", ("bbc.co.uk", "bbc.com")),
    "bbc_uk": Feed("BBC News", "https://feeds.bbci.co.uk/news/uk/rss.xml", ("bbc.co.uk", "bbc.com")),
    "bbc_world": Feed("BBC News", "https://feeds.bbci.co.uk/news/world/rss.xml", ("bbc.co.uk", "bbc.com")),
    "bbc_africa": Feed("BBC News", "https://feeds.bbci.co.uk/news/world/africa/rss.xml", ("bbc.co.uk", "bbc.com")),
    "bbc_asia": Feed("BBC News", "https://feeds.bbci.co.uk/news/world/asia/rss.xml", ("bbc.co.uk", "bbc.com")),
    "bbc_india": Feed("BBC News", "https://feeds.bbci.co.uk/news/world/asia/india/rss.xml", ("bbc.co.uk", "bbc.com")),
    "bbc_latam": Feed("BBC News", "https://feeds.bbci.co.uk/news/world/latin_america/rss.xml", ("bbc.co.uk", "bbc.com")),
    "bbc_mundo": Feed("BBC Mundo", "https://feeds.bbci.co.uk/mundo/rss.xml", ("bbc.co.uk", "bbc.com"), "es"),
    "bbc_brasil": Feed("BBC Brasil", "https://feeds.bbci.co.uk/portuguese/rss.xml", ("bbc.co.uk", "bbc.com"), "pt"),
    "guardian_uk": Feed("The Guardian", "https://www.theguardian.com/uk-news/rss", ("theguardian.com",)),
    "guardian_au": Feed("The Guardian", "https://www.theguardian.com/australia-news/rss", ("theguardian.com",)),
    "elpais_mx": Feed("El País", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/mexico/portada", ("elpais.com",), "es"),
    "elpais_es": Feed("El País", "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/portada", ("elpais.com",), "es"),
    "jornada": Feed("La Jornada", "https://www.jornada.com.mx/rss/edicion.xml?v=1", ("jornada.com.mx",), "es"),
    "dw_en": Feed("DW", "https://rss.dw.com/xml/rss-en-all", ("dw.com",)),
    "dw_es": Feed("DW Español", "https://rss.dw.com/xml/rss-sp-all", ("dw.com",), "es"),
    "dw_de": Feed("DW", "https://rss.dw.com/xml/rss-de-all", ("dw.com",), "de"),
    "dw_pt": Feed("DW Brasil", "https://rss.dw.com/xml/rss-br-all", ("dw.com",), "pt"),
    "cbc": Feed("CBC News", "https://www.cbc.ca/webfeed/rss/rss-topstories", ("cbc.ca",)),
    "abc_au": Feed("ABC News (Australia)", "https://www.abc.net.au/news/feed/51120/rss.xml", ("abc.net.au",)),
    "hindu": Feed("The Hindu", "https://www.thehindu.com/news/national/feeder/default.rss", ("thehindu.com",)),
    "france24": Feed("France 24", "https://www.france24.com/en/rss", ("france24.com",)),
    "rte": Feed("RTÉ News", "https://www.rte.ie/feeds/rss/?index=/news/", ("rte.ie",)),
}

# Where a few worldwide headlines come from when a region has its own feeds, and what everyone else gets.
WORLD = ("bbc_world", "dw_en", "france24")

# Country code -> its own feeds. Countries not listed fall back to their part of the world, then WORLD.
BY_COUNTRY: dict[str, tuple[str, ...]] = {
    "US": ("npr", "pbs", "bbc_us"),
    "CA": ("cbc", "bbc_us"),
    "GB": ("bbc_uk", "guardian_uk"),
    "IE": ("rte", "bbc_uk"),
    "AU": ("abc_au", "guardian_au"),
    "NZ": ("guardian_au", "bbc_world"),
    "MX": ("elpais_mx", "jornada", "bbc_mundo"),
    "ES": ("elpais_es", "dw_es"),
    "IN": ("hindu", "bbc_india"),
    "DE": ("dw_de", "dw_en"),
    "AT": ("dw_de", "dw_en"),
    "CH": ("dw_de", "dw_en"),
    "BR": ("bbc_brasil", "dw_pt"),
    "PT": ("dw_pt", "bbc_world"),
    "FR": ("france24", "bbc_world"),
}
LATIN_AMERICA = frozenset("AR BO CL CO CR CU DO EC GT HN NI PA PE PY SV UY VE PR".split())
AFRICA = frozenset("DZ AO BJ BW BF BI CM CV CF TD KM CG CD CI DJ EG GQ ER SZ ET GA GM GH GN GW KE LS LR LY MG MW ML MR MU MA MZ NA NE NG RW ST SN SC SL SO ZA SS SD TZ TG TN UG ZM ZW".split())
ASIA = frozenset("AF BD BT BN KH CN HK ID JP KZ KG LA MY MV MN MM NP KP PK PH SG KR LK TW TJ TH TL TM UZ VN".split())


def feeds_for(region: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(the region's own feeds, the worldwide feeds that fill the rest of the list)."""
    code = region.upper()
    if code in BY_COUNTRY:
        return BY_COUNTRY[code], WORLD
    if code in LATIN_AMERICA:
        return ("bbc_mundo", "dw_es", "bbc_latam"), WORLD
    if code in AFRICA:
        return ("bbc_africa",), WORLD
    if code in ASIA:
        return ("bbc_asia",), WORLD
    return (), WORLD


_cache: dict[str, tuple[float, list[dict]]] = {}


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _on_domain(url: str, domains: tuple[str, ...]) -> bool:
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    return parts.scheme in ("http", "https") and any(host == d or host.endswith("." + d) for d in domains)


_IMG_TAG = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)
_NOT_A_PHOTO = re.compile(r"pixel|tracking|1x1|spacer|\.gif(\?|$)|\.svg(\?|$)", re.I)


_BBC_SIZED = re.compile(r"(ichef\.bbci\.co\.uk/ace/(?:standard|ws)/)\d+/")
_BRIGHTSPOT = re.compile(r"crop/(\d+)x(\d+)\+\d+\+\d+/resize/(\d+)x(\d+)!")
_ABC_CROP = re.compile(r"cropH=(\d+)&cropW=(\d+)")
_RTE_SIZED = re.compile(r"(rte\.ie/images/[0-9a-f-]+)-\d+\.jpg")
_WIDTH_HINTS = (re.compile(r"[?&]width=(\d+)"), re.compile(r"/ace/(?:standard|ws)/(\d+)/"), re.compile(r"-(\d{3,4})\.jpg"), re.compile(r"/w:(\d+)"))
SMALL_PICTURE = 600          # a feed picture narrower than this is replaced by the article page's own picture when it has one


def _upgrade(url: str) -> str:
    """Ask the outlet's own image server for a bigger size of the same picture, where the address allows it.

    These are all the outlets' ordinary resize addresses; a picture that cannot be enlarged is left as it was."""
    url = _BBC_SIZED.sub(r"\g<1>976/", url)                         # BBC serves 976px wide
    if (m := _BRIGHTSPOT.search(url)) and int(m.group(3)) > 1600:    # NPR sends 5850px (1.6 MB); 1400px is plenty
        width = 1400
        url = url.replace(f"resize/{m.group(3)}x{m.group(4)}!", f"resize/{width}x{round(width * int(m.group(2)) / int(m.group(1)))}!")
    if "abc-cdn.net.au" in url and (m := _ABC_CROP.search(url)):     # ABC Australia: same crop, 1600px wide
        url = re.sub(r"width=\d+&height=\d+", f"width=1600&height={round(1600 * int(m.group(1)) / int(m.group(2)))}", url)
    return _RTE_SIZED.sub(r"\g<1>-1600.jpg", url)                   # RTÉ serves 1600px


def _picture_width(url: str) -> int | None:
    """How wide the picture at this address is, when the address says so. None when it does not."""
    if re.search(r"static\.dw\.com/image/\d+_30\d\.", url):      # DW's small rendition, about 460px
        return 460
    for pattern in _WIDTH_HINTS:
        if m := pattern.search(url):
            return int(m.group(1))
    return None


def _https_image(url: str | None) -> str | None:
    """An image address the page may show: https only, nothing that looks like a tracking pixel, as large as the outlet serves."""
    url = _clean(url)
    if not url or len(url) > 600 or _NOT_A_PHOTO.search(url):
        return None
    return _upgrade(url) if urlparse(url).scheme == "https" else None


def _summary(node, title: str) -> str:
    """A short plain-text teaser from the item's description: no markup, no repeat of the title, cut at a word."""
    raw = node.findtext("description") or ""
    if "<" in raw:
        try:
            raw = lxml_html.fromstring(f"<div>{raw}</div>").text_content()
        except (etree.ParserError, ValueError):
            raw = re.sub(r"<[^>]+>", " ", raw)
    text = _clean(raw)
    if len(text) < 30 or text.lower().startswith(title.lower()[:40]):
        return ""
    if len(text) <= SUMMARY_CHARS:
        return text
    return text[:SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def _feed_image(node) -> str | None:
    """The best picture an item carries: the widest landscape one among its media tags, else an image enclosure, else the first <img> in its HTML."""
    found: list[tuple[bool, int, str]] = []
    for tag in ("thumbnail", "content"):
        for element in node.iter(f"{{{MEDIA_NS}}}{tag}"):
            kind = (element.get("type") or element.get("medium") or "image").lower()
            url = _https_image(element.get("url")) if "image" in kind else None
            if not url:
                continue
            width, height = (int(element.get(k) or 0) if str(element.get(k) or "").isdigit() else 0 for k in ("width", "height"))
            landscape = not (width and height) or 1.3 <= width / height <= 2.4
            found.append((landscape, width, url))
    if found:
        return max(found, key=lambda row: (row[0], row[1]))[2]
    for element in node.iter("enclosure"):
        if "image" in (element.get("type") or "").lower() and (url := _https_image(element.get("url"))):
            return url
    for markup in (node.findtext(f"{{{CONTENT_NS}}}encoded"), node.findtext("description")):
        for match in _IMG_TAG.finditer(markup or ""):
            if url := _https_image(match.group(1)):
                return url
    return None


def parse_feed(xml: bytes, feed: Feed) -> list[dict]:
    """Headlines from an RSS document. Anything malformed or pointing off the outlet's domain is skipped."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, recover=True)
    try:
        root = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError:
        return []
    if root is None:
        return []
    items: list[dict] = []
    for node in root.iter("item"):
        title = _clean(node.findtext("title"))
        link = _clean(node.findtext("link"))
        if not title or not link or not _on_domain(link, feed.domains):
            continue
        published = None
        raw = _clean(node.findtext("pubDate"))
        if raw:
            try:
                published = parsedate_to_datetime(raw).timestamp()
            except (TypeError, ValueError):
                published = None
        items.append({"title": title[:220], "url": link, "source": feed.name, "lang": feed.lang, "published": published,
                      "image": _feed_image(node), "summary": _summary(node, title)})
        if len(items) >= PER_FEED:
            break
    return items


async def fetch_feed(client: httpx.AsyncClient, key: str) -> list[dict]:
    """One feed's headlines, from the cache when fresh. A feed that fails gives an empty list, never an error."""
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < CACHE_SECONDS:
        return hit[1]
    feed = FEEDS[key]
    try:
        response = await client.get(feed.url, headers={"User-Agent": "TrustLens/0.1 (headline reader)"})
        response.raise_for_status()
        items = parse_feed(response.content[:MAX_FEED_BYTES], feed)
    except (httpx.HTTPError, OSError) as exc:
        _LOG.warning("news feed %s failed: %s", key, type(exc).__name__)
        return hit[1] if hit else []
    _cache[key] = (now, items)
    return items


def _round_robin(lists: list[list[dict]]) -> list[dict]:
    merged: list[dict] = []
    for index in range(max((len(rows) for rows in lists), default=0)):
        merged.extend(rows[index] for rows in lists if index < len(rows))
    return merged


def blend(own: list[dict], world: list[dict], size: int = RESULT_SIZE) -> list[dict]:
    """Mostly the region's headlines: three of every four, the rest worldwide. No story twice."""
    seen: set[str] = set()
    own_rows = [row for row in own if not (row["url"] in seen or seen.add(row["url"]))]
    world_rows = [row for row in world if not (row["url"] in seen or seen.add(row["url"]))]
    if not own_rows:
        return world_rows[:size]
    out: list[dict] = []
    while len(out) < size and (own_rows or world_rows):
        for pool, take in ((own_rows, 3), (world_rows, 1)):
            for _ in range(take):
                if pool and len(out) < size:
                    out.append(pool.pop(0))
    return out


_image_cache: dict[str, tuple[float, str | None]] = {}
IMAGE_CACHE_MAX = 500


async def _page_image(client: httpx.AsyncClient, gate: asyncio.Semaphore, url: str) -> str | None:
    """The article page's own preview picture (og:image), for outlets whose feed has none. Cached for hours."""
    now = time.monotonic()
    hit = _image_cache.get(url)
    if hit and now - hit[0] < IMAGE_CACHE_SECONDS:
        return hit[1]
    found: str | None = None
    try:
        target = url
        async with gate:
            for _hop in range(4):
                async with client.stream("GET", target, timeout=PAGE_TIMEOUT, follow_redirects=False,
                                         headers={"User-Agent": "TrustLens/0.1 (headline reader)"}) as response:
                    if response.is_redirect and response.headers.get("location"):
                        target = urljoin(target, response.headers["location"])
                        if not is_safe_url(target):  # never follow a redirect to localhost or a private address
                            raise ValueError("unsafe redirect")
                        continue
                    response.raise_for_status()
                    head = b""
                    async for chunk in response.aiter_bytes():
                        head += chunk
                        if len(head) >= PAGE_BYTES or b"</head>" in head:
                            break
                    break
            else:
                raise ValueError("too many redirects")
        doc = lxml_html.fromstring(head[:PAGE_BYTES])
        for query in ("//meta[@property='og:image']/@content", "//meta[@name='twitter:image']/@content"):
            for raw in doc.xpath(query):
                if found := _https_image(urljoin(target, raw)):
                    break
            if found:
                break
    except (httpx.HTTPError, OSError, ValueError, etree.ParserError):
        found = None
    if len(_image_cache) >= IMAGE_CACHE_MAX:
        _image_cache.clear()  # a few hundred headlines is a day or two; refetching them costs little
    _image_cache[url] = (now, found)
    return found


async def add_missing_images(client: httpx.AsyncClient, rows: list[dict]) -> None:
    """Fill in or improve the picture of the rows that will be shown, a few pages at a time."""
    gate = asyncio.Semaphore(PAGE_CONCURRENCY)
    # no picture at all, or a feed picture too small to show sharply: try the article page's own picture
    wanted = [row for row in rows if not row.get("image") or (_picture_width(row["image"]) or SMALL_PICTURE) < SMALL_PICTURE]
    found = await asyncio.gather(*(_page_image(client, gate, row["url"]) for row in wanted))
    for row, image in zip(wanted, found):
        if image:
            row["image"] = image
        elif not row.get("image"):
            row["image"] = None


router = APIRouter()


# Kept out of the OpenAPI document: the committed API contract covers investigations only.
@router.get("/api/news", include_in_schema=False)
async def news(
    region: str = Query("", max_length=2, pattern=r"^[A-Za-z]{0,2}$"),
    user: AuthUser = Depends(current_user),
) -> dict:
    own_keys, world_keys = feeds_for(region)
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=True) as client:
        own_rows, world_rows = await asyncio.gather(
            asyncio.gather(*(fetch_feed(client, key) for key in own_keys)),
            asyncio.gather(*(fetch_feed(client, key) for key in world_keys)),
        )
        rows = blend(_round_robin(list(own_rows)), _round_robin(list(world_rows)))
        await add_missing_images(client, rows)
    return {"region": region.upper(), "items": rows}
