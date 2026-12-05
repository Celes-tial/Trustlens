# LLM integration: what the model does and what plain code decides

The model reads language. It never decides truth, never browses, never edits the claim, never invents a
citation, and never decides whether two sources are independent.

```
input -> claim selection -> SearchRouter -> sources -> fetch/parse -> quality.py -> localization
      -> [LLM: stance of one passage]  -> [LLM: copy scope phrases] -> compare_scope (plain code)
      -> source independence (provenance graph) -> deterministic verdict -> structured report
```

## Evidence boundary

`classify_evidence` only sends a passage to the model if it survived `quality.py` and localization
(`passes_threshold`, source status `localized`). The model sees the canonical claim text and one passage in an
untrusted `<passage>` fence. It does not see the search context, other sources, or the verdict.

## What the model returns (stance call)

`evidence_quote` (exact substring of the passage, at most 400 characters), `attributed_to`, `stance`
(`supports|contradicts|repeats|contextual|neutral`), `confidence`, `rationale`, `grounded_facts`.
Invalid JSON, an unknown stance, a quote that is not in the passage, or a label requested by an instruction
planted in the passage is rejected, repaired once (`LLM_MAX_ATTEMPTS`), then recorded as a typed failure.

## What the model returns (scope call, `LLM_SCOPE_ENABLED`)

`population`, `geography`, `time_scope`, up to four `qualifiers`: each copied from the text and verified as
an exact substring that is not inside an injected-instruction span. `pipeline/scope.py::compare_scope`
then produces typed `ScopeChange` records:

| kind | meaning |
| --- | --- |
| `POPULATION_CHANGED` | evidence is about a narrower or different group |
| `SAMPLE_GENERALIZED` | evidence describes respondents/participants, claim states it for everyone |
| `GEOGRAPHY_CHANGED` | worldwide claim vs one place, or a different place |
| `TIMEFRAME_CHANGED` | different period |
| `CAUSALITY_OVERSTATED` | claim says cause, evidence reports association |
| `QUALIFIER_DROPPED` | may/suggests/preliminary, up to N, estimated, average dropped by the claim |

A field missing on either side is not a change.

## Deterministic verdict (public labels)

First match wins (`pipeline/verdict.py`): scope or context change without clean independent support
(`CONTEXT_CHANGED`); independent support and independent contradiction (`INSUFFICIENT_EVIDENCE`, reason
`CONFLICTING_INDEPENDENT_EVIDENCE`); central figure mismatch (`FIGURE_MISMATCH`); independent contradiction
(`CONTRADICTED`); quote absent; only repeats; independence unknown (`INSUFFICIENT_EVIDENCE`); extra unmatched
number (`PARTIALLY_SUPPORTED`); independent support (`SUPPORTED`); anything else
(`INSUFFICIENT_EVIDENCE`). When the model is unreachable and nothing could be classified the reason is
`SEMANTIC_ANALYSIS_UNAVAILABLE`, and the report status is `partial`. Lack of evidence is never a false verdict.

Mapping to the four product states: SUPPORTED -> Supported; PARTIALLY_SUPPORTED, CONTEXT_CHANGED -> Partial;
CONTRADICTED, FIGURE_MISMATCH and conflicting-evidence INSUFFICIENT_EVIDENCE -> Conflicting;
other INSUFFICIENT_EVIDENCE -> Undefined. The public API keeps its six labels.

## Source language

`primary_source_status` is `likely_primary_source`, `earliest_recovered_source` or `source_not_confirmed`.
There is no "confirmed original source" value.

## Failure behaviour

Timeouts: after two consecutive timeouts the rest of that claim's passages are recorded as failures without a
call. Unreachable or missing model: instant typed failure, retrieval and sources stay in the report.
Metrics (`StanceAnalysisResult.metrics`, one `claim_llm` timing log line) are internal and not in the API.
