"""SECURITY evidence: authoritative pages about the same KIND of scam, found by a search that is separate from claim
verification and from social-post recovery.

Three source types never mix:

* SOCIAL RECOVERY sources  help reconstruct what a post said          (``sourceroot/social``)
* FACT VERIFICATION sources are weighed to support or contradict a claim (the existing pipeline and verdict)
* SECURITY EVIDENCE sources describe the scam PATTERN                  (this module)

An FTC page about celebrity cryptocurrency giveaways may support the security explanation; it does not say whether this
post's giveaway exists, and this search never feeds the verdict. Likewise a page found here never counts as an
independent confirmation of the claim, and a news article that merely quotes the post is not security evidence.

The search runs only when scam signals already cross a deterministic threshold (the aggregation reached MEDIUM or
above on content-level evidence) and a web search provider is configured. Its queries come from the PATTERN and the
named identity ("celebrity cryptocurrency giveaway scam warning"), never from the post's text, link or wallet. Results
are filtered by rule: a safe public URL, a host in the authority tables below, a scam word and a topical word in the
title or snippet. No model reads a result, and a snippet is the only passage kept (the page itself is not fetched).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sourceroot.cache.artifacts import ArtifactCache, stable_key
from sourceroot.security.domains import registrable_domain
from sourceroot.security.metrics import METRICS, SecurityMetrics
from sourceroot.security.models import EvidenceSearchInfo, SecurityEvidence, SecuritySignal
from sourceroot.services.search import SearchError
from sourceroot.services.urlsafe import is_safe_url

SECURITY_EVIDENCE_VERSION = "1"
NAMESPACE = "security"
MAX_KEEP = 5
MAX_PER_DOMAIN = 2

_GOV_DOMAINS = frozenset({
    "ftc.gov", "consumer.ftc.gov", "ic3.gov", "fbi.gov", "cisa.gov", "sec.gov", "cftc.gov", "consumerfinance.gov",
    "usa.gov", "justice.gov", "treasury.gov", "irs.gov", "ssa.gov", "actionfraud.police.uk", "ncsc.gov.uk", "gov.uk",
    "scamwatch.gov.au", "accc.gov.au", "cyber.gov.au", "canada.ca", "antifraudcentre-centreantifraude.ca",
    "fca.org.uk", "europa.eu", "europol.europa.eu", "interpol.int", "consumer.gov",
})
_LAW_ENFORCEMENT = frozenset({"fbi.gov", "ic3.gov", "europol.europa.eu", "interpol.int", "actionfraud.police.uk", "justice.gov"})
_SECURITY_ORGS = frozenset({
    "apwg.org", "malwarebytes.com", "sans.org", "owasp.org", "kaspersky.com", "mcafee.com", "norton.com", "sophos.com",
    "eset.com", "bitdefender.com", "trendmicro.com", "proofpoint.com", "cisco.com", "crowdstrike.com", "paloaltonetworks.com",
    "fortinet.com", "staysafeonline.org", "stopthinkconnect.org", "consumerreports.org", "bbb.org", "ncsc.nl",
})
_REPORTING = frozenset({
    "krebsonsecurity.com", "bleepingcomputer.com", "therecord.media", "arstechnica.com", "reuters.com", "apnews.com",
    "bbc.com", "bbc.co.uk", "theguardian.com", "nytimes.com", "wired.com", "wsj.com", "cnbc.com",
})
# Hosts where anyone can post: never an authority, even when the "company" is the one named in the post.
_USER_CONTENT_HOSTS = frozenset({
    "x.com", "twitter.com", "youtube.com", "facebook.com", "instagram.com", "reddit.com", "medium.com", "tiktok.com",
    "t.me", "telegram.org", "github.io", "blogspot.com", "wordpress.com", "substack.com", "quora.com", "linkedin.com",
})
_RANK = {"law_enforcement": 0, "government": 1, "official_company": 2, "security_organization": 3, "reputable_reporting": 4}
_INSTITUTIONAL = re.compile(r"(?:^|\.)(?:gov|gouv|gob|govt|mil)(?:\.[a-z]{2})?$|\.gov\.[a-z]{2}$|\.europa\.eu$")

_SCAM_WORDS = re.compile(r"\b(?:scams?|fraud(?:s|ulent)?|phishing|impersonat\w*|beware|fake|deceptive|warns?|warning|alert|swindle|con\b)", re.I)
# kind -> (topic words that must ALSO appear, the signal code the page is matched to)
_TOPICS: dict[str, tuple[re.Pattern[str], str]] = {
    "giveaway": (re.compile(r"\b(?:giveaway|give\s*away|giving\s+away|double\s+your|celebrity|impersonat\w*|crypto\w*|bitcoin)\b", re.I), "CRYPTO_GIVEAWAY"),
    "phishing": (re.compile(r"\b(?:phishing|account|verify|verification|suspend\w*|log\s*in|credential\w*|password|email|text\s+message)\b", re.I), "CREDENTIAL_REQUEST"),
    "seed": (re.compile(r"\b(?:seed\s+phrase|recovery\s+phrase|private\s+key|wallet)\b", re.I), "SEED_PHRASE_REQUEST"),
    "payment": (re.compile(r"\b(?:advance[- ]fee|upfront|gift\s+cards?|payment|wire|prize|lottery|romance|job)\b", re.I), "ADVANCE_PAYMENT"),
    "support": (re.compile(r"\b(?:tech(?:nical)?\s+support|remote\s+access|fake\s+(?:alert|virus)|pop-?up)\b", re.I), "SUPPORT_TECH_SCAM"),
}
_CRYPTO_ONLY = re.compile(r"\b(?:crypto\w*|bitcoin|btc|ethereum|wallet|giveaway)\b", re.I)


@dataclass
class EvidencePlan:
    kind: str                                         # giveaway | phishing | seed | payment | support
    identities: list[str] = field(default_factory=list)
    official_domains: list[str] = field(default_factory=list)
    signal_codes: list[str] = field(default_factory=list)


def queries_for(plan: EvidencePlan, limit: int) -> list[str]:
    """Search words for the PATTERN, never the post's own text, link, handle or wallet."""
    who = f'"{plan.identities[0]}" ' if plan.identities else ""
    table = {
        "giveaway": [f"{who}crypto giveaway scam warning".strip(), "celebrity cryptocurrency giveaway scam consumer warning",
                     "impersonation crypto giveaway fraud official warning"],
        "phishing": [f"{who}account suspended phishing email warning".strip(), "fake account verification phishing scam official warning",
                     "phishing look-alike domain scam consumer alert"],
        "seed": ["wallet recovery phrase scam warning", "never share seed phrase crypto scam official warning"],
        "payment": ["advance fee scam warning consumer protection", "pay first to receive prize scam warning"],
        "support": ["tech support scam warning", "fake security alert remote access scam consumer warning"],
    }
    return table.get(plan.kind, [])[: max(1, limit)]


