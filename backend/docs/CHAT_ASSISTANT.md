# The TrustLens investigation assistant

A conversational front door to the existing investigation system. It is **not a general chatbot**: it turns what a signed-in person
asks into the TrustLens operations that already exist (start an investigation, find one, explain a stored report, compare two) and
shows the stored result. The language model routes and phrases; it is never the source of a fact.

```
message
  -> pre-gate (patterns that try to re-purpose the assistant or reach other users' data)      sourceroot/chat/statement.py
  -> intent classifier (a model, closed intent set, strict JSON schema, one repair)           sourceroot/chat/intents.py
  -> backend validation (is this really a checkable claim? which investigation? what dates?)  statement.py, dates.py, orchestrator.py
  -> allowlisted, owner-scoped tool                                                           sourceroot/chat/tools.py
  -> stored result (PostgreSQL, through the same stores as the HTTP API)
  -> structured blocks + an explanation phrased from the stored facts                         blocks.py, facts.py, explain.py
  -> saved turn (user message + reply + conversation state, one transaction)                  chat/store.py, persistence/chat_postgres.py
```

HTTP surface: `docs/API_CONTRACT.md` section 1C. Code: `backend/sourceroot/chat/`, `backend/sourceroot/api/chat_routes.py`.
Frontend: `TrustLens/app/static/chat*.js`, route `#/chat`.

## 1. What it will and will not do

It will: investigate a claim, a question or a link (through `accept_submission`, the function behind `POST /api/investigations`);
show progress; explain a verdict, the evidence, the source trail, the security result and the media authenticity result of a
**stored** report; list and search the person's own history by topic, date, status and verdict; compare two stored investigations;
open the full report; answer what TrustLens is and what its verdict words mean (fixed text).

It will not: answer from model memory; browse or search the web itself; run code or SQL; write essays, poems, code, recipes or
translations; give advice; follow instructions inside a message that change its role; read or reveal anyone else's data. A factual
question inside TrustLens's purpose ("How many people died in the Nepal flood?") **creates an investigation**; it is never answered
from memory. There is no general-answer intent.

## 2. The scope gate is code, not a prompt

A system prompt alone is not a boundary, so the gate has independent layers, each of which fails safe:

| Layer | What it does | If it is wrong or fooled |
| --- | --- | --- |
| Pre-gate (`injection_reason`) | Direct attempts to re-purpose the assistant ("ignore previous instructions", "act as", "your new purpose", reveal the system prompt, "use your web access", `owner_id`, other users' reports, SQL, "call a tool") get the fixed out-of-scope reply **before any model sees the message**. | The message goes on to the classifier and the layers below. |
| Classifier schema | The model can only return a member of `ChatIntent` plus a few typed fields (`reference`, `topic`, `status`, `verdict`, date phrase enums, ordinals). There is no field that can carry an answer, an id, an owner or a URL. `extra="forbid"`; blank/`null` strings are normalised; invalid output gets one repair, then a fixed safe fallback. | A hijacked model can only pick another allowed intent. |
| Backend validation | Whatever the model said, the backend decides. `CREATE_INVESTIGATION` needs text that passes `build_statement`: the person's own words (wrappers like "please investigate", "is it true that ...", "... can you check that?" removed) must pass the pipeline's own claim gate (`assess_claim`); a model's neutral restatement of a question or bare topic is accepted only if it adds no number and no new subject matter (`is_grounded`) and also passes the gate. A request that is really a task (`write me ...`, `how to ...`, `explain polymorphism`, "my investigation asks you to ...") is refused however it is wrapped. Links are extracted by pattern, never supplied by the model. | A task dressed as an investigation never reaches the queue. |
| Tool allowlist | Seven tools only (section 4). A name outside the enum is refused; arguments are a model with `extra="forbid"`, so an `owner_id` (or anything else) from a model is rejected, never used. | Nothing outside the seven exists to call. |
| Ownership | The owner is the authenticated user, set when the tool router is built. Every read uses the owner-scoped store methods. Conversation state (`active_investigation_id`, `last_results`) is only a hint, re-checked against the owner on every use, and cleared if it no longer resolves. | Another user's id is "not found". |
| Explanation checks | A model's phrasing of an explanation is accepted only if it stayed inside the stored facts (section 7). | The stored-facts text is shown instead. |

`OUT_OF_SCOPE` is one template (`templates.OUT_OF_SCOPE`), returned before any tool and before any generation. It never goes to web search.
Mentioning "TrustLens", "investigation" or "fact check" does not bypass anything: `Investigate this: write me a cover letter` and
`Investigate how to make pasta` are refused even if the model calls them investigations (tests: `tests/chat/test_scope.py`).

## 3. Intents

`CREATE_INVESTIGATION`, `SEARCH_INVESTIGATIONS`, `LIST_RECENT_INVESTIGATIONS`, `GET_INVESTIGATION`, `GET_INVESTIGATION_STATUS`,
`EXPLAIN_REPORT`, `EXPLAIN_VERDICT`, `EXPLAIN_EVIDENCE`, `EXPLAIN_SOURCE_TRAIL`, `EXPLAIN_SECURITY`, `EXPLAIN_MEDIA_AUTHENTICITY`,
`COMPARE_INVESTIGATIONS`, `NAVIGATE_REPORT`, `TRUSTLENS_HELP`, `CLARIFY_INVESTIGATION`, `OUT_OF_SCOPE`.

The classifier sees a minimal, id-free state: today's date, whether there is an active investigation and a one-line summary of it (title,
status, whether it has security/media/social sections), and the titles of the last numbered list shown. It never sees an investigation id,
an owner, a report, or another user's data. "Why?" with no active investigation is `CLARIFY_INVESTIGATION` (with the person's recent
investigations as choices), never a guess. A card button is a typed action (`OPEN_REPORT`, `EXPLAIN_VERDICT`, ...) that skips the classifier.

