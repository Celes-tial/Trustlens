"""Deterministic risk aggregation: named signals in, a risk level and the rule that produced it out.

There is no score. Each signal belongs to a CATEGORY (technical, identity, payment/credential, social engineering,
external evidence) and a FAMILY (one idea seen several ways). Several signals of one family or one category are one
piece of evidence, so repeating a phrase or stacking weak hints never adds up to a finding. The level rises only when
INDEPENDENT kinds of evidence agree:

  HIGH     a critical technical or payment/credential signal (for example a request for a wallet recovery phrase)
           OR two categories that each hold a strong signal
           OR a strong scam pattern + an impersonation signal + a suspicious destination
           OR authoritative security evidence for the same pattern + at least one moderate signal
  MEDIUM   one category with a strong signal, OR two categories with at least a moderate one
  LOW      anything weaker, or nothing

Status follows: HIGH is LIKELY_SCAM when the evidence includes a scam pattern (a payment or credential request, an
unrealistic offer, an identity/domain mismatch) and REVIEW_RECOMMENDED when it is purely technical; MEDIUM is
REVIEW_RECOMMENDED; LOW is NO_HIGH_RISK_SIGNALS. A result built only from "could not inspect" signals is INCONCLUSIVE.
The thresholds live in ``RiskPolicy`` and are configurable; the rule that fired is returned so it can be shown and tested.
Nothing here reads a verdict, a media-authenticity result or a social-recovery result.
"""

from __future__ import annotations

from dataclasses import dataclass

from sourceroot.security.models import (
    STRENGTH_ORDER,
    Aggregation,
    Category,
    RiskLevel,
    SecurityConfidence,
    SecuritySignal,
    SecurityStatus,
)

_SCORED = (Category.TECHNICAL, Category.IDENTITY, Category.PAYMENT_CREDENTIAL, Category.SOCIAL_ENGINEERING, Category.EXTERNAL_EVIDENCE)
_PATTERN_CATEGORIES = frozenset({Category.PAYMENT_CREDENTIAL, Category.SOCIAL_ENGINEERING})
_DESTINATION_SIGNALS = frozenset({
    "SUSPICIOUS_EXTERNAL_DESTINATION", "IDENTITY_DOMAIN_MISMATCH", "LOOKALIKE_DOMAIN", "CONFUSABLE_DOMAIN",
    "QR_LOOKALIKE_DOMAIN", "CRYPTO_WALLET_ADDRESS", "QR_CRYPTO_WALLET", "CRYPTO_WALLET_REQUEST", "RAW_IP_HOST",
    "OBFUSCATED_IP_HOST", "URL_SHORTENER", "MIXED_SCRIPT_DOMAIN", "EXECUTABLE_DOWNLOAD",
})
_LIMIT_ONLY = frozenset({"ENCRYPTED_OR_UNREADABLE_CONTENT", "SECURITY_ANALYSIS_LIMITED"})
_STRONG = STRENGTH_ORDER["strong"]
_MODERATE = STRENGTH_ORDER["moderate"]
_CRITICAL = STRENGTH_ORDER["critical"]


@dataclass(frozen=True)
class RiskPolicy:
    """The thresholds, in one place. Defaults are the documented policy; settings may tighten or loosen them."""

    strong_categories_for_high: int = 2
    moderate_categories_for_medium: int = 2

    @classmethod
    def from_settings(cls, settings: object | None) -> RiskPolicy:
        if settings is None:
            return cls()
        return cls(
            strong_categories_for_high=int(getattr(settings, "security_high_min_strong_categories", 2)),
            moderate_categories_for_medium=int(getattr(settings, "security_medium_min_moderate_categories", 2)),
        )


@dataclass(frozen=True)
class Outcome:
    status: SecurityStatus
    risk: RiskLevel
    confidence: SecurityConfidence
    aggregation: Aggregation


def strongest_by_family(signals: list[SecuritySignal]) -> dict[str, SecuritySignal]:
    best: dict[str, SecuritySignal] = {}
    for signal in signals:
        if signal.category is Category.CONTENT_INTEGRITY:
            continue
        current = best.get(signal.family)
        if current is None or signal.rank > current.rank:
            best[signal.family] = signal
    return best


