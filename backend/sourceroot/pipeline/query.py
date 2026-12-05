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
from typing import Iterable, Literal

from pydantic import BaseModel

from sourceroot.contracts import ClaimTarget, NumericValue

QueryPurpose = Literal[
    # scholarly (OpenAlex)
    "statistic_phenomenon",   # number + phenomenon terms          (primary)
    "statistic_context",      # number + source context + phenomenon (context the claim sentence lacks)
    "statistic_variant",      # alternate spelling of the number   (recall)
    "statistic_population",   # number + phenomenon + population   (precision)
    "topic_population",       # phenomenon + population, no number (the source may state it differently)
    "topic",                  # phenomenon only                    (fallback breadth)
    "topic_context",          # source context + phenomenon        (claim has no figure to spell)
    # general web (SearXNG)
    "web_exact",              # "<number>" phenomenon              (quoted statistic)
    "web_context",            # "<number>" source context phenomenon (context the claim sentence lacks)
    "web_comparator",         # "more than 500" phenomenon          (the claim's own comparator, as news states it)
    "web_report",             # <number variant> phenomenon report (grey literature)
    "web_pdf",                # phenomenon <bare number> filetype:pdf
    "web_population",         # <number> phenomenon population
    "web_topic_report",       # phenomenon population report       (no number)
    # two-sided search (both providers): never carry the claim's figure
    "neutral_topic",          # phenomenon + place + population + period, as a plain topic
    "neutral_challenge",      # the same, asking for official / revised / differing figures
]

NEUTRAL_PURPOSES: frozenset[str] = frozenset({"neutral_topic", "neutral_challenge"})
#: every purpose whose query text never carries the claim's figure (the neutral ones, and the older topic-only ones)
FIGURE_FREE_PURPOSES: frozenset[str] = NEUTRAL_PURPOSES | frozenset(
    {"topic_population", "topic", "topic_context", "web_topic_report"}
)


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


_WORD_ONLY = re.compile(r"[a-z][a-z-]*")
_WORDS_IN = re.compile(r"[a-z][a-z-]*")


def _join(*parts: list[str]) -> str:
    """Space-join the parts. A plain word already present earlier in the query (including inside a
    multi-word number phrase such as "500 people") is not repeated: a query is a bag of words."""
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        for token in part:
            key = token.strip('"').lower()
            if _WORD_ONLY.fullmatch(key):
                if key in seen:
                    continue
                seen.add(key)
            else:
                seen.update(_WORDS_IN.findall(key))
            out.append(token)
    return " ".join(out)


# --- weak-query repair ---------------------------------------------------------------------------------
# Words that say where the claim was SEEN, not what it is about ("posts circulating online"). They are
# kept in the claim and in every comparison; they are only left out of the words a search engine is
# given, because "people died posts circulating online" retrieves papers about online communities.
_SEEN_ON = re.compile(
    r"\b(?:(?:posts?|messages?|videos?|rumou?rs?|reports?|claims?|clips?|images?)\s+"
    r"(?:circulating|spreading|going\s+viral|shared|doing\s+the\s+rounds)"
    r"(?:\s+(?:online|widely|on\s+social\s+media|on\s+whatsapp))?"
    r"|(?:circulating|spreading|trending)\s+(?:online|on\s+social\s+media)"
    r"|(?:allegedly|reportedly|supposedly|apparently|unverified))\b",
    re.IGNORECASE,
)
# Auxiliary verbs add nothing to a search ("have died" -> "died"); kept out of content_terms because
# claim selection also uses it and must not change.
_QUERY_AUXILIARY: frozenset[str] = frozenset({"have", "has", "had"})


def strip_seen_on(text: str | None) -> str:
    """The text without attribution-to-circulation phrases. Used for search words only."""
    return " ".join(_SEEN_ON.sub(" ", text or "").split())


def query_content_terms(text: str | None) -> list[str]:
    return [t for t in content_terms(strip_seen_on(text)) if t not in _QUERY_AUXILIARY]


