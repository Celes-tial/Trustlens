# Performance and evidence quality

This describes the adaptive evidence analysis and the shared public artifact cache. Nothing here changes the public
API, the verdict rules, or authentication. The previous behavior is still available:
`ADAPTIVE_ANALYSIS_ENABLED=false` runs the old loop, `ARTIFACT_CACHE_ENABLED=false` turns the cache off.

## The pipeline

```
claim -> signature -> two-sided search (claim-specific + figure-free) -> candidates
      -> role + accessibility -> fetch (a bounded window ahead of reading) -> parse -> quality gate
      -> localize (numeric, or semantic for a claim with no number) -> rank passages
      -> stance for the best passage of the best independent source -> enough? (A / B / C) -> no: next passage
      -> scope only when plain checks find a difference -> independence / provenance -> deterministic verdict
```

The model only reads (a stance with a verified quote, a scope copied verbatim). Everything that decides is plain
code: ranking, sufficiency, independence, the verdict.

## Early-stop rules (`pipeline/sufficiency.py`)

Evaluated after every stance. A row is *clean* when it supports or contradicts, has a verified quote, is not
low-confidence, shows no scope change and no attribution wording.

| Rule | Stops when |
| --- | --- |
| A `A_primary_support` | an independent, strong primary-class source (PRIMARY, OFFICIAL, ORIGINAL_RESEARCH, DATASET) states the claim cleanly and nothing read contradicts it |
| B `B_independent_agreement` | two credible sources from different origin clusters state it cleanly and nothing contradicts |
| C `C_primary_contradiction` | an independent primary-class source contradicts it cleanly and no primary-class source supports it |

Never enough: one weak secondary source, a blog, a source of unknown independence, a mirror or repost, a changed
scope, low confidence. A PRIMARY role that rests only on "an organisation's domain with a report-shaped URL" is
credible (rule B) but not strong enough to stop alone (rules A and C).

Reading continues while anything unread could overturn the outcome: another primary-class source among those
selected, the source only a figure-free query found (the *challenge* source), or a localized passage with a
different figure for the same metric. Unread sources and passages are listed as skipped (`not_needed:<rule>`),
never dropped.

## Budgets

`LLM_MAX_STANCE_CALLS_PER_CLAIM` (default 8) and `LLM_MAX_SCOPE_CALLS_PER_CLAIM` (default 4). A call over the limit
is refused before it reaches the model; the passage is recorded as skipped with `LLM_CALL_BUDGET_REACHED`, and
`budget_reached` is set. The verdict stays conservative: a SUPPORTED or PARTIALLY_SUPPORTED verdict reached with
unread evidence is lowered to INSUFFICIENT_EVIDENCE (`rule_trace` carries `BUDGET_GUARD`). A contradiction verdict
is kept.

## Conditional scope (`pipeline/scope_gate.py`)

The scope model call runs only when a deterministic signal says the passage may differ from the claim in
population, geography or time frame, or does not state what the claim states. Wording changes (causal, hedge,
bound, estimate, attribution) never needed the model and are still found by `compare_scope`. Skipped passages carry
`scope_skipped_reason`: `no_claim_scope`, `scope_consistent`, `scope_disabled`, `scope_model_unavailable`,
`LLM_CALL_BUDGET_REACHED`.

## Source roles and accessibility (`pipeline/source_role.py`)

A role is read from objective signals (host shape, URL path, document type, provenance edges, attribution wording).
There is no list of trusted domains. A role is a description, not a truth label; a `.gov` news item is not OFFICIAL.
Accessibility (open PDF, repository, ordinary page, DOI redirect only, a domain that keeps refusing us) changes
only the fetch order.

## Caches (`cache/artifacts.py`, `cache/wrappers.py`)

| Namespace | Key | Lives |
| --- | --- | --- |
| search | provider, normalized query, limit, relevant provider settings | by freshness class; empty answers at most 30 min; failures never |
| fetch | canonical URL | by freshness class; a refused or missing URL 30 min; bytes stay in the content-addressed BlobStore |
| parse | SHA-256 of the bytes + parser code fingerprint | 30 days |
| localization | claim target + search context + bytes hash + localizer code fingerprint | 30 days |
| stance | claim signature + passage text + provenance notes + model name/digest/params + prompt version | 30 days |
| scope | text + kind + model identity + prompt version | 30 days |
| access | domain | 1 day (ordering only) |

A hit never skips a check: a cached fetch is re-validated (scheme, host literal, credentials) and needs its blob; a
cached stance is re-checked against the passage (quote verification) every time; a model whose digest cannot be read
has no identity and nothing is cached for it. Any read or write error is a miss.

Freshness (`pipeline/claim_signature.py::freshness_class`): `dynamic` (death tolls, current officeholders, prices)
reuses search and fetch for 30 minutes; `standard` 6 hours; `stable` (research findings) 7 days; `historical` 30
days. A final conclusion is never taken from a cache.

## Cross-user reuse and privacy

The cache holds public work products only, keyed by hashes of public inputs (a query, a URL, document bytes, claim
wording, passage text). No key or value carries a user id, investigation id, filename or upload. User B submitting
an equivalent claim after user A gets separate investigation ids and ownership, and reuses A's searches, fetched
pages, parsed text, passages, stance and scope answers. The user-owned result cache (`cache/fingerprint.py`) is
unchanged and still owner-scoped. The runner's `input_fetcher` (what a user submits) is never wrapped by the cache,
so a private link or upload is read fresh every time and nothing about it enters the shared store.

Claim signatures are conservative: "500 children" is not "500 people"; a different figure, place, period, polarity
or hedge is a different claim. An incomplete signature is never reused for a stance.

## Metrics (internal)

`ClaimInvestigation.stance.perf` (`AnalysisMetrics`) is stored with the investigation and logged as `claim_perf`.
It is not part of any public response. Fields: cache hits per namespace, `stance_calls`, `scope_calls`,
`stance_calls_saved`, `scope_calls_saved`, `evidence_passages_considered`, `evidence_passages_sent_to_llm`,
`early_stop_reason`, `source_chains_examined`, `provenance_depth_used`, and `total_ms`, `search_ms`, `fetch_ms`,
`parse_ms`, `localization_ms`, `llm_stance_ms`, `llm_scope_ms`, `provenance_ms`.

## Benchmark

`py -3.14 eval/perf_benchmark.py` runs eight scenarios through the real runner, legacy versus adaptive. It is
synthetic: a scripted model and a fake network. Counts are exact for those scenarios; the "modeled" time is
arithmetic over assumed unit costs, not a measurement. It cannot say how a real model would label a passage.
