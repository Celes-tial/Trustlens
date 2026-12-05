"""Hostnames, deterministically: normalise, find the registrable domain, inspect scripts, and spot look-alikes.

Offline and model-free. There is no public-suffix database in the dependency set, so the registrable domain comes
from a small table of two-part suffixes plus the hosts that hand out sub-domains to anyone (github.io, vercel.app).
That is good enough for "is this the brand's domain", where being wrong in either direction only changes the
strength of a signal, never a block.

A look-alike is judged on a *skeleton*: the name with accents removed, look-alike letters from other scripts mapped to
the Latin one, digits read as the letters they imitate (paypa1), and "rn" read as "m". A skeleton match against a
brand's name, where the host is not that brand's, is a look-alike; a typo (one letter off) is a weaker finding and
is never enough on its own.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from sourceroot.security.brands import BRANDS, Identity
from sourceroot.security.models import LookalikeFinding
from sourceroot.services.urlsafe import parse_ip_host

# Two-part public suffixes (country second-level domains) that make a registrable domain three labels long.
_TWO_PART_SUFFIXES = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "ltd.uk", "plc.uk", "net.uk", "sch.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au", "co.nz", "org.nz", "govt.nz", "ac.nz",
    "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp", "co.kr", "or.kr", "go.kr", "co.in", "net.in", "org.in", "gov.in",
    "ac.in", "com.br", "net.br", "org.br", "gov.br", "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "com.hk",
    "com.tw", "com.sg", "edu.sg", "gov.sg", "com.my", "com.ph", "com.vn", "co.th", "co.id", "com.mx", "com.ar",
    "com.co", "com.pe", "com.tr", "com.ua", "com.pl", "com.ru", "co.za", "org.za", "gov.za", "ac.za", "com.ng",
    "com.eg", "com.sa", "com.pk", "com.bd", "co.il", "org.il", "co.ke", "com.gh",
})
# Hosts that give a sub-domain to anyone: ``paypal.github.io`` is github's customer, not PayPal.
_SHARED_HOSTING = frozenset({
    "github.io", "gitlab.io", "pages.dev", "workers.dev", "vercel.app", "netlify.app", "herokuapp.com",
    "blogspot.com", "wordpress.com", "wixsite.com", "weebly.com", "web.app", "firebaseapp.com", "appspot.com",
    "azurewebsites.net", "cloudfront.net", "amazonaws.com", "onrender.com", "glitch.me", "repl.co", "replit.app",
    "ngrok.io", "ngrok-free.app", "trycloudflare.com", "duckdns.org", "ddns.net", "no-ip.org", "000webhostapp.com",
    "mystrikingly.com", "godaddysites.com", "square.site", "carrd.co", "webflow.io", "framer.app", "surge.sh",
    "bubbleapps.io", "notion.site", "typedream.app", "myshopify.com", "sites.google.com", "r2.dev",
})
_TLD_RESERVED_FOR_EXAMPLES = frozenset({"example", "test", "invalid"})


@dataclass(frozen=True)
class HostInfo:
    raw: str
    ascii: str
    unicode: str
    registrable: str                       # ASCII (punycode) form
    registrable_unicode: str
    subdomain_labels: tuple[str, ...]      # labels left of the registrable domain, unicode form
    is_ip: bool
    has_punycode: bool
    non_ascii: bool
    mixed_script: bool
    scripts: tuple[str, ...]


# --- normalisation -------------------------------------------------------------------------------------------------


def _to_ascii(host: str) -> str:
    try:
        import idna

        return idna.encode(host, uts46=True).decode("ascii")
    except Exception:                                              # noqa: BLE001 - not valid IDNA: fall back
        pass
    try:
        return host.encode("idna").decode("ascii")
    except Exception:                                              # noqa: BLE001
        return host


def _to_unicode(ascii_host: str) -> str:
    labels = []
    for label in ascii_host.split("."):
        if label.startswith("xn--"):
            try:
                import idna

                labels.append(idna.decode(label))
                continue
            except Exception:                                      # noqa: BLE001
                try:
                    labels.append(label.encode("ascii").decode("idna"))
                    continue
                except Exception:                                  # noqa: BLE001
                    pass
        labels.append(label)
    return ".".join(labels)


def registrable_domain(host: str) -> str:
    """The domain a person would register (``login.example.co.uk`` -> ``example.co.uk``). IPs are returned as is."""
    host = host.lower().strip(".")
    if not host or parse_ip_host(host) is not None:
        return host
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    if ".".join(labels[-2:]) in _SHARED_HOSTING or ".".join(labels[-2:]) in _TWO_PART_SUFFIXES:
        return ".".join(labels[-3:])
    if ".".join(labels[-3:]) in _SHARED_HOSTING:
        return ".".join(labels[-4:]) if len(labels) >= 4 else host
    return ".".join(labels[-2:])


def script_of(ch: str) -> str:
    """A coarse script name for one letter: LATIN, CYRILLIC, GREEK, ARMENIAN, CJK, HANGUL, ARABIC, ... or COMMON."""
    if not ch.isalpha():
        return "COMMON"
    name = unicodedata.name(ch, "")
    first = name.split(" ", 1)[0] if name else "UNKNOWN"
    if first in {"CJK", "HIRAGANA", "KATAKANA", "BOPOMOFO"}:
        return "CJK"                                              # Japanese and Chinese are written mixed, legitimately
    return first


@lru_cache(maxsize=4096)
def normalize_host(host: str) -> HostInfo:
    raw = host
    host = unicodedata.normalize("NFKC", (host or "").strip().strip(".")).lower()
    ascii_host = _to_ascii(host) if host else ""
    unicode_host = _to_unicode(ascii_host)
    registrable = registrable_domain(ascii_host)
    parts = ascii_host.split(".")
    reg_len = len(registrable.split(".")) if registrable else 0
    subdomains = tuple(_to_unicode(label) for label in parts[: max(0, len(parts) - reg_len)])
    scripts: set[str] = set()
    mixed = False
    for label in unicode_host.split("."):
        label_scripts = {script_of(ch) for ch in label} - {"COMMON"}
        scripts |= label_scripts
        if len(label_scripts) > 1:
            mixed = True
    return HostInfo(
        raw=raw, ascii=ascii_host, unicode=unicode_host, registrable=registrable,
        registrable_unicode=registrable_domain(unicode_host), subdomain_labels=subdomains,
        is_ip=parse_ip_host(ascii_host) is not None,
        has_punycode=any(label.startswith("xn--") for label in ascii_host.split(".")),
        non_ascii=any(ord(ch) > 127 for ch in unicode_host), mixed_script=mixed,
        scripts=tuple(sorted(scripts)),
    )


# --- look-alikes -----------------------------------------------------------------------------------------------------

# Letters from other scripts (and Latin variants) that read as a plain Latin letter.
_CONFUSABLES: dict[str, str] = {
    # Cyrillic
    "а": "a", "в": "b", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c", "т": "t",
    "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s", "ԁ": "d", "һ": "h", "ӏ": "l", "ԛ": "q", "ԝ": "w",
    "ѵ": "v", "ь": "b", "ё": "e", "ї": "i", "ӓ": "a", "ө": "o",
    # Greek
    "α": "a", "β": "b", "γ": "y", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t",
    "υ": "u", "χ": "x", "ω": "w", "η": "n", "μ": "u",
    # Armenian and others
    "ս": "u", "ո": "n", "օ": "o", "գ": "q", "ց": "g", "հ": "h",
    # Latin look-alikes
    "ı": "i", "ɑ": "a", "ɡ": "g", "ɩ": "i", "ĸ": "k", "ℓ": "l", "ⅼ": "l", "ǀ": "l", "ƅ": "b", "ɓ": "b",
    "ƒ": "f", "ǥ": "g", "ɦ": "h", "ʃ": "f",
    # small capitals
    "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ɢ": "g", "ʜ": "h", "ɪ": "i", "ᴊ": "j", "ᴋ": "k",
    "ʟ": "l", "ᴍ": "m", "ɴ": "n", "ᴏ": "o", "ᴘ": "p", "ʀ": "r", "ꜱ": "s", "ᴛ": "t", "ᴜ": "u", "ᴠ": "v",
    "ᴡ": "w", "ʏ": "y", "ᴢ": "z",
}
_DIGITS_AS_LETTERS = {"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t"}
_BAIT_WORDS = (
    "secure", "security", "login", "signin", "logon", "verify", "verification", "support", "account", "accounts",
    "update", "billing", "help", "helpdesk", "service", "services", "wallet", "official", "online", "mail", "pay",
    "payment", "payments", "auth", "authenticate", "id", "team", "center", "centre", "customer", "care", "claim",
    "free", "bonus", "giveaway", "airdrop", "app", "web", "portal", "access", "recovery", "confirm", "alert",
    "notice", "refund", "unlock", "reset", "my", "get", "the", "now", "live", "store", "shop", "us", "uk",
)
_BAIT_PATTERN = re.compile(r"^(?:" + "|".join(sorted(_BAIT_WORDS, key=len, reverse=True)) + r")*$")


def unicode_skeleton(text: str) -> str:
    """Accents dropped, other-script look-alikes mapped to Latin. ASCII input is returned lower-cased unchanged."""
    text = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text.lower()))
    out = []
    for ch in text:
        if unicodedata.combining(ch):
            continue
        out.append(_CONFUSABLES.get(ch, ch))
    return "".join(out)


def ascii_skeleton(text: str) -> str:
    """The unicode skeleton, with digits read as letters, ``i``/``l`` merged and ``rn``/``vv``/``cl`` read as one letter."""
    base = unicode_skeleton(text)
    base = "".join(_DIGITS_AS_LETTERS.get(ch, ch) for ch in base)
    base = base.replace("i", "l").replace("rn", "m").replace("vv", "w").replace("cl", "d")
    return re.sub(r"[^a-z0-9]", "", base)


def _edit_distance_at_most_one(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        if len(diffs) == 1:
            return True
        return len(diffs) == 2 and diffs[1] == diffs[0] + 1 and a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]]
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    for i in range(len(long_)):
        if long_[:i] + long_[i + 1:] == short:
            return True
    return False


def _kind_of_difference(token: str, brand: str) -> str:
    if any(ord(ch) > 127 for ch in token):
        return "homoglyph"
    if any(ch in _DIGITS_AS_LETTERS for ch in token) and not any(ch in _DIGITS_AS_LETTERS for ch in brand):
        return "digit_swap"
    return "letter_swap"


def _bait_only(rest: str) -> bool:
    return bool(rest) and bool(_BAIT_PATTERN.match(rest))


def lookalike_of(host: HostInfo, *, extra: tuple[Identity, ...] = ()) -> LookalikeFinding | None:
    """The brand this host imitates without being, or None. Order: character tricks, then brand-in-name, then typo."""
    if host.is_ip or not host.registrable or "." not in host.registrable:
        return None
    registrable_label = host.registrable_unicode.split(".")[0]
    subdomain_text = ".".join(host.subdomain_labels)
    best: LookalikeFinding | None = None
    rank = {"homoglyph": 0, "digit_swap": 1, "letter_swap": 2, "brand_subdomain": 3, "brand_in_name": 4, "typo": 5}
    for identity in (*BRANDS, *extra):
        if identity.owns(host.registrable) or identity.owns(host.registrable_unicode):
            continue
        for brand_label in identity.labels:
            found: LookalikeFinding | None = None
            brand_skeleton = ascii_skeleton(brand_label)
            tokens = [registrable_label, *registrable_label.split("-")]
            for token in dict.fromkeys(t for t in tokens if t):
                if token == brand_label:
                    # The brand's own name under someone else's domain (paypal.example): only a look-alike when
                    # the TLD is not one the brand uses; this is the plain "borrowed name" case.
                    found = LookalikeFinding(brand=identity.name, official_domains=list(identity.domains),
                                             kind="brand_in_name", observed=host.registrable_unicode)
                elif ascii_skeleton(token) == brand_skeleton and len(token) >= 4:
                    found = LookalikeFinding(brand=identity.name, official_domains=list(identity.domains),
                                             kind=_kind_of_difference(token, brand_label),
                                             observed=host.registrable_unicode)
                if found is None and token == registrable_label and brand_label in token and token != brand_label:
                    rest = token.replace(brand_label, "", 1)
                    if len(brand_label) >= 5 and _bait_only(rest):
                        found = LookalikeFinding(brand=identity.name, official_domains=list(identity.domains),
                                                 kind="brand_in_name", observed=host.registrable_unicode)
                if found is None and len(brand_label) >= 6 and token == registrable_label \
                        and _edit_distance_at_most_one(token, brand_label):
                    found = LookalikeFinding(brand=identity.name, official_domains=list(identity.domains),
                                             kind="typo", observed=host.registrable_unicode)
                if found is not None:
                    break
            # The brand's domain spelled out in the sub-domain part: paypal.com.verify-now.example
            if found is None and subdomain_text:
                padded = f".{subdomain_text}."
                for domain in identity.domains:
                    if f".{domain}." in padded and len(domain.split(".")[0]) >= 4:
                        found = LookalikeFinding(brand=identity.name, official_domains=list(identity.domains),
                                                 kind="brand_subdomain", observed=host.ascii)
                        break
                if found is None and brand_label in subdomain_text.split(".") and len(brand_label) >= 5:
                    found = LookalikeFinding(brand=identity.name, official_domains=list(identity.domains),
                                             kind="brand_subdomain", observed=host.ascii)
            if found is not None and (best is None or rank[found.kind] < rank[best.kind]):
                best = found
    return best


def is_example_tld(host: str) -> bool:
    return host.rsplit(".", 1)[-1] in _TLD_RESERVED_FOR_EXAMPLES
