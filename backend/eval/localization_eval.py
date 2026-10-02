"""Evidence-localization evaluation over the frozen development set.

    uv run python eval/localization_eval.py            # metrics + per-case table
    uv run python eval/localization_eval.py -v         # also print top-3 with score components

Metrics:
    top1            positive cases whose rank-1 passage is the labeled passage
    top5            positive cases whose labeled passage is anywhere in the top-5
    accepted        positive cases where rank-1 is the labeled passage AND passes the threshold
    neg_precision   negative cases where NO passage was accepted as evidence (top is None)

Development goals (not a licence to edit labels): top1 >= 0.70, top5 >= 0.90.
Runs fully offline against tests/fixtures/localization/eval_set.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sourceroot.contracts import ClaimTarget  # noqa: E402
from sourceroot.numbers import normalize_number  # noqa: E402
from sourceroot.parsing import parse_bytes  # noqa: E402
from sourceroot.parsing.models import ParsedBlock, ParsedDocument, ParsedTable  # noqa: E402
from sourceroot.pipeline.localize import LocalizationResult, localize  # noqa: E402

EVAL_SET = BACKEND / "tests" / "fixtures" / "localization" / "eval_set.json"
DOC_FIXTURES = BACKEND / "tests" / "fixtures" / "documents"


# --- building cases --------------------------------------------------------------------------


def build_target(spec: dict) -> ClaimTarget:
    number = normalize_number(spec["number"])
    if number is None:
        raise ValueError(f"unparseable target number {spec['number']!r}")
    return ClaimTarget(
        number=number, phenomenon=spec["phenomenon"], population=spec.get("population"),
        geography=spec.get("geography"), time_period=spec.get("time_period"),
        qualifier_terms=spec.get("qualifier_terms", []), direction=spec.get("direction", "none"),
    )


def build_document(spec: dict) -> ParsedDocument:
    """Inline synthetic document: blocks are [kind, text] (headings set the section of what
    follows), tables are {"rows": [[...]], "caption": ..., "page": ...}."""
    if "fixture" in spec:
        path = DOC_FIXTURES / spec["fixture"]
        kind = "pdf" if path.suffix.lower() == ".pdf" else "html"
        parsed = parse_bytes(kind, path.read_bytes())
        if not isinstance(parsed, ParsedDocument):
            raise RuntimeError(f"fixture {spec['fixture']} failed to parse: {parsed}")
        return parsed
    blocks: list[ParsedBlock] = []
    section: str | None = None
    for ordinal, (kind, text) in enumerate(spec["blocks"]):
        blocks.append(ParsedBlock(ordinal=ordinal, kind=kind, text=text, page=spec.get("page", 1), section=section))
        if kind == "heading":
            section = text
    tables = [ParsedTable(ordinal=i, rows=t["rows"], caption=t.get("caption"), page=t.get("page", 1),
                          section=t.get("section")) for i, t in enumerate(spec.get("tables", []))]
    char_count = sum(len(b.text) for b in blocks) + sum(len(c) for t in tables for r in t.rows for c in r)
    return ParsedDocument(document_type="pdf", sha256=spec.get("sha256", "synthetic" + "0" * 56), blocks=blocks,
                          tables=tables, parser="synthetic", char_count=char_count)


def load_cases(path: Path = EVAL_SET) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


# --- scoring one case -------------------------------------------------------------------------


def passage_matches(text: str, passage_type: str, expected: dict) -> bool:
    needles = [expected["contains"], *expected.get("accept", [])]
    if expected.get("passage_type") and passage_type != expected["passage_type"]:
        return False
    return any(n in text for n in needles)


@dataclass
class CaseOutcome:
    case_id: str
    category: str
    positive: bool
    top1: bool
    top5: bool
    accepted: bool          # positives: rank-1 correct AND passes threshold; negatives: nothing accepted
    outcome: str
    result: LocalizationResult

    @property
    def ok(self) -> bool:
        return self.accepted if self.positive else self.accepted


def run_case(case: dict) -> CaseOutcome:
    result = localize(build_document(case["document"]), build_target(case["target"]))
    expected = case["expected"]
    if expected is None:
        return CaseOutcome(case["id"], case["category"], False, False, False, result.top is None,
                           result.outcome, result)
    hits = [r for r in result.ranked if passage_matches(r.passage.text, r.passage.passage_type, expected)]
    top1 = bool(result.ranked) and passage_matches(result.ranked[0].passage.text, result.ranked[0].passage.passage_type, expected)
    return CaseOutcome(case["id"], case["category"], True, top1, bool(hits), top1 and result.top is not None,
                       result.outcome, result)


# --- metrics -----------------------------------------------------------------------------------


@dataclass
class Metrics:
    positives: int
    negatives: int
    top1: float
    top5: float
    accepted: float
    neg_precision: float
    false_accepts: int


def compute_metrics(outcomes: list[CaseOutcome]) -> Metrics:
    pos = [o for o in outcomes if o.positive]
    neg = [o for o in outcomes if not o.positive]
    frac = lambda xs, pred: (sum(1 for x in xs if pred(x)) / len(xs)) if xs else 0.0  # noqa: E731
    return Metrics(
        positives=len(pos), negatives=len(neg),
        top1=frac(pos, lambda o: o.top1), top5=frac(pos, lambda o: o.top5), accepted=frac(pos, lambda o: o.accepted),
        neg_precision=frac(neg, lambda o: o.accepted), false_accepts=sum(1 for o in neg if not o.accepted),
    )


def run_eval(path: Path = EVAL_SET) -> tuple[list[CaseOutcome], Metrics]:
    outcomes = [run_case(c) for c in load_cases(path)]
    return outcomes, compute_metrics(outcomes)


# --- CLI ---------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    outcomes, m = run_eval()
    print(f"{'case':40s} {'kind':4s} {'top1':5s} {'top5':5s} {'acc':5s} outcome")
    for o in outcomes:
        kind = "pos" if o.positive else "neg"
        mark = lambda b: "yes" if b else "-"  # noqa: E731
        print(f"{o.case_id:40s} {kind:4s} {mark(o.top1) if o.positive else 'n/a':5s} "
              f"{mark(o.top5) if o.positive else 'n/a':5s} {mark(o.accepted):5s} {o.outcome}")
        if args.verbose:
            for r in o.result.ranked[:3]:
                print(f"    #{r.rank} {r.group:10s} total={r.total:.2f} numeric={r.numeric_score:.1f} "
                      f"({r.numeric_match_kind}) ctx={r.context_score:.2f} pass={r.passes_threshold}")
                print(f"       {r.passage.text[:110]!r}")
                print(f"       {r.components}")
    print()
    print(f"positives={m.positives} negatives={m.negatives}")
    print(f"Top-1 accuracy        : {m.top1:.0%}")
    print(f"Top-5 accuracy        : {m.top5:.0%}")
    print(f"Top-1 accepted        : {m.accepted:.0%}   (rank-1 correct AND passes the evidence threshold)")
    print(f"No-evidence precision : {m.neg_precision:.0%}   ({m.false_accepts} false accept(s))")
    print(f"goals: top1>=70% {'met' if m.top1 >= 0.7 else 'NOT met'}; top5>=90% {'met' if m.top5 >= 0.9 else 'NOT met'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
