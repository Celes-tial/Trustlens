"""Words for a security result: what was found, why it matters, what the evidence is, what to do.

A strong result must answer four questions and must not be a bare "HIGH": WHAT was detected, WHY it is suspicious, WHAT
supports the assessment, and WHAT the reader should avoid or do. The wording is deliberately measured: it never says a
destination is "safe", never calls anything "malware" or "confirmed", and describes what a signal is (a look-alike
domain, an unrealistic promise) rather than asserting intent.
"""

from __future__ import annotations

from sourceroot.security.aggregate import strongest_by_family
from sourceroot.security.models import (
    Category,
    QrAnalysis,
    RedirectAnalysis,
    RiskLevel,
    SecurityAssessment,
    SecurityEvidence,
    SecuritySignal,
    SecurityStatus,
)

LABELS: dict[str, str] = {
    "PRIVATE_NETWORK_DESTINATION": "The destination is a private, local or internal network address",
    "METADATA_IP_DESTINATION": "The destination is a cloud instance-metadata address",
    "EMBEDDED_CREDENTIALS": "The link carries a username or password",
    "DECEPTIVE_USERINFO": "The link puts a website name before an '@' so the real host is hidden",
    "UNUSUAL_PORT": "The link uses an unusual port",
    "PUNYCODE_DOMAIN": "The domain uses international characters",
    "MIXED_SCRIPT_DOMAIN": "The domain mixes alphabets in one name",
    "CONFUSABLE_DOMAIN": "Look-alike domain detected (characters imitate a known name)",
    "LOOKALIKE_DOMAIN": "Look-alike domain detected",
    "RAW_IP_HOST": "The link points at a bare IP address",
    "OBFUSCATED_IP_HOST": "The link hides an IP address in a disguised form",
    "URL_SHORTENER": "A link shortener hides the real destination",
    "PLATFORM_LINK_WRAPPER": "The platform's redirector hides the real destination",
    "SUSPICIOUS_LOGIN_PATH": "The link's path asks to log in, verify or update an account",
    "LONG_URL": "The link is unusually long",
    "ENCODED_PATH": "The link uses heavy or doubled encoding",
    "EXCESSIVE_SUBDOMAINS": "The link has an unusual number of name parts",
    "RISKY_TLD": "The domain ends in a suffix often used by throw-away sites",
    "INSECURE_HTTP": "The link is not encrypted (http)",
    "DOWNLOADABLE_FILE": "The link leads to an archive or macro-enabled document",
    "EXECUTABLE_DOWNLOAD": "The link leads to a program or script",
    "DANGEROUS_URI_SCHEME": "The link runs code or reads local data instead of opening a page",
    "CRYPTO_TERMS_IN_URL": "The link's address has giveaway, claim or wallet wording",
    "EXCESSIVE_REDIRECTS": "The link passes through many redirects",
    "REDIRECT_TO_BLOCKED_DESTINATION": "A redirect led to a destination TrustLens will not contact",
    "REDIRECT_CROSSES_DOMAINS": "The link redirects to a different site",
    "QR_DETECTED": "A QR code is present",
    "QR_URL": "A QR code contains a link",
    "QR_TEXT_ONLY": "A QR code contains plain text",
    "QR_PRIVATE_DESTINATION": "A QR code points at a private, local or internal address",
    "QR_LOOKALIKE_DOMAIN": "A QR code points at a look-alike domain",
    "QR_CRYPTO_WALLET": "A QR code carries a cryptocurrency payment address",
    "QR_LIMIT_REACHED": "More QR codes were present than were examined",
    "FILE_TYPE_MISMATCH": "The file's name or declared type does not match its contents",
    "EXECUTABLE_AS_DOCUMENT": "The file is a program presented as a document, image or video",
    "UNSUPPORTED_FILE": "The file is not a supported format",
    "MALFORMED_FILE": "The file's structure is not valid",
    "TRUNCATED_FILE": "The file ends before it is complete",
    "OVERSIZED_FILE": "The file is larger than the allowed size",
    "DECOMPRESSION_RISK": "The image would expand to an unusually large size when decoded",
    "SUSPICIOUS_DIMENSIONS": "The image has an unusual size",
    "UNEXPECTED_TRAILING_DATA": "Extra data follows the end of the file",
    "PDF_ACTIVE_CONTENT": "The PDF contains script or automatic actions (not run by TrustLens)",
    "PDF_EMBEDDED_FILE": "The PDF contains an embedded file (not opened by TrustLens)",
    "ENCRYPTED_OR_UNREADABLE_CONTENT": "The content is encrypted or unreadable, so it could not be inspected",
    "SECURITY_ANALYSIS_LIMITED": "The security analysis was limited",
    "IMPERSONATION_SIGNAL": "The text speaks as a known organisation",
    "PUBLIC_FIGURE_IMPERSONATION": "A well-known person is named next to an offer (possible impersonation)",
    "IDENTITY_DOMAIN_MISMATCH": "The sender's claimed identity does not match where the link goes",
    "SUSPICIOUS_EXTERNAL_DESTINATION": "The offer leads to a site that does not belong to the person or company named",
    "CREDENTIAL_REQUEST": "Asks you to log in or verify an account",
    "PASSWORD_REQUEST": "Asks for a password or PIN",
    "MFA_CODE_REQUEST": "Asks for a one-time or verification code",
    "SEED_PHRASE_REQUEST": "Asks for a wallet recovery phrase or private key",
    "CRYPTO_WALLET_REQUEST": "Asks you to send cryptocurrency to a wallet",
    "CRYPTO_WALLET_ADDRESS": "A cryptocurrency wallet address appears",
    "SEND_MONEY_FIRST": "Requests money or cryptocurrency before you receive anything",
    "ADVANCE_PAYMENT": "Asks for a fee before something is released",
    "PRIZE_REQUIRES_PAYMENT": "A prize or reward that requires a payment",
    "GIFT_CARD_PAYMENT": "Asks for payment by gift card",
    "REMOTE_ACCESS_REQUEST": "Asks you to give remote access to a device",
    "JOB_PAYMENT_SCAM": "A job offer that asks you to pay first",
    "INVOICE_PAYMENT_SCAM": "New payment details for an invoice",
    "ROMANCE_PAYMENT_SIGNAL": "An affectionate message that asks for money",
    "SUPPORT_TECH_SCAM": "A fake security alert that asks you to call",
    "URGENCY": "Urgent action requested",
    "ACCOUNT_SUSPENSION_PRESSURE": "Threatens to suspend or close an account",
    "CRYPTO_GIVEAWAY": "A cryptocurrency giveaway",
    "GUARANTEED_RETURN": "A guaranteed return is promised",
    "UNREALISTIC_RETURN": "An unrealistic multiple of what you send is promised",
    "DOUBLE_YOUR_CRYPTO": "Promises to multiply what you send",
    "UNREALISTIC_REWARD": "Says you won a prize or reward",
    "SECURITY_EVIDENCE_MATCH": "Authoritative sources describe the same kind of scam",
    "PROMPT_INJECTION_SIGNAL": "The content contains instructions aimed at an automated reader",
}

