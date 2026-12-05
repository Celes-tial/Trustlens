"""Deterministic scoring of search hits that might reconstruct a shared post. No model, no network.

The question is only "what did THIS post say?", never "is it true?". A hit counts only when it is ANCHORED to the
post:

* ``exact_url``   the hit IS the post's own URL (or an alias of it), indexed by a search engine;
* ``post_id``     the post's numeric id is in the hit's URL or its snippet;
* ``handle_text`` weaker: the account is named AND a verbatim quotation is given. This counts only when two
                  different sites agree on that quotation.

A page that merely mentions the same person or topic has no anchor and is dropped. A page dated BEFORE the post
existed (X post ids encode their creation time) cannot be quoting it and is dropped. A hit for a DIFFERENT post id
is dropped. Agreement is judged on the words of the quoted text across DIFFERENT domains; two copies on one site
count once.

Confidence and wording are separate answers:

* confidence says how sure we are that this is the post (HIGH / MEDIUM / LOW);
* wording says how faithful the text is (EXACT_TEXT only when the platform supplied it, or two domains agree
  word for word; PARTIAL_TEXT for one unchecked copy or anything truncated; PARAPHRASE for a description).

Conflicting copies are never merged: the platform's own indexed text wins, else a clear multi-domain majority
(confidence capped at MEDIUM), else the text is withheld.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Literal

from sourceroot.social.models import (
    RecoveryConfidence,
    RecoveryMethod,
    RecoverySource,
    SourceRole,
    WordingStatus,
)
from sourceroot.social.page import looks_like_shell
from sourceroot.social.platform import SocialUrl, detect_social_platform

AGREE_RATIO = 0.8          # word-level similarity at which two quotations are "the same text"
EXACT_RATIO = 0.95         # ... and at which they are the same word for word
MIN_QUOTE_WORDS = 4
MAX_TEXT_CHARS = 600

_X_TITLE = re.compile(
    r"^(?:.+?)\s+on\s+(?:X|Twitter)\s*:\s*[“\"](?P<t>.+?)[”\"]?\s*(?:/\s*(?:X|Twitter))?\s*$", re.IGNORECASE | re.DOTALL,
)
_QUOTE = re.compile(r"[“\"](?P<t>[^“”\"]{20,500}?)[”\"]")
_DATE_PREFIX = re.compile(r"^\s*(?:[A-Z][a-z]{2,8}\.? \d{1,2}, \d{4}|\d{1,2} [A-Z][a-z]{2,8}\.? \d{4}|\d{4}-\d{2}-\d{2})\s*[—–\-·:]\s*")
_GENERIC_BLURB = re.compile(r"\b(?:latest posts|sign up|join (?:x|twitter)|the latest|formerly twitter)\b", re.IGNORECASE)
_ELLIPSIS = re.compile(r"\s*(?:…|\.{3})\s*$")
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_WORD = re.compile(r"[\w$%’'-]+", re.UNICODE)
_NEWS_PATH = re.compile(r"/(?:news|world|politics|article|articles|story|stories|live|business)/|/20\d\d/\d\d/", re.IGNORECASE)
_MULTI_SUFFIX = frozenset({"co", "com", "org", "gov", "ac", "net", "edu"})

Anchor = Literal["exact_url", "post_id", "handle_text", "none"]
_ANCHOR_RANK = {"exact_url": 3, "post_id": 2, "handle_text": 1, "none": 0}


# --- inputs / outputs ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Hit:
    """One search result, reduced to what scoring may look at."""

    url: str
    title: str | None = None
    snippet: str | None = None
    published: date | None = None
    query_kind: str = "exact_url"          # exact_url | post_id | handle_id | fragment


@dataclass
class Quoted:
    text: str
    words: list[str]
    truncated: bool
    quoted: bool                           # a verbatim quotation, as opposed to a description
    origin: str                            # title | platform_snippet | snippet_quote | unquoted


@dataclass
class Assessed:
    hit: Hit
    domain: str
    anchor: Anchor
    signals: list[str]
    handle_seen: bool
    role: SourceRole
    texts: list[Quoted] = field(default_factory=list)


@dataclass
class RecoveryScore:
    text: str | None = None
    confidence: RecoveryConfidence = RecoveryConfidence.UNRECOVERED
    wording: WordingStatus = WordingStatus.UNKNOWN
    method: RecoveryMethod = RecoveryMethod.NOT_RECOVERED
    sources: list[RecoverySource] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rejected: dict[str, int] = field(default_factory=dict)
    conflict: bool = False
    fragment: str | None = None            # a distinctive quoted fragment worth one more search, if any


# --- text helpers --------------------------------------------------------------------------------------------------


def words_of(text: str) -> list[str]:
    return _WORD.findall(_URL.sub(" ", text).lower())


def split_truncation(text: str) -> tuple[str, bool]:
    cleaned = " ".join(text.split())
    stripped = _ELLIPSIS.sub("", cleaned).strip()
    return stripped, stripped != cleaned


def registrable_domain(host: str | None) -> str:
    labels = (host or "").lower().removeprefix("www.").split(".")
    if len(labels) >= 3 and labels[-2] in _MULTI_SUFFIX and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else ".".join(labels)


def _host(url: str) -> str:
    match = re.match(r"https?://([^/\s:?#]+)", url, re.IGNORECASE)
    return match.group(1).lower() if match else ""


def agree(a: list[str], b: list[str]) -> bool:
    """The two word lists are the same text, or one is a clean truncation / excerpt of the other."""
    if not a or not b:
        return False
    if SequenceMatcher(None, a, b, autojunk=False).ratio() >= AGREE_RATIO:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= MIN_QUOTE_WORDS and " ".join(short) in " ".join(long_)


def same_words(a: list[str], b: list[str]) -> bool:
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= EXACT_RATIO


def _quoted(text: str, origin: str, *, quoted: bool = True) -> Quoted | None:
    stripped, truncated = split_truncation(text)
    words = words_of(stripped)
    if len(words) < (MIN_QUOTE_WORDS if quoted else 3):
        return None
    return Quoted(stripped[:MAX_TEXT_CHARS], words, truncated, quoted, origin)


def _extract_texts(hit: Hit, *, exact_url: bool, anchored: bool) -> list[Quoted]:
    found: list[Quoted] = []
    title, snippet = (hit.title or "").strip(), (hit.snippet or "").strip()
    for source, origin in ((title, "title"), (snippet, "snippet_quote")):
        match = _X_TITLE.match(source) if source else None
        if match:
            item = _quoted(match.group("t"), "title")
            if item:
                found.append(item)
    if exact_url and snippet and not found and not looks_like_shell(snippet) and not _GENERIC_BLURB.search(snippet):
        item = _quoted(_DATE_PREFIX.sub("", snippet), "platform_snippet")
        if item:
            found.append(item)
    if not found and snippet:
        for match in _QUOTE.finditer(snippet):
            item = _quoted(match.group("t"), "snippet_quote")
            if item:
                found.append(item)
    if not found and anchored and snippet:
        item = _quoted(_DATE_PREFIX.sub("", snippet)[:300], "unquoted", quoted=False)
        if item:
            found.append(item)
    return found


# --- one hit -------------------------------------------------------------------------------------------------------


def _expected_floor(expected: datetime | None) -> date | None:
    if expected is None:
        return None
    stamp = expected if expected.tzinfo else expected.replace(tzinfo=timezone.utc)
    return (stamp - timedelta(days=1)).date()


def assess_hit(target: SocialUrl, hit: Hit, expected_time: datetime | None) -> tuple[Assessed | None, str | None]:
    """The hit as evidence about the post, or (None, reason) when it must not be used."""
    seen = detect_social_platform(hit.url)
    exact_url = False
    if seen.platform is target.platform and seen.is_post:
        if seen.post_id != target.post_id:
            return None, "different_post"
        exact_url = True
    floor = _expected_floor(expected_time)
    if floor is not None and hit.published is not None and hit.published < floor:
        return None, "predates_post"

    blob = f"{hit.title or ''} {hit.snippet or ''}"
    post_id = target.post_id or ""
    id_in_url = bool(post_id) and post_id in hit.url
    id_in_text = bool(post_id) and re.search(rf"(?<!\d){re.escape(post_id)}(?!\d)", blob) is not None
    handle = (target.handle or "").lower()
    haystack = f"{hit.url} {blob}".lower()
    handle_seen = bool(handle) and (
        re.search(rf"@{re.escape(handle)}\b", haystack) is not None
        or f"/{handle}/" in haystack or f"x.com/{handle}" in haystack or f"twitter.com/{handle}" in haystack
    )

    signals: list[str] = []
    if exact_url:
        signals.append("exact_url")
    if id_in_url or id_in_text:
        signals.append("post_id")
    if handle_seen:
        signals.append("handle")

    if exact_url:
        anchor: Anchor = "exact_url"
    elif id_in_url or id_in_text:
        anchor = "post_id"
    else:
        anchor = "handle_text" if handle_seen else "none"
    texts = _extract_texts(hit, exact_url=exact_url, anchored=anchor in ("exact_url", "post_id"))
    if anchor == "handle_text":
        texts = [t for t in texts if t.quoted]          # a handle alone anchors nothing without a verbatim quote
        if not texts:
            anchor = "none"
    if anchor == "none":
        return None, "no_anchor"
    if texts:
        signals.append("quoted_text" if any(t.quoted for t in texts) else "description")
    host = _host(hit.url)
    role: SourceRole
    if exact_url:
        role = "platform_page"
    elif anchor == "handle_text" or _NEWS_PATH.search(hit.url):
        role = "news_quote"
    else:
        role = "indexed_copy"
    return Assessed(hit, registrable_domain(host), anchor, signals, handle_seen, role, texts), None


# --- the whole result set ------------------------------------------------------------------------------------------


@dataclass
class _Cluster:
    members: list[tuple[Assessed, Quoted]] = field(default_factory=list)

    @property
    def domains(self) -> set[str]:
        return {a.domain for a, _ in self.members}

    @property
    def strong_domains(self) -> set[str]:
        return {a.domain for a, _ in self.members if a.anchor in ("exact_url", "post_id")}

    @property
    def has_platform(self) -> bool:
        return any(a.anchor == "exact_url" for a, _ in self.members)

    @property
    def best_anchor(self) -> int:
        return max(_ANCHOR_RANK[a.anchor] for a, _ in self.members)


def _cluster(items: list[tuple[Assessed, Quoted]]) -> list[_Cluster]:
    clusters: list[_Cluster] = []
    # Strongest anchors first, so a platform text seeds its cluster; ties keep input (query) order.
    for assessed, text in sorted(items, key=lambda it: -_ANCHOR_RANK[it[0].anchor]):
        for cluster in clusters:
            if any(agree(text.words, other.words) for _, other in cluster.members):
                cluster.members.append((assessed, text))
                break
        else:
            clusters.append(_Cluster([(assessed, text)]))
    return clusters


def _representative(cluster: _Cluster) -> Quoted:
    texts = [t for _, t in cluster.members]
    platform = [t for a, t in cluster.members if a.anchor == "exact_url"]
    pool = platform or [t for t in texts if t.quoted] or texts
    whole = [t for t in pool if not t.truncated]
    return max(whole or pool, key=lambda t: len(t.words))


def _sources(assessed: list[Assessed], accepted: _Cluster | None) -> list[RecoverySource]:
    agreeing = {id(a) for a, _ in accepted.members} if accepted else set()
    out: list[RecoverySource] = []
    seen: set[str] = set()
    for item in assessed:
        if item.hit.url in seen:
            continue
        seen.add(item.hit.url)
        out.append(RecoverySource(
            url=item.hit.url, domain=item.domain or None, title=item.hit.title, role=item.role,
            signals=list(item.signals), agrees_with_text=id(item) in agreeing,
        ))
    return out


def score_recovery(target: SocialUrl, hits: list[Hit], expected_time: datetime | None = None) -> RecoveryScore:
    """Turn search hits into (text, confidence, wording, method, sources). Pure and deterministic."""
    score = RecoveryScore()
    assessed: list[Assessed] = []
    for hit in hits:
        item, reason = assess_hit(target, hit, expected_time)
        if item is None:
            score.rejected[reason or "rejected"] = score.rejected.get(reason or "rejected", 0) + 1
        else:
            assessed.append(item)
    if not assessed:
        return score

    items = [(a, t) for a in assessed for t in a.texts]
    clusters = _cluster(items)
    quoted_clusters = [c for c in clusters if any(t.quoted for _, t in c.members)]
    if not quoted_clusters:
        return _paraphrase(score, assessed, clusters)

    strong = [c for c in quoted_clusters if c.best_anchor >= _ANCHOR_RANK["post_id"]]
    weak = [c for c in quoted_clusters if c not in strong]
    # A weakly anchored cluster (handle + quotation) needs two different sites to agree before it counts at all.
    weak = [c for c in weak if len(c.domains) >= 2]
    candidates = sorted(strong + weak, key=lambda c: (c.has_platform, len(c.strong_domains), len(c.domains), c.best_anchor),
                        reverse=True)
    if not candidates:
        score.warnings.append("single_unanchored_quotation")
        return _paraphrase(score, assessed, clusters)

    best = candidates[0]
    rivals = [c for c in candidates[1:] if c.best_anchor >= _ANCHOR_RANK["post_id"] or len(c.domains) >= 2]
    capped = False
    if rivals:
        score.warnings.append("conflicting_copies")
        majority = best.has_platform or (len(best.domains) >= 2 and all(len(r.domains) < len(best.domains) for r in rivals))
        if not majority:
            score.conflict = True
            score.sources = _sources(assessed, None)
            return score
        capped = True

    representative = _representative(best)
    domains = best.domains
    platform = best.has_platform
    exact_pair = len({
        a.domain for a, t in best.members if not t.truncated and same_words(t.words, representative.words)
    }) >= 2
    if representative.origin == "unquoted":
        wording = WordingStatus.PARAPHRASE
    elif platform and not representative.truncated:
        wording = WordingStatus.EXACT_TEXT
    elif representative.truncated or not exact_pair:
        wording = WordingStatus.PARTIAL_TEXT
    else:
        wording = WordingStatus.EXACT_TEXT

    handle_seen = any(a.handle_seen for a, _ in best.members)
    if platform:
        confidence = RecoveryConfidence.HIGH
    elif len(best.strong_domains) >= 2 and handle_seen:
        confidence = RecoveryConfidence.HIGH
    elif best.best_anchor >= _ANCHOR_RANK["post_id"] or len(domains) >= 2:
        confidence = RecoveryConfidence.MEDIUM
    else:
        confidence = RecoveryConfidence.LOW
    if capped and confidence is RecoveryConfidence.HIGH:
        confidence = RecoveryConfidence.MEDIUM

    if platform:
        method = RecoveryMethod.SEARCH_EXACT_URL
    elif best.best_anchor >= _ANCHOR_RANK["post_id"]:
        strong_kinds = {a.hit.query_kind for a, _ in best.members if a.anchor in ("exact_url", "post_id")}
        method = RecoveryMethod.SEARCH_QUOTED_COPY if strong_kinds == {"fragment"} else RecoveryMethod.SEARCH_POST_ID
    else:
        method = RecoveryMethod.INDEXED_COPY

    score.text = representative.text
    score.confidence = confidence
    score.wording = wording
    score.method = method
    score.sources = _sources(assessed, best)
    if representative.truncated:
        score.warnings.append("text_may_be_truncated")
    if len(domains) < 2 and not platform:
        score.warnings.append("single_indexed_copy")
        words = representative.words
        if len(words) >= 6:
            score.fragment = " ".join(words[:10])
    return score


def _paraphrase(score: RecoveryScore, assessed: list[Assessed], clusters: list[_Cluster]) -> RecoveryScore:
    """Anchored hits that only DESCRIBE the post. Usable as a lead, never as its wording."""
    described = [c for c in clusters if c.best_anchor >= _ANCHOR_RANK["post_id"]]
    if not described:
        score.sources = _sources(assessed, None)
        return score
    best = max(described, key=lambda c: (c.has_platform, len(c.domains), c.best_anchor))
    text = _representative(best)
    score.text = text.text
    score.confidence = RecoveryConfidence.LOW
    score.wording = WordingStatus.PARAPHRASE
    score.method = RecoveryMethod.SEARCH_POST_ID
    score.sources = _sources(assessed, best)
    score.warnings.append("description_not_original_wording")
    return score
