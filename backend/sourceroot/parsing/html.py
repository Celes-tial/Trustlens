"""HTML -> ParsedDocument with readability-lxml (main content) + BeautifulSoup (structure).

    bytes -> decode -> readability.Document(...).summary() -> BeautifulSoup
          -> strip script/style/nav/aside/footer/forms/cookie & ad containers
          -> headings / paragraphs / list items / tables / captions in document order
          -> [too little text? retry on the full body minus noise] -> ParsedDocument

This is not a browser. No JavaScript runs. A page whose server-returned HTML has no
meaningful text (typical of JS-rendered apps) is a typed `scanned_no_text` failure
with detail "javascript_required" when the markup says so — never silent emptiness.
Link-only list items (menus) are dropped; anchor text inside a real paragraph stays.
"""

from __future__ import annotations

import logging
import re
import time

from bs4 import BeautifulSoup, NavigableString, Tag, UnicodeDammit

from sourceroot.parsing.models import MIN_HTML_CHARS, ParsedBlock, ParsedDocument, ParsedTable, ParseError

# readability logs a full traceback at ERROR for unparseable input; we handle that
# case ourselves (fallback extraction / typed failure), so keep its logger quiet.
logging.getLogger("readability.readability").setLevel(logging.CRITICAL)

_WS = re.compile(r"\s+")
NOISE_TAGS = ("script", "style", "noscript", "nav", "header", "footer", "aside", "form", "iframe", "svg",
              "button", "template", "select", "input", "menu", "dialog")
_NOISE_ATTR = re.compile(
    r"(^|[\s_-])(nav|navbar|menu|sidebar|side-bar|footer|header|cookie|consent|banner|advert|adsense|"
    r"ad-slot|ads?|promo|sponsor|share|social|breadcrumb|related|recommend|newsletter|subscribe|popup|modal)"
    r"($|[\s_-])", re.IGNORECASE)
_NOISE_ROLE = {"navigation", "banner", "contentinfo", "complementary", "search", "dialog", "menu", "menubar"}
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_JS_HINT = re.compile(r"(enable|requires?|turn on)\s+javascript|javascript\s+(is\s+)?(required|disabled)", re.IGNORECASE)
_MIN_LOOSE_TEXT = 40      # bare text directly inside a container must be at least this long
READABILITY_MIN_SHARE = 0.5   # readability must keep at least half of the body text to be trusted


def _text(node: Tag | NavigableString) -> str:
    return _WS.sub(" ", node.get_text(" ", strip=True) if isinstance(node, Tag) else str(node)).strip()


def decode_html(data: bytes) -> str:
    dammit = UnicodeDammit(data, ["utf-8", "windows-1252", "latin-1"])
    return dammit.unicode_markup or data.decode("utf-8", errors="replace")


def _is_noise(tag: Tag) -> bool:
    if tag.name in NOISE_TAGS:
        return True
    if (tag.get("role") or "").lower() in _NOISE_ROLE:
        return True
    if tag.get("hidden") is not None or (tag.get("aria-hidden") or "").lower() == "true":
        return True
    ident = " ".join([*(tag.get("class") or []), tag.get("id") or ""])
    return bool(ident and _NOISE_ATTR.search(ident))


def strip_noise(soup: Tag) -> None:
    for tag in list(soup.find_all(True)):
        if getattr(tag, "decomposed", False):      # removed with an ancestor already
            continue
        if _is_noise(tag) and tag.name not in ("body", "html", "main", "article"):
            tag.decompose()


def _link_only(li: Tag) -> bool:
    """A list item that is just a link (or links) is a menu, not body evidence."""
    text = _text(li)
    links = li.find_all("a")
    if not links:
        return False
    link_text = _WS.sub(" ", " ".join(a.get_text(" ", strip=True) for a in links)).strip()
    return text == link_text or len(text) - len(link_text) < 3


class _Collector:
    def __init__(self) -> None:
        self.blocks: list[ParsedBlock] = []
        self.tables: list[ParsedTable] = []
        self.section: str | None = None
        self._last = ""

    def add(self, kind: str, text: str) -> None:
        text = _WS.sub(" ", text).strip()
        if not text or text == self._last:
            return
        self._last = text
        if kind == "heading":
            self.blocks.append(ParsedBlock(ordinal=len(self.blocks), kind="heading", text=text))
            self.section = text
        else:
            self.blocks.append(ParsedBlock(ordinal=len(self.blocks), kind=kind, text=text, section=self.section))  # type: ignore[arg-type]

    def add_table(self, table: Tag) -> None:
        rows: list[list[str]] = []
        for tr in table.find_all("tr"):
            cells = [_text(td) for td in tr.find_all(("td", "th"))]
            if any(cells):
                rows.append(cells)
        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
            cap = table.find("caption")
            self.tables.append(ParsedTable(ordinal=len(self.tables), rows=rows, section=self.section,
                                           caption=_text(cap) or None if cap else None))
        elif rows:                                   # layout table: keep its text as paragraphs
            for r in rows:
                self.add("paragraph", " ".join(c for c in r if c))

    def walk(self, node: Tag) -> None:
        for child in list(node.children):
            if isinstance(child, NavigableString):
                # Bare text inside a container (no <p>): keep it only if substantial.
                # Comments / doctype / CDATA are NavigableString subclasses — skipped.
                if type(child) is NavigableString:
                    text = _text(child)
                    if len(text) >= _MIN_LOOSE_TEXT:
                        self.add("paragraph", text)
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower()
            if name in HEADINGS:
                self.add("heading", _text(child))
            elif name == "p":
                self.add("paragraph", _text(child))
            elif name == "li":
                if not _link_only(child):
                    nested = child.find(("ul", "ol"))
                    if nested:
                        own = _WS.sub(" ", "".join(s for s in child.find_all(string=True, recursive=False))).strip()
                        if own:
                            self.add("list_item", own)
                        self.walk(child)
                    else:
                        self.add("list_item", _text(child))
            elif name == "table":
                self.add_table(child)
            elif name == "figcaption":
                self.add("caption", _text(child))
            elif name in ("pre", "blockquote"):
                self.add("paragraph", _text(child))
            elif name == "a":
                # A bare anchor directly inside a container (not within a paragraph) is
                # navigation-like: never body evidence on its own.
                continue
            else:
                self.walk(child)