_ACTIONS = {
    "giveaway": "Do not send cryptocurrency, money or credentials, and do not scan the code or open the link. Check any claimed giveaway on the person's or company's own official website or verified account, typed in by hand.",
    "phishing": "Do not enter credentials, codes or payment details. Do not open the link; if you think the message may be real, go to the organisation's official website or app by typing its address yourself.",
    "seed": "Never enter a wallet recovery phrase or private key anywhere you were sent to. Do not open the link.",
    "payment": "Do not send money, gift cards or cryptocurrency, and do not share account details. Verify the request through a contact method you already trust.",
    "support": "Do not call the number, install anything or give remote access. Contact the company through its official website.",
    "review": "Review where this leads before opening it, and do not enter credentials or payment details until you are sure of the destination.",
    "limited": "The content could not be inspected, so no conclusion is drawn. Open it only if you trust the sender, and never enter credentials or payment details because of it.",
    "none": "No specific action is needed because of this check. Keep the usual caution with links, attachments and payment requests.",
    "blocked": "TrustLens did not contact this destination because doing so would put the service at risk. Nothing was fetched, opened or run.",
}


def label_for(signal: SecuritySignal) -> str:
    if signal.code == "LOOKALIKE_DOMAIN" and signal.detail:
        # A one-letter typo is only a possibility; the other tricks are what the label says.
        head = "Possible look-alike domain" if signal.strength == "weak" else "Look-alike domain detected"
        return f"{head} ({signal.detail})"
    return LABELS.get(signal.code, signal.code.replace("_", " ").capitalize())


def _kind(families: set[str], signals: list[SecuritySignal]) -> str:
    codes = {s.code for s in signals}
    if "seed_phrase" in families:
        return "seed"
    if "giveaway" in families or ({"wallet", "advance_payment"} <= families) or "unrealistic_return" in families:
        return "giveaway"
    if families & {"tech_support", "remote_access"}:
        return "support"
    if families & {"credential", "account_pressure"} or codes & {"IDENTITY_DOMAIN_MISMATCH", "LOOKALIKE_DOMAIN", "CONFUSABLE_DOMAIN"}:
        return "phishing"
    if families & {"advance_payment", "gift_card", "job_scam", "invoice_scam", "romance_scam"}:
        return "payment"
    return "review"