def comparator_phrase(number: NumericValue) -> str | None:
    """'"more than 500"' for a figure the claim states with a comparator, else None.

    Comparator words are not part of the plain number variants (they are noise for a scholarly index),
    but news and report text states exactly "more than 500 people", so the web builder can use the
    quoted phrase. Only the comparator already in ``number.raw`` is used; nothing is invented.
    """
    raw = " ".join((number.raw or "").split())
    match = _COMPARATOR_PREFIX.match(raw)
    if not match:
        return None
    figure = _fmt_count(number.value)[0] if number.kind == "count" else _clean_raw(raw).split(" ")[0]
    if not figure:
        return None
    return f'"{match.group(0).strip().lower()} {figure}"'


# --- query priority -----------------------------------------------------------------------------------
# Words that describe an impact or a generic subject, not the thing the claim is about. A claim made
# only of these ("500 people have died") cannot be searched on its own words.
_GENERIC_ANCHORS: frozenset[str] = frozenset("""
    people person persons men women children man woman child died dead die dies death deaths killed kill kills
    injured injuries hurt wounded missing displaced homeless affected victims casualties fatalities lives lost
    improved improve increased increase decreased decrease reduced reduce rose fell grew risen higher lower
    number total overall reportedly now since many several some few all
""".split())
ANCHORS_NEEDED = 3        # a claim with fewer specific terms than this is "underspecified"


def specific_terms(*groups: list[str]) -> list[str]:
    """Terms that actually identify the topic: not generic impact or subject words."""
    seen: set[str] = set()
    out: list[str] = []
    for group in groups:
        for term in group:
            if term not in _GENERIC_ANCHORS and len(term) >= 3 and term not in seen:
                seen.add(term)
                out.append(term)
    return out


def claim_is_underspecified(target: ClaimTarget) -> bool:
    """True when the claim's own words are too generic to tell a real match from a coincidence
    ("500 people died": every document about any death has those words)."""
    phen = query_content_terms(target.phenomenon) or content_terms(target.phenomenon)
    pop = [t for t in query_content_terms(target.population) if t not in phen]
    geography = content_terms(" ".join([target.geography or "", *target.qualifier_terms]))
    return len(specific_terms(phen, pop, geography)) < ANCHORS_NEEDED


def context_leads(
    ctx: list[str], strong: Iterable[str], phen: list[str], pop: list[str], extra: list[str]
) -> bool:
    """Should the context-enhanced query come first?

    Yes when the claim's own words are underspecified (fewer than ``ANCHORS_NEEDED`` specific terms)
    AND the context brought at least one strong term (a place, an event, a population or a date). No
    when the claim already identifies its topic, or when the context only added weak topic words."""
    strong_set = {t.lower() for t in strong}
    if not any(t in strong_set for t in ctx):
        return False
    return len(specific_terms(phen, pop, extra)) < ANCHORS_NEEDED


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
    phen = query_content_terms(target.phenomenon) or content_terms(target.phenomenon)
    pop_all = query_content_terms(target.population)
    if not phen:
        phen, pop_all = pop_all, []
    return phen, [t for t in pop_all if t not in phen]


def _bare_number(number: NumericValue) -> str:
    """'14.5' for 14.5% — the digits alone, for engines that tokenize '%' away."""
    if number.range_low is not None and number.range_high is not None:
        return f"{_fmt(number.range_low)}-{_fmt(number.range_high)}"
    return _fmt(number.value)


def _context_only(context_terms: Iterable[str], *taken: list[str]) -> list[str]:
    """Context terms the claim's own terms do not already carry, in order."""
    have = {t for part in taken for t in part}
    out: list[str] = []
    for term in context_terms:
        t = term.lower()
        if t and t not in have and t not in out:
            out.append(t)
    return out


