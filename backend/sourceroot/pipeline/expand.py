"""Depth-1 explicit source expansion with provenance.

    ranked candidate (depth 0)
        -> structured references   (OpenAlex referenced_works)      relation: references
        -> discovered hyperlinks    (bounded HTML link discovery)    relation: direct_pdf | cites | source_link | links_to
        -> child candidates (depth 1)
        -> STOP  (children are never inspected; see expand_candidates)

A child is only created when there is provenance EVIDENCE — a structured
reference relation or an actual <a href> on the parent page. Two documents
discussing the same statistic is not evidence. No candidate is ever labelled
"original source" here; children are "referenced" or "directly linked" sources.
Rules are general (anchor-text and URL-shape signals), never claim-specific.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from sourceroot.contracts import ClaimTarget, Document, Provider, RetrievalCandidate
from sourceroot.pipeline.retrieve import prescreen
from sourceroot.pipeline.search_exec import bounded_map
from sourceroot.services.linkdiscovery import DiscoveredLink, LinkDiscoverer
from sourceroot.services.search import SearchError, is_pdf_url
from sourceroot.services.urlsafe import UnsafeURLError, canonical_url, url_domain, validate_url

# --- provenance models (retrieval-stage; contracts.py untouched) --------------

RelationType = Literal["links_to", "cites", "references", "direct_pdf", "source_link", "structured_reference"]
DiscoveredVia = Literal["openalex_referenced_works", "html_link_discovery"]


class ProvenanceLink(BaseModel):
    """parent --relation--> child, with the evidence that justified it.
    Keys are Document.canonical_key values of the candidates in the final pool."""

    parent_key: str
    child_key: str
    relation: RelationType
    discovered_via: DiscoveredVia
    evidence: str = Field(max_length=300)


class ExpansionTrace(BaseModel):
    max_depth: int
    parents_inspected: list[str] = Field(default_factory=list)   # canonical keys, in order
    children_found: int = 0
    relation_counts: dict[str, int] = Field(default_factory=dict)
    blocked_urls: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    latency_ms: float | None = None


@dataclass(frozen=True)
class ExpansionResult:
    children: list[RetrievalCandidate]
    links: list[ProvenanceLink]
    trace: ExpansionTrace


class ReferenceProvider(Protocol):
    """Structured 'this work cites these works' relation (OpenAlexClient implements it)."""

    name: Provider

    def referenced_works(self, external_id: str, *, limit: int) -> list[RetrievalCandidate]: ...


# --- link selection --------------------------------------------------------------

MAX_CHILDREN_PER_PARENT = 5
MAX_REFERENCES_TO_SCREEN = 50

# Anchor text that suggests the link points at underlying evidence.
_SOURCE_ANCHOR = re.compile(
    r"\b(stud(?:y|ies)|research|report|paper|source|sources|pdf|publication|journal|doi|"
    r"findings|full text|read more about the (?:study|report)|download|dataset|data|survey|"
    r"analysis|assessment|white ?paper|working paper|methodology|original)\b",
    re.IGNORECASE,
)
# URL paths that publishers/organizations use for documents.
_SOURCE_PATH = re.compile(
    r"/(doi|article|articles|publication|publications|report|reports|document|documents|"
    r"paper|papers|research|study|studies|pubs|pub|content|fulltext|abs|download|resources?|"
    r"press-release|news-release|whitepaper)/",
    re.IGNORECASE,
)
# Never a source: sharing widgets, social networks, account/nav chrome.
_IGNORED_DOMAINS = (
    "facebook.com", "twitter.com", "x.com", "linkedin.com", "instagram.com", "youtube.com",
    "pinterest.com", "reddit.com", "whatsapp.com", "t.me", "tiktok.com", "google.com/share",
    "addthis.com", "sharethis.com", "mastodon.social", "bsky.app", "threads.net",
)
_NAV_ANCHOR = re.compile(
    r"^(home|about(?: us)?|contact(?: us)?|privacy(?: policy)?|terms(?: of (?:use|service))?|"
    r"login|log in|sign in|sign up|subscribe|menu|search|cookies?|sitemap|careers|jobs|"
    r"share|tweet|print|email|help|faq|next|previous|back|more|skip to (?:main )?content|"
    r"donate|newsletter|advertise|accessibility|english|español|français|中文)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SelectedLink:
    link: DiscoveredLink
    relation: RelationType
    evidence: str
    strength: int          # for deterministic ordering only


def _domain_ignored(href: str) -> bool:
    host = url_domain(href) or ""
    low = href.lower()
    return any(host == d or host.endswith("." + d) or d in low for d in _IGNORED_DOMAINS)


def select_source_links(links: list[DiscoveredLink], parent_url: str) -> list[SelectedLink]:
    """Keep only links with source-like evidence, strongest first, document order on ties.

    strength 3  PDF href                      -> direct_pdf
    strength 3  doi.org href                  -> cites
    strength 2  source-like anchor text       -> source_link
    strength 1  document-like URL path        -> links_to
    Dropped: same page as parent, ignored domains, nav/share chrome, no signal.
    """
    parent_canon = canonical_url(parent_url)
    parent_host = url_domain(parent_url)
    out: list[SelectedLink] = []
    seen: set[str] = set()
    for position, link in enumerate(links):
        canon = canonical_url(link.href)
        if not canon or canon == parent_canon or canon in seen or _domain_ignored(link.href):
            continue
        text = link.text.strip()
        if _NAV_ANCHOR.match(text):
            continue
        anchor_hit = bool(text) and bool(_SOURCE_ANCHOR.search(text))
        if is_pdf_url(link.href):
            sel = SelectedLink(link, "direct_pdf", f"pdf href; anchor={text!r}", 3)
        elif "doi.org/" in link.href.lower():
            sel = SelectedLink(link, "cites", f"doi href; anchor={text!r}", 3)
        elif anchor_hit:
            sel = SelectedLink(link, "source_link", f"source-like anchor={text!r}", 2)
        elif _SOURCE_PATH.search(link.href) and (url_domain(link.href) != parent_host or len(text) >= 12):
            sel = SelectedLink(link, "links_to", f"document-like path; anchor={text!r}", 1)
        else:
            continue
        seen.add(canon)
        out.append(sel)
    out.sort(key=lambda s: -s.strength)   # stable: ties keep document order
    return out


# --- child candidates -------------------------------------------------------------


def candidate_from_link(sel: SelectedLink, rank_in_provider: int) -> RetrievalCandidate:
    """A depth-1 candidate known only by its URL. Nothing is invented: no title
    (anchor text is evidence, not a title), no year, no authors."""
    url = sel.link.href
    is_pdf = is_pdf_url(url)
    canon = canonical_url(url) or url
    doc = Document(
        canonical_key=f"url:{hashlib.sha256(canon.encode('utf-8')).hexdigest()}",
        url=url,
        landing_url=None if is_pdf else url,
        oa_url=url if is_pdf else None,
        type="unknown",
        fetch_status="not_fetched",
    )
    return RetrievalCandidate(
        document=doc,
        provider="link_follow",
        rank_in_provider=rank_in_provider,
        linked_from_secondary=True,
        source_name=url_domain(url),
    )


def _mark_child(c: RetrievalCandidate, rank: int) -> RetrievalCandidate:
    return c.model_copy(update={"linked_from_secondary": True, "rank_in_provider": rank})


def provenance_parent_counts(links: list[ProvenanceLink]) -> dict[str, int]:
    """child_key -> number of DISTINCT parent keys that reference/link it.
    Several links from the same parent (e.g. a PDF href and a DOI href to the same
    document) count once. Retrieval signal only; see retrieve.provenance_support_score."""
    parents: dict[str, set[str]] = {}
    for link in links:
        parents.setdefault(link.child_key, set()).add(link.parent_key)
    return {child: len(ps) for child, ps in parents.items()}


# --- expansion ----------------------------------------------------------------------


@dataclass
class _Inspection:
    """What inspecting one parent produced, before it is merged into the shared result."""

    children: list[tuple[RetrievalCandidate, RelationType, DiscoveredVia, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)


def expand_candidates(
    parents: list[RetrievalCandidate],
    target: ClaimTarget | None,
    *,
    reference_provider: ReferenceProvider | None = None,
    link_discoverer: LinkDiscoverer | None = None,
    max_parents: int = 3,
    max_depth: int = 1,
    max_children_per_parent: int = MAX_CHILDREN_PER_PARENT,
    workers: int = 1,
) -> ExpansionResult:
    """Inspect the first `max_parents` parents ONCE and return their depth-1 children.

    Scholarly parents (have an external_id) use the structured reference relation
    when a `reference_provider` is given; referenced works are prescreened against
    the target and the best `max_children_per_parent` kept. Without a target the
    provider's order is kept and no number is invented. Non-PDF web parents use
    HTML link discovery when a `link_discoverer` is given. Children are returned,
    never inspected: the loop runs over `parents` only, and max_depth > 1 is refused.
    """
    if max_depth not in (0, 1):
        raise ValueError("max_depth must be 0 or 1: SourceRoot does not crawl")
    trace = ExpansionTrace(max_depth=max_depth)
    if max_depth == 0 or not parents:
        return ExpansionResult([], [], trace)

    started = time.perf_counter()
    children: list[RetrievalCandidate] = []
    links: list[ProvenanceLink] = []
    seen_child_keys: set[str] = set()

    def add_child(parent: RetrievalCandidate, child: RetrievalCandidate, relation: RelationType,
                  via: DiscoveredVia, evidence: str) -> None:
        key = child.document.canonical_key
        if key == parent.document.canonical_key:
            return
        if key not in seen_child_keys:
            seen_child_keys.add(key)
            children.append(child)
        links.append(ProvenanceLink(parent_key=parent.document.canonical_key, child_key=key,
                                    relation=relation, discovered_via=via, evidence=evidence[:300]))
        trace.relation_counts[relation] = trace.relation_counts.get(relation, 0) + 1

    def inspect(parent: RetrievalCandidate) -> _Inspection:
        """All the network work for ONE parent; touches no shared state, so parents can run together."""
        found = _Inspection()
        if reference_provider is not None and parent.external_id and parent.provider == reference_provider.name:
            try:
                refs = reference_provider.referenced_works(parent.external_id, limit=MAX_REFERENCES_TO_SCREEN)
            except SearchError as exc:
                found.errors.append(f"{parent.document.canonical_key}: references {exc.label}: {exc}"[:200])
                refs = []
            if target is None:
                # No statistic to score against. Keep the provider's order.
                # Do not invent a numeric target.
                ordered = list(refs)
            else:
                ordered = sorted(
                    (prescreen(r, target) for r in refs),
                    key=lambda c: (-c.score, c.rank_in_provider, c.document.canonical_key),
                )
            for i, ref in enumerate(ordered[:max_children_per_parent], start=1):
                found.children.append((_mark_child(ref, i), "references", "openalex_referenced_works",
                                       f"{parent.external_id} referenced_works -> {ref.external_id}"))
            return found

        if link_discoverer is not None:
            page_url = parent.document.landing_url or parent.document.url
            if is_pdf_url(page_url):
                return found   # a PDF has no anchors; reading it is the parsing subsystem's job
            result = link_discoverer.discover(page_url)
            if result.blocked_reason:
                found.blocked.append(page_url)
                return found
            if result.error:
                found.errors.append(f"{parent.document.canonical_key}: {result.error}"[:200])
                return found
            selected = select_source_links(result.links, result.final_url or page_url)
            rank = 0
            for sel in selected:
                if rank >= max_children_per_parent:
                    break
                try:
                    validate_url(sel.link.href, resolve=False)
                except UnsafeURLError:
                    found.blocked.append(sel.link.href)
                    continue
                rank += 1
                found.children.append((candidate_from_link(sel, rank), sel.relation, "html_link_discovery",
                                       sel.evidence))
        return found

    inspected = parents[:max_parents]
    # Parents are independent, so their requests overlap; the merge below walks them in parent order,
    # so children, links and trace entries come out exactly as they did when this loop was sequential.
    results = bounded_map(inspect, inspected, max_workers=max(1, int(workers)))
    for parent, found in zip(inspected, results):
        trace.parents_inspected.append(parent.document.canonical_key)
        if isinstance(found, Exception):
            trace.errors.append(f"{parent.document.canonical_key}: inspect failed: {found}"[:200])
            continue
        trace.errors.extend(found.errors)
        trace.blocked_urls.extend(found.blocked)
        for child, relation, via, evidence in found.children:
            add_child(parent, child, relation, via, evidence)

    trace.children_found = len(children)
    trace.latency_ms = (time.perf_counter() - started) * 1000.0
    return ExpansionResult(children, links, trace)
