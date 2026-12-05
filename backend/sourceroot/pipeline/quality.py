"""Deterministic passage-quality guardrail. No network, no LLM, no claim input.

    chunk(doc) -> Passage[]  -->  assess_passage()  -->  localize() / term overlap  -->  stance

Why this exists: scoring is claim-driven, so a citation line ("How to Cite ... Livestock
Supply Chains ... doi.org/...") contains the claim's words and incidental digits and can
outrank, or tie with, real prose. Quality is judged here once, from the passage alone, so
claim terms and numeric matches can never rescue boilerplate.

Model: a small set of composable signals, not one large pattern list.

    section class   citation | references | navigation | copyright | metadata | soft | positive | unknown
    text features   prose-ness (stopword and capitalisation ratios, sentence length), link
                    density, citation-entry features (author list, year, volume/pages, DOI,
                    "et al.", journal words), navigation-phrase coverage, label density
    decision        HARD reject (eligible=False, score 0) or SOFT down-rank (score < 1)

A heading alone never rejects prose: a bad section with substantive prose is down-ranked
(sections carry forward past the real end of a box), and a good section never excuses a
citation line. Table rows, captions and heading statistics are short and non-sentence-like
by nature, so only the unambiguous text rules (citation phrase, copyright, navigation,
DOI-only, metadata label) apply to them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property
from typing import Literal

from pydantic import BaseModel, Field

from sourceroot.pipeline.chunk import Passage

BOILERPLATE_CITATION = "BOILERPLATE_CITATION"
BOILERPLATE_REFERENCES = "BOILERPLATE_REFERENCES"
BOILERPLATE_NAVIGATION = "BOILERPLATE_NAVIGATION"
BOILERPLATE_METADATA = "BOILERPLATE_METADATA"
BOILERPLATE_COPYRIGHT = "BOILERPLATE_COPYRIGHT"
LOW_SUBSTANTIVE_TEXT = "LOW_SUBSTANTIVE_TEXT"

QUALITY_REASON_CODES = frozenset({
    BOILERPLATE_CITATION,
    BOILERPLATE_REFERENCES,
    BOILERPLATE_NAVIGATION,
    BOILERPLATE_METADATA,
    BOILERPLATE_COPYRIGHT,
    LOW_SUBSTANTIVE_TEXT,
})

SectionClass = Literal[
    "citation", "references", "navigation", "copyright", "metadata", "soft", "positive", "unknown"
]

# Rank penalty at quality score 0. A passage's total is reduced by (1 - score) * this.
QUALITY_PENALTY = 3.0
UNKNOWN_SECTION_SCORE = 0.95
MAX_RECORDED_EXCLUSIONS = 20

_RELAXED_TYPES = frozenset({"table_row", "caption", "heading_context"})


class PassageQualityResult(BaseModel):
    """Why a passage is, or is not, usable as evidence text. Says nothing about the claim."""

    eligible: bool
    score: float = Field(ge=0.0, le=1.0)
    reason_codes: list[str] = Field(default_factory=list)
    section_class: SectionClass = "unknown"
    signals: dict[str, float] = Field(default_factory=dict)

    @property
    def rejected(self) -> bool:
        return not self.eligible

    @property
    def penalty(self) -> float:
        return round((1.0 - self.score) * QUALITY_PENALTY, 4)


class QualityExclusion(BaseModel):
    """A passage the guardrail removed before ranking. Kept for the trace, never shown as evidence."""

    passage_id: str
    section: str | None = None
    passage_type: str | None = None
    reason_codes: list[str] = Field(default_factory=list)
    preview: str = ""


@dataclass
class QualityGate:
    kept: list[Passage]
    results: dict[str, PassageQualityResult]
    rejected: list[tuple[Passage, PassageQualityResult]] = field(default_factory=list)

    @property
    def downranked(self) -> int:
        return sum(1 for item in self.results.values() if item.score < UNKNOWN_SECTION_SCORE)

    def exclusions(self) -> list[QualityExclusion]:
        return [
            QualityExclusion(
                passage_id=p.id, section=p.section, passage_type=p.passage_type,
                reason_codes=list(r.reason_codes), preview=p.text[:80],
            )
            for p, r in self.rejected[:MAX_RECORDED_EXCLUSIONS]
        ]

    def summary(self) -> str | None:
        if not self.rejected:
            return None
        counts: dict[str, int] = {}
        for _p, result in self.rejected:
            for code in result.reason_codes[:1]:
                counts[code] = counts.get(code, 0) + 1
        detail = ", ".join(f"{code} x{n}" for code, n in sorted(counts.items()))
        return f"{len(self.rejected)} passage(s) excluded as boilerplate ({detail})"


# --- section classes --------------------------------------------------------------------------

_WS = re.compile(r"\s+")
_NUMBERING = re.compile(r"^\s*(?:(?:[ivxlc]+|\d+(?:\.\d+)*|[a-z])[.)]\s+|\d+(?:\.\d+)*\s+)", re.IGNORECASE)

_SECTION_PATTERNS: tuple[tuple[SectionClass, re.Pattern[str]], ...] = (
    ("citation", re.compile(
        r"^(?:how to cite(?: this \w+| us)?|cite this(?: \w+)*|cite as|cited as|please cite.*|suggested citation"
        r"|recommended citation|to cite this.*|article citation|citing this.*|citation|cite)$")),
    ("references", re.compile(
        r"^(?:references?(?: list| cited)?|bibliography|works cited|literature cited|selected references"
        r"|notes and references|references and notes|endnotes|footnotes|further reading)$")),
    ("copyright", re.compile(
        r"^(?:copyrights?(?: and (?:permissions|licen[sc]e))?|rights and permissions|(?:reprints and )?permissions"
        r"|licen[sc]e|licen[sc]ing|usage rights|creative commons.*)$")),
    ("navigation", re.compile(
        r"^(?:related (?:articles?|content|links|posts|reading|publications|papers)|recommended(?: articles?| reading)?"
        r"|more (?:from|like this|articles).*|share(?: this.*)?|downloads?(?: pdf)?|metrics|article metrics|altmetric"
        r"|usage|views|article tools|tools|cookies?(?: policy| notice| settings| consent)?|privacy(?: policy| notice)?"
        r"|terms(?: of (?:use|service))?(?: and conditions)?|subscribe|newsletter|sign up|menu|navigation|breadcrumbs?"
        r"|footer|header|skip to .*|follow us|social media|comments?|cited by|citing articles|get alerts|alerts"
        r"|print|export(?: citations?)?)$")),
    ("metadata", re.compile(
        r"^(?:keywords?|key words|index terms|subject (?:headings|terms|areas?)|article info(?:rmation)?"
        r"|article (?:history|details)|publication (?:history|details)|document info(?:rmation)?|metadata"
        r"|about this (?:article|paper|journal)|details)$")),
    ("soft", re.compile(
        r"^(?:authors?(?: information| contributions?| and affiliations?)?|author (?:information|bio\w*|contributions?)"
        r"|affiliations?|about the authors?|contributors?|acknowledg(?:e)?ments?|funding(?: information| sources?| statement)?"
        r"|financial support|grants?|disclosures?(?: statement)?|conflicts? of interest|competing interests?"
        r"|declarations?|declaration of .*|ethics(?: statement| approval)?|data availability(?: statement)?"
        r"|code availability|contact(?: us| information| details)?|correspondence|corresponding author|disclaimer)$")),
)
_POSITIVE_SECTION = re.compile(
    r"^(?:abstract|summary|executive summary|key (?:findings|points|messages|results|takeaways)|(?:main |major )?findings"
    r"|results?|discussion|conclusions?|concluding remarks|introduction|background|overview|highlights"
    r"|methods?|methodology|materials and methods|methods and materials|statistical analysis|limitations"
    r"|implications|recommendations)\b"
)


def classify_section(section: str | None) -> SectionClass:
    if not section:
        return "unknown"
    name = _WS.sub(" ", section).strip().lower()
    name = _NUMBERING.sub("", name).strip().rstrip(":.;").strip()
    if not name or len(name) > 90:
        return "unknown"
    for label, pattern in _SECTION_PATTERNS:
        if pattern.match(name):
            return label
    if _POSITIVE_SECTION.match(name):
        return "positive"
    return "unknown"


# --- text features ----------------------------------------------------------------------------

_URL = re.compile(r"(?:https?://|www\.)[^\s\"<>]+", re.IGNORECASE)
_DOI = re.compile(
    r"\bdoi\s*[:=]?\s*(?:https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/[^\s\"<>]+|\b10\.\d{4,9}/[^\s\"<>]+|\bdoi\s*:\s*\S+",
    re.IGNORECASE,
)
_ALPHA = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(\[])")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")

_COPYRIGHT_START = re.compile(r"^\W{0,3}(?:©|\(c\)|copyright\b)", re.IGNORECASE)
_COPYRIGHT_ANY = re.compile(
    r"all rights reserved|©\s*(?:19|20)\d{2}|\(c\)\s*(?:19|20)\d{2}|copyright\s*(?:©|\(c\))?\s*(?:19|20)\d{2}"
    r"|\bthis\s+(?:article|work|content|paper|publication|site|website)\s+(?:is|are)\s+licensed|creative commons"
    r"|reprints? and permissions",
    re.IGNORECASE,
)
_CITE_START = re.compile(
    r"^\W{0,3}(?:(?:how to cite|cite this|cite as|cited as|please cite|suggested citation|recommended citation"
    r"|to cite this)\b|(?:citation|cite)\s*:)",
    re.IGNORECASE,
)
_META_LABEL = re.compile(
    r"\b(?:doi|e?issn|isbn|publication(?:\s*/\s*|\s+)(?:report\s+)?number|report\s+number|article\s+(?:number|info|history)"
    r"|received|accepted|revised|published(?:\s+online)?|available\s+online|volume|issue|publisher|journal"
    r"|keywords?|key\s+words|submitted|pmid|pmcid|handle)\s*[:/]",
    re.IGNORECASE,
)
_COOKIE = re.compile(
    r"\b(?:we|this\s+(?:web)?site|our\s+(?:web)?site)\s+uses?\s+cookies\b|\bcookie\s+(?:policy|settings|preferences|consent|notice)\b"
    r"|\baccept\s+(?:all\s+)?cookies\b",
    re.IGNORECASE,
)
_NAV_PHRASES = sorted(
    (
        "skip to main content", "skip to content", "back to top", "download pdf", "download full text",
        "download citation", "download", "view pdf", "view full text", "full text", "pdf", "html", "epub",
        "share this article", "share this page", "share this", "share", "tweet", "facebook", "twitter", "linkedin",
        "whatsapp", "reddit", "email", "e-mail", "print", "cite this article", "cite", "export citation", "export",
        "save article", "save", "bookmark", "add to favorites", "copy link", "get alerts", "sign in", "log in",
        "login", "register", "subscribe", "menu", "home", "about us", "about", "contact us", "contact",
        "privacy policy", "terms of use", "terms and conditions", "terms of service", "cookie policy", "cookies",
        "accept all cookies", "accept cookies", "accept all", "reject all", "manage preferences", "cookie settings",
        "read more", "show more", "view all", "view more", "next article", "previous article", "next", "previous",
        "related articles", "related content", "recommended articles", "cited by", "citations", "views",
        "downloads", "altmetric", "article metrics", "metrics", "shares", "readers", "mentions", "article views",
        "advertisement", "supplementary material", "supplementary materials", "figures", "tables", "references",
    ),
    key=len,
    reverse=True,
)
_NAV_RE = re.compile(r"\b(?:" + "|".join(re.escape(p) for p in _NAV_PHRASES) + r")\b", re.IGNORECASE)

_AUTHOR_LIST = re.compile(
    r"\b[A-Z][A-Za-z'’\-]+,\s*(?:[A-Z]\.\s*){1,4}|\b[A-Z][a-z]+\s+[A-Z]{1,3}\b(?=\s*[,;&]|\s+et\s+al)"
)
_YEAR = re.compile(r"\((?:19|20)\d{2}[a-z]?\)|(?<=[.,]\s)(?:19|20)\d{2}[a-z]?(?=[.,;])")
_VOL_PAGES = re.compile(
    r"\b\d{1,4}\s*\(\d{1,3}\)\s*[,:]?\s*\d{1,6}\s*[-–]\s*\d{1,6}|\bpp?\.\s*\d|\bvol(?:ume)?\.?\s*\d|\b\d{1,4}\s*[:,]\s*\d{1,6}\s*[-–]\s*\d{1,6}\b"
)
_ET_AL = re.compile(r"\bet\s+al\b", re.IGNORECASE)
_JOURNAL = re.compile(
    r"\bjournal\s+of\b|\bproceedings\b|\b(?:j|int|ann|rev)\.\s+[A-Z]|\bin:\s|\bretrieved\s+from\b|\bavailable\s+at\b"
    r"|\baccessed\b|\bpress\b,|\bpreprint\b|\barxiv\b",
    re.IGNORECASE,
)
_NUMBERED_ENTRY = re.compile(r"^\s*(?:\[\d{1,3}\]|\d{1,3}[.)])\s+\S")
_MARKER = re.compile(
    r"\[\d+(?:\s*[,–-]\s*\d+)*\]|\([A-Z][A-Za-z\-]+(?:\s+et\s+al\.?)?,?\s+(?:19|20)\d{2}[a-z]?\)"
)
_AFFILIATION = re.compile(
    r"\b(?:department|dept\.|faculty|school|institute|university|college|laborator(?:y|ies)|hospital|centre|center|academy)\b",
    re.IGNORECASE,
)
_STOPWORDS = frozenset(
    "a an the of in on at to for from by with without and or but nor as is are was were be been being has have had "
    "do does did that this these those it its they their them which who whom whose what when where while than then "
    "not no more most less least also can could may might will would shall should into over under between among "
    "about per such other some any each both all if so after before during across within".split()
)


_MAX_ANALYSED_CHARS = 2000   # chunk() keeps passages near 1200 chars; this bounds odd table rows and hostile input


class _Features:
    """Text signals, each computed lazily and at most once. Most passages are plain prose and only
    need the cheap core (token ratios, sentence length); link, citation and navigation checks run
    only when a rule that needs them is reached."""

    def __init__(self, raw: str) -> None:
        self.raw = raw[:_MAX_ANALYSED_CHARS]
        self.low = self.raw.lower()

    @cached_property
    def links(self) -> list[str]:
        low = self.low
        if "http" not in low and "www." not in low and "doi" not in low and "10." not in low:
            return []
        return _URL.findall(self.raw) + _DOI.findall(self.raw)

    @cached_property
    def link_fraction(self) -> float:
        return sum(len(item) for item in self.links) / max(1, len(self.raw)) if self.links else 0.0

    @cached_property
    def stripped(self) -> str:
        return _DOI.sub(" ", _URL.sub(" ", self.raw)) if self.links else self.raw

    @cached_property
    def tokens(self) -> list[str]:
        return _ALPHA.findall(self.stripped)

    @cached_property
    def words(self) -> int:
        return len(self.tokens)

    @cached_property
    def stop_ratio(self) -> float:
        n = self.words
        return sum(1 for w in self.tokens if w.lower() in _STOPWORDS) / n if n else 0.0

    @cached_property
    def cap_ratio(self) -> float:
        n = self.words
        return sum(1 for w in self.tokens if w[0].isupper()) / n if n else 0.0

    @cached_property
    def long_sentences(self) -> int:
        return sum(1 for s in _SENTENCE.split(self.stripped) if len(s.split()) >= 5)

    @cached_property
    def prose(self) -> bool:
        n, cap, stop, long_ = self.words, self.cap_ratio, self.stop_ratio, self.long_sentences
        return n >= 5 and cap <= 0.40 and long_ >= 1 and (
            stop >= 0.22 or (long_ >= 2 and stop >= 0.15 and cap <= 0.30)
        )

    @cached_property
    def author_matches(self) -> int:
        return len(_AUTHOR_LIST.findall(self.stripped))

    @cached_property
    def cite_features(self) -> int:
        raw = self.raw
        return sum((
            self.author_matches >= 1, bool(_YEAR.search(raw)), bool(_VOL_PAGES.search(raw)), bool(self.links),
            bool(_ET_AL.search(raw)), bool(_JOURNAL.search(raw)),
        ))

    @cached_property
    def marker_density(self) -> float:
        raw = self.raw
        if raw.count("[") + raw.count("(") < 4 or not self.words:      # 8 markers per 100 words needs many brackets
            return 0.0
        return len(_MARKER.findall(raw)) / self.words * 100.0

    @cached_property
    def nav_coverage(self) -> float:
        if self.words > 25:                                              # navigation text is short by nature
            return 0.0
        covered = 0
        matched = False
        for m in _NAV_RE.finditer(self.stripped):
            matched = True
            covered += len(_ALPHA.findall(m.group(0)))
        return covered / self.words if (self.words and matched) else 0.0

    @cached_property
    def ends_sentence(self) -> bool:
        return self.raw.rstrip().endswith((".", "!", "?", "%", ")", '"', "”"))

    def signals(self, section_class: str) -> dict[str, float]:
        """Core signals always; the optional ones only if a rule evaluated them."""
        seen = self.__dict__
        out = {
            "words": float(self.words), "stopword_ratio": round(self.stop_ratio, 3),
            "capitalised_ratio": round(self.cap_ratio, 3), "long_sentences": float(self.long_sentences),
            "prose": 1.0 if self.prose else 0.0, "link_fraction": round(self.link_fraction, 3),
            "section_positive": 1.0 if section_class == "positive" else 0.0,
        }
        if "cite_features" in seen:
            out["citation_features"] = float(seen["cite_features"])
        if "marker_density" in seen:
            out["citation_marker_density"] = round(seen["marker_density"], 2)
        if "nav_coverage" in seen:
            out["navigation_coverage"] = round(seen["nav_coverage"], 3)
        return out


def _reject(code: str, section_class: SectionClass, signals: dict[str, float], *extra: str) -> PassageQualityResult:
    codes = [code, *(c for c in extra if c != code)]
    return PassageQualityResult(
        eligible=False, score=0.0, reason_codes=codes, section_class=section_class, signals=signals
    )


_SECTION_REASON = {
    "citation": BOILERPLATE_CITATION, "references": BOILERPLATE_REFERENCES, "navigation": BOILERPLATE_NAVIGATION,
    "copyright": BOILERPLATE_COPYRIGHT, "metadata": BOILERPLATE_METADATA, "soft": BOILERPLATE_METADATA,
}
_COPYRIGHT_HINTS = ("©", "(c)", "copyright", "rights reserved", "creative commons", "this article is licensed",
                    "this work is licensed", "permissions")


def assess_text(text: str, *, section: str | None = None, passage_type: str = "paragraph") -> PassageQualityResult:
    """Pure and cheap (lazy signals, bounded input). Never raises on odd input; no I/O of any kind."""
    raw = _WS.sub(" ", text or "").strip()
    section_class = classify_section(section)
    if not raw:
        return _reject(LOW_SUBSTANTIVE_TEXT, section_class, {"words": 0.0})
    f = _Features(raw)
    raw = f.raw
    low = f.low
    relaxed = passage_type in _RELAXED_TYPES

    # --- unambiguous text rules (apply to every passage type) ----------------------------
    if _COPYRIGHT_START.match(raw) or (
        any(hint in low for hint in _COPYRIGHT_HINTS) and _COPYRIGHT_ANY.search(raw) and f.words <= 80
    ):
        return _reject(BOILERPLATE_COPYRIGHT, section_class, f.signals(section_class))
    if _CITE_START.match(raw):
        return _reject(BOILERPLATE_CITATION, section_class, f.signals(section_class))
    if "cookie" in low and len(raw) <= 500 and _COOKIE.search(raw):
        return _reject(BOILERPLATE_NAVIGATION, section_class, f.signals(section_class))
    if f.words <= 25 and f.nav_coverage >= 0.6:
        return _reject(BOILERPLATE_NAVIGATION, section_class, f.signals(section_class))
    if f.links and f.words <= 3:
        return _reject(BOILERPLATE_METADATA, section_class, f.signals(section_class))
    labels = len(_META_LABEL.findall(raw)) if f.words <= 60 else 0
    if _META_LABEL.match(raw.lstrip(" \t-–•*")) and (not f.prose or (labels >= 2 and f.words <= 60)):
        return _reject(BOILERPLATE_METADATA, section_class, f.signals(section_class))
    if labels >= 3 and not f.prose:
        return _reject(BOILERPLATE_METADATA, section_class, f.signals(section_class))

    base = 1.0 if section_class == "positive" else UNKNOWN_SECTION_SCORE
    if relaxed:
        return PassageQualityResult(
            eligible=True, score=base, section_class=section_class, signals=f.signals(section_class)
        )

    # --- section-driven rules: a bad heading rejects only text that looks like its content --
    reasons: list[str] = []
    score = base
    if section_class in ("citation", "references"):
        entry_like = f.cap_ratio >= 0.3 or f.words < 15 or not f.prose or f.cite_features >= 2
        if entry_like:
            return _reject(_SECTION_REASON[section_class], section_class, f.signals(section_class))
        score *= 0.5
        reasons.append(_SECTION_REASON[section_class])
    elif section_class in ("navigation", "copyright", "metadata"):
        if not f.prose or f.words < 20:
            return _reject(_SECTION_REASON[section_class], section_class, f.signals(section_class))
        score *= 0.5
        reasons.append(_SECTION_REASON[section_class])
    elif section_class == "soft":
        score *= 0.4
        reasons.append(BOILERPLATE_METADATA)

    # --- text-level reference / citation entries, whatever the section --------------------
    if not f.prose and (f.cite_features >= 3 or (_NUMBERED_ENTRY.match(raw) and f.cite_features >= 2)):
        code = BOILERPLATE_CITATION if section_class == "citation" else BOILERPLATE_REFERENCES
        return _reject(code, section_class, f.signals(section_class))

    # --- soft down-ranks -------------------------------------------------------------------
    if f.links and f.link_fraction > 0.4 and (len(f.links) >= 2 or not f.prose):   # one link in real prose is normal
        score *= 0.5
        reasons.append(BOILERPLATE_METADATA)
    if not f.prose and ((_AFFILIATION.search(raw) and raw.count(",") >= 2) or ("@" in raw and _EMAIL.search(raw))):
        score *= 0.4
        reasons.append(BOILERPLATE_METADATA)
    elif not f.prose and f.words <= 25 and f.author_matches >= 2:
        score *= 0.3
        reasons.append(BOILERPLATE_METADATA)
    if f.marker_density >= 8.0:
        score *= 0.7
    if f.words < 4 and f.stop_ratio == 0.0:
        score *= 0.6
        reasons.append(LOW_SUBSTANTIVE_TEXT)
    elif not f.prose and f.stop_ratio < 0.12 and not f.ends_sentence:
        score *= 0.6
        reasons.append(LOW_SUBSTANTIVE_TEXT)
    return PassageQualityResult(
        eligible=True, score=round(max(0.0, min(1.0, score)), 4),
        reason_codes=list(dict.fromkeys(reasons)), section_class=section_class, signals=f.signals(section_class),
    )


def assess_passage(passage: Passage) -> PassageQualityResult:
    return assess_text(passage.text, section=passage.section, passage_type=passage.passage_type)


def apply_quality_gate(passages: Iterable[Passage]) -> QualityGate:
    kept: list[Passage] = []
    results: dict[str, PassageQualityResult] = {}
    rejected: list[tuple[Passage, PassageQualityResult]] = []
    for passage in passages:
        result = assess_passage(passage)
        if result.eligible:
            kept.append(passage)
            results[passage.id] = result
        else:
            rejected.append((passage, result))
    return QualityGate(kept=kept, results=results, rejected=rejected)
