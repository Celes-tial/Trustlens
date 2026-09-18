"""Model-selection experiment: structured claim extraction on the 20 frozen claims.

    py eval/extract_eval.py --models qwen3:8b qwen2.5:7b-instruct --runs 3

For each model: 20 claims x N runs (default 3 -> 60 responses). Results are
written to eval/runs/<UTC-timestamp>_<model>.json plus a <timestamp>_summary.md;
files are timestamped so prior runs are never overwritten.

Metrics (see README for definitions) are computed against
eval/extraction_ground_truth.json, which was labeled BEFORE any run.
This script never modifies the frozen claims or the ground truth.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from sourceroot.config import Settings, load_settings  # noqa: E402
from sourceroot.contracts import Claim  # noqa: E402
from sourceroot.numbers import normalize_number  # noqa: E402
from sourceroot.services import (  # noqa: E402
    LLMError,
    LLMModelMissingError,
    LLMUnavailableError,
    OllamaClient,
    extract_claim_with_trace,
)

CLAIMS_PATH = BACKEND_ROOT / "eval" / "data" / "feasibility_claims.json"
TRUTH_PATH = BACKEND_ROOT / "eval" / "extraction_ground_truth.json"
RUNS_DIR = BACKEND_ROOT / "eval" / "runs"

SCHEMA_VALIDITY_GATE = 0.95

# --- text matching helpers ---------------------------------------------------

_PUNCT = re.compile(r"[^a-z0-9%\s]+")
_WS = re.compile(r"\s+")


def norm(s: str | None) -> str:
    if not s:
        return ""
    s = _PUNCT.sub(" ", s.lower())
    s = _WS.sub(" ", s).strip()
    return s[4:] if s.startswith("the ") else s


def lenient_match(model_value: str | None, truth: str | None, aliases: list[str]) -> bool:
    """Equal or containment (>= 4 chars) against the label or any alias."""
    if model_value is None:
        return truth is None
    m = norm(model_value)
    if len(m) < 3:
        return False
    for cand in [c for c in [truth, *aliases] if c]:
        c = norm(cand)
        if m == c or (len(m) >= 4 and (m in c or c in m)):
            return True
    return False


def grounded(value: str | None, text: str) -> bool:
    """A non-null field is 'honest' if it is literally present in the claim text."""
    return value is None or (norm(value) != "" and norm(value) in norm(text))


def numeric_matches(nv, truth_stat: dict[str, Any]) -> bool:
    return (
        nv is not None
        and math.isclose(nv.value, float(truth_stat["value"]), rel_tol=1e-9)
        and nv.kind == truth_stat["kind"]
        and nv.unit == truth_stat["unit"]
        and nv.comparator == truth_stat["comparator"]
    )


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, math.ceil(p / 100.0 * len(s)) - 1))
    return s[k]


# --- resources ---------------------------------------------------------------


def machine_info(client: OllamaClient) -> dict[str, Any]:
    info: dict[str, Any] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "python": platform.python_version(),
        "cpu_count": __import__("os").cpu_count(),
        "ram_gb": None,
        "ollama_version": None,
    }
    try:
        import psutil  # optional

        info["ram_gb"] = round(psutil.virtual_memory().total / 2**30, 1)
    except Exception:
        pass
    try:
        info["ollama_version"] = client.version()
    except LLMError:
        pass
    return info


# --- scoring -----------------------------------------------------------------


def score_response(rec: dict[str, Any], truth: dict[str, Any], text: str) -> dict[str, Any]:
    """Per-response booleans. `rec` is the serialized trace."""
    out = rec.get("llm_output") or {}
    is_claim = rec["result_type"] == "Claim"
    stat_text = out.get("statistic_text")
    nv = normalize_number(stat_text) if stat_text else None

    accepted_stats = truth["statistics"]
    statistic_ok = is_claim and nv is not None and any(
        math.isclose(nv.value, float(s["value"]), rel_tol=1e-9) for s in accepted_stats
    )
    # numeric accuracy uses the number that actually landed in the Claim (may be regex fallback)
    claim_num = rec.get("claim_number")
    numeric_ok = is_claim and claim_num is not None and any(
        math.isclose(claim_num["value"], float(s["value"]), rel_tol=1e-9)
        and claim_num["kind"] == s["kind"]
        and claim_num["unit"] == s["unit"]
        and claim_num["comparator"] == s["comparator"]
        for s in accepted_stats
    )

    population_ok = is_claim and lenient_match(out.get("population"), truth["population"], truth["population_aliases"])
    phenomenon_ok = is_claim and lenient_match(out.get("phenomenon"), truth["phenomenon"], truth["phenomenon_aliases"])

    truth_q = truth["qualifier"]
    model_q = out.get("qualifier")
    if truth_q is None:
        qualifier_ok = is_claim and (model_q is None or norm(model_q) in {norm(a) for a in truth["qualifier_aliases"]}
                                     or (claim_num is not None and claim_num["comparator"] == "eq"))
    else:
        expected_comp = accepted_stats[0]["comparator"]
        qualifier_ok = is_claim and (
            lenient_match(model_q, truth_q, truth["qualifier_aliases"])
            or (claim_num is not None and claim_num["comparator"] == expected_comp)
        )

    honesty_fields = [f for f in ("population", "geography", "time_period") if truth[f] is None]
    honest = [grounded(out.get(f), text) for f in honesty_fields]

    return {
        "statistic_ok": statistic_ok,
        "numeric_ok": numeric_ok,
        "population_ok": population_ok,
        "phenomenon_ok": phenomenon_ok,
        "qualifier_ok": qualifier_ok,
        "honesty_checks": len(honest),
        "honesty_passed": sum(honest),
    }


def consistency_key(rec: dict[str, Any]) -> tuple:
    out = rec.get("llm_output") or {}
    return tuple(norm(out.get(k)) for k in
                 ("statistic_text", "population", "phenomenon", "qualifier", "geography", "time_period")) + (
        rec["result_type"], rec.get("reason_code"))


def aggregate(records: list[dict[str, Any]], truth_by_id: dict[str, Any], text_by_id: dict[str, str]) -> dict[str, Any]:
    n = len(records)
    if n == 0:
        return {"responses": 0}

    json_valid = sum(1 for r in records if r["attempt1_json_valid"])
    schema_valid = sum(1 for r in records if r["attempt1_schema_valid"])
    final_ok = sum(1 for r in records if r["final_accepted"])

    scores = [score_response(r, truth_by_id[r["claim_id"]], text_by_id[r["claim_id"]]) for r in records]
    gap_ids = {cid for cid, t in truth_by_id.items() if t.get("numbers_engine_known_gap")}
    no_gap = [(r, s) for r, s in zip(records, scores) if r["claim_id"] not in gap_ids]

    by_claim: dict[str, list[tuple]] = defaultdict(list)
    for r in records:
        by_claim[r["claim_id"]].append(consistency_key(r))
    consistent = sum(1 for keys in by_claim.values() if len(set(keys)) == 1)

    lat1 = [r["attempt1_latency_ms"] for r in records]
    lat_total = [r["total_latency_ms"] for r in records]
    honesty_checks = sum(s["honesty_checks"] for s in scores)
    honesty_passed = sum(s["honesty_passed"] for s in scores)

    def rate(key: str, pairs=None) -> float:
        pool = scores if pairs is None else [s for _, s in pairs]
        return sum(1 for s in pool if s[key]) / len(pool) if pool else float("nan")

    return {
        "responses": n,
        "claims": len(by_claim),
        "json_valid_rate": json_valid / n,
        "schema_valid_rate": schema_valid / n,
        "final_accepted_rate": final_ok / n,
        "repair_used_rate": sum(1 for r in records if r["attempts_used"] > 1) / n,
        "regex_fallback_rate": sum(1 for r in records if r.get("extraction_method") == "regex_fallback") / n,
        "statistic_accuracy": rate("statistic_ok"),
        "numeric_accuracy": rate("numeric_ok"),
        "numeric_accuracy_excluding_known_engine_gaps": rate("numeric_ok", no_gap),
        "population_accuracy": rate("population_ok"),
        "phenomenon_accuracy": rate("phenomenon_ok"),
        "qualifier_accuracy": rate("qualifier_ok"),
        "missing_field_honesty": honesty_passed / honesty_checks if honesty_checks else float("nan"),
        "consistency_rate": consistent / len(by_claim),
        "latency_ms": {
            "attempt1_p50": percentile(lat1, 50), "attempt1_p95": percentile(lat1, 95),
            "total_p50": percentile(lat_total, 50), "total_p95": percentile(lat_total, 95),
            "mean_total": sum(lat_total) / n,
        },
        "passes_schema_gate": (schema_valid / n) >= SCHEMA_VALIDITY_GATE,
    }


# --- running -----------------------------------------------------------------


def serialize_trace(claim_id: str, run: int, trace) -> dict[str, Any]:
    result = trace.result
    first = trace.attempts[0] if trace.attempts else None
    rec: dict[str, Any] = {
        "claim_id": claim_id,
        "run": run,
        "model": trace.model,
        "attempts_used": trace.attempts_used,
        "attempt1_json_valid": bool(first) and not (first.error or "").startswith("invalid JSON") and not (first.error or "").startswith("JSON must"),
        "attempt1_schema_valid": bool(first) and (first.accepted or not (first.error or "").startswith(("invalid JSON", "JSON must", "schema violation"))),
        "final_accepted": bool(trace.attempts) and trace.attempts[-1].accepted,
        "attempt1_latency_ms": first.latency_ms if first else None,
        "total_latency_ms": trace.total_latency_ms,
        "attempts": [a.__dict__ for a in trace.attempts],
        "llm_output": trace.llm_output.model_dump() if trace.llm_output else None,
        "result_type": type(result).__name__,
    }
    if isinstance(result, Claim):
        rec["extraction_method"] = result.extraction_method
        rec["claim_number"] = result.target.number.model_dump()
        rec["claim_target"] = result.target.model_dump()
    else:
        rec["reason_code"] = result.reason_code
        rec["detail"] = result.detail
    return rec


def run_model(model: str, claims: list[dict[str, Any]], runs: int, base_settings: Settings) -> dict[str, Any]:
    settings = Settings(**{**base_settings.__dict__, "ollama_model": model})
    client = OllamaClient(settings=settings)
    try:
        client.ensure_model_available()
    except LLMModelMissingError as exc:
        print(f"  SKIP {model}: {exc}")
        return {"model": model, "status": "not_run", "reason": str(exc)}

    records: list[dict[str, Any]] = []
    for run in range(1, runs + 1):
        for claim in claims:
            trace = extract_claim_with_trace(claim["claim_text"], client)
            rec = serialize_trace(claim["id"], run, trace)
            records.append(rec)
            print(f"  [{model}] run {run} {claim['id']} -> {rec['result_type']}"
                  f"{'' if rec['result_type']=='Claim' else ' ('+str(rec.get('reason_code'))+')'}"
                  f"  {rec['total_latency_ms']:.0f} ms  attempts={rec['attempts_used']}")
    return {"model": model, "status": "completed", "settings": settings.__dict__, "records": records}


def markdown_table(summaries: dict[str, dict[str, Any]]) -> str:
    models = list(summaries)
    rows = [
        ("Responses", "responses", "{:d}"),
        ("JSON-valid rate", "json_valid_rate", "{:.1%}"),
        ("Schema-valid rate", "schema_valid_rate", "{:.1%}"),
        ("Final accepted (<=2 attempts)", "final_accepted_rate", "{:.1%}"),
        ("Statistic accuracy", "statistic_accuracy", "{:.1%}"),
        ("Numeric accuracy", "numeric_accuracy", "{:.1%}"),
        ("Numeric accuracy (excl. known engine gaps)", "numeric_accuracy_excluding_known_engine_gaps", "{:.1%}"),
        ("Population accuracy", "population_accuracy", "{:.1%}"),
        ("Phenomenon accuracy", "phenomenon_accuracy", "{:.1%}"),
        ("Qualifier accuracy", "qualifier_accuracy", "{:.1%}"),
        ("Missing-field honesty", "missing_field_honesty", "{:.1%}"),
        ("Consistency (3 runs identical)", "consistency_rate", "{:.1%}"),
        ("Repair attempt used", "repair_used_rate", "{:.1%}"),
        ("Regex fallback used", "regex_fallback_rate", "{:.1%}"),
    ]
    lines = ["| Metric | " + " | ".join(models) + " |", "|---|" + "---|" * len(models)]
    for label, key, fmt in rows:
        cells = []
        for m in models:
            s = summaries[m]
            v = s.get(key)
            cells.append("n/a" if v is None or s.get("responses", 0) == 0 or (isinstance(v, float) and math.isnan(v)) else fmt.format(v))
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    for label, key in (("Median latency (total)", "total_p50"), ("p95 latency (total)", "total_p95")):
        cells = []
        for m in models:
            lat = summaries[m].get("latency_ms") or {}
            v = lat.get(key)
            cells.append("n/a" if v is None else f"{v/1000:.1f} s")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["qwen3:8b", "qwen2.5:7b-instruct"])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--claims", type=Path, default=CLAIMS_PATH)
    ap.add_argument("--truth", type=Path, default=TRUTH_PATH)
    ap.add_argument("--out", type=Path, default=RUNS_DIR)
    ap.add_argument("--limit", type=int, default=None, help="debug: only the first N claims")
    args = ap.parse_args()

    claims = json.loads(args.claims.read_text(encoding="utf-8"))["claims"]
    truth = json.loads(args.truth.read_text(encoding="utf-8"))["claims"]
    if args.limit:
        claims = claims[: args.limit]
    truth_by_id = {t["id"]: t for t in truth}
    text_by_id = {c["id"]: c["claim_text"] for c in claims}
    missing = [c["id"] for c in claims if c["id"] not in truth_by_id]
    if missing:
        print(f"ERROR: ground truth missing for {missing}", file=sys.stderr)
        return 2

    base_settings = load_settings()
    probe = OllamaClient(settings=base_settings)
    try:
        installed = probe.list_models()
    except LLMUnavailableError as exc:
        print(f"ERROR (infrastructure): {exc}", file=sys.stderr)
        return 2
    print(f"Ollama reachable at {base_settings.ollama_base_url}; installed: {installed}")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.out.mkdir(parents=True, exist_ok=True)
    resources = machine_info(probe)
    summaries: dict[str, dict[str, Any]] = {}

    for model in args.models:
        print(f"\n=== {model}: {len(claims)} claims x {args.runs} runs ===")
        result = run_model(model, claims, args.runs, base_settings)
        summary = aggregate(result.get("records", []), truth_by_id, text_by_id) if result["status"] == "completed" else {"responses": 0, "status": result["status"], "reason": result.get("reason")}
        summaries[model] = summary
        payload = {
            "experiment": "SourceRoot v1 structured claim extraction — model selection",
            "timestamp_utc": stamp,
            "dataset": str(args.claims.relative_to(BACKEND_ROOT)) if args.claims.is_relative_to(BACKEND_ROOT) else str(args.claims),
            "ground_truth": str(args.truth.relative_to(BACKEND_ROOT)) if args.truth.is_relative_to(BACKEND_ROOT) else str(args.truth),
            "runs_per_claim": args.runs,
            "resources": resources,
            "schema_validity_gate": SCHEMA_VALIDITY_GATE,
            **result,
            "summary": summary,
        }
        path = args.out / f"{stamp}_{re.sub(r'[^A-Za-z0-9._-]+', '_', model)}.json"
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        print(f"  saved {path.relative_to(BACKEND_ROOT)}")

    table = markdown_table(summaries)
    md = (f"# Extraction model experiment — {stamp}\n\n"
          f"Dataset: 20 frozen claims x {args.runs} runs per model. Machine: {resources['platform']}, "
          f"RAM: {resources['ram_gb']} GB, CPU: {resources['processor']}, Ollama {resources['ollama_version']}.\n\n"
          f"{table}\n\n"
          f"Schema-validity gate: >= {SCHEMA_VALIDITY_GATE:.0%}. "
          + ", ".join(f"{m}: {'PASS' if s.get('passes_schema_gate') else ('not run' if s.get('responses',0)==0 else 'FAIL')}" for m, s in summaries.items())
          + "\n\nModel selection is recorded in eval/MODEL_DECISION.md after human review of this table.\n")
    md_path = args.out / f"{stamp}_summary.md"
    md_path.write_text(md, encoding="utf-8")
    print("\n" + table)
    print(f"\nsaved {md_path.relative_to(BACKEND_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