def build_web_queries(
    target: ClaimTarget,
    *,
    max_queries: int = DEFAULT_MAX_QUERIES,
    context_terms: Iterable[str] = (),
    context_strong: Iterable[str] = (),
) -> list[Query]:
    """3-5 deterministic general-web queries, oriented at reports and PDFs.

    Order (fixed):
      1. "<number>" <phenomenon>                          web_exact
      1b. "<number>" <context terms> <phenomenon>         web_context    (only when context terms are supplied;
                                                                          the claim itself is never altered;
                                                                          FIRST when the claim alone is underspecified
                                                                          and the context adds a place/event/population)
      1c. "more than 500" <phenomenon>                    web_comparator (only when the claim states a comparator)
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
    ctx = _context_only(context_terms, phen, pop)
    lead = context_leads(ctx, context_strong, phen, pop, [])
    context_query = (_join([f'"{primary}"'], ctx, phen[:5]), "web_context") if primary and ctx else None
    if context_query and lead:
        proposals.append(context_query)
    if primary:
        proposals.append((_join([f'"{primary}"'], phen), "web_exact"))
    if context_query and not lead:
        proposals.append(context_query)
    comparator = comparator_phrase(target.number)
    if comparator:
        proposals.append((_join([comparator], ctx[:2], phen[:5]), "web_comparator"))
    if alt:
        proposals.append((_join([alt], phen, ["report"]), "web_report"))
    proposals.append((_join(phen, [_bare_number(target.number)], ["filetype:pdf"]), "web_pdf"))
    if primary and pop:
        proposals.append((_join([primary], phen, pop), "web_population"))
    if pop:
        proposals.append((_join(phen, pop, ["report"]), "web_topic_report"))
    elif not primary:
        proposals.append((_join(phen, ["report"]), "web_topic_report"))
    if not primary and ctx:
        proposals.append((_join(ctx, phen[:6], ["report"]), "web_context"))
    return _dedupe_queries(proposals, max_queries)


def build_queries(
    target: ClaimTarget,
    *,
    max_queries: int = DEFAULT_MAX_QUERIES,
    context_terms: Iterable[str] = (),
    context_strong: Iterable[str] = (),
) -> list[Query]:
    """3-5 deterministic, deduplicated queries for one statistical target.

    Order (fixed):
      1. <number> <phenomenon>                       statistic_phenomenon
      1b. <number> <context terms> <phenomenon>      statistic_context       (only when context terms are supplied;
                                                                              FIRST when the claim alone is underspecified
                                                                              and the context adds a place, event,
                                                                              population or date; see context_leads)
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
    ctx = _context_only(context_terms, phen, pop, extra)
    lead = context_leads(ctx, context_strong, phen, pop, extra)
    context_query: tuple[str, QueryPurpose] | None = None
    if variants and phen and ctx:
        context_query = (_join([variants[0]], ctx, phen[:5]), "statistic_context")
    elif not variants and phen and ctx:     # no figure to spell: the claim terms + context
        context_query = (_join(ctx, phen[:8]), "topic_context")
    if context_query and lead:
        proposals.append(context_query)
    if variants and phen:
        proposals.append((_join([variants[0]], phen), "statistic_phenomenon"))
    if context_query and not lead and variants:
        proposals.append(context_query)
    if len(variants) > 1 and phen:
        proposals.append((_join([variants[1]], phen), "statistic_variant"))
    if phen and pop:
        proposals.append((_join(phen, pop), "topic_population"))
    elif phen:
        proposals.append((_join(phen), "topic"))
    if context_query and not lead and not variants:
        proposals.append(context_query)
    if variants and phen and pop:
        proposals.append((_join([variants[0]], phen, pop), "statistic_population"))
    if phen and extra:
        proposals.append((_join(phen, extra), "topic"))
    if not proposals and variants:          # degenerate target: number only
        proposals.append((variants[0], "statistic_phenomenon"))
    return _dedupe_queries(proposals, max_queries)


def build_topic_queries(
    text: str,
    *,
    purpose: QueryPurpose = "topic",
    max_queries: int = DEFAULT_MAX_QUERIES,
    context_terms: Iterable[str] = (),
    context_strong: Iterable[str] = (),
) -> list[Query]:
    """One query from content terms when there is no ClaimTarget to spell a statistic.

    Used for checkable claims that have no number. The router picks the provider;
    this function only chooses the words. Source-context terms (if any) follow the claim's
    own terms; they are search words only and are never part of the claim. When the claim alone
    is underspecified and the context adds a strong term, the context goes first."""
    if max_queries < 1:
        raise ValueError("max_queries must be >= 1")
    terms = (query_content_terms(text) or content_terms(text))[:12]
    if not terms:
        return []
    ctx = _context_only(context_terms, terms)
    if not ctx:
        return _dedupe_queries([(" ".join(terms), purpose)], max_queries)
    plain = (" ".join(terms), purpose)
    enriched = (" ".join([*terms[:8], *ctx[:4]]), "topic_context")
    if context_leads(ctx, context_strong, terms, [], []):
        enriched = (" ".join([*ctx[:4], *terms[:8]]), "topic_context")
        return _dedupe_queries([enriched, plain], max_queries)
    return _dedupe_queries([(enriched[0], purpose)], max_queries)