def aggregate(
    signals: list[SecuritySignal], *, blocked: bool = False, limits: list[str] | tuple[str, ...] = (),
    analyzed_anything: bool = True, policy: RiskPolicy | None = None,
) -> Outcome:
    policy = policy or RiskPolicy()
    families = strongest_by_family([s for s in signals if s.rank > STRENGTH_ORDER["info"] or s.code in _LIMIT_ONLY])
    scored = {f: s for f, s in families.items() if s.category in _SCORED and s.rank > STRENGTH_ORDER["info"]}
    by_category: dict[Category, int] = {}
    for signal in scored.values():
        by_category[signal.category] = max(by_category.get(signal.category, -1), signal.rank)
    categories = [c.value for c in _SCORED if c in by_category]
    strong_categories = [c.value for c in _SCORED if by_category.get(c, -1) >= _STRONG]

    def done(rule: str, status: SecurityStatus, risk: RiskLevel, confidence: SecurityConfidence, *reasons: str) -> Outcome:
        return Outcome(status, risk, confidence, Aggregation(
            rule=rule, categories=categories, strong_categories=strong_categories, families=sorted(scored),
            reasons=list(reasons),
        ))

    if blocked:
        critical = any(s.rank == _CRITICAL for s in signals)
        return done("BLOCKED_BY_POLICY", SecurityStatus.BLOCKED, RiskLevel.CRITICAL if critical else RiskLevel.HIGH,
                    SecurityConfidence.HIGH, "continuing would itself create technical risk")

    scam_pattern = any(s.category in _PATTERN_CATEGORIES and s.rank >= _MODERATE for s in scored.values()) or any(
        s.code == "IDENTITY_DOMAIN_MISMATCH" for s in scored.values())

    def high(rule: str, confidence: SecurityConfidence, *reasons: str) -> Outcome:
        status = SecurityStatus.LIKELY_SCAM if scam_pattern else SecurityStatus.REVIEW_RECOMMENDED
        return done(rule, status, RiskLevel.HIGH, confidence, *reasons)

    many = SecurityConfidence.HIGH if len(categories) >= 3 else SecurityConfidence.MEDIUM

    critical = [s for s in scored.values() if s.rank == _CRITICAL and s.category in {Category.TECHNICAL, Category.PAYMENT_CREDENTIAL}]
    if critical:
        return high("CRITICAL_SIGNAL", many if len(categories) >= 2 else SecurityConfidence.MEDIUM, f"critical signal: {critical[0].code}")
    if len(strong_categories) >= policy.strong_categories_for_high:
        return high("TWO_STRONG_CATEGORIES", many, f"strong signals in {len(strong_categories)} independent categories")
    pattern_strong = any(s.category in _PATTERN_CATEGORIES and s.rank >= _STRONG for s in scored.values())
    impersonation = any(s.category is Category.IDENTITY for s in scored.values())
    destination = any(s.code in _DESTINATION_SIGNALS for s in signals)
    if pattern_strong and impersonation and destination:
        return high("PATTERN_IMPERSONATION_DESTINATION", many, "scam pattern + impersonation + suspicious destination")
    evidence_strong = by_category.get(Category.EXTERNAL_EVIDENCE, -1) >= _STRONG
    others_moderate = any(s.rank >= _MODERATE and s.category is not Category.EXTERNAL_EVIDENCE for s in scored.values())
    if evidence_strong and others_moderate:
        return high("EVIDENCE_PLUS_SIGNAL", SecurityConfidence.HIGH, "authoritative warning about the same pattern + a matching signal")

    if strong_categories:
        return done("STRONG_SIGNAL", SecurityStatus.REVIEW_RECOMMENDED, RiskLevel.MEDIUM,
                    SecurityConfidence.MEDIUM if len(categories) >= 2 else SecurityConfidence.LOW, "a strong signal in one category")
    moderate_categories = [c for c in _SCORED if by_category.get(c, -1) >= _MODERATE]
    if len(moderate_categories) >= policy.moderate_categories_for_medium:
        return done("MODERATE_AGREEMENT", SecurityStatus.REVIEW_RECOMMENDED, RiskLevel.MEDIUM, SecurityConfidence.LOW,
                    f"moderate signals in {len(moderate_categories)} independent categories")

    if any(s.code in _LIMIT_ONLY for s in signals) and not scored:
        return done("ANALYSIS_LIMITED", SecurityStatus.INCONCLUSIVE, RiskLevel.UNKNOWN, SecurityConfidence.LOW,
                    "the content could not be inspected")
    if not analyzed_anything:
        return done("NOTHING_TO_ANALYZE", SecurityStatus.INCONCLUSIVE, RiskLevel.UNKNOWN, SecurityConfidence.LOW,
                    "no text, link, code or file could be examined")
    confidence = SecurityConfidence.LOW if limits else SecurityConfidence.MEDIUM
    rule = "WEAK_SIGNALS_ONLY" if scored else "NO_SIGNALS"
    return done(rule, SecurityStatus.NO_HIGH_RISK_SIGNALS, RiskLevel.LOW, confidence,
                "only weak or isolated signals" if scored else "no high-risk signals were found in what could be examined")
