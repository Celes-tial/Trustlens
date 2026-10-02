"""Deterministic search-query generation from a structured ClaimTarget.

Pure: no LLM, no network, no settings. The same target always yields the same
ordered list of queries (3-5, deduplicated). Rules are small and explicit so a
test can pin every line of output.

Number variants come from the ALREADY-normalized NumericValue produced by the
numeric engine (numbers.py); we only re-spell what that engine already
understood (14.5 -> "14.5%" / "14.5 percent"). We never invent equivalences
that normalization did not establish.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from sourceroot.contracts import ClaimTarget, NumericValue

QueryPurpose = Literal[
    # scholarly (OpenAlex)
    "statistic_phenomenon",   # number + phenomenon terms          (primary)
    "statistic_variant",      # alternate spelling of the number   (recall)
    "statistic_population",   # number + phenomenon + population   (precision)
    "topic_population",       # phenomenon + population, no number (the source may state it differently)
    "topic",                  # phenomenon only                    (fallback breadth)
    # general web (SearXNG)
    "web_exact",              # "<number>" phenomenon              (quoted statistic)
    "web_report",             # <number variant> phenomenon report (grey literature)
    "web_pdf",                # phenomenon <bare number> filetype:pdf
    "web_population",         # <number> phenomenon population
    "web_topic_report",       # phenomenon population report       (no number)
]


class Query(BaseModel):
    text: str
    purpose: QueryPurpose


DEFAULT_MAX_QUERIES = 5

# --- term extraction ---------------------------------------------------------

# Function words + claim scaffolding that carries no retrieval signal. Kept
# deliberately short and visible; extend by test, not by intuition.
_STOPWORDS: frozenset[str] = frozenset(
    """
    a an the of in on at to for by with from as into over under about than
    and or nor but is are was were be been being it its this that these those
    all any some each every per more less most least very just only also
    responsible according said says say show shows showed found finds find
    report reports reported study studies research researchers percent percentage
    who which what when where there their they them our your
    """.split()
)

_TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def content_terms(text: str | None) -> list[str]:
    """Lowercase content tokens in order of first appearance, stopwords removed,
    hyphenated compounds kept whole ("human-caused"). Pure numbers are dropped
    (the statistic is added separately)."""
    if not text:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for tok in _TOKEN.findall(text.lower()):
        if tok in _STOPWORDS or tok.replace("-", "").replace(".", "").isdigit():
            continue
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


# --- number variants ---------------------------------------------------------


def _fmt(value: float) -> str:
    """14.0 -> '14'; 14.5 -> '14.5'; 0.2 -> '0.2'. Never scientific notation."""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _fmt_count(value: float) -> list[str]:
    plain = _fmt(value)
    if value == int(value) and abs(value) >= 1000:
        return [f"{int(value):,}", plain]   # "1,000" then "1000"
    return [plain]


_COMPARATOR_PREFIX = re.compile(
    r"^(?:more than|less than|fewer than|greater than|over|under|at least|at most|about|roughly|"
    r"nearly|approximately|around|almost|up to|as much as|as many as|just|only)\s+",
    re.IGNORECASE,
)


def _clean_raw(raw: str) -> str:
    """Whitespace-normalized raw phrase with leading comparator words removed
    ("more than 1,000" -> "1,000"). Comparators are search noise."""
    return _COMPARATOR_PREFIX.sub("", " ".join(raw.split()))


def number_variants(number: NumericValue) -> list[str]:
    """Search spellings for a normalized number, most specific first, deduplicated.

    percent   14.5%          -> ["14.5%", "14.5 percent"]
    fraction  "1 in 5" (0.2) -> ["1 in 5", "20%"]   (only when value*100 is a whole number)
    count     1000           -> ["1,000", "1000"]
              "1.5 million"  -> ["1.5 million", "1,500,000", "1500000"]  (raw phrase leads
                                whenever it carries a magnitude/unit word)
    multiplier 2.0 "twice"   -> ["twice", "2 times"]
    ratio     HR 0.30        -> ["HR 0.30"]           (raw only; no safe re-spelling)
    range     30-40%         -> [raw, "30-40%"]
    Comparator words ("more than") are never included: they are search noise.
    """
    raw = _clean_raw(number.raw)
    out: list[str] = []

    def add(s: str) -> None:
        if s and s not in out:
            out.append(s)

    is_range = number.range_low is not None and number.range_high is not None
    if is_range:
        add(raw)
        lo, hi = _fmt(number.range_low), _fmt(number.range_high)  # type: ignore[arg-type]
        add(f"{lo}-{hi}%" if number.unit == "%" else f"{lo}-{hi}")
        return out

    if number.kind == "percent":
        if number.unit == "pp":
            add(raw)
            add(f"{_fmt(number.value)} percentage points")
        else:
            add(f"{_fmt(number.value)}%")
            add(f"{_fmt(number.value)} percent")
    elif number.kind == "fraction":
        add(raw)
        pct = number.value * 100.0
        if abs(pct - round(pct)) < 1e-9 and 0 < pct <= 100:
            add(f"{int(round(pct))}%")
    elif number.kind == "count":
        if re.search(r"[a-z]", raw, re.IGNORECASE):
            add(raw)                      # "1.5 million", "5 grams" — keep the word phrase
        for v in _fmt_count(number.value):
            add(v)
    elif number.kind == "multiplier":
        add(raw)
        add(f"{_fmt(number.value)} times")
    else:                                 # ratio / other: only what the engine saw
        add(raw)
    return out


# --- query assembly ----------------------------------------------------------


def _join(*parts: list[str]) -> str:
    return " ".join(t for part in parts for t in part)


def _dedupe_queries(proposals: list[tuple[str, QueryPurpose]], max_queries: int) -> list[Query]:
    queries: list[Query] = []
    seen: set[str] = set()
    for text, purpose in proposals:
        key = " ".join(text.lower().split())
        if key and key not in seen:
            seen.add(key)
            queries.append(Query(text=text, purpose=purpose))
        if len(queries) >= max_queries:
            break
    return queries


def _split_terms(target: ClaimTarget) -> tuple[list[str], list[str]]:
    """(phenomenon terms, population-only terms); population stands in for an empty phenomenon."""
    phen = content_terms(target.phenomenon)
    pop_all = content_terms(target.population)
    if not phen:
        phen, pop_all = pop_all, []
    return phen, [t for t in pop_all if t not in phen]


def _bare_number(number: NumericValue) -> str:
    """'14.5' for 14.5% — the digits alone, for engines that tokenize '%' away."""
    if number.range_low is not None and number.range_high is not None:
        return f"{_fmt(number.range_low)}-{_fmt(number.range_high)}"
    return _fmt(number.value)


def build_web_queries(target: ClaimTarget, *, max_queries: int = DEFAULT_MAX_QUERIES) -> list[Query]:
    """3-5 deterministic general-web queries, oriented at reports and PDFs.

    Order (fixed):
      1. "<number>" <phenomenon>                          web_exact
      2. <number variant> <phenomenon> report             web_report     (variant if any, else number)
      3. <phenomenon> <bare number> filetype:pdf          web_pdf
      4. <number> <phenomenon> <population terms>         web_population (if population adds terms)
      5. <phenomenon> <population terms> report           web_topic_report (if population adds terms)
    No organization names are ever injected: those must come from discovered evidence.
    """
    if max_queries < 1:
        raise ValueError("max_queries must be >= 1")
    variants = number_variants(target.number)
    phen, pop = _split_terms(target)
    if not phen:
        return _dedupe_queries([(v, "web_exact") for v in variants[:1]], max_queries)

    primary = variants[0] if variants else None
    alt = variants[1] if len(variants) > 1 else primary
    proposals: list[tuple[str, QueryPurpose]] = []
    if primary:
        proposals.append((_join([f'"{primary}"'], phen), "web_exact"))
    if alt:
        proposals.append((_join([alt], phen, ["report"]), "web_report"))
    proposals.append((_join(phen, [_bare_number(target.number)], ["filetype:pdf"]), "web_pdf"))
    if primary and pop:
        proposals.append((_join([primary], phen, pop), "web_population"))
    if pop:
        proposals.append((_join(phen, pop, ["report"]), "web_topic_report"))
    elif not primary:
        proposals.append((_join(phen, ["report"]), "web_topic_report"))
    return _dedupe_queries(proposals, max_queries)


def build_queries(target: ClaimTarget, *, max_queries: int = DEFAULT_MAX_QUERIES) -> list[Query]:
    """3-5 deterministic, deduplicated queries for one statistical target.

    Order (fixed):
      1. <number> <phenomenon>                       statistic_phenomenon
      2. <number variant> <phenomenon>               statistic_variant       (if a variant exists)
      3. <phenomenon> <population-only terms>        topic_population        (if population adds terms)
         else <phenomenon>                           topic
      4. <number> <phenomenon> <population terms>    statistic_population    (if population adds terms)
      5. <phenomenon> <geography/qualifier terms>    topic                   (if any)
    Population terms already present in the phenomenon are not repeated.
    If the phenomenon yields no content terms, population terms take its place.
    """
    if max_queries < 1:
        raise ValueError("max_queries must be >= 1")

    variants = number_variants(target.number)
    phen, pop = _split_terms(target)
    extra = [
        t
        for t in content_terms(" ".join([target.geography or "", *target.qualifier_terms]))
        if t not in phen and t not in pop
    ]

    proposals: list[tuple[str, QueryPurpose]] = []
    if variants and phen:
        proposals.append((_join([variants[0]], phen), "statistic_phenomenon"))
    if len(variants) > 1 and phen:
        proposals.append((_join([variants[1]], phen), "statistic_variant"))
    if phen and pop:
        proposals.append((_join(phen, pop), "topic_population"))
    elif phen:
        proposals.append((_join(phen), "topic"))
    if variants and phen and pop:
        proposals.append((_join([variants[0]], phen, pop), "statistic_population"))
    if phen and extra:
        proposals.append((_join(phen, extra), "topic"))
    if not proposals and variants:          # degenerate target: number only
        proposals.append((variants[0], "statistic_phenomenon"))
    return _dedupe_queries(proposals, max_queries)


def build_topic_queries(
    text: str, *, purpose: QueryPurpose = "topic", max_queries: int = DEFAULT_MAX_QUERIES
) -> list[Query]:
    """One query from content terms when there is no ClaimTarget to spell a statistic.

    Used for checkable claims that have no number. The router picks the provider;
    this function only chooses the words."""
    if max_queries < 1:
        raise ValueError("max_queries must be >= 1")
    terms = content_terms(text)[:12]
    if not terms:
        return []
    return _dedupe_queries([(" ".join(terms), purpose)], max_queries)


def queries_for_route(
    route: str,
    *,
    target: ClaimTarget | None,
    text: str,
    max_queries: int = DEFAULT_MAX_QUERIES,
) -> list[Query]:
    """Queries for one already-chosen provider. No provider HTTP and no routing."""
    if target is not None and route in ("openalex", "crossref"):
        return build_queries(target, max_queries=max_queries)
    if target is not None and route == "searxng":
        return build_web_queries(target, max_queries=max_queries)
    purpose: QueryPurpose = "topic"
    return build_topic_queries(text, purpose=purpose, max_queries=max_queries)
