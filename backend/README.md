# SourceRoot v1 — backend

Frozen contracts, strict reason codes, the deterministic numeric engine, and
structured claim extraction through a local Ollama model. No paid AI service is
required anywhere.

## Runtime

CPython **3.14.x** (normal, not free-threaded `3.14t`). Managed with `uv`.
LLM: local **Ollama** (`qwen3:8b` provisional default; see `eval/README.md`).

## Layout

```
backend/
  .python-version          # 3.14
  .env.example             # copy to .env; OPENAI_API_KEY may stay empty
  pyproject.toml
  sourceroot/
    contracts.py           # FROZEN data models
    reason_codes.py        # FROZEN, STRICT reason-code registry
    numbers.py             # FROZEN deterministic numeric engine (pure: no LLM/net/DB)
    config.py              # centralized settings (env -> Settings); only services read it
    services/
      llm.py               # OllamaClient — the ONLY place that speaks HTTP to a model
      prompts.py           # extraction prompt templates (one place, reviewable)
      extraction.py        # extract_claim(): LLM language fields + numbers.py -> Claim | ExtractionFailure
  tests/
    test_contracts.py, test_numbers.py, test_config.py, test_llm.py, test_extraction.py
    test_ground_truth.py   # eval labels are verbatim + consistent with numbers.py
    fakes.py               # FakeTransport: offline Ollama double
    adversarial_inputs.py  # ~40 curated adversarial cases
    conftest.py            # frozen acceptance constants (5/5, leases, p95)
    live/test_live_ollama.py   # opt-in: marker `live_llm`
  eval/
    data/feasibility_claims.json   # verbatim copy of the frozen 20 claims
    extraction_ground_truth.json   # expected extraction fields (labeled before any run)
    extract_eval.py                # 20 claims x 3 runs per model -> eval/runs/<stamp>_*.json
```

## Extraction architecture (do not invert this)

```
text ─► OllamaClient.chat_json (JSON-schema constrained, temperature 0)
     ─► LLMClaimExtraction   (Pydantic; language fields only — no numeric fields exist)
     ─► deterministic checks (statistic_text verbatim in text, exactly one number)
     ─► numbers.normalize_number  → NumericValue (value/unit/comparator)
     ─► Claim  |  ExtractionFailure(extraction_no_statistic | claim_not_checkable | extraction_failed)
```

Max 2 model calls (1 attempt + 1 structured repair). Infrastructure problems
(`LLMUnavailableError`, `LLMTimeoutError`, `LLMModelMissingError`) **raise** —
they are not extraction failures. The LLM never sees retrieved documents and
never judges truth.

## Setup & run (uv)

```bash
uv python install 3.14
uv python pin 3.14
uv sync
uv run pytest -v              # offline suite; live tests deselected
uv run pytest -m live_llm -v  # opt-in, needs `ollama serve` + pulled model
```

Model selection experiment: see `eval/README.md`.