_YEAR_TOKEN = re.compile(r"^(?:19|20)\d\d$")
_NUMBER_WORDS = frozenset(
    "one two three four five six seven eight nine ten eleven twelve twenty thirty forty fifty sixty seventy eighty "
    "ninety hundred thousand million billion trillion dozen half".split()
)


def _figure_free(tokens: Iterable[str], number: NumericValue) -> list[str]:
    """Tokens without the claim's figure (any spelling of it) or any other number but a plain year."""
    figure_words = {
        w for variant in number_variants(number) for w in re.findall(r"[a-z0-9.,%]+", variant.lower())
        if any(ch.isdigit() for ch in w) or w in _NUMBER_WORDS
    }
    figure_words.add(_bare_number(number))
    out: list[str] = []
    for token in tokens:
        bare = token.strip('"').lower()
        if bare in figure_words or bare in _NUMBER_WORDS:
            continue
        if any(ch.isdigit() for ch in bare) and not _YEAR_TOKEN.match(bare):
            continue
        out.append(token)
    return out


def build_neutral_queries(
    target: ClaimTarget, *, count: int = 2, context_terms: Iterable[str] = (),
) -> list[Query]:
    """Queries that ask about the TOPIC without the claim's figure.

    A claim-specific query ("500 children died Nepal floods") mostly returns documents that already carry
    that figure, which is how a search confirms what it was asked to confirm. A neutral query
    ("children died Nepal floods", then the same with "official figures revised") returns what is said about the
    event whatever the figure is, so a different number can surface. They are deterministic and never contain the
    claim's number in any spelling; ``context_terms`` (place, event) may follow the claim's own words.
    """
    if count < 1:
        return []
    phen, pop = _split_terms(target)
    if not phen:
        return []
    geo = content_terms(target.geography)
    period = content_terms(target.time_period)
    ctx = _context_only(context_terms, phen, pop, geo, period)
    topic = _figure_free([*phen, *pop, *geo, *period, *ctx[:3]], target.number)
    if not topic:
        return []
    # The challenge query goes first: it is the one that asks for a differing figure. The plain topic query is
    # often the same words as the existing topic+population query and is then dropped by the merge.
    challenge = _figure_free([*phen, *geo, *period, "official", "figures", "revised"], target.number)
    proposals: list[tuple[str, QueryPurpose]] = [(" ".join(dict.fromkeys(challenge)), "neutral_challenge")]
    proposals.append((" ".join(dict.fromkeys(topic)), "neutral_topic"))
    return _dedupe_queries(proposals, count)


def merge_two_sided(specific: list[Query], neutral: list[Query]) -> list[Query]:
    """Claim-specific and neutral queries in one deterministic order: the first claim-specific query, the first
    neutral one (so it runs in the first adaptive round), the remaining claim-specific, the remaining neutral.
    A neutral query identical to a claim-specific one is dropped."""
    seen = {" ".join(q.text.lower().split()) for q in specific}
    fresh = []
    for q in neutral:
        key = " ".join(q.text.lower().split())
        if key and key not in seen:
            seen.add(key)
            fresh.append(q)
    if not specific:
        return fresh
    return [specific[0], *fresh[:1], *specific[1:], *fresh[1:]]


def queries_for_route(
    route: str,
    *,
    target: ClaimTarget | None,
    text: str,
    max_queries: int = DEFAULT_MAX_QUERIES,
    context_terms: Iterable[str] = (),
    context_strong: Iterable[str] = (),
) -> list[Query]:
    """Queries for one already-chosen provider. No provider HTTP and no routing.

    `context_terms` are extra search words from the claim's source neighbourhood and
    `context_strong` the subset that is a place, event, population or date. With no context the
    queries depend on the claim alone."""
    context_terms, context_strong = list(context_terms), list(context_strong)
    if target is not None and route in ("openalex", "crossref"):
        return build_queries(target, max_queries=max_queries, context_terms=context_terms,
                             context_strong=context_strong)
    if target is not None and route == "searxng":
        return build_web_queries(target, max_queries=max_queries, context_terms=context_terms,
                                 context_strong=context_strong)
    purpose: QueryPurpose = "topic"
    return build_topic_queries(text, purpose=purpose, max_queries=max_queries, context_terms=context_terms,
                               context_strong=context_strong)
