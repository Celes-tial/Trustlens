"""Development smoke test for retrieval (NOT a production endpoint).

Takes a frozen structured target, prints the generated queries, calls the real
providers, and prints ranked candidates with score components — plus, in
combined mode, depth-1 provenance links (parent --relation--> child).

    uv run python eval/retrieve_smoke.py                      # livestock, OpenAlex + SearXNG + expansion
    uv run python eval/retrieve_smoke.py --claim dbir         # Verizon DBIR-style statistic (SR-018)
    uv run python eval/retrieve_smoke.py --scholarly-only     # previous behaviour (OpenAlex only)
    uv run python eval/retrieve_smoke.py --no-expand          # skip depth-1 expansion
    uv run python eval/retrieve_smoke.py --list

Requires internet (OpenAlex) and, for the web path, a reachable SearXNG
(SEARXNG_BASE_URL). A missing provider is reported and the other one still runs.
Never calls Ollama. Nothing here decides what the "original source" is.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sourceroot.config import load_settings  # noqa: E402
from sourceroot.contracts import ClaimTarget, RetrievalCandidate  # noqa: E402
from sourceroot.numbers import normalize_number  # noqa: E402
from sourceroot.pipeline import retrieve_candidates_with_trace, retrieve_sources_with_trace  # noqa: E402
from sourceroot.services.linkdiscovery import LinkDiscoverer  # noqa: E402
from sourceroot.services.openalex import OpenAlexClient  # noqa: E402
from sourceroot.services.search import SearchError, classify_candidate  # noqa: E402
from sourceroot.services.searxng import SearXNGClient  # noqa: E402


def _nv(raw: str):
    nv = normalize_number(raw)
    assert nv is not None, raw
    return nv


# Frozen structured targets (what the extractor would produce; no LLM involved).
TARGETS: dict[str, tuple[str, ClaimTarget]] = {
    "livestock": (
        "Livestock is responsible for 14.5% of all human-caused greenhouse-gas emissions. (SR-009)",
        ClaimTarget(
            number=_nv("14.5%"),
            phenomenon="livestock greenhouse gas emissions",
            population="human-caused greenhouse gas emissions",
        ),
    ),
    "dbir": (
        "82% of data breaches involve a human element. (SR-018)",
        ClaimTarget(number=_nv("82%"), phenomenon="data breaches involve a human element",
                    population="data breaches"),
    ),
    "companies": (
        "Just 100 companies are responsible for 71% of global greenhouse-gas emissions. (SR-010)",
        ClaimTarget(number=_nv("71%"), phenomenon="100 companies global greenhouse gas emissions",
                    population="global industrial greenhouse gas emissions"),
    ),
    "remote": (
        "Remote work improves productivity by 13%.",
        ClaimTarget(number=_nv("13%"), phenomenon="remote work productivity", direction="increase"),
    ),
    "microplastics": (
        "93% of bottled water contains microplastics. (SR-007)",
        ClaimTarget(number=_nv("93%"), phenomenon="bottled water contains microplastics",
                    population="bottled water"),
    ),
}


def _print_candidate(i: int, c: RetrievalCandidate) -> None:
    d = c.document
    print(f"{i}. [{c.provider} / {classify_candidate(c)}] {d.title or '(no title — known by URL only)'}")
    print(f"   URL:   {d.url}")
    if d.doi:
        print(f"   DOI:   {d.doi}")
    print(f"   year:  {c.publication_year}   source: {c.source_name}   key: {d.canonical_key[:60]}")
    terms = ", ".join(f"{k}={v:g}" for k, v in c.score_terms.items() if v)
    print(f"   score: {c.score:g}  ({terms})")
    if c.abstract:
        print(f"   text:  {c.abstract[:160]}{'…' if len(c.abstract) > 160 else ''}")
    print()


def _print_queries(label: str, trace) -> None:
    if trace is None:
        print(f"{label}: (provider not configured)")
        return
    status = f"FAILED — {trace.failed}" if trace.failed else f"{trace.raw_count} raw candidates"
    print(f"{label} [{trace.provider}]: {status}")
    for i, qt in enumerate(trace.query_traces, start=1):
        st = f"error={qt.error}" if qt.error else f"{qt.raw_count} results, {qt.latency_ms or 0:.0f} ms"
        blocked = f", blocked={len(qt.blocked_urls)}" if qt.blocked_urls else ""
        print(f"  {i}. [{qt.query.purpose}] {qt.query.text}  ({st}{blocked})")


def run_scholarly_only(target: ClaimTarget, top: int) -> int:
    client = OpenAlexClient()
    try:
        run = retrieve_candidates_with_trace(target, provider=client)
    except SearchError as exc:
        print(f"RETRIEVAL FAILED ({exc.label}): {exc}", file=sys.stderr)
        return 1
    for i, qt in enumerate(run.trace.query_traces, start=1):
        status = f"error={qt.error}" if qt.error else f"{qt.raw_count} results, {qt.latency_ms:.0f} ms"
        print(f"Query {i} [{qt.query.purpose}]: {qt.query.text}  ({status})")
    t = run.trace
    print(f"\nraw={t.raw_candidate_count}  deduplicated={t.deduplicated_count}  ranked={t.ranked_count}"
          + (f"  reason_code={t.reason_code}" if t.reason_code else ""))
    print("\nTop candidates:")
    for i, c in enumerate(run.candidates[:top], start=1):
        _print_candidate(i, c)
    return 0


def run_combined(target: ClaimTarget, top: int, expand: bool, max_parents: int) -> int:
    settings = load_settings()
    openalex = OpenAlexClient(settings)
    web = SearXNGClient(settings) if settings.web_search_provider == "searxng" else None
    if web is None:
        print("web search disabled (WEB_SEARCH_PROVIDER=none)\n")
    else:
        print(f"web search: SearXNG at {settings.searxng_base_url}\n")

    try:
        run = retrieve_sources_with_trace(
            target,
            scholarly=openalex,
            web=web,
            reference_provider=openalex if expand else None,
            link_discoverer=LinkDiscoverer(settings) if expand else None,
            per_query_limit=settings.retrieval_per_query_limit,
            web_per_query_limit=settings.web_search_results_per_query,
            max_queries=settings.retrieval_max_queries,
            web_max_queries=settings.web_search_max_queries,
            max_results=max(top, 10),
            expansion_max_depth=settings.source_expansion_max_depth if expand else 0,
            expansion_max_parents=max_parents,
        )
    except SearchError as exc:
        print(f"RETRIEVAL FAILED — every provider failed ({exc.label}): {exc}", file=sys.stderr)
        return 1

    t = run.trace
    _print_queries("Scholarly queries", t.scholarly)
    print()
    _print_queries("Web queries", t.web)
    print(f"\nmerged={t.merged_count}  final={t.final_count}"
          + (f"  reason_code={t.reason_code}" if t.reason_code else ""))

    if t.expansion is not None:
        e = t.expansion
        print(f"\nDepth-1 expansion: parents_inspected={len(e.parents_inspected)}  children_found={e.children_found}"
              f"  relations={dict(e.relation_counts)}  blocked={len(e.blocked_urls)}  errors={len(e.errors)}"
              f"  ({(e.latency_ms or 0):.0f} ms)")
        for err in e.errors:
            print(f"  error: {err}")
        for b in e.blocked_urls:
            print(f"  blocked: {b}")

    by_key = {c.document.canonical_key: c for c in run.candidates}
    print(f"\nTop {top} candidates (of {len(run.candidates)}):")
    for i, c in enumerate(run.candidates[:top], start=1):
        _print_candidate(i, c)

    if run.provenance:
        print("Provenance (parent --relation--> child):")
        for link in run.provenance:
            p = by_key.get(link.parent_key)
            c = by_key.get(link.child_key)
            pl = (p.document.title or p.document.url) if p else link.parent_key[:40]
            cl = (c.document.title or c.document.url) if c else link.child_key[:40]
            print(f"  {pl[:70]}")
            print(f"      --{link.relation}--> {cl[:90]}")
            print(f"      via {link.discovered_via}: {link.evidence[:110]}")
    else:
        print("Provenance: no explicit depth-1 relationships found.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--claim", default="livestock", choices=sorted(TARGETS))
    parser.add_argument("--top", type=int, default=8)
    parser.add_argument("--scholarly-only", action="store_true", help="OpenAlex only (previous behaviour)")
    parser.add_argument("--no-expand", action="store_true", help="skip depth-1 expansion")
    parser.add_argument("--max-parents", type=int, default=3)
    parser.add_argument("--list", action="store_true", help="list frozen claims and exit")
    args = parser.parse_args(argv)

    if args.list:
        for key, (text, _) in TARGETS.items():
            print(f"{key:14} {text}")
        return 0

    text, target = TARGETS[args.claim]
    print(f"Claim: {text}")
    print(f"Target: {target.number.raw} | phenomenon={target.phenomenon!r} | population={target.population!r}\n")
    if args.scholarly_only:
        return run_scholarly_only(target, args.top)
    return run_combined(target, args.top, expand=not args.no_expand, max_parents=args.max_parents)


if __name__ == "__main__":
    raise SystemExit(main())
