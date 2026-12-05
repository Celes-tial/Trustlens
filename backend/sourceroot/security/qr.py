"""What a decoded QR code says, as TEXT. A QR payload is data: nothing here (or anywhere) opens it.

    image / video frame -> decoder (``qr_decoder.py``) -> payload strings -> ``analyze_qr`` -> QrAnalysis

A payload is classified (a web link, a crypto-wallet address or payment URI, plain text, a Wi-Fi or phone or
contact record), links go through the same URL analyser as every other link, and the result says so: "analysed as
text, not opened". The number of codes examined is bounded and identical codes count once, so a picture tiled with
hundreds of generated patterns cannot create unbounded work.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from sourceroot.security.models import QrAnalysis, QrFinding, SecuritySignal, make_signal
from sourceroot.security.url import analyze_url, display_url

DEFAULT_MAX_CODES = 8
MAX_PAYLOAD_CHARS = 2048
_PREVIEW_CHARS = 200

_URL = re.compile(r"(?:https?|ftp|javascript|data|file):[^\s<>\"']+", re.IGNORECASE)
_WALLET_SCHEMES = frozenset({
    "bitcoin", "ethereum", "litecoin", "monero", "solana", "tron", "dogecoin", "ripple", "xrp", "bitcoincash",
    "cardano", "polkadot", "stellar", "ton", "binancecoin", "tether",
})
# Wallet-LIKE shapes only. They say "this looks like a payment address", not that it is valid or whose it is.
_ETH = re.compile(r"^0x[0-9a-fA-F]{40}$")
_BTC_BECH32 = re.compile(r"^(?:bc1|tb1)[ac-hj-np-z02-9]{11,71}$")
_BTC_LEGACY = re.compile(r"^[13][a-km-zA-HJ-NP-Z1-9]{25,34}$")
_LTC = re.compile(r"^(?:ltc1[ac-hj-np-z02-9]{11,71}|[LM][a-km-zA-HJ-NP-Z1-9]{26,33})$")
_TRON = re.compile(r"^T[a-km-zA-HJ-NP-Z1-9]{33}$")
_XRP = re.compile(r"^r[1-9A-HJ-NP-Za-km-z]{24,34}$")
_SOLANA = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{43,44}$")
_MONERO = re.compile(r"^4[0-9AB][1-9A-HJ-NP-Za-km-z]{93}$")
WALLET_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ethereum", _ETH), ("bitcoin", _BTC_BECH32), ("bitcoin", _BTC_LEGACY), ("litecoin", _LTC),
    ("tron", _TRON), ("ripple", _XRP), ("monero", _MONERO), ("solana", _SOLANA),
)


def wallet_shape(text: str) -> str | None:
    """The kind of wallet address the WHOLE string looks like, or None."""
    candidate = (text or "").strip()
    for name, pattern in WALLET_SHAPES:
        if pattern.match(candidate):
            return name
    return None


def _redact_text(payload: str) -> str:
    """Bounded, with the secrets some payload types carry removed (Wi-Fi password, one-time-password secret)."""
    text = re.sub(r"(?i)(P:)[^;]*", r"\1<redacted>", payload) if payload.upper().startswith("WIFI:") else payload
    text = re.sub(r"(?i)(secret=)[^&\s]+", r"\1<redacted>", text)
    text = " ".join(text.split())
    return text[:_PREVIEW_CHARS] + ("…" if len(text) > _PREVIEW_CHARS else "")


def _subtype(payload: str) -> str | None:
    upper = payload[:12].upper()
    lowered = payload[:12].lower()
    if upper.startswith("WIFI:"):
        return "wifi"
    if lowered.startswith("tel:"):
        return "phone"
    if lowered.startswith(("sms:", "smsto:", "mms:")):
        return "sms"
    if lowered.startswith("mailto:"):
        return "email"
    if lowered.startswith("geo:"):
        return "location"
    if upper.startswith(("BEGIN:VCARD", "MECARD:")):
        return "contact"
    if lowered.startswith("otpauth:"):
        return "otp_secret"
    if lowered.startswith(("upi:", "weixin:", "alipays:", "wechat:")) or re.match(r"^000201\d{2}", payload):
        return "payment_request"
    return None


def classify_payload(payload: str, *, source: str = "image") -> QrFinding:
    """Classify ONE decoded payload. Never opens anything, never raises."""
    text = (payload or "")[:MAX_PAYLOAD_CHARS].strip()
    signals: list[SecuritySignal] = []

    def sig(code: str, detail: str = "", evidence: str | None = None) -> None:
        signals.append(make_signal(code, source="qr", detail=detail, evidence=evidence))

    scheme = text.split(":", 1)[0].lower() if ":" in text[:16] else ""
    if scheme in _WALLET_SCHEMES or wallet_shape(text):
        kind = "QR_CRYPTO_WALLET"
        subtype = scheme if scheme in _WALLET_SCHEMES else wallet_shape(text)
        sig("QR_CRYPTO_WALLET", f"the code carries a {subtype} payment address or request", subtype)
        return QrFinding(kind=kind, payload=_redact_text(text), subtype=subtype, signals=signals, source=source)

    urls = _URL.findall(text)
    if urls:
        analysis = analyze_url(urls[0].rstrip(".,;)"), origin="qr")
        extra = len(urls) - 1
        sig("QR_URL", "the code contains a link" + (f" (and {extra} more)" if extra else ""), analysis.host)
        if any(s.code == "PRIVATE_NETWORK_DESTINATION" for s in analysis.signals):
            sig("QR_PRIVATE_DESTINATION", "the link points at a private, local or metadata address", analysis.host)
        if analysis.lookalike is not None:
            sig("QR_LOOKALIKE_DOMAIN", f"the link's domain imitates {analysis.lookalike.brand}", analysis.lookalike.observed)
        subtype = None if text == urls[0] else "text_with_link"
        shown = display_url(urls[0]) if text == urls[0] else _redact_text(text)
        return QrFinding(
            kind="QR_URL", payload=shown, subtype=subtype, url_analysis=analysis, signals=signals, source=source,
        )

    subtype = _subtype(text)
    sig("QR_TEXT_ONLY", "the code is plain text, not a link" if subtype is None else f"the code is a {subtype.replace('_', ' ')} record")
    return QrFinding(kind="QR_TEXT_ONLY", payload=_redact_text(text), subtype=subtype, signals=signals, source=source)


def analyze_qr(
    payloads: Sequence[str], *, source: str = "image", max_codes: int = DEFAULT_MAX_CODES,
    status: str | None = None,
) -> QrAnalysis:
    """Distinct payloads, at most ``max_codes``, each classified. ``status`` overrides when a decoder was not run."""
    if status in {"unavailable", "failed", "not_applicable"} and not payloads:
        return QrAnalysis(status=status)                                    # type: ignore[arg-type]
    seen: list[str] = []
    for payload in payloads:
        text = (payload or "").strip()
        if text and text not in seen:
            seen.append(text)
    if not seen:
        return QrAnalysis(status="none_found")
    limit = max(1, int(max_codes))
    findings = [classify_payload(text, source=source) for text in seen[:limit]]
    return QrAnalysis(status="scanned", count=len(seen), truncated=len(seen) > limit, findings=findings)


def qr_signals(analysis: QrAnalysis | None) -> list[SecuritySignal]:
    """The signals of every finding plus the url-level signals of any link in a code, plus QR_DETECTED / QR_LIMIT_REACHED."""
    if analysis is None or not analysis.findings:
        return []
    out: list[SecuritySignal] = [make_signal("QR_DETECTED", source="qr", detail=f"{analysis.count} QR code(s) found")]
    if analysis.truncated:
        out.append(make_signal("QR_LIMIT_REACHED", source="qr", detail=f"only the first {len(analysis.findings)} of {analysis.count} were examined"))
    for finding in analysis.findings:
        out.extend(finding.signals)
        if finding.url_analysis is not None:
            out.extend(finding.url_analysis.signals)
    return out
