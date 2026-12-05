"""URL technical analysis: what the SHAPE of a link says, before anyone fetches it.

This module never opens a URL, never resolves a name, and never raises for a bad one. Whether a destination may be
contacted is decided by ``services/urlsafe.validate_url`` (the SSRF validator every fetch already goes through); this
module asks that function and only adds the explanation: which kind of private address, whether the host is a
look-alike, whether the path asks for a login, whether the file is an installer. A signal is a reason to look
closer, not a finding that the page is malicious, and ``risk == "NONE"`` means "nothing in the URL's shape", not "safe".

Credentials in a URL and the query string are never copied into the result (they can be secrets).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import unquote, urlsplit

from sourceroot.security.brands import Identity, identity_owning
from sourceroot.security.domains import lookalike_of, normalize_host
from sourceroot.security.models import (
    BLOCKING_SIGNALS,
    STRENGTH_ORDER,
    SecuritySignal,
    UrlAnalysis,
    UrlRisk,
    make_signal,
)
from sourceroot.services.urlsafe import UnsafeURLError, classify_ip, parse_ip_host, validate_url

MAX_URLS = 20
LONG_URL_CHARS = 300
VERY_LONG_URL_CHARS = 2000
MAX_ANALYSED_CHARS = 4096

_PLATFORM_WRAPPERS = frozenset({"t.co"})
SHORTENERS = frozenset({
    "bit.ly", "tinyurl.com", "goo.gl", "ow.ly", "is.gd", "buff.ly", "cutt.ly", "rb.gy", "shorturl.at", "t.ly",
    "rebrand.ly", "lnkd.in", "tiny.cc", "s.id", "v.gd", "bl.ink", "soo.gd", "clck.ru", "tr.im", "shorte.st",
    "adf.ly", "bc.vc", "qr.ae", "short.io", "l.ead.me", "linktr.ee", "urlz.fr", "han.gl", "gg.gg", "ift.tt",
})
RISKY_TLDS = frozenset({
    "zip", "mov", "top", "xyz", "click", "link", "work", "gq", "tk", "ml", "cf", "ga", "buzz", "rest", "cam",
    "monster", "loan", "country", "stream", "download", "racing", "win", "bid", "men", "date", "review", "cyou",
    "icu", "sbs", "cfd", "onion",
})
_DANGEROUS_SCHEMES = frozenset({
    "javascript", "data", "vbscript", "file", "blob", "jar", "intent", "ms-msdt", "search-ms", "ms-officecmd",
})
_INTERNAL_NAME_REASONS = frozenset({"blocked_host"})
_LOGIN_PATH = re.compile(
    r"/(?:log-?in|sign-?in|log-?on|verify|verification|account|secure|auth|oauth|webscr|update-?(?:payment|billing)|"
    r"confirm|wallet|recovery|unlock|billing|password|reset)(?:/|$|\.|\?|-)", re.IGNORECASE)
_CRYPTO_WORDS = re.compile(
    r"(?:airdrop|giveaway|connect-?wallet|claim|presale|double(?:-|_)?your|seed-?phrase|free-?(?:btc|bitcoin|eth|crypto))",
    re.IGNORECASE)
_EXECUTABLE_EXT = frozenset({
    "exe", "msi", "scr", "bat", "cmd", "ps1", "vbs", "vbe", "js", "jse", "wsf", "hta", "jar", "apk", "dmg", "pkg",
    "iso", "img", "lnk", "dll", "reg", "sh", "com", "pif", "cpl", "msp", "appx", "msix", "deb", "rpm",
})
_RISKY_DOCUMENT_EXT = frozenset({"zip", "rar", "7z", "cab", "gz", "tgz", "docm", "xlsm", "pptm", "xlam"})
_USERINFO_LOOKS_LIKE_SITE = re.compile(r"(?:^|[^a-z0-9])(?:https?:|www\.)|[a-z0-9-]+\.(?:com|net|org|io|co|gov|edu|app)\b", re.I)
_DOTTED_QUAD = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_PERCENT = re.compile(r"%[0-9a-fA-F]{2}")


def display_url(url: str) -> str:
    """The URL without credentials or query string, bounded: safe to log, store and show."""
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = parts.port
    except ValueError:
        return url.strip()[:80] + ("…" if len(url.strip()) > 80 else "")
    netloc = f"{host}:{port}" if port else host
    path = parts.path or ""
    if len(path) > 120:
        path = path[:119] + "…"
    shown = f"{parts.scheme}://{netloc}{path}" if parts.scheme else f"{netloc}{path}"
    if parts.query or parts.fragment:
        shown += "?…" if parts.query else "#…"
    return shown[:240]


def _rank(signals: Iterable[SecuritySignal]) -> int:
    return max((STRENGTH_ORDER[s.strength] for s in signals), default=-1)


def _risk(signals: list[SecuritySignal]) -> UrlRisk:
    if any(s.code in BLOCKING_SIGNALS for s in signals):
        return "BLOCKED"
    if not signals:
        return "NONE"
    top = _rank(signals)
    families = {s.family for s in signals if STRENGTH_ORDER[s.strength] >= STRENGTH_ORDER["weak"]}
    if top >= STRENGTH_ORDER["moderate"] or len(families) >= 2:
        return "ELEVATED"
    return "LOW"


def analyze_url(
    url: str, *, origin: str = "shared_url", extra_identities: tuple[Identity, ...] = (),
) -> UrlAnalysis:
    """Analyse one URL's text. Never raises, never opens it, never resolves its name."""
    raw = (url or "").strip()
    original_length = len(raw)
    raw = raw[:MAX_ANALYSED_CHARS]                       # bound the work: nothing past this changes what a link IS
    shown = display_url(raw)
    signals: list[SecuritySignal] = []

    def add(code: str, detail: str = "", evidence: str | None = None, **kw) -> None:
        signals.append(make_signal(code, source=origin, detail=detail, evidence=evidence, **kw))

    try:
        parts = urlsplit(raw)
        host_text = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return UrlAnalysis(url=shown, origin=origin, blocked=True, block_reason="malformed", signals=[], risk="LOW")
    scheme = parts.scheme.lower()

    # The authoritative question (may we contact this?) is the SSRF validator's. No DNS here (resolve=False).
    blocked_reason: str | None = None
    try:
        validate_url(raw, resolve=False)
    except UnsafeURLError as exc:
        blocked_reason = exc.reason

    if scheme and scheme not in {"http", "https"}:
        if scheme in _DANGEROUS_SCHEMES:
            add("DANGEROUS_URI_SCHEME", f"{scheme}: links run code or read local data instead of opening a page", scheme)
        return UrlAnalysis(url=shown, origin=origin, scheme=scheme, blocked=True, block_reason="scheme",
                           signals=signals, risk=_risk(signals))

    if original_length > VERY_LONG_URL_CHARS:
        add("LONG_URL", f"{original_length} characters", strength="moderate")
    elif original_length > LONG_URL_CHARS:
        add("LONG_URL", f"{original_length} characters")

    userinfo = parts.netloc.rsplit("@", 1)[0] if "@" in parts.netloc else None
    if userinfo is not None:
        if _USERINFO_LOOKS_LIKE_SITE.search(unquote(userinfo)):
            add("DECEPTIVE_USERINFO", "the part before '@' looks like a website, so the real host is the one after it", host_text)
        else:
            add("EMBEDDED_CREDENTIALS", "the link carries a username or password", host_text)

    ip = parse_ip_host(host_text) if host_text else None
    ip_kind: str | None = None
    if ip is not None:
        ip_kind = classify_ip(ip)
        canonical = bool(_DOTTED_QUAD.match(host_text)) or ":" in host_text
        if not canonical:
            add("OBFUSCATED_IP_HOST", f"the address is written in a disguised form and means {ip}", host_text)
        else:
            add("RAW_IP_HOST", "the link points at a bare IP address, not a named site", host_text)
        if ip_kind == "metadata":
            add("METADATA_IP_DESTINATION", "cloud instance-metadata address", str(ip))
        if ip_kind != "public":
            add("PRIVATE_NETWORK_DESTINATION", f"{ip_kind.replace('_', ' ')} address", str(ip))
    elif host_text in {"localhost", "0.0.0.0", "broadcasthost"} or host_text.endswith((".localhost", ".local", ".internal")):
        add("PRIVATE_NETWORK_DESTINATION", "local or internal name", host_text)
        if host_text.startswith("metadata.") or host_text == "metadata.google.internal":
            add("METADATA_IP_DESTINATION", "cloud instance-metadata name", host_text)

    info = normalize_host(host_text) if host_text and ip is None else None
    registrable = info.registrable if info else (host_text or None)
    lookalike = None
    if info is not None:
        if info.has_punycode:
            add("PUNYCODE_DOMAIN", "internationalised (xn--) host name", info.unicode)
        elif info.non_ascii:
            add("PUNYCODE_DOMAIN", "host name uses non-ASCII letters", info.unicode)
        if info.mixed_script:
            add("MIXED_SCRIPT_DOMAIN", "one name part mixes alphabets (" + ", ".join(info.scripts) + ")", info.unicode)
        lookalike = lookalike_of(info, extra=extra_identities)
        if lookalike is not None:
            if lookalike.kind == "homoglyph":
                add("CONFUSABLE_DOMAIN", f"look-alike characters imitate {lookalike.brand}", lookalike.observed)
            else:
                strength = {"digit_swap": "strong", "letter_swap": "strong", "typo": "weak"}.get(lookalike.kind, "moderate")
                what = {
                    "digit_swap": "digits stand in for letters",
                    "letter_swap": "letters are swapped for look-alikes",
                    "brand_in_name": "uses the brand's name in a domain that is not theirs",
                    "brand_subdomain": "puts the brand's domain in front of a different one",
                    "typo": "one letter away from the brand's name",
                }[lookalike.kind]
                add("LOOKALIKE_DOMAIN", f"{what} ({lookalike.brand})", lookalike.observed, strength=strength)
        if len(info.subdomain_labels) >= 4:
            add("EXCESSIVE_SUBDOMAINS", f"{len(info.subdomain_labels)} name parts before the main domain", info.ascii)
        tld = info.ascii.rsplit(".", 1)[-1]
        if tld in RISKY_TLDS:
            add("RISKY_TLD", f".{tld} is a suffix often used by throw-away sites", tld)
        if info.registrable in _PLATFORM_WRAPPERS:
            add("PLATFORM_LINK_WRAPPER", "the platform's own redirector hides the real destination until opened", info.ascii)
        elif info.registrable in SHORTENERS or info.ascii in SHORTENERS:
            add("URL_SHORTENER", "a link shortener hides the real destination", info.ascii)

    if port is not None and port not in {80, 443}:
        add("UNUSUAL_PORT", f"port {port}", str(port))
    if scheme == "http":
        add("INSECURE_HTTP", "not encrypted (http)")

    path = parts.path or ""
    path_and_query = path + ("?" + parts.query if parts.query else "")
    owner = identity_owning(registrable)
    if _LOGIN_PATH.search(path_and_query) and (owner is None) and registrable not in {"x.com", "twitter.com"}:
        add("SUSPICIOUS_LOGIN_PATH", "the path asks to log in, verify or update an account", path[:80])
    extension = path.rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    if extension in _EXECUTABLE_EXT:
        add("EXECUTABLE_DOWNLOAD", f".{extension} is a program or script", f".{extension}")
    elif extension in _RISKY_DOCUMENT_EXT:
        add("DOWNLOADABLE_FILE", f".{extension} is an archive or macro-enabled document", f".{extension}")
    percent = _PERCENT.findall(path_and_query)
    lowered = path_and_query.lower()
    if len(percent) > 8 or "%252" in lowered or "%2e%2e" in lowered or "%00" in lowered:
        add("ENCODED_PATH", "heavy or doubled percent-encoding in the path")
    if _CRYPTO_WORDS.search(host_text + path):
        add("CRYPTO_TERMS_IN_URL", "giveaway, claim or wallet wording in the address")

    return UrlAnalysis(
        url=shown, origin=origin, host=host_text or None, ascii_host=info.ascii if info else host_text or None,
        unicode_host=info.unicode if info else None, registrable_domain=registrable, scheme=scheme or None,
        port=port, ip_kind=ip_kind, blocked=blocked_reason is not None, block_reason=blocked_reason,
        lookalike=lookalike, signals=signals, risk=_risk(signals),
    )


def analyze_urls(urls: Iterable[str], *, origin: str = "text_link", limit: int = MAX_URLS) -> list[UrlAnalysis]:
    """Each distinct URL once, in order, bounded."""
    seen: set[str] = set()
    out: list[UrlAnalysis] = []
    for url in urls:
        key = (url or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(analyze_url(key, origin=origin))
        if len(out) >= limit:
            break
    return out
