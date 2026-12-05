"""What a redirect chain looked like. The chain is produced by the existing fetcher, which validates every hop with the
SSRF validator BEFORE requesting it (``services/fetch.py``); this module only reads the record it left and explains it.

It does not follow a redirect, resolve a name or contact anything. A hop the validator refused is reported as the
blocked hop with its reason; a shortener that leads to a look-alike domain is flagged because every hop is analysed
like any other URL.
"""

from __future__ import annotations

from sourceroot.security.models import RedirectAnalysis, RedirectHop, SecuritySignal, make_signal
from sourceroot.security.url import analyze_url, display_url

EXCESSIVE_REDIRECTS = 3
_HOP_SIGNALS_THAT_MATTER = frozenset({
    "LOOKALIKE_DOMAIN", "CONFUSABLE_DOMAIN", "MIXED_SCRIPT_DOMAIN", "EXECUTABLE_DOWNLOAD", "DOWNLOADABLE_FILE",
    "OBFUSCATED_IP_HOST", "RAW_IP_HOST", "DECEPTIVE_USERINFO", "SUSPICIOUS_LOGIN_PATH", "CRYPTO_TERMS_IN_URL",
})


def _reason(error: str | None, reason_code: str | None) -> str | None:
    if error and ":" in error:
        head = error.split(":", 1)[0].strip()
        if head and " " not in head:
            return head
    if reason_code and ":" in reason_code:
        return reason_code.split(":", 1)[1]
    return None


def analyze_redirects(
    original_url: str, chain: list[str], *, final_url: str | None = None, blocked_url: str | None = None,
    reason_code: str | None = None, error: str | None = None,
) -> RedirectAnalysis | None:
    """None when there was no redirect and nothing was blocked (nothing to say)."""
    hops_urls = [url for url in chain if url]
    count = max(0, len(hops_urls) - 1)
    if count == 0 and not blocked_url:
        return None
    signals: list[SecuritySignal] = []
    hops: list[RedirectHop] = []
    for index, url in enumerate(hops_urls):
        analysis = analyze_url(url, origin="redirect")
        hops.append(RedirectHop(url=analysis.url, host=analysis.host, signals=[s.code for s in analysis.signals]))
        if index > 0:
            signals.extend(s for s in analysis.signals if s.code in _HOP_SIGNALS_THAT_MATTER)
    blocked_hop = None
    block_reason = None
    if blocked_url:
        blocked_hop = display_url(blocked_url)
        block_reason = _reason(error, reason_code) or "policy"
        analysis = analyze_url(blocked_url, origin="redirect")
        signals.extend(s for s in analysis.signals if s.code in {"METADATA_IP_DESTINATION", "PRIVATE_NETWORK_DESTINATION"})
        if hops_urls:
            signals.append(make_signal(
                "REDIRECT_TO_BLOCKED_DESTINATION", source="redirect",
                detail=f"a redirect led to a destination TrustLens will not contact ({block_reason})", evidence=analysis.host,
            ))
    if count >= EXCESSIVE_REDIRECTS:
        signals.append(make_signal("EXCESSIVE_REDIRECTS", source="redirect", detail=f"{count} redirects"))
    first = analyze_url(hops_urls[0], origin="redirect").registrable_domain if hops_urls else None
    last_url = final_url or (hops_urls[-1] if hops_urls else None)
    final_domain = analyze_url(last_url, origin="redirect").registrable_domain if last_url else None
    if first and final_domain and first != final_domain and count:
        signals.append(make_signal("REDIRECT_CROSSES_DOMAINS", source="redirect", detail=f"{first} -> {final_domain}"))
    return RedirectAnalysis(
        original_url=display_url(original_url), redirect_count=count, final_domain=final_domain, hops=hops[:12],
        blocked_hop=blocked_hop, block_reason=block_reason,
        limit_reached=reason_code == "source_fetch_failed:redirect_limit", signals=signals,
    )
