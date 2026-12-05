"""What the links inside a social post look like. Offline and deterministic: a URL is NEVER opened here.

A giveaway post usually carries the real risk in its link, not in its wording: a shortened URL that hides the
destination, a look-alike of a well-known brand, a wallet or "claim" page, a login prompt. The detection is done by
the security layer's URL analyser (``sourceroot/security/url.py``), the one place that knows what a suspicious link
looks like; this module only lists the links in a post and renders that analysis as the ``LinkFinding`` flags the
SOCIAL SOURCE section has always shown. A flag is a reason to be careful, not a finding that the page is malicious;
``NONE`` means "nothing in the URL's shape", not "safe".

The platform's own wrapper (``t.co``) is flagged ``platform_wrapper``: the destination is unknown until the link
is opened, and TrustLens does not open it.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from sourceroot.security.url import analyze_url
from sourceroot.social.models import LinkFinding

_URL = re.compile(r"https?://[^\s<>\"'\)\]]+", re.IGNORECASE)
_ETH_ADDRESS = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
_BTC_ADDRESS = re.compile(r"\b(?:bc1|[13])[a-zA-HJ-NP-Z0-9]{25,59}\b")

MAX_LINKS = 20

# Security signal -> the flag name this section has always used.
_FLAG_FOR_SIGNAL = {
    "PLATFORM_LINK_WRAPPER": "platform_wrapper",
    "URL_SHORTENER": "shortened_link",
    "INSECURE_HTTP": "not_https",
    "EMBEDDED_CREDENTIALS": "credentials_in_url",
    "DECEPTIVE_USERINFO": "credentials_in_url",
    "RAW_IP_HOST": "ip_address_host",
    "OBFUSCATED_IP_HOST": "ip_address_host",
    "RISKY_TLD": "risky_tld",
    "SUSPICIOUS_LOGIN_PATH": "login_or_verify_page",
    "CRYPTO_TERMS_IN_URL": "crypto_or_giveaway_terms",
}
_ELEVATED_FLAGS = {"credentials_in_url", "ip_address_host", "punycode_host", "non_ascii_host", "crypto_wallet_address"}


def urls_in_post(text: str | None) -> list[str]:
    """http(s) URLs in the post, in order, de-duplicated, trailing punctuation trimmed."""
    seen: list[str] = []
    for match in _URL.findall(text or ""):
        url = match.rstrip(".,;:!?")
        if url not in seen:
            seen.append(url)
    return seen[:MAX_LINKS]


def _brand_key(name: str) -> str:
    return "twitter" if name.lower().startswith("x (") else re.sub(r"[^a-z0-9]", "", name.lower())


def assess_link(url: str) -> LinkFinding:
    """Flag the shape of one URL. Never raises, never opens it."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return LinkFinding(url=url, flags=["malformed_url"], risk="LOW")
    if not host:
        return LinkFinding(url=url, flags=["malformed_url"], risk="LOW")

    analysis = analyze_url(url, origin="post_link")
    flags: list[str] = []
    for signal in analysis.signals:
        flag = _FLAG_FOR_SIGNAL.get(signal.code)
        if flag and flag not in flags:
            flags.append(flag)
        elif signal.code in {"CONFUSABLE_DOMAIN", "LOOKALIKE_DOMAIN"} and analysis.lookalike is not None:
            brand_flag = f"lookalike_of_{_brand_key(analysis.lookalike.brand)}"
            if brand_flag not in flags:
                flags.append(brand_flag)
        elif signal.code == "PUNYCODE_DOMAIN":
            flags.append("punycode_host" if "xn--" in (analysis.ascii_host or "") else "non_ascii_host")
    if _ETH_ADDRESS.search(url) or _BTC_ADDRESS.search(parts.path or ""):
        flags.append("crypto_wallet_address")

    if any(flag in _ELEVATED_FLAGS or flag.startswith("lookalike_of_") for flag in flags):
        risk = "ELEVATED"
    elif sum(flag in {"login_or_verify_page", "crypto_or_giveaway_terms", "risky_tld"} for flag in flags) >= 1 and len(flags) >= 2:
        risk = "ELEVATED"
    elif flags:
        risk = "LOW"
    else:
        risk = "NONE"
    return LinkFinding(url=url, host=host, flags=flags, risk=risk)


def assess_links(urls: list[str]) -> list[LinkFinding]:
    return [assess_link(url) for url in urls[:MAX_LINKS]]
