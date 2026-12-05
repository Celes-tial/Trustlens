"""The security result: is it dangerous to INTERACT with this content (a link, a QR code, a payment request, a file)?

This is a different question from "is the claim true" (verification) and "is the picture synthetic" (media
authenticity), and the three never feed each other. A true claim can carry a phishing link; a fabricated video can
link to a legitimate site. ``SecurityAssessment`` is its own section on the report and has no path into a verdict.

Language is deliberate. The assessment never says "safe", "malware" or "scam confirmed": the strongest finding is
LIKELY_SCAM, the mildest is NO_HIGH_RISK_SIGNALS, and neither is a percentage. There is no score, because nothing
here is a calibrated model; a risk level comes from named, explainable rules over named signals (``aggregate.py``).
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SECURITY_VERSION = "1"

# Typed investigation outcome. A run is blocked only when carrying on would itself create technical risk.
SECURITY_BLOCKED = "SECURITY_BLOCKED"
FAILURE_CODES: tuple[str, ...] = (SECURITY_BLOCKED,)


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"
    UNKNOWN = "UNKNOWN"


class SecurityStatus(str, Enum):
    NO_HIGH_RISK_SIGNALS = "NO_HIGH_RISK_SIGNALS"
    REVIEW_RECOMMENDED = "REVIEW_RECOMMENDED"
    LIKELY_SCAM = "LIKELY_SCAM"
    BLOCKED = "BLOCKED"
    INCONCLUSIVE = "INCONCLUSIVE"
    UNAVAILABLE = "UNAVAILABLE"


class SecurityConfidence(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class Category(str, Enum):
    """The independent kinds of evidence the aggregation counts. Two signals of one category are one category."""

    TECHNICAL = "TECHNICAL"                          # where the link goes, how the file is built
    IDENTITY = "IDENTITY"                            # who the content claims to be, against where it points
    PAYMENT_CREDENTIAL = "PAYMENT_CREDENTIAL"        # a request for money, a code, a password, a seed phrase
    SOCIAL_ENGINEERING = "SOCIAL_ENGINEERING"        # pressure, an unrealistic offer
    EXTERNAL_EVIDENCE = "EXTERNAL_EVIDENCE"          # an authoritative source describing the same pattern
    CONTENT_INTEGRITY = "CONTENT_INTEGRITY"          # about TrustLens itself (prompt injection); never a scam score


Strength = Literal["info", "weak", "moderate", "strong", "critical"]
STRENGTH_ORDER: dict[str, int] = {"info": 0, "weak": 1, "moderate": 2, "strong": 3, "critical": 4}

SignalLayer = Literal["technical", "content"]
UrlRisk = Literal["NONE", "LOW", "ELEVATED", "BLOCKED"]

# --- the signal catalogue -----------------------------------------------------------------------------------------
# code -> (category, family, strength). A FAMILY is one idea seen several ways ("urgency" for "act now" and "offer ends
# in 10 minutes"); the aggregation counts a family once, so repeating a phrase never adds weight.
SIGNALS: dict[str, tuple[Category, str, Strength]] = {
    # URL, destination, redirect
    "PRIVATE_NETWORK_DESTINATION": (Category.TECHNICAL, "internal_destination", "strong"),
    "METADATA_IP_DESTINATION": (Category.TECHNICAL, "internal_destination", "critical"),
    "EMBEDDED_CREDENTIALS": (Category.TECHNICAL, "userinfo", "strong"),
    "DECEPTIVE_USERINFO": (Category.TECHNICAL, "userinfo", "critical"),
    "UNUSUAL_PORT": (Category.TECHNICAL, "port", "weak"),
    "PUNYCODE_DOMAIN": (Category.TECHNICAL, "idn", "moderate"),
    "MIXED_SCRIPT_DOMAIN": (Category.TECHNICAL, "idn", "strong"),
    "CONFUSABLE_DOMAIN": (Category.TECHNICAL, "lookalike", "strong"),
    "LOOKALIKE_DOMAIN": (Category.TECHNICAL, "lookalike", "moderate"),
    "RAW_IP_HOST": (Category.TECHNICAL, "ip_host", "moderate"),
    "OBFUSCATED_IP_HOST": (Category.TECHNICAL, "ip_host", "strong"),
    "URL_SHORTENER": (Category.TECHNICAL, "shortener", "weak"),
    "PLATFORM_LINK_WRAPPER": (Category.TECHNICAL, "shortener", "info"),
    "SUSPICIOUS_LOGIN_PATH": (Category.TECHNICAL, "login_path", "weak"),
    "LONG_URL": (Category.TECHNICAL, "url_shape", "weak"),
    "ENCODED_PATH": (Category.TECHNICAL, "url_shape", "weak"),
    "EXCESSIVE_SUBDOMAINS": (Category.TECHNICAL, "url_shape", "weak"),
    "RISKY_TLD": (Category.TECHNICAL, "tld", "weak"),
    "INSECURE_HTTP": (Category.TECHNICAL, "transport", "info"),
    "DOWNLOADABLE_FILE": (Category.TECHNICAL, "download", "moderate"),
    "EXECUTABLE_DOWNLOAD": (Category.TECHNICAL, "download", "strong"),
    "DANGEROUS_URI_SCHEME": (Category.TECHNICAL, "scheme", "strong"),
    "CRYPTO_TERMS_IN_URL": (Category.TECHNICAL, "url_terms", "weak"),
    "EXCESSIVE_REDIRECTS": (Category.TECHNICAL, "redirects", "weak"),
    "REDIRECT_TO_BLOCKED_DESTINATION": (Category.TECHNICAL, "internal_destination", "critical"),
    "REDIRECT_CROSSES_DOMAINS": (Category.TECHNICAL, "redirects", "info"),
    # QR
    "QR_DETECTED": (Category.TECHNICAL, "qr", "info"),
    "QR_URL": (Category.TECHNICAL, "qr", "info"),
    "QR_TEXT_ONLY": (Category.TECHNICAL, "qr", "info"),
    "QR_PRIVATE_DESTINATION": (Category.TECHNICAL, "internal_destination", "strong"),
    "QR_LOOKALIKE_DOMAIN": (Category.TECHNICAL, "lookalike", "moderate"),
    "QR_CRYPTO_WALLET": (Category.PAYMENT_CREDENTIAL, "wallet", "moderate"),
    "QR_LIMIT_REACHED": (Category.TECHNICAL, "qr", "info"),
    # files
    "FILE_TYPE_MISMATCH": (Category.TECHNICAL, "file_type", "moderate"),
    "EXECUTABLE_AS_DOCUMENT": (Category.TECHNICAL, "file_type", "critical"),
    "UNSUPPORTED_FILE": (Category.TECHNICAL, "file_support", "weak"),
    "MALFORMED_FILE": (Category.TECHNICAL, "file_structure", "weak"),
    "TRUNCATED_FILE": (Category.TECHNICAL, "file_structure", "weak"),
    "OVERSIZED_FILE": (Category.TECHNICAL, "file_limits", "weak"),
    "DECOMPRESSION_RISK": (Category.TECHNICAL, "file_limits", "moderate"),
    "SUSPICIOUS_DIMENSIONS": (Category.TECHNICAL, "file_limits", "weak"),
    "UNEXPECTED_TRAILING_DATA": (Category.TECHNICAL, "file_structure", "moderate"),
    "PDF_ACTIVE_CONTENT": (Category.TECHNICAL, "pdf_active", "moderate"),
    "PDF_EMBEDDED_FILE": (Category.TECHNICAL, "pdf_active", "moderate"),
    "ENCRYPTED_OR_UNREADABLE_CONTENT": (Category.TECHNICAL, "unreadable", "info"),
    "SECURITY_ANALYSIS_LIMITED": (Category.TECHNICAL, "limited", "info"),
    # identity
    "IMPERSONATION_SIGNAL": (Category.IDENTITY, "claimed_identity", "moderate"),
    "PUBLIC_FIGURE_IMPERSONATION": (Category.IDENTITY, "claimed_identity", "moderate"),
    "IDENTITY_DOMAIN_MISMATCH": (Category.IDENTITY, "identity_domain", "strong"),
    "SUSPICIOUS_EXTERNAL_DESTINATION": (Category.IDENTITY, "identity_domain", "moderate"),
    # payment / credential
    "CREDENTIAL_REQUEST": (Category.PAYMENT_CREDENTIAL, "credential", "moderate"),
    "PASSWORD_REQUEST": (Category.PAYMENT_CREDENTIAL, "credential", "strong"),
    "MFA_CODE_REQUEST": (Category.PAYMENT_CREDENTIAL, "credential", "strong"),
    "SEED_PHRASE_REQUEST": (Category.PAYMENT_CREDENTIAL, "seed_phrase", "critical"),
    "CRYPTO_WALLET_REQUEST": (Category.PAYMENT_CREDENTIAL, "wallet", "strong"),
    "CRYPTO_WALLET_ADDRESS": (Category.PAYMENT_CREDENTIAL, "wallet", "moderate"),
    "SEND_MONEY_FIRST": (Category.PAYMENT_CREDENTIAL, "advance_payment", "strong"),
    "ADVANCE_PAYMENT": (Category.PAYMENT_CREDENTIAL, "advance_payment", "strong"),
    "PRIZE_REQUIRES_PAYMENT": (Category.PAYMENT_CREDENTIAL, "advance_payment", "strong"),
    "GIFT_CARD_PAYMENT": (Category.PAYMENT_CREDENTIAL, "gift_card", "strong"),
    "REMOTE_ACCESS_REQUEST": (Category.PAYMENT_CREDENTIAL, "remote_access", "strong"),
    "JOB_PAYMENT_SCAM": (Category.PAYMENT_CREDENTIAL, "job_scam", "moderate"),
    "INVOICE_PAYMENT_SCAM": (Category.PAYMENT_CREDENTIAL, "invoice_scam", "moderate"),
    "ROMANCE_PAYMENT_SIGNAL": (Category.PAYMENT_CREDENTIAL, "romance_scam", "moderate"),
    "SUPPORT_TECH_SCAM": (Category.PAYMENT_CREDENTIAL, "tech_support", "moderate"),
    # social engineering
    "URGENCY": (Category.SOCIAL_ENGINEERING, "urgency", "weak"),
    "ACCOUNT_SUSPENSION_PRESSURE": (Category.SOCIAL_ENGINEERING, "account_pressure", "moderate"),
    "CRYPTO_GIVEAWAY": (Category.SOCIAL_ENGINEERING, "giveaway", "moderate"),
    "GUARANTEED_RETURN": (Category.SOCIAL_ENGINEERING, "unrealistic_return", "moderate"),
    "UNREALISTIC_RETURN": (Category.SOCIAL_ENGINEERING, "unrealistic_return", "strong"),
    "DOUBLE_YOUR_CRYPTO": (Category.SOCIAL_ENGINEERING, "unrealistic_return", "strong"),
    "UNREALISTIC_REWARD": (Category.SOCIAL_ENGINEERING, "unrealistic_reward", "moderate"),
    # external evidence
    "SECURITY_EVIDENCE_MATCH": (Category.EXTERNAL_EVIDENCE, "authoritative_warning", "strong"),
    # about TrustLens itself
    "PROMPT_INJECTION_SIGNAL": (Category.CONTENT_INTEGRITY, "prompt_injection", "info"),
}

# Signals whose presence stops processing: continuing would itself create technical risk. Everything else warns.
BLOCKING_SIGNALS = frozenset({
    "PRIVATE_NETWORK_DESTINATION", "METADATA_IP_DESTINATION", "EXECUTABLE_AS_DOCUMENT",
    "REDIRECT_TO_BLOCKED_DESTINATION", "DANGEROUS_URI_SCHEME",
})


class SecuritySignal(BaseModel):
    """One observation. A signal is a reason to look closer, never a verdict on its own."""

    model_config = ConfigDict(frozen=True)

    code: str
    category: Category
    family: str
    strength: Strength
    layer: SignalLayer = "technical"
    # Where it was seen: shared_url, post_link, text_link, qr, redirect, file, post_text, ocr, transcript, page ...
    source: str = ""
    detail: str = ""
    # A short excerpt or the host involved, never a credential. Bounded.
    evidence: str | None = None
    # Where in the input ("chars 120-160", "ocr line 3", "frame 12.0s") and how sure the READING was (OCR confidence).
    location: str | None = None
    confidence: float | None = None

    @property
    def rank(self) -> int:
        return STRENGTH_ORDER[self.strength]


def make_signal(
    code: str, *, source: str = "", detail: str = "", evidence: str | None = None,
    strength: Strength | None = None, layer: SignalLayer | None = None,
    location: str | None = None, confidence: float | None = None,
) -> SecuritySignal:
    category, family, default_strength = SIGNALS[code]
    if layer is None:
        layer = "content" if category in {
            Category.IDENTITY, Category.PAYMENT_CREDENTIAL, Category.SOCIAL_ENGINEERING,
            Category.CONTENT_INTEGRITY, Category.EXTERNAL_EVIDENCE,
        } else "technical"
    return SecuritySignal(
        code=code, category=category, family=family, strength=strength or default_strength, layer=layer,
        source=source, detail=detail[:240], evidence=(evidence[:160] if evidence else None),
        location=location, confidence=confidence,
    )


# --- URL, redirect, QR, file ----------------------------------------------------------------------------------


class LookalikeFinding(BaseModel):
    brand: str
    official_domains: list[str] = Field(default_factory=list)
    # homoglyph: letters from another script; digit_swap: paypa1; letter_swap: rn for m; brand_in_name: microsoft-login;
    # brand_subdomain: paypal.com.evil.example; typo: one letter off.
    kind: str
    observed: str


class UrlAnalysis(BaseModel):
    """What the shape of one URL says. The URL was NOT opened to learn any of this."""

    url: str                                          # credentials and the query string are removed
    origin: str = "shared_url"
    host: str | None = None
    ascii_host: str | None = None
    unicode_host: str | None = None
    registrable_domain: str | None = None
    scheme: str | None = None
    port: int | None = None
    ip_kind: str | None = None                        # loopback, private, metadata, link_local, public ... for IP hosts
    blocked: bool = False                             # the SSRF validator would refuse to contact it
    block_reason: str | None = None
    lookalike: LookalikeFinding | None = None
    signals: list[SecuritySignal] = Field(default_factory=list)
    risk: UrlRisk = "NONE"
    opened: bool = False                              # always False: analysing a URL never opens it


class RedirectHop(BaseModel):
    url: str
    host: str | None = None
    signals: list[str] = Field(default_factory=list)


class RedirectAnalysis(BaseModel):
    """How a fetched link got to where it ended up. Every hop was checked BEFORE it was requested."""

    original_url: str
    redirect_count: int = 0
    final_domain: str | None = None
    hops: list[RedirectHop] = Field(default_factory=list)
    blocked_hop: str | None = None
    block_reason: str | None = None
    limit_reached: bool = False
    signals: list[SecuritySignal] = Field(default_factory=list)


class QrFinding(BaseModel):
    kind: str                                         # QR_URL, QR_CRYPTO_WALLET, QR_TEXT_ONLY
    payload: str                                      # decoded text, bounded and with secrets removed
    subtype: str | None = None                        # wifi, phone, sms, email, contact, geo, bitcoin, ethereum ...
    url_analysis: UrlAnalysis | None = None
    signals: list[SecuritySignal] = Field(default_factory=list)
    source: str = "image"
    opened: bool = False                              # always False: a QR payload is data


class QrAnalysis(BaseModel):
    status: Literal["scanned", "none_found", "unavailable", "failed", "not_applicable"] = "not_applicable"
    count: int = 0
    truncated: bool = False
    findings: list[QrFinding] = Field(default_factory=list)


class FileFinding(BaseModel):
    detected_type: str | None = None                  # what the bytes are, from their magic numbers
    declared_mime: str | None = None
    extension: str | None = None
    parser: str | None = None
    size_bytes: int | None = None
    width: int | None = None
    height: int | None = None
    signals: list[SecuritySignal] = Field(default_factory=list)
    blocked: bool = False
    notes: list[str] = Field(default_factory=list)


class ClaimedIdentity(BaseModel):
    name: str
    kind: Literal["brand", "organization", "person"] = "brand"
    official_domains: list[str] = Field(default_factory=list)
    evidence: str | None = None


class ScamAnalysis(BaseModel):
    """What the wording does: patterns found in the text, and who the text says it is."""

    patterns: list[str] = Field(default_factory=list)                     # signal codes, one per pattern found
    claimed_identities: list[ClaimedIdentity] = Field(default_factory=list)
    observed_domains: list[str] = Field(default_factory=list)
    identity_domain_mismatch: bool = False
    sources_scanned: list[str] = Field(default_factory=list)
    text_chars: int = 0
    # The text discusses or warns about scams (a news item, a fact-check) rather than making an offer. When true the
    # content signals were stepped down one level so a warning is not scored like the scam it describes.
    awareness_context: bool = False
    # What a message-like text shows: sender name/address, phone numbers, wallet-like strings, payment amounts. OCR
    # text is read, not verified, so these are observations. (A future header analysis, SPF/DKIM/DMARC and
    # Reply-To/From mismatch, would attach here.)
    message_fields: dict[str, list[str]] = Field(default_factory=dict)


class PromptInjectionFinding(BaseModel):
    """Instruction-like text aimed at an automated reader. It is DATA: the model fencing is the defence, and a
    source is never dropped only for containing it."""

    detected: bool = False
    count: int = 0
    sources: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    requested_labels: list[str] = Field(default_factory=list)
    handling: str = ""


class SecurityEvidence(BaseModel):
    """An authoritative page describing the same KIND of scam. It does not prove this exact message is one."""

    title: str
    url: str
    source_role: Literal["SECURITY_EVIDENCE"] = "SECURITY_EVIDENCE"
    authority: str                                    # government, law_enforcement, official_company, security_organization, reputable_reporting
    matched_signal: str
    passage: str | None = None                        # the search snippet; the page itself was not read by a model
    published_at: str | None = None
    relevance: Literal["same_pattern", "same_identity_and_pattern"] = "same_pattern"


class EvidenceSearchInfo(BaseModel):
    status: Literal["not_run", "ran", "unavailable", "cached", "failed"] = "not_run"
    reason: str | None = None
    queries: list[str] = Field(default_factory=list)
    results_considered: int = 0
    results_kept: int = 0


class Aggregation(BaseModel):
    """Why the risk level is what it is, so it can be explained and tested."""

    rule: str
    categories: list[str] = Field(default_factory=list)
    strong_categories: list[str] = Field(default_factory=list)
    families: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class SecurityAssessment(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: str = SECURITY_VERSION
    status: SecurityStatus = SecurityStatus.UNAVAILABLE
    risk_level: RiskLevel = RiskLevel.UNKNOWN
    confidence: SecurityConfidence = SecurityConfidence.LOW
    headline: str = ""
    summary: list[str] = Field(default_factory=list)                      # WHAT / WHY / EVIDENCE / ACTION, ready to show
    why: list[str] = Field(default_factory=list)
    recommended_action: str = ""
    signals: list[SecuritySignal] = Field(default_factory=list)
    technical_signals: list[str] = Field(default_factory=list)
    content_signals: list[str] = Field(default_factory=list)
    url_analysis: list[UrlAnalysis] = Field(default_factory=list)
    redirect_analysis: RedirectAnalysis | None = None
    qr_analysis: QrAnalysis | None = None
    file_analysis: FileFinding | None = None
    scam_analysis: ScamAnalysis | None = None
    prompt_injection: PromptInjectionFinding | None = None
    blocked: bool = False
    blocked_reason: str | None = None
    evidence: list[SecurityEvidence] = Field(default_factory=list)
    evidence_search: EvidenceSearchInfo = Field(default_factory=EvidenceSearchInfo)
    aggregation: Aggregation | None = None
    # What could not be examined (no OCR engine, no QR decoder, unreadable file), so a quiet result is not read as
    # "checked everything".
    limits: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    destinations_opened: bool = False                                     # always False


def unavailable(reason: str) -> SecurityAssessment:
    return SecurityAssessment(
        status=SecurityStatus.UNAVAILABLE, risk_level=RiskLevel.UNKNOWN, confidence=SecurityConfidence.LOW,
        headline="Security analysis was not available",
        summary=["Security analysis was not available for this input."],
        limits=[reason], warnings=["SECURITY_ANALYSIS_UNAVAILABLE"],
    )


def signal_codes(signals: list[SecuritySignal]) -> list[str]:
    return list(dict.fromkeys(signal.code for signal in signals))


def as_dict(value: Any) -> dict[str, Any]:
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else dict(value)