def classify_authority(url: str, official_domains: list[str]) -> str | None:
    try:
        from urllib.parse import urlsplit

        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if not host:
        return None
    registrable = registrable_domain(host)
    if any(host == d or host.endswith("." + d) for d in _LAW_ENFORCEMENT) or re.search(r"(?:^|\.)police\.[a-z.]+$", host):
        return "law_enforcement"
    if any(host == d or host.endswith("." + d) for d in _GOV_DOMAINS) or _INSTITUTIONAL.search(host):
        return "government"
    if registrable not in _USER_CONTENT_HOSTS and any(registrable == d or registrable.endswith("." + d) for d in official_domains):
        return "official_company"
    if registrable in _SECURITY_ORGS:
        return "security_organization"
    if registrable in _REPORTING:
        return "reputable_reporting"
    return None


@dataclass
class Hit:
    url: str
    title: str
    snippet: str
    published: str | None = None


def _clean(text: str | None, limit: int = 300) -> str:
    return " ".join((text or "").split())[:limit]


def judge(hit: Hit, plan: EvidencePlan) -> SecurityEvidence | None:
    """Keep a hit only if it is safe to list, comes from a recognised authority, and is about this kind of scam."""
    if not hit.url or not is_safe_url(hit.url, resolve=False):
        return None
    authority = classify_authority(hit.url, plan.official_domains)
    if authority is None:
        return None
    text = f"{hit.title} {hit.snippet}"
    topic, default_code = _TOPICS.get(plan.kind, (None, "SECURITY_EVIDENCE_MATCH"))
    if topic is None or not _SCAM_WORDS.search(text) or not topic.search(text):
        return None
    if plan.kind == "giveaway" and not _CRYPTO_ONLY.search(text):
        return None
    matched = next((code for code in plan.signal_codes if code == default_code), default_code)
    names = [n for n in plan.identities if n and n.lower() in text.lower()]
    return SecurityEvidence(
        title=_clean(hit.title, 200) or hit.url, url=hit.url, authority=authority, matched_signal=matched,
        passage=_clean(hit.snippet) or None, published_at=hit.published,
        relevance="same_identity_and_pattern" if names else "same_pattern",
    )


