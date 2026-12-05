# TrustLens evaluation protocol (Phase 6)

Status: the harness is built and tested offline. The 150+ claim benchmark, the direct-model comparison and the
human annotation have NOT been run. See "What blocked the run" in the Phase 6 report. Nothing in this file is a
result.

## Labels

Four evaluation labels. Public API labels map to them in `eval/e2e/metrics.py::map_verdict`:

| API label | evaluation label |
| --- | --- |
| SUPPORTED | SUPPORTED |
| PARTIALLY_SUPPORTED, CONTEXT_CHANGED | PARTIAL |
| CONTRADICTED, FIGURE_MISMATCH | CONFLICTING |
| INSUFFICIENT_EVIDENCE with reason `CONFLICTING_INDEPENDENT_EVIDENCE` | CONFLICTING |
| INSUFFICIENT_EVIDENCE otherwise | UNDEFINED |
| no verdict (failed investigation) | NONE, counted as wrong, never dropped |

## Annotation guide (two raters, then adjudication)

Each rater sees the claim and the evidence TrustLens retrieved (exact quotes and links). A rater does NOT see the
TrustLens verdict, the direct-model answer, or the other rater's label. Label what the retrieved evidence supports.

* **SUPPORTED** - the material claim (figure, group, place, period, strength of wording) is supported by evidence
  whose scope matches the claim.
* **PARTIAL** - some material part is supported, but an important limitation or scope mismatch exists: a narrower
  group or place, a different period, association stated as cause, a dropped hedge ("may", "up to"), an extra figure
  that does not match.
* **CONFLICTING** - credible evidence materially contradicts the claim (different figure for the same metric,
  opposite finding), or credible independent sources disagree.
* **UNDEFINED** - insufficient grounded evidence, unresolved, or not recoverable. UNDEFINED is NOT "false". A claim
  nobody can find evidence for is UNDEFINED, not CONFLICTING.

Tie-breaks: if evidence supports part of the claim and contradicts another part, label PARTIAL. If the only
evidence is repeats of one source, label by that one source's content, not by how many copies exist. Difficult
examples go in the `notes` column and are listed in the report.

Procedure: `eval/e2e/annotation.py sheets` -> raters fill `label` independently -> `agree` (raw agreement, Cohen's
kappa, disagreeing ids) -> a third pass adjudicates only the disagreements -> `finalize` writes `gold.json`.
Both raters' sheets and the adjudication file are kept.

## Frozen configuration

`eval/e2e/freeze_config.py write` snapshots pipeline version, model identity (name, digest, quantization, Ollama
version), LLM parameters, prompt hashes (stance, scope, baseline), scope setting, claim gate, localization,
search, provenance and evidence limits, and hashes of the verdict rules and scope comparison. `check` fails if
anything differs. Changing a threshold after seeing labels is a new experiment with a new snapshot.

## Experiments

* **Main benchmark** - `eval/e2e/run_pipeline.py` over the claim file (>=150 claims, `gold_label` from
  `annotation.py finalize`), then `summarize.py metrics`.
* **RQ1 direct baseline** - `eval/e2e/direct_baseline.py`, same model, only the claim, frozen prompt
  (`direct-baseline-v1`). Flags (cites sources, cites statistics, confident, unsupported certainty, expresses
  uncertainty) are computed by code. Answers are never edited.
* **RQ3 independence** - humans label sources from real runs in `independence_labels.json`;
  `independence_eval.py` reports accuracy, precision, recall, F1, false positives (a repeat counted as
  independent) and mirrors counted as independent.
* **Scope cost** - run the same set with `--no-scope` and without, then `summarize.py scope-cost`.
* **Failure taxonomy** - `metrics.classify_failure`, earliest blocking stage first.

## Rules that keep the numbers honest

Failed investigations stay in every denominator. Undefined claims are never dropped. The sanity set's
`expected_category` is design intent and is refused as a gold label. Retrieval-only runs (no model) must not be
scored. Scripted-model tests are not model performance. Do not change the model during a benchmark.
