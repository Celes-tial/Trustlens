"""What kind of document is this, and how easy is it to read? Neither question is about truth.

``classify_source_role`` assigns one conservative role from OBJECTIVE signals only:

* the document type and bibliographic metadata the search returned (DOI, authors, abstract, type),
* the shape of the URL (a PDF, a ``/report/`` path, a dated news path, a blog platform, an archive copy),
* the provenance graph (a source that repeats or archives another; a source others point at),
* attribution wording in the passage itself ("according to ...").

There is NO reputation list. A famous domain is not a signal; a ``.gov`` host is only evidence that the page
is a government publication, and it can be wrong. A role says what the document appears to BE. It never says
the document is correct, and a BLOG is not "false". When the signals do not settle it the role is UNKNOWN.

``assess_accessibility`` says how likely a fetch is to return readable text without a login or paywall. It
decides only the ORDER in which already-selected sources are fetched and nothing about trust.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from sourceroot.attribution import has_attribution
from sourceroot.contracts import RetrievalCandidate
from sourceroot.services.search import is_organization_domain, is_pdf_url
from sourceroot.services.urlsafe import url_domain

SourceRole = Literal[
    "PRIMARY", "OFFICIAL", "ORIGINAL_RESEARCH", "DATASET", "SECONDARY_REPORT", "NEWS_REPORT",
    "BLOG", "MIRROR", "REPOST", "UNKNOWN",
]

#: roles whose document appears to present a measurement itself
PRIMARY_CLASS: frozenset[str] = frozenset({"PRIMARY", "OFFICIAL", "ORIGINAL_RESEARCH", "DATASET"})
#: roles that may count as a credible, independent confirmation when the provenance says they are independent
CREDIBLE: frozenset[str] = frozenset(PRIMARY_CLASS | {"SECONDARY_REPORT", "NEWS_REPORT"})

_GOV_LABELS = frozenset({"gov", "gouv", "mil", "int", "govt"})
_REPORT_PATH = re.compile(
    r"/(?:reports?|publications?|situation[-_ ]?reports?|press[-_ ]?releases?|news[-_ ]?releases?|statements?|"
    r"bulletins?|factsheets?|fact-sheets?|documents?|pubs?|whitepapers?|working[-_ ]papers?|briefs?)(?:/|\.|$)",
    re.IGNORECASE,
)
_DATASET_PATH = re.compile(
    r"/(?:datasets?|data[-_]?portal|open[-_]?data|data[-_]?tables?|statistics?/tables?|indicators?)(?:/|\.|$)|\.csv(?:$|\?)",
    re.IGNORECASE,
)
_DATASET_TITLE = re.compile(r"\b(?:data\s?set|statistical\s+tables?|data\s+portal|open\s+data|database)\b", re.IGNORECASE)
_NEWS_PATH = re.compile(r"/(?:news|world|article|articles|story|stories|live)/|/20\d\d/\d\d/", re.IGNORECASE)
_BLOG_FORMAT = re.compile(
    r"(?:^|\.)(?:medium\.com|substack\.com|wordpress\.com|blogspot\.[a-z.]+|tumblr\.com|blogger\.com)$"
    r"|(?:^|\.)blog\.|/blogs?/|/opinion/|/op-ed/|/commentary/|/newsletter/",
    re.IGNORECASE,
)
_ARCHIVE_HOST = re.compile(
    r"(?:^|\.)(?:web\.archive\.org|archive\.ph|archive\.today|archive\.is|webcache\.googleusercontent\.com)$",
    re.IGNORECASE,
)
_OPEN_REPOSITORY = re.compile(
    r"(?:^|\.)(?:arxiv\.org|biorxiv\.org|medrxiv\.org|zenodo\.org|osf\.io|europepmc\.org|ncbi\.nlm\.nih\.gov|"
    r"core\.ac\.uk|hal\.science|doaj\.org|plos\.org|frontiersin\.org|mdpi\.com)$"
    r"|(?:^|\.)(?:repository|repositories|eprints|dspace|handle|openaccess|open-access)\.|/handle/|/bitstream/",
    re.IGNORECASE,
)
_REPOST_RELATIONS = frozenset({"reposts", "syndicated_from"})
_MIRROR_RELATIONS = frozenset({"historical_copy_of"})
_POINTED_AT = frozenset({"references", "cites", "links_to", "attributes_to", "quotes", "derived_from"})
_ATTRIBUTING = frozenset({"attributes_to", "quotes", "derived_from"})


@dataclass(frozen=True)
class RoleAssessment:
    role: SourceRole
    signals: tuple[str, ...] = ()

    @property
    def primary_class(self) -> bool:
        return self.role in PRIMARY_CLASS

    @property
    def credible(self) -> bool:
        return self.role in CREDIBLE


def _host(candidate: RetrievalCandidate) -> str:
    return url_domain(candidate.document.url or "") or ""


def _government_host(host: str) -> bool:
    labels = host.split(".")
    return any(label in _GOV_LABELS for label in labels[-3:])


def _path(url: str) -> str:
    return url.split("?", 1)[0].split("#", 1)[0]


def classify_source_role(
    candidate: RetrievalCandidate,
    *,
    graph=None,
    passage_text: str | None = None,
) -> RoleAssessment:
    """One role plus the signals that produced it. UNKNOWN when nothing objective decides it."""
    doc = candidate.document
    url = doc.url or ""
    host = _host(candidate)
    path = _path(url)
    signals: list[str] = []

    outgoing: list = []
    incoming: list = []
    if graph is not None:
        source_id = graph.resolve(doc.canonical_key)
        if source_id is not None:
            outgoing = graph.outgoing_edges(source_id)
            incoming = graph.incoming_edges(source_id)

    # 1. a copy of another document is never a source of its own
    if _ARCHIVE_HOST.search(host) or any(e.relation in _MIRROR_RELATIONS for e in outgoing):
        return RoleAssessment("MIRROR", ("archive_or_historical_copy",))
    if any(e.relation in _REPOST_RELATIONS for e in outgoing):
        return RoleAssessment("REPOST", ("reposts_or_syndicates_another_source",))

    attributes = bool(passage_text) and has_attribution(passage_text or "")
    if attributes:
        signals.append("passage_attributes_to_another_source")
    if any(e.relation in _ATTRIBUTING for e in outgoing):
        attributes = True
        signals.append("graph_attributes_to_another_source")

    scholarly = doc.type in ("journal_article", "preprint") or bool(
        doc.doi and candidate.provider in ("openalex", "crossref", "semantic_scholar")
        and candidate.authors and candidate.abstract
    )
    document_like = (
        doc.type == "report" or is_pdf_url(url) or is_pdf_url(doc.oa_url) or bool(_REPORT_PATH.search(path))
    )
    government = _government_host(host)

    # 2. a document that presents its own measurement
    if not attributes:
        if scholarly:
            return RoleAssessment("ORIGINAL_RESEARCH", (*signals, "scholarly_record_with_authors_and_abstract"))
        if _DATASET_PATH.search(url) or _DATASET_TITLE.search(doc.title or ""):
            return RoleAssessment("DATASET", (*signals, "dataset_shaped_url_or_title"))
        if government and (document_like or _NEWS_PATH.search(path) is None):
            return RoleAssessment("OFFICIAL", (*signals, "government_or_intergovernmental_host", "publication_page"))
        if is_organization_domain(url) and document_like:
            return RoleAssessment("PRIMARY", (*signals, "institutional_publication"))
        pointed_at = [e for e in incoming if e.relation in _POINTED_AT]
        if pointed_at and not outgoing:
            return RoleAssessment("PRIMARY", (*signals, "other_sources_point_here_and_it_points_nowhere"))

    # 3. second-hand or format-based roles
    if _BLOG_FORMAT.search(host) or _BLOG_FORMAT.search(path):
        return RoleAssessment("BLOG", (*signals, "blog_or_opinion_format"))
    if attributes or any(e.relation in ("references", "cites") for e in outgoing):
        return RoleAssessment("SECONDARY_REPORT", (*signals, "relays_or_cites_another_source"))
    if _NEWS_PATH.search(path) or (doc.published_date is not None and candidate.provider == "web_search"):
        return RoleAssessment("NEWS_REPORT", (*signals, "news_shaped_url_or_dated_web_article"))
    return RoleAssessment("UNKNOWN", tuple(signals))


# --- accessibility ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class AccessAssessment:
    tier: int                    # 0 = most likely readable, 3 = least; the fetch ORDER only
    score: float                 # 1.0 .. 0.2, a ranking component; never a trust signal
    signals: tuple[str, ...] = field(default_factory=tuple)


def assess_accessibility(candidate: RetrievalCandidate, *, cache=None) -> AccessAssessment:
    """How likely a fetch is to return readable text. Open PDFs, institutional repositories and open-access
    copies first; a DOI that only redirects to a publisher, and a domain that keeps refusing us, last."""
    doc = candidate.document
    url = doc.url or ""
    host = _host(candidate)
    signals: list[str] = []
    refusals = cache.refusal_count(host) if cache is not None and host else 0
    if refusals >= 2:
        signals.append(f"domain_refused_{refusals}_times")

    open_copy = bool(doc.oa_url) or is_pdf_url(url) or is_pdf_url(doc.oa_url)
    repository = bool(_OPEN_REPOSITORY.search(host) or _OPEN_REPOSITORY.search(_path(url)))
    doi_only = bool(doc.doi) and not open_copy and (host in ("doi.org", "dx.doi.org") or not url)
    if open_copy:
        signals.append("open_copy_or_direct_pdf")
        tier = 0
    elif repository or _government_host(host):
        signals.append("open_repository_or_public_institution")
        tier = 0
    elif doi_only:
        signals.append("doi_redirect_only")
        tier = 2
    else:
        signals.append("ordinary_web_page")
        tier = 1
    if refusals >= 2:
        tier = min(3, tier + 2)
    score = {0: 1.0, 1: 0.8, 2: 0.5, 3: 0.2}[tier]
    return AccessAssessment(tier=tier, score=score, signals=tuple(signals))