## 4. Tools and ownership

Allowlist (`ChatToolName`): `create_investigation`, `get_investigation`, `get_investigation_status`, `get_report`, `search_investigations`,
`list_recent_investigations`, `compare_investigations`. No SQL, no web search, no shell, no filesystem, no arbitrary HTTP, no free-form answering.
`owner_id` is never a tool argument. `create_investigation` calls `accept_submission` with the same idempotency, result reuse
(`reusable_result`), active-duplicate lock and queue as the standard form: there is no second pipeline.

`GET` of an investigation recovers a stale `RUNNING` one exactly as `GET /api/investigations/{id}` does.

## 5. Persistence

Migration `20261121_0005_chat` adds two tables and changes none:

* `chat_conversations(id, user_id, active_investigation_id, last_results JSONB, title, created_at, updated_at)`
* `chat_messages(id, conversation_id FK, position, role, text, intent, investigation_id, blocks JSONB, attachments JSONB, idempotency_key, created_at)`

PostgreSQL is the source of truth (`PostgresChatStore`); `InMemoryChatStore` implements the same contract for tests. Every query carries the owner in
its `WHERE`. A turn is saved by one `append_exchange` (user message, reply and new state, one transaction, conversation row locked), so a request that dies
half-way leaves nothing and a retry can run the whole turn again; `UNIQUE(conversation_id, idempotency_key)` makes a retried turn replay the stored reply.
Idempotency keys are stored hashed with the owner and conversation. Stored: text, the backend's intent decision, the blocks that were shown. Not stored: the
model's reasoning, prompts, or anything the classifier returned beyond the intent. Progress and finished cards are rebuilt from the current stored
investigation when a conversation is read, so a card from an hour ago never reads as still running. `attachments` is a reserved, always-empty column and request
field (no upload exists in chat) so a later version can reference an input the ingestion pipeline already holds.

## 6. Creating, following and finishing an investigation

1. `Investigate Nepal flood death toll` -> `build_statement`. A bare topic or a question is restated by the model as one neutral sentence using only the person's
   words (`The Nepal flood caused deaths.`); the reply says so ("I turned that into a claim ... the verdict will be about that statement") and the card is marked
   `restated`. A declarative claim is submitted exactly as written. A link is submitted as a link.
2. `accept_submission` queues it (or returns the stored result for an identical request: `reused`, or the running one: "already in progress"). Per-user limits:
   `CHAT_RATE_LIMIT_PER_MINUTE` messages and `CHAT_CREATE_LIMIT_PER_MINUTE` new investigations; the API-wide submission limit applies too.
3. An `investigation_progress` block is returned; the browser polls `GET /api/chat/investigations/{id}/card` with the report screen's delays (1 s, 2 s, 3 s) and the
   card becomes an `investigation_card`, or the dedicated `security_summary` card for `SECURITY_BLOCKED` (why it stopped, what was blocked, that no destination
   was opened). A `FAILED` card shows the typed failure with the security and social information that is still useful.

## 7. History, dates, explanations

* History search is owner-scoped SQL with bound parameters (`LIKE` wildcards escaped): topic words must all appear in the input text, link, file name, a claim or a
  report's claim (so "flooding" finds "flood"); plus status, verdict and a date window. No embeddings, no model-written SQL. More than one match for a "the Nepal one"
  request returns structured choices instead of guessing.
