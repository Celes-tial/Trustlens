"""Development smoke test for acquisition + parsing (NOT a production endpoint).

    candidate -> acquire (SSRF-safe, streamed, hashed, stored) -> parse -> ParsedDocument

Two modes:

    uv run python eval/acquire_smoke.py --claim livestock --pick "Tackling climate change through livestock"
        Run the real retrieval for a frozen claim (same targets as retrieve_smoke.py), select the
        ranked candidate whose title contains --pick (or --rank N), acquire it, parse it, and report.
        No URL is hard-coded: whatever URL retrieval recovered is what gets acquired.

    uv run python eval/acquire_smoke.py --url https://example.org/report.pdf
        Acquire + parse one explicit URL (development convenience).

Reports: selected URL and why, final URL, redirect chain, detected type, bytes, SHA-256, blob
reuse, parser, page count, block/table counts, warnings, timings, and whether a --needle
(default "14.5") appears anywhere in the parsed content. It does NOT try to find the best
passage — that is the next subsystem.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.retrieve_smoke import TARGETS  # noqa: E402
from sourceroot.config import load_settings  # noqa: E402
from sourceroot.contracts import Document, RetrievalCandidate  # noqa: E402
from sourceroot.parsing import ParsedDocument, parse  # noqa: E402
from sourceroot.pipeline import acquire, retrieve_sources_with_trace, select_urls  # noqa: E402
from sourceroot.services.fetch import Fetcher  # noqa: E402
from sourceroot.services.linkdiscovery import LinkDiscoverer  # noqa: E402
from sourceroot.services.openalex import OpenAlexClient  # noqa: E402
from sourceroot.services.search import SearchError  # noqa: E402
from sourceroot.services.searxng import SearXNGClient  # noqa: E402


def _retrieve(claim: str, pick: str | None, rank: int | None) -> RetrievalCandidate | None:
    settings = load_settings()
    text, target = TARGETS[claim]
    print(f"Claim: {text}")
    openalex = OpenAlexClient(settings)
    web = SearXNGClient(settings) if settings.web_search_provider == "searxng" else None
    try:
        run = retrieve_sources_with_trace(
            target, scholarly=openalex, web=web, reference_provider=openalex,
            link_discoverer=LinkDiscoverer(settings), max_results=30,
            expansion_max_depth=settings.source_expansion_max_depth,
            expansion_max_parents=settings.source_expansion_max_parents,
        )
    except SearchError as exc:
        print(f"RETRIEVAL FAILED ({exc.label}): {exc}", file=sys.stderr)
        return None
    print(f"retrieval: {len(run.candidates)} ranked candidates")
    if pick:
        needle = pick.lower()
        for i, c in enumerate(run.candidates, start=1):
            if needle in (c.document.title or "").lower():
                print(f"picked rank #{i}: {c.document.title}")
                return c
        print(f"no ranked candidate title contains {pick!r}. Top titles:")
        for i, c in enumerate(run.candidates[:10], start=1):
            print(f"  {i}. {c.document.title or c.document.url}")
        return None
    index = (rank or 1) - 1
    if index >= len(run.candidates):
        print(f"rank {rank} out of range")
        return None
    c = run.candidates[index]
    print(f"picked rank #{index + 1}: {c.document.title or c.document.url}")
    return c


def _candidate_for_url(url: str) -> RetrievalCandidate:
    return RetrievalCandidate(document=Document(canonical_key=f"url:{url}", url=url), provider="web_search",
                              rank_in_provider=1)


def run(candidate: RetrievalCandidate, needle: str, isolate: bool) -> int:
    settings = load_settings()
    fetcher = Fetcher(settings)
    print("\nURL preference:")
    for ch in select_urls(candidate):
        print(f"  [{ch.role}] {ch.url}   — {ch.why}")

    acquired = acquire(candidate, fetcher)
    print("\nAcquisition attempts:")
    for a in acquired.attempts:
        status = "OK" if a.ok else f"FAILED {a.reason_code} — {a.error}"
        print(f"  {a.source_url}\n     -> {status}  (HTTP {a.http_status}, {a.bytes_downloaded} bytes, "
              f"{(a.latency_ms or 0):.0f} ms)")
        if len(a.redirect_chain) > 1:
            for hop in a.redirect_chain[1:]:
                print(f"     redirect -> {hop}")
        if a.blocked_url:
            print(f"     blocked: {a.blocked_url}")
    if not acquired.ok:
        print(f"\nNOT ACQUIRED. reason_code={acquired.reason_code}")
        print(f"document.fetch_status={acquired.document.fetch_status} fetch_error_code={acquired.document.fetch_error_code}")
        return 2

    f = acquired.fetch
    print("\nAcquired:")
    print(f"  selected:      [{acquired.selected.role}] {acquired.selected.url}")
    print(f"  final URL:     {f.final_url}")
    print(f"  declared type: {f.declared_content_type}   detected: {f.detected_type}")
    print(f"  bytes:         {f.bytes_downloaded} (Content-Length {f.content_length})")
    print(f"  sha256:        {f.sha256}")
    print(f"  blob:          {f.blob_path}  (reused={f.blob_reused})")
    print(f"  download:      {(f.latency_ms or 0):.0f} ms")

    parsed = parse(f, settings=settings, isolate=isolate)
    print("\nParse:")
    if isinstance(parsed, ParsedDocument):
        text = parsed.full_text()
        print(f"  parser:        {parsed.parser}   ({(parsed.parse_ms or 0):.0f} ms)")
        print(f"  title:         {parsed.title}")
        print(f"  pages:         {parsed.page_count}")
        kinds = {}
        for b in parsed.blocks:
            kinds[b.kind] = kinds.get(b.kind, 0) + 1
        print(f"  blocks:        {len(parsed.blocks)} {kinds}")
        print(f"  tables:        {len(parsed.tables)}  rows={sum(len(t.rows) for t in parsed.tables)}")
        print(f"  chars:         {parsed.char_count}")
        for w in parsed.warnings:
            print(f"  warning:       {w}")
        hits = text.count(needle)
        print(f"\n  contains {needle!r}: {'YES' if hits else 'NO'}  ({hits} occurrence(s))")
        if hits:
            pos = text.find(needle)
            snippet = text[max(0, pos - 120):pos + 120].replace("\n", " ")
            print(f"  first context: …{snippet}…")
        return 0
    print(f"  PARSE FAILED: {parsed.reason_code} — {parsed.detail}  (parser={parsed.parser})")
    return 3


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--claim", default="livestock", choices=sorted(TARGETS))
    ap.add_argument("--pick", help="substring of the ranked candidate title to acquire")
    ap.add_argument("--rank", type=int, help="1-based rank of the candidate to acquire (default 1)")
    ap.add_argument("--url", help="skip retrieval; acquire this URL directly")
    ap.add_argument("--needle", default="14.5", help="string to look for in parsed content")
    ap.add_argument("--in-process", action="store_true", help="parse in-process instead of a bounded subprocess")
    args = ap.parse_args(argv)

    if args.url:
        candidate = _candidate_for_url(args.url)
    else:
        candidate = _retrieve(args.claim, args.pick, args.rank)
        if candidate is None:
            return 1
    return run(candidate, args.needle, isolate=not args.in_process)


if __name__ == "__main__":
    raise SystemExit(main())