_HEADLINES = {
    "seed": "Likely wallet recovery-phrase theft attempt",
    "giveaway": "Likely cryptocurrency giveaway scam",
    "support": "Likely tech-support scam",
    "phishing": "Likely phishing attempt",
    "payment": "Likely advance-payment scam",
    "review": "Likely scam",
}


def headline_for(status: SecurityStatus, risk: RiskLevel, signals: list[SecuritySignal], kind: str) -> str:
    if status is SecurityStatus.BLOCKED:
        return "Blocked by security policy"
    if status is SecurityStatus.LIKELY_SCAM:
        return _HEADLINES.get(kind, "Likely scam")
    if status is SecurityStatus.REVIEW_RECOMMENDED:
        best = max((s for s in signals if s.category is not Category.CONTENT_INTEGRITY and s.rank >= 2), key=lambda s: s.rank, default=None)
        return f"Review recommended: {label_for(best).rstrip('.').lower()}" if best else "Review recommended"
    if status is SecurityStatus.INCONCLUSIVE:
        return "Security analysis was limited"
    if status is SecurityStatus.UNAVAILABLE:
        return "Security analysis was not available"
    return "No high-risk signals found"


def why_lines(signals: list[SecuritySignal], limit: int = 8) -> list[str]:
    ranked = sorted(strongest_by_family(signals).values(), key=lambda s: -s.rank)
    return [label_for(s) for s in ranked if s.rank >= 1][:limit]


def _qr_line(qr: QrAnalysis | None) -> str | None:
    if qr is None or not qr.findings:
        return None
    first = qr.findings[0]
    more = f" (+{qr.count - 1} more)" if qr.count > 1 else ""
    return f"QR: {qr.count} code(s) detected{more}. Content read as text, not opened: {first.payload[:120]}"


def _redirect_line(redirect: RedirectAnalysis | None) -> str | None:
    if redirect is None or (not redirect.redirect_count and not redirect.blocked_hop):
        return None
    if redirect.blocked_hop:
        return f"Redirects: stopped before contacting a blocked hop ({redirect.block_reason or 'policy'})."
    return f"Redirects: {redirect.redirect_count} hop(s), ending at {redirect.final_domain or 'an unknown domain'}."


def evidence_lines(evidence: list[SecurityEvidence]) -> list[str]:
    if not evidence:
        return []
    kinds = list(dict.fromkeys(item.authority.replace("_", " ") for item in evidence))
    return [
        f"Security evidence: {len(evidence)} source(s) ({', '.join(kinds)}) describe similar scams. They show the pattern is "
        "known; they do not prove this exact message is fraudulent."
    ]


def build_summary(assessment: SecurityAssessment, kind: str) -> list[str]:
    lines = [assessment.headline + "."]
    if assessment.why:
        lines.append("Why: " + "; ".join(item.rstrip(".") for item in assessment.why[:6]) + ".")
    for extra in (_qr_line(assessment.qr_analysis), _redirect_line(assessment.redirect_analysis)):
        if extra:
            lines.append(extra)
    lines.extend(evidence_lines(assessment.evidence))
    if assessment.prompt_injection is not None and assessment.prompt_injection.detected:
        lines.append("The content contains instructions aimed at an automated reader; they were treated as untrusted text and changed nothing.")
    if any(s.code == "ENCRYPTED_OR_UNREADABLE_CONTENT" for s in assessment.signals):
        lines.append("The content is encrypted or unreadable, so it could not be inspected. TrustLens does not try to decrypt "
                     "it, and being unreadable is not a finding about what it contains.")
    if assessment.limits:
        lines.append("Not examined: " + "; ".join(assessment.limits[:4]) + ".")
    lines.append("Recommended action: " + assessment.recommended_action)
    if assessment.url_analysis or (assessment.qr_analysis and assessment.qr_analysis.findings):
        lines.append("Destinations were analysed as text and were not opened.")
    return lines


def action_for(status: SecurityStatus, kind: str) -> str:
    if status is SecurityStatus.BLOCKED:
        return _ACTIONS["blocked"]
    if status is SecurityStatus.LIKELY_SCAM:
        return _ACTIONS.get(kind, _ACTIONS["payment"])
    if status is SecurityStatus.REVIEW_RECOMMENDED:
        return _ACTIONS["review"]
    if status in {SecurityStatus.INCONCLUSIVE, SecurityStatus.UNAVAILABLE}:
        return _ACTIONS["limited"]
    return _ACTIONS["none"]


def kind_of(signals: list[SecuritySignal]) -> str:
    return _kind({s.family for s in signals if s.rank >= 2}, signals)