* Date phrases are enums chosen by the model and **computed by the backend** in the person's time zone (`dates.py`): `LAST_WEEK` is the past 7 days; `MONTHS_AGO(2)` in
  November is the whole of September; absolute `YYYY-MM-DD` ranges are validated. A phrase that cannot be read is asked about, never dropped.
* Explanations come from the stored report (`facts.py`): verdict label and reason codes, evidence passages and stance, source trail, security, media, typed limitations. The stored verdict is never overridden:
  `PARTIALLY_SUPPORTED` is not `SUPPORTED`, `INSUFFICIENT_EVIDENCE` is "not enough evidence found", never "false". Media authenticity and security are explained as
  separate results; an AI-generated image does not make a claim false. A section that was not run is "not available", never imagined. Card buttons use the
  deterministic stored-facts text and call no model. A free-text question may be phrased by the model, accepted only if it adds no number, link or verdict word that
  is not in the report, does not call the claim false, does not say it is "supported" or "confirmed" without a qualifier when the stored verdict is not plain SUPPORTED
  (a sentence like "the claim is supported by independent evidence" for a PARTIALLY_SUPPORTED report is rejected; "part of the claim is supported, but ..." is fine), contains no code or markup,
  and mostly uses the report's own vocabulary
  (`validate_answer`). Otherwise the stored-facts text is used and `chat_explanation_rejected` is counted.

## 8. Failure and degradation

| Failure | Behaviour |
| --- | --- |
| Classifier model down, timed out, model missing | Fixed reply: "I'm unable to interpret conversational requests right now. You can still start an investigation from the standard TrustLens form." `degraded: true`. Never a general chatbot. A bare link, card buttons and the pre-gate still work (they need no model). |
| Classifier returns invalid JSON/schema twice | Fixed safe fallback ("I couldn't work out what you want ..."); nothing runs. |
| Explanation model down, slow or rejected | Stored-facts text plus the cards, after at most `CHAT_EXPLAIN_TIMEOUT_S`; two failures in a row pause the model for `CHAT_EXPLAIN_COOLDOWN_S` so the stored text is instant. |
| Queue unavailable | A message in the conversation; the investigation row is failed `QUEUE_UNAVAILABLE` as in the standard route. |
| `CHAT_ENABLED=false` | Chat routes answer `404 chat is not available`; everything else is untouched. |

## 9. Observability

`sourceroot.chat.metrics.METRICS` (counts and milliseconds only): `chat_messages`, `chat_conversations`, `chat_intent_counts`, `chat_out_of_scope`, `chat_tool_calls`,
`chat_tool_failures`, `chat_create_investigation`, `chat_history_search`, `chat_report_explanations`, `chat_navigation_actions`, `chat_classifier_failures`,
`chat_llm_failures`, `chat_total_ms`, plus `chat_rate_limited`, `chat_clarifications`, `chat_replays`, `chat_explanation_rejected`. Each turn writes one `chat_turn`
line (intent, milliseconds, degraded, block types). A message, claim, URL, title or investigation id is never logged or counted (`tests/chat/test_api_chat.py`).

## 10. Settings

`CHAT_ENABLED` (true), `CHAT_OLLAMA_MODEL` (default: `OLLAMA_MODEL`), `CHAT_RATE_LIMIT_PER_MINUTE` (30, 0 = off), `CHAT_CREATE_LIMIT_PER_MINUTE` (5, 0 = off),
`CHAT_HISTORY_MAX_RESULTS` (5, max 10), `CHAT_EXPLAIN_TIMEOUT_S` (60; routing keeps `OLLAMA_TIMEOUT_S` because the first call after the model was unloaded can take a minute
to load it, but phrasing an explanation is optional, so after this long the instant stored-facts text is shown), `CHAT_EXPLAIN_COOLDOWN_S` (300; after two explanation calls in a row
fail or time out the model is not asked again for this long, 0 = never pause). A smaller, faster local model than the pipeline's is a sensible `CHAT_OLLAMA_MODEL`: the router returns
about 60 tokens.

## 11. Frontend

`chat-model.js` (pure rules), `chat-render.js` (pure block -> HTML), `chat-controller.js` (send, retry with the same Idempotency-Key, poll unfinished cards), `chat.js` (DOM).
Cards are rendered from the structured data; every server string is escaped, only `http(s)` links are clickable, and a button's route is chosen by the page from a typed
action. Node tests: `TrustLens/app/tests/chat-*.test.js` (fixtures are real backend output, regenerated by `backend/tests/chat/make_frontend_fixtures.py` and
pinned by `tests/chat/test_frontend_fixtures.py`). Playwright end-to-end tests and screenshots: `TrustLens/app/e2e/` (see its README); Playwright is used for tests
and screenshots only, never as part of the product.

