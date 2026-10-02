"""Development smoke test for passage chunking + numeric-first evidence localization.

    uv run python eval/localize_smoke.py --blob data/blobs/<sha256>.pdf --claim livestock
        Parse an already-acquired blob (see acquire_smoke.py) and localize the frozen claim's
        target inside it. This is the real-world FAO NEGATIVE test: the 226-page report contains
        "14.5 percent CP" (crude protein) — a numeric match with no greenhouse-gas context — and
        localization must NOT accept it as evidence.

    uv run python eval/localize_smoke.py --fixture report_with_tables.pdf --number 14.5% \
        --phenomenon "share of anthropogenic emissions" --population adults
        Ad-hoc target against a test fixture.

Reports chunk counts by type, numeric-fact coverage, numeric-compatible candidates, the ranked
top-k with every score component, the threshold decision, and timings. No verdict is produced.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from eval.retrieve_smoke import TARGETS  # noqa: E402
from sourceroot.contracts import ClaimTarget  # noqa: E402
from sourceroot.numbers import normalize_number  # noqa: E402
from sourceroot.parsing import ParsedDocument, parse_bytes  # noqa: E402
from sourceroot.pipeline.chunk import chunk  # noqa: E402
from sourceroot.pipeline.localize import localize  # noqa: E402


def _target(args: argparse.Namespace) -> ClaimTarget:
    if args.claim:
        return TARGETS[args.claim][1]
    number = normalize_number(args.number)
    if number is None:
        sys.exit(f"cannot parse --number {args.number!r}")
    return ClaimTarget(number=number, phenomenon=args.phenomenon, population=args.population,
                       direction=args.direction)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--blob", help="path to an acquired blob (<sha256>.pdf / .html)")
    src.add_argument("--fixture", help="file name under tests/fixtures/documents")
    ap.add_argument("--claim", choices=sorted(TARGETS), help="frozen claim target from retrieve_smoke.py")
    ap.add_argument("--number"); ap.add_argument("--phenomenon"); ap.add_argument("--population")
    ap.add_argument("--direction", default="none", choices=["increase", "decrease", "level", "none"])
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--grep", help="also list every passage containing this substring (e.g. '14.5')")
    args = ap.parse_args(argv)
    if not args.claim and not (args.number and args.phenomenon):
        ap.error("give --claim or --number + --phenomenon")

    path = Path(args.blob) if args.blob else BACKEND / "tests" / "fixtures" / "documents" / args.fixture
    kind = "pdf" if path.suffix.lower() == ".pdf" else "html"
    t0 = time.perf_counter()
    parsed = parse_bytes(kind, path.read_bytes(), sha256=path.stem if args.blob else None)
    parse_ms = (time.perf_counter() - t0) * 1000
    if not isinstance(parsed, ParsedDocument):
        print(f"PARSE FAILED: {parsed.reason_code} — {parsed.detail}")
        return 1
    print(f"document : {path.name}  ({kind}, {parsed.page_count} pages, {len(parsed.blocks)} blocks, "
          f"{len(parsed.tables)} tables, parse {parse_ms:.0f} ms)")

    target = _target(args)
    print(f"target   : {target.number.raw}  phenomenon={target.phenomenon!r}  population={target.population!r}  "
          f"direction={target.direction}")

    chunked = chunk(parsed)
    ct = chunked.trace
    print(f"chunk    : {ct.passage_count} passages {ct.passage_types}  with numeric facts={ct.passages_with_numeric_facts} "
          f"(facts={ct.numeric_fact_count})  split={ct.blocks_split} merged={ct.blocks_merged} "
          f"dupes dropped={ct.duplicates_dropped}  {ct.duration_ms:.0f} ms")

    result = localize(parsed, target, passages=chunked.passages, chunk_trace=ct, top_k=args.top_k)
    tr = result.trace
    print(f"localize : numeric-compatible={tr.numeric_compatible_count} (strong={tr.strong_count}, "
          f"compatible={tr.compatible_count})  fallback shown={tr.fallback_shown}  {tr.duration_ms:.0f} ms")
    print(f"terms    : {tr.claim_terms}")
    print(f"OUTCOME  : {result.outcome}   threshold: context >= {tr.min_context_score}   "
          f"top passage: {tr.top_passage_id or 'none'}   reason_code: {tr.reason_code}")
    for w in result.warnings:
        print(f"  warning: {w}")
    print()
    for r in result.ranked:
        p = r.passage
        loc = f"p{p.page}" + (f" table {p.table_index} row {p.row_index}" if p.table_index is not None else "")
        print(f"#{r.rank} [{r.group}] total={r.total:.2f} numeric={r.numeric_score:.1f} ({r.numeric_match_kind}"
              f"{'/' + r.transform_applied if r.transform_applied else ''}) context={r.context_score:.2f} "
              f"passes_threshold={r.passes_threshold}")
        print(f"   {p.passage_type} {loc} id={p.id} section={p.section!r}")
        print(f"   text: {p.text[:220]!r}")
        if r.matched_fact:
            print(f"   matched number: {r.matched_fact.number.raw!r} at {r.matched_fact.char_start}-{r.matched_fact.char_end}")
        print(f"   components: {r.components}")
        print(f"   matched text terms={r.matched_text_terms} context terms={r.matched_context_terms} near={r.near_terms}")
    if args.grep:
        print()
        hits = [p for p in chunked.passages if args.grep in p.text]
        print(f"passages containing {args.grep!r}: {len(hits)}")
        for p in hits:
            print(f"  {p.id} p{p.page} {p.passage_type} section={p.section!r}: {p.text[:160]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