@dataclass
class EvidenceResult:
    items: list[SecurityEvidence] = field(default_factory=list)
    info: EvidenceSearchInfo = field(default_factory=EvidenceSearchInfo)


class SecurityEvidenceSearch:
    """Bounded search through the web provider the SearchRouter already registers. No second search stack."""

    def __init__(
        self, provider: Any | None, *, max_queries: int = 3, per_query_limit: int = 10,
        cache: ArtifactCache | None = None, ttl_s: float = 21_600, metrics: SecurityMetrics | None = None,
    ) -> None:
        self.provider = provider
        self.max_queries = max(1, int(max_queries))
        self.per_query_limit = max(1, min(int(per_query_limit), 50))
        self.cache = cache
        self.ttl_s = float(ttl_s)
        self.metrics = metrics or METRICS

    @property
    def available(self) -> bool:
        return self.provider is not None

    def _cached(self, query: str) -> list[dict[str, Any]] | None:
        if self.cache is None or not self.cache.enabled or self.ttl_s <= 0:
            return None
        value = self.cache.get(NAMESPACE, stable_key("security_evidence", SECURITY_EVIDENCE_VERSION, query))
        return value if isinstance(value, list) else None

    def _store(self, query: str, hits: list[Hit]) -> None:
        if self.cache is None or not self.cache.enabled or self.ttl_s <= 0:
            return
        self.cache.put(NAMESPACE, stable_key("security_evidence", SECURITY_EVIDENCE_VERSION, query),
                       [h.__dict__ for h in hits], ttl_s=self.ttl_s)

    def search(self, plan: EvidencePlan) -> EvidenceResult:
        info = EvidenceSearchInfo()
        planned = queries_for(plan, self.max_queries)
        if self.provider is None or not planned:
            info.status, info.reason = "unavailable", "no web search provider is configured"
            return EvidenceResult(info=info)
        hits: dict[str, Hit] = {}
        failed = cached_hits = 0
        for query in planned:
            info.queries.append(query)
            raw = self._cached(query)
            if raw is not None:
                cached_hits += 1
                got = [Hit(**row) for row in raw if isinstance(row, dict) and {"url", "title", "snippet"} <= set(row)]
            else:
                self.metrics.add("security_evidence_searches")
                try:
                    result = self.provider.search(query, limit=self.per_query_limit)
                except SearchError:
                    failed += 1
                    continue
                except Exception:                                  # noqa: BLE001 - a provider bug is "no answer"
                    failed += 1
                    continue
                got = [
                    Hit(url=c.document.url or "", title=c.document.title or "", snippet=c.abstract or "",
                        published=c.document.published_date.isoformat() if getattr(c.document, "published_date", None) else None)
                    for c in result.candidates
                ]
                self._store(query, got)
            for hit in got:
                hits.setdefault(hit.url, hit)
        info.results_considered = len(hits)
        kept: list[SecurityEvidence] = []
        per_domain: dict[str, int] = {}
        judged = [judged for judged in (judge(hit, plan) for hit in hits.values()) if judged is not None]
        judged.sort(key=lambda e: e.published_at or "", reverse=True)       # newest first ...
        judged.sort(key=lambda e: _RANK[e.authority])                       # ... then the most authoritative first (stable)
        for item in judged:
            domain = registrable_domain((item.url.split("//", 1)[-1].split("/", 1)[0]).lower())
            if per_domain.get(domain, 0) >= MAX_PER_DOMAIN:
                continue
            per_domain[domain] = per_domain.get(domain, 0) + 1
            kept.append(item)
            if len(kept) >= MAX_KEEP:
                break
        info.results_kept = len(kept)
        if failed == len(planned):
            info.status, info.reason = "failed", "every search query failed"
        elif cached_hits == len(planned):
            info.status = "cached"
        else:
            info.status = "ran"
        return EvidenceResult(items=kept, info=info)


def plan_from(signals: list[SecuritySignal], identities: list[tuple[str, list[str]]], kind: str) -> EvidencePlan:
    return EvidencePlan(
        kind=kind, identities=[name for name, _ in identities],
        official_domains=[d for _, domains in identities for d in domains],
        signal_codes=list(dict.fromkeys(s.code for s in signals)),
    )
