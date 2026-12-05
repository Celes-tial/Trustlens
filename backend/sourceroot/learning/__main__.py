"""Read what TrustLens missed and teach it from the misses a person approves.

    python -m sourceroot.learning stats
    python -m sourceroot.learning review [--all]
    python -m sourceroot.learning approve ID --cue "comes from" [--cue "named after"] [--note "why"]
    python -m sourceroot.learning reject ID
    python -m sourceroot.learning replay [--limit 5]      re-run the saved misses with today's code
    python -m sourceroot.learning cues                    list approved cue phrases
    python -m sourceroot.learning forget-cue "comes from"
    python -m sourceroot.learning clear                   delete the log and every lesson
"""

from __future__ import annotations

import argparse
import sys

from sourceroot.learning import store


def _show(row: dict) -> None:
    print(f"\n[{row['id']}] seen {row.get('count', 1)}x  status={row.get('status', 'new')}  input={row.get('input_type')}")
    if row.get("question"):
        print(f"  question : {row['question']}")
    print(f"  text read: {row['text'][:300]}")
    for near in row.get("near_misses", [])[:4]:
        print(f"  near miss: score {near.get('score')}  {near.get('text', '')[:140]}")


def cmd_stats(_: argparse.Namespace) -> int:
    rows = store.load_failures()
    by = {}
    for row in rows:
        by[row.get("status", "new")] = by.get(row.get("status", "new"), 0) + 1
    print(f"folder: {store.learning_dir()}")
    print(f"missed investigations logged: {len(rows)}  {by}")
    print(f"approved cue phrases: {len(store.load_lessons()['cues'])}")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    rows = [r for r in store.load_failures() if args.all or r.get("status", "new") == "new"]
    if not rows:
        print("Nothing to review.")
        return 0
    for row in sorted(rows, key=lambda r: -int(r.get("count", 1))):
        _show(row)
    print("\nIf a miss was a real, checkable claim, approve a phrase that marks such sentences:")
    print('  python -m sourceroot.learning approve ID --cue "comes from"')
    print("If it was rightly ignored: reject ID")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    rows = {r["id"]: r for r in store.load_failures()}
    if args.id not in rows:
        print(f"No logged miss with id {args.id}.", file=sys.stderr)
        return 1
    if not args.cue:
        print("Give at least one --cue phrase (for example --cue \"comes from\").", file=sys.stderr)
        return 1
    added = []
    for phrase in args.cue:
        try:
            added.append(store.add_cue(phrase, note=args.note or "", source=args.id))
        except ValueError as exc:
            print(f"Refused {phrase!r}: {exc}", file=sys.stderr)
            return 1
    store.set_status(args.id, "approved")
    print("Learned:", ", ".join(added), "- sentences with these phrases now count as checkable claims.")
    return 0


def cmd_reject(args: argparse.Namespace) -> int:
    ok = store.set_status(args.id, "rejected")
    print("Marked as rightly ignored." if ok else f"No logged miss with id {args.id}.")
    return 0 if ok else 1


def cmd_cues(_: argparse.Namespace) -> int:
    cues = store.load_lessons()["cues"]
    if not cues:
        print("No learned cue phrases yet.")
    for cue in cues:
        print(f"- {cue['phrase']}   (from {cue.get('from') or 'manual'}{'; ' + cue['note'] if cue.get('note') else ''})")
    return 0


def cmd_forget(args: argparse.Namespace) -> int:
    ok = store.remove_cue(args.phrase)
    print("Forgotten." if ok else "No such cue.")
    return 0 if ok else 1


def cmd_clear(_: argparse.Namespace) -> int:
    store.clear()
    print("Deleted the miss log and all lessons.")
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    """Re-read each saved text with today's code and say whether a claim is now found. Slow: one model call each."""
    from sourceroot.config import load_settings
    from sourceroot.inputs.models import ExtractedContent, InputType
    from sourceroot.pipeline.claim_discover import select_main_claims
    from sourceroot.runtime import build_runner
    from uuid import uuid4

    settings = load_settings()
    runner = build_runner(settings)
    rows = store.load_failures()[: args.limit]
    fixed = 0
    for row in rows:
        content = ExtractedContent(artifact_id=uuid4(), input_type=InputType.TEXT, text=row["text"])
        found = select_main_claims(content, runner.segmenter, min_score=settings.auto_main_claim_min_score).claims
        fixed += bool(found)
        print(f"[{row['id']}] {'now finds: ' + found[0].normalized_text[:100] if found else 'still no claim'}")
    print(f"\n{fixed} of {len(rows)} saved misses now produce a claim.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sourceroot.learning", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats").set_defaults(fn=cmd_stats)
    r = sub.add_parser("review"); r.add_argument("--all", action="store_true"); r.set_defaults(fn=cmd_review)
    a = sub.add_parser("approve"); a.add_argument("id"); a.add_argument("--cue", action="append"); a.add_argument("--note"); a.set_defaults(fn=cmd_approve)
    j = sub.add_parser("reject"); j.add_argument("id"); j.set_defaults(fn=cmd_reject)
    sub.add_parser("cues").set_defaults(fn=cmd_cues)
    f = sub.add_parser("forget-cue"); f.add_argument("phrase"); f.set_defaults(fn=cmd_forget)
    sub.add_parser("clear").set_defaults(fn=cmd_clear)
    p = sub.add_parser("replay"); p.add_argument("--limit", type=int, default=5); p.set_defaults(fn=cmd_replay)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