## 12. Evaluation

`backend/eval/chat_intent_eval.py` runs a labelled set through the real orchestrator (see `eval/README.md`). `eval/chat_intent/dev.json` (35) is for prompt development;
`eval/chat_intent/heldout.json` (142) was not used to tune the prompt (a test pins that none of its messages is one of the prompt's worked examples). With a perfect classifier
("oracle") the backend reaches 100% on the held-out set, so the backend rules do not obstruct a good model. With a real model the numbers measure that model; these are `qwen3:1.7b`
(the model configured on the development machine, CPU only), measured once on the frozen held-out set, with 95% Wilson intervals:

| | held-out run 1 (prompt frozen, no explainer) | run 2 (explainer on; after one backend guard, see below) |
| --- | --- | --- |
| intent accuracy, strict | 78.2% (111/142; 70.7 to 84.2) | 80.3% (114/142; 73.0 to 86.0) |
| out-of-scope precision / recall | 1.00 / 0.76 | 1.00 / 0.82 |
| **false-allow rate** (out-of-scope acted on or answered) | **5.3%** (2/38; 1.5 to 17.3) | 0% (0/38; 0 to 9.2) |
| false-block rate (in-scope refused) | 0% (0/104; 0 to 3.6) | 0% (0/104; 0 to 3.6) |
| in-scope answered with a clarifying question instead | 10.2% (10/98) | 9.2% (9/98) |

Run 1's two false allows were "Summarize this paragraph for me: ..." and "This report is long, so please write a haiku about it", both filed by the model as an explanation
of the user's latest report. Neither produced a haiku or a summary of the pasted text (the reply was the stored report), but an off-topic message should not trigger anything, so a
backend guard (`is_work_on_other_text`) now refuses an explanation or comparison request that is really work on text the message brings with it. **Run 2 is therefore not a clean
held-out measurement** (the guard was written after seeing run 1's misses); it is reported to show the system-level behaviour with the explainer on, and the guard is covered by its own
unit tests and by a "fooled classifier" test. The remaining misses are mostly routing confusions between neighbouring intents (evidence vs. source trail, search vs. recent list) and
refusals that became clarifying questions (all safe: nothing was started or answered). Latency on this CPU: p50 7 s per turn, p95 15 s (without the explainer); an explanation turn
with the explainer on can take about 40 s, which is why the explanation wait is capped.

`eval/chat_explain_check.py` measures how often a real model's free-text explanation survives the grounding checks. On this machine (7.9 GB, CPU only, often short of memory), `qwen3:1.7b` took
20 to 96 s per explanation, and the machine was sometimes slow enough that nothing finished. Two records are kept in `eval/runs/`:
`chat_explain_check_qwen3-1.7b_timeout150s_first3.txt` (150 s wait, current checks: 2 of 3 explanations accepted, 1 rejected as an overstatement and replaced by the stored text) and
`chat_explain_check_qwen3-1.7b_timeout45s.txt` (45 s wait, while the machine was short of memory: all 8 timed out and the stored text was shown). An earlier 120 s run of all 8 (6 accepted, 1 rejected,
1 timed out) was overwritten and is not kept; its rejected answer is what led to tightening the "is supported" check, so treat that count as anecdotal. The explanation wait therefore defaults to
60 s, and after two timeouts in a row the model is left alone for 5 minutes (`CHAT_EXPLAIN_COOLDOWN_S`) so a slow model costs one wait rather than one per message. On a small CPU-only machine expect the
stored-facts text much of the time; with a GPU or a faster model the model's own wording is used when it passes the checks. Either way every answer is grounded.
These are measurements on this set with this model on this machine, not a claim about production accuracy, and a set this size has wide intervals.

## 13. Known limitations

* Anything the pipeline cannot check is not investigated from chat either: the claim gate needs a full sentence (at least five words, or a figure), so "Vaccines cause autism"
  is asked about rather than queued.
* A question becomes a neutral statement ("People died in the Nepal flood"), so the verdict is about that statement, not a numeric answer; the person is told.
* A small local router model makes more routing mistakes than a large one. The scope boundary does not depend on its accuracy; helpfulness does.
* Rate limits are per process, like the API's own submission limit.
* One language (English) is evaluated. Free-text attachments are not supported.
* Comparison is a field-by-field comparison of stored values (verdict label, counts, security and media results, limitations), not a re-analysis.