def _meta_refresh(soup: BeautifulSoup) -> bool:
    for meta in soup.find_all("meta"):
        if (meta.get("http-equiv") or "").strip().lower() == "refresh":
            return True
    return False


def _collect(root: Tag) -> _Collector:
    col = _Collector()
    col.walk(root)
    return col


def _chars(col: _Collector) -> int:
    return sum(len(b.text) for b in col.blocks) + sum(len(c) for t in col.tables for r in t.rows for c in r)


def parse_html_bytes(
    data: bytes,
    *,
    sha256: str | None = None,
    source_url: str | None = None,
    final_url: str | None = None,
    min_chars: int = MIN_HTML_CHARS,
) -> ParsedDocument:
    """Parse HTML bytes in-process. Raises ParseError for typed failures."""
    started = time.perf_counter()
    warnings: list[str] = []
    if not data.strip():
        raise ParseError("scanned_no_text", "empty HTML body")
    if b"\x00" in data[:8192]:
        raise ParseError("corrupt", "binary content (NUL bytes) is not HTML")
    html = decode_html(data)

    full = BeautifulSoup(html, "lxml")
    title = None
    if full.title and full.title.string:
        title = _WS.sub(" ", full.title.string).strip() or None
    js_required = bool(_JS_HINT.search(full.get_text(" ", strip=True)[:20000]))

    # --- 1. readability main-content pass ------------------------------------------
    col: _Collector | None = None
    parser = "readability+bs4"
    try:
        from readability import Document as ReadabilityDocument

        rdoc = ReadabilityDocument(html)
        summary = rdoc.summary(html_partial=True)
        # readability's short_title() strips site-name suffixes ("… | Example News").
        short = _WS.sub(" ", rdoc.short_title() or "").strip()
        if short and (not title or len(short) < len(title)):
            title = short
        main = BeautifulSoup(summary, "lxml")
        strip_noise(main)
        col = _collect(main.body or main)
    except Exception as exc:
        warnings.append(f"readability failed: {type(exc).__name__}; using full-body extraction")
        col = None

    # --- 2. whole body minus noise: the fallback, and a check on readability ---------
    # readability picks ONE best content node. On long structured documents (reports,
    # standards, multi-section pages) that can be a single small section, silently
    # dropping most of the text. If it captured less than READABILITY_MIN_SHARE of the
    # noise-stripped body, the body extraction wins.
    strip_noise(full)
    root = full.find("main") or full.find("article") or full.body or full
    body_col = _collect(root)
    body_chars = _chars(body_col)
    if col is None or _chars(col) < min_chars:
        if col is not None:
            warnings.append("readability extracted too little text; using full-body extraction")
        parser = "bs4"
        col = body_col
    elif body_chars and _chars(col) < READABILITY_MIN_SHARE * body_chars:
        share = 100.0 * _chars(col) / body_chars
        warnings.append(f"readability captured only {share:.0f}% of page text; using full-body extraction")
        parser = "bs4"
        col = body_col

    if not title:
        first_heading = next((b for b in col.blocks if b.kind == "heading"), None)
        title = first_heading.text if first_heading else None

    chars = _chars(col)
    if chars < min_chars:
        if _meta_refresh(full):
            detail = "redirect_shell: page is a meta-refresh/JavaScript redirect stub, not a document"
        elif js_required:
            detail = "javascript_required: page markup says JavaScript is needed"
        elif full.find("script") is not None:
            detail = "javascript_required: page has scripts but no server-rendered text"
        else:
            detail = f"no meaningful text ({chars} chars after removing navigation/scripts)"
        raise ParseError("scanned_no_text", detail)
    if js_required and chars < 4 * min_chars:
        warnings.append("page says JavaScript is required and little text was found; content may be partial")
    if not col.tables:
        warnings.append("no tables detected")

    return ParsedDocument(
        document_type="html", sha256=sha256, source_url=source_url, final_url=final_url, title=title,
        blocks=col.blocks, tables=col.tables, warnings=warnings, parser=parser,
        parse_ms=(time.perf_counter() - started) * 1000.0, char_count=chars,
    )
