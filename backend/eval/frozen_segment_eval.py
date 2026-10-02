"""Count how the deterministic segmenter labels the frozen feasibility claims.

This does not invent expected verdicts. The frozen file withholds source and
verdict labels on purpose. Retrieval recall is not computed here.

    py -3.14 eval/frozen_segment_eval.py
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sourceroot.claims import DeterministicClaimSegmenter  # noqa: E402

CLAIMS = BACKEND / "eval" / "data" / "feasibility_claims.json"
OUT = BACKEND / "eval" / "runs" / "frozen_segment_counts.json"


def main() -> None:
    payload = json.loads(CLAIMS.read_text(encoding="utf-8"))
    segmenter = DeterministicClaimSegmenter()
    rows = []
    types: Counter[str] = Counter()
    for claim in payload["claims"]:
        found = segmenter.segment(claim["claim_text"])
        labels = [item.claim_type for item in found]
        types.update(labels)
        rows.append({"id": claim["id"], "claim_types": labels, "count": len(found)})
    summary = {
        "dataset": payload["dataset"],
        "version": payload["version"],
        "claim_count": len(rows),
        "segmented_count": sum(1 for row in rows if row["count"]),
        "type_counts": dict(types),
        "rows": rows,
        "not_measured": [
            "retrieval Recall@k: the frozen set withholds expected sources",
            "stance accuracy: no frozen stance labels in this file",
            "verdict accuracy: no frozen verdict labels in this file",
            "direct LLM baseline: Ollama was not running for this run",
        ],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({key: summary[key] for key in ("claim_count", "segmented_count", "type_counts")}, indent=2))


if __name__ == "__main__":
    main()
