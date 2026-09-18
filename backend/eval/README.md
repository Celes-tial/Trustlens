# Extraction model evaluation

Selects the local Ollama model used for structured claim extraction. The
purpose of the model is **language extraction only** (population, phenomenon,
qualifier, verbatim statistic text). Numbers are normalized by `numbers.py`;
truth is never judged by the model.

## Files

```
eval/
  data/feasibility_claims.json   # VERBATIM copy of the frozen 20 claims. Never edit.
  extraction_ground_truth.json   # expected extraction fields, labeled BEFORE any run. Never tune.
  extract_eval.py                # runs 20 claims x N runs per model, scores, saves
  runs/                          # timestamped outputs; never overwritten
  MODEL_DECISION.md              # written by a human AFTER reviewing a run (see template below)
```

## Prerequisites (one-time, zero paid services)

```bash
# 1. Install Ollama: https://ollama.com/download   then make sure it is running
ollama serve
# 2. Pull both candidates (~5 GB each)
ollama pull qwen3:8b
ollama pull qwen2.5:7b-instruct
# 3. Sanity check the wrapper against the live server
uv run pytest -m live_llm -v
```

Hardware note: an 8B Q4 model needs roughly 5–6 GB of free RAM on CPU. On an
8 GB machine close other applications; expect tens of seconds per response.

## Run the experiment

```bash
uv run python eval/extract_eval.py --models qwen3:8b qwen2.5:7b-instruct --runs 3
```

Produces `eval/runs/<UTC-stamp>_<model>.json` (every raw response, every
attempt, latencies, machine info) and `eval/runs/<UTC-stamp>_summary.md`
(comparison table). Both models must run on the **same machine** for latency
and resource numbers to be comparable; the run file records the machine.

## Metric definitions

| Metric | Definition |
|---|---|
| JSON-valid rate | attempt-1 output parses as JSON |
| Schema-valid rate | attempt-1 output validates as `LLMClaimExtraction` (no grounding checks) |
| Final accepted | accepted within ≤ 2 attempts (schema + grounding + exactly one number) |
| Statistic accuracy | model's verbatim `statistic_text` normalizes to an accepted value |
| Numeric accuracy | the `NumericValue` that landed in the `Claim` matches value/kind/unit/comparator (reported with and without items flagged `numbers_engine_known_gap`) |
| Population / phenomenon accuracy | lenient containment vs. label + aliases |
| Qualifier accuracy | qualifier word matches, or the normalized comparator matches the expected one |
| Missing-field honesty | for fields the claim does not state, model returned `null` or a value literally present in the text |
| Consistency | all runs for a claim produce the identical structured tuple |
| Latency p50 / p95 | over all responses (60 per model at 3 runs) |

## Selection gate (priority order)

1. Schema/JSON reliability — **gate: schema-valid ≥ 95%**
2. Statistic + numeric accuracy
3. Population accuracy
4. Qualifier accuracy
5. Consistency
6. Latency
7. RAM

If both models fail the gate, do **not** move numeric reasoning into the LLM.
The wrapper already implements the fallback (`extraction_method="regex_fallback"`):
deterministic numbers from the text + LLM only for population/phenomenon/context.
Evaluate that path's rates (`regex_fallback_rate`) before choosing.

## MODEL_DECISION.md template

```
Selected local model: <name>
Pinned via: OLLAMA_MODEL=<name> in .env (config only; no Python file hard-codes it)
Date tested: <YYYY-MM-DD>   Machine: <cpu / ram / os>   Ollama: <version>
Dataset: eval/data/feasibility_claims.json x 3 runs; truth = eval/extraction_ground_truth.json v1.0
Run file(s): eval/runs/<stamp>_<model>.json
Why it won: <metrics, priority order>
Known weaknesses: <e.g. multi-statistic claims, qualifier recall>
```

## Status

No decision has been recorded yet: this machine had no Ollama installed, so the
experiment has not been executed. `OLLAMA_MODEL=qwen3:8b` in `.env.example` is
a **provisional default**, not a selection.
