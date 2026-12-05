# TrustLens backend API contract (frozen, v1)

This is the public HTTP interface of the TrustLens backend. It describes what the code does today.
Nothing here is aspirational, and nothing is shaped to match old frontend mocks.

| Artifact | What it is |
| --- | --- |
| `docs/API_CONTRACT.md` | This document (for people). |
| `docs/api/contract.json` | Machine-readable contract: OpenAPI 3 (`openapi`), enums, emitted stage codes, failure codes, error details, limits. Generated. |
| `GET /openapi.json` | The same OpenAPI document, served live. `/docs` and `/redoc` are disabled. |
| `tests/test_api_contract.py` | Fails if code and `contract.json` disagree, and pins every table below. |

Changing anything in this document is a contract change: regenerate with
`python -m sourceroot.api.contract --write`, update this file, and call it out in review.

Base path: `/api`. All bodies are JSON (UTF-8). Every non-2xx body is exactly `{"detail": "<string>"}`
(see section 6). FastAPI's usual `422 {"detail": [ ... ]}` array shape is **never** returned.
CORS is closed unless `CORS_ALLOWED_ORIGINS` lists origins (methods `GET`, `POST`; headers
`Content-Type`, `Idempotency-Key`, `Authorization`; no credentials).

> **Change log.** *Authentication amendment:* every investigation route now requires
> `Authorization: Bearer <Supabase access token>` and is scoped to the signed-in user (section 1A). Added:
> `GET /api/investigations` (history), responses `401` and `503 authentication unavailable`, and per-user idempotency
> and result reuse. No existing request or response *field* changed. Anonymous clients no longer work.

---

## 1. Endpoint inventory

| Method | Path | Auth | Success | Purpose |
| --- | --- | --- | --- | --- |
| `GET` | `/api/health` | public | 200 `{"status":"ok","service":"trustlens"}` | Process is up. Touches nothing. |
| `GET` | `/api/ready` | public | 200 `{"status":"ok","checks":{"store":"ok","redis":"ok"}}` | Store and Redis reachable. Does not check the worker, search providers or Ollama. |
| `POST` | `/api/investigations` | **Bearer** | 201 or 200, `InvestigationView` | Submit one input. The caller becomes its owner. |
| `GET` | `/api/investigations` | **Bearer** | 200 `HistoryPage` | The caller's own investigations, newest first (section 1B). |
| `GET` | `/api/investigations/{id}` | **Bearer**, owner only | 200 `InvestigationView` | Poll one investigation. |
| `GET` | `/api/investigations/{id}/report` | **Bearer**, owner only | 200 `TrustLensReport` or `{"reports":[...]}` | Fetch the report(s). |
| `GET` | `/openapi.json` | public | 200 | OpenAPI document. |

The static web app is served at `/` and is public, so the login screen can load. No other API route exists (`PUT`, `DELETE`, `PATCH` return 405). `/api/ready` returns
`503 {"status":"unavailable","store":"unavailable"}` or `503 {"status":"unavailable","redis":"unavailable","store":"ok"}`.
`{id}` is the opaque string returned as `id`. It is a UUID today; do not parse it.

---

## 1A. Authentication and ownership

Authentication is **Supabase Auth**. The browser signs up, logs in, refreshes and logs out against Supabase; this API never
sees a password and has no login, signup or session endpoint. It only verifies the access token Supabase issued.

```
Authorization: Bearer <Supabase access token (JWT)>
```

| Rule | Behavior |
| --- | --- |
| Which routes | `POST /api/investigations`, `GET /api/investigations`, `GET /api/investigations/{id}`, `GET /api/investigations/{id}/report`, `DELETE /api/investigations/{id}`, `DELETE /api/investigations`. `GET /api/health`, `GET /api/ready` and `GET /openapi.json` are public. |
| Which routes | `POST /api/investigations`, `GET /api/investigations`, `GET /api/investigations/{id}`, `GET /api/investigations/{id}/report`. `GET /api/health`, `GET /api/ready` and `GET /openapi.json` are public. |
| Where the token goes | Only the `Authorization` header. A token in a query string or cookie is ignored (401). |
| What is checked | Signature (Supabase signing keys from the project JWKS, or the legacy shared secret), `exp`, `aud` (`authenticated`), `iss` (`<SUPABASE_URL>/auth/v1`), a usable `sub`, `role: authenticated`. Anonymous Supabase users and service-role tokens are rejected. |
| Who the caller is | The token's `sub` (the Supabase user id). A user id sent in a body, query string or header is **never** read. |
| Ownership | The creator owns an investigation, set once at creation. Nothing changes it later, including the worker. |
| Order of checks in `POST` | **401** first, before the rate limit, body parsing and queueing. |

**Status codes**

| Situation | Status | `detail` |
| --- | --- | --- |
| No `Authorization` header, a scheme other than `Bearer`, or an empty token | **401** | `authentication required` |
| Token invalid, forged, wrong audience or issuer, anonymous, or expired | **401** | `invalid or expired token` |
| Someone else's investigation or report (`GET /{id}`, `GET /{id}/report`) | **404** | `investigation not found` |
| An investigation created before authentication existed (it has no owner) | **404** | `investigation not found` |
| Tokens cannot be verified: authentication is not configured, or the signing keys cannot be fetched and none are cached | **503** | `authentication unavailable` |

Every 401 carries `WWW-Authenticate: Bearer`. **403 is not used.** Reading another user's investigation is
a privacy-preserving **404** with the same body as an unknown id, so an id cannot be probed to learn that it exists.
A 401 means "get a fresh token" (refresh the session; if that fails, log in again). A 503 means "try again later"; do not log the
user out. The server **fails closed**: with no Supabase configuration it never lets a request through.

**Per-user scoping.** The `Idempotency-Key`, the result-reuse fingerprint (`cache_hit`) and the active-job lock are all
scoped to the owner. Two users never share a key, a cached result or a running job: user B submitting the same claim as user A
gets a new investigation (`201`, `cache_hit: false`), never A's. Reuse still works for the same user.

Investigations created before authentication keep `user_id = NULL`. They are not deleted and not assigned to anyone; no API call
returns them.

---

## 1C. Deleting history

| Call | Result |
|---|---|
| `DELETE /api/investigations/{id}` | **204** and no body: the investigation, its claims, progress events and reports are removed for good. **404** `investigation not found` for an unknown id or someone else's (the same 404, so ids cannot be probed). **409** `investigation is still running` while it is `QUEUED` or `RUNNING`. |
| `DELETE /api/investigations` | **200** `{"deleted": n, "still_running": m}`: every finished investigation the caller owns is removed; running ones are kept and counted. |

Both need the bearer token. Deleting never touches another user's rows. Nothing can be undone.

## 1D. Link checkpoint

Links to adult sites are refused. `POST /api/investigations` with `input_type: "url"` answers **422** with
`This link looks like adult content, so TrustLens will not open it.` before anything is queued. The same screen runs again on
every fetch (redirects and search results included) and on the fetched page's own adult labels (RTA label, rating meta
tags). When that happens after the job was accepted, the investigation ends `FAILED` with code `CONTENT_NOT_ALLOWED`.
The screen is local and offline (`sourceroot/services/contentsafety.py`); it cannot know every site.

## 1B. `GET /api/investigations` (history)

The signed-in user's own investigations, newest first. Reads columns and a few fields only; it never returns a report.

| Query | Rule |
| --- | --- |
| `limit` | Whole number 1 to 100. Default 50. Otherwise `422 limit must be a whole number from 1 to 100`. |
| `before` | The `next_cursor` of the previous page (opaque). Otherwise `422 before is not a valid cursor`. |

`HistoryPage`: `items` (`HistoryItem[]`), `next_cursor` (string \| null, null on the last page).

| `HistoryItem` field | Type | Meaning |
| --- | --- | --- |
| `id` | string | Open it with `GET /api/investigations/{id}`. |
| `status` | `InvestigationStatus` | Section 4. |
| `input_type` | string | `text`, `url`, `document`, `image` or `video`. |
| `terminal_code` | string \| null | Section 7. |
| `preview` | string | Filename, else URL, else text; whitespace collapsed, at most 140 characters (ends with `…` if clipped). |
| `claim_count` | int | 0 until the investigation is terminal. |
| `report_available` | bool | A report exists. |
| `created_at` | ISO 8601 datetime | When it was submitted. |
| `completed_at` | ISO 8601 datetime \| null | When it finished. |

```json
{"items": [{"id": "11111111-1111-1111-1111-111111111111", "status": "COMPLETE", "input_type": "text",
            "terminal_code": null, "preview": "Livestock accounts for 14.5% of human-caused greenhouse gas emissions.",
            "claim_count": 1, "report_available": true,
            "created_at": "2026-10-16T21:00:00Z", "completed_at": "2026-10-16T21:02:10Z"}],
 "next_cursor": null}
```

---

## 2. Submission contracts: `POST /api/investigations`

The body type is chosen by `Content-Type`:
`application/json` for text and URL, `multipart/form-data` for document, image and video.
Any other content type is `415 use application/json or multipart/form-data`.

### Optional inputs (all input types)

| Input | Where | Rule |
| --- | --- | --- |
| `Idempotency-Key` | header | Trimmed. Blank means absent. Over 200 characters is `422 Idempotency-Key is too long`. |
| `force_refresh` | JSON field, multipart form field, or query `?force_refresh=` | Only `1`, `true`, `yes` (case-insensitive) mean true. Anything else is false. Query string works for every input type. |
| `question` | JSON field or multipart form field | What the user wants checked about this input. Whitespace is collapsed; blank means absent; over **1 000 characters** is `422 question is too long`. When present, only the few claims that answer it (default at most 3, `QUESTION_GUIDED_MAX_CLAIMS`) are investigated, chosen from the whole content; the selected claims appear in `claims[]` as usual. When no claim answers it the investigation is `COMPLETE` with `NO_CHECKABLE_CLAIMS` and `warnings` has `NO_QUESTION_RELEVANT_CLAIMS`. Without a question, a single typed or pasted statement is investigated as written; any other input (document, article, transcript, caption, long pasted text) is read as a whole and its **one** strongest checkable claim is investigated (`claims[]` has at most one entry; `AUTO_MAIN_CLAIM_MIN_SCORE`). If no claim is strong enough the investigation is `COMPLETE` with `NO_CHECKABLE_CLAIMS`, and nothing is searched. The same input with a different question is a different investigation (it is part of the result-reuse fingerprint). Added in a backward-compatible way: clients that never send it are unaffected. |

### TEXT: JSON

```json
{"input_type": "text", "text": "Livestock accounts for 14.5% of human-caused greenhouse gas emissions.", "force_refresh": false}
```

| Field | Type | Rule |
| --- | --- | --- |
| `input_type` | `"text"` | Required. Lowercase literal only. |
| `text` | string | Required, must not be blank. At most **15 728 640 UTF-8 bytes** (else 413). |
| `force_refresh` | bool, default `false` | |
| `question` | string, optional | See "Optional inputs". |

### URL: JSON

```json
{"input_type": "url", "source_url": "https://example.org/article"}
```

| Field | Type | Rule |
| --- | --- | --- |
| `input_type` | `"url"` | Required. |
| `source_url` | string | Required, non-blank. **Not fetched or validated at submit time.** A bad, private or unreachable URL becomes a `FAILED` investigation (`INPUT_FAILED`), not an HTTP error. |

Extra JSON fields are ignored. Missing/blank `text` or `source_url`, wrong types, or wrong `input_type`
(`"TEXT"`, `"document"`, ...) are 422 (see section 6).

### DOCUMENT, IMAGE, VIDEO: multipart

`Content-Type: multipart/form-data` with exactly these field names:

| Form field | Required | Value |
| --- | --- | --- |
| `input_type` | yes | `document`, `image` or `video` (trimmed, case-insensitive). `text`/`url` here is 422. |
| `file` | yes | The upload, as a real file part. The name `file` is mandatory; a plain string field named `file` is "file is required". |
| `force_refresh` | no | See above. |
| `question` | no | See "Optional inputs". A plain string field. |

| Type | Size limit (code default) | Accepted content |
| --- | --- | --- |
| document | 15 728 640 B (`FETCH_MAX_DOCUMENT_BYTES`) | PDF or HTML, decided by MIME type or file extension in the worker |
| image | 15 728 640 B (`API_MAX_UPLOAD_BYTES`) | PNG, JPEG, WEBP, decided by content in the worker |
| video | 52 428 800 B (`VIDEO_MAX_BYTES`), 180 s, 5 keyframes | MP4, MOV (`video/quicktime`), WEBM, decided by content in the worker |

What the **HTTP layer** checks, in this order: rate limit (429), content type (415), form parse (400),
`input_type` (422), `file` present (422), non-empty (422), size (413), archive (415).
Archives (`.zip .tar .gz .tgz .7z .rar`, or a ZIP/GZIP magic number) are `415 archives are not accepted`.
The upload filename is flattened to its base name and truncated to 180 characters.

What it does **not** check: whether a document is a supported type, whether an image or video decodes,
and whether OCR, speech-to-text or ffmpeg are installed. Those are discovered in the worker and show up as a
`FAILED`/`PARTIAL` investigation with a typed code (sections 5 and 7). A clearly bad file therefore gets
`201 QUEUED` first.

The whole upload is read into memory before the size check; there is no streaming limit.
Limits shown are code defaults; a deployment can change them via environment variables.

### Responses

| Status | Meaning | Body |
| --- | --- | --- |
| **201** | New investigation created and queued. | `InvestigationView`, `status: "QUEUED"` |
| **200** | Nothing new was queued. One of: same `Idempotency-Key` seen before; an identical completed result was reused (`cache_hit: true`); an identical investigation is already `QUEUED`/`RUNNING`. | `InvestigationView` of the existing investigation (its real current status, possibly already terminal) |
| 400 / 413 / 415 / 422 / 429 / 503 | Section 6 | `{"detail": ...}` |

### Idempotency-Key behavior

- The key is **scoped to the signed-in user**: the same key from two users is two unrelated keys.
- The key identifies **one investigation**, not a request body. The same key with a different body returns the
  **first** investigation unchanged (200); the new body is ignored.
- It is scoped to the stored investigation, including a failed one. Retrying the same key after a
  `FAILED` investigation returns that failed investigation; it does **not** start a new run.
- After a `503 job queue is unavailable`, the failed row already owns that key. Retrying with the **same** key
  replays it (200, `status: "FAILED"`, `terminal_code: "QUEUE_UNAVAILABLE"`). To really try again, use a new key or none.
- Without a key, an identical submission attaches to an already-active one (200) or reuses a fresh completed
  result (200, `cache_hit: true`). `force_refresh` skips both of those; it does **not** bypass the idempotency key.
- Results with a missing capability (`PARTIAL` because OCR/transcription/ffmpeg/LLM was unavailable) are never
  reused from cache, so they are retried automatically once the capability is back.

---

## 3. `InvestigationView`

Returned by `POST` and `GET /api/investigations/{id}`. Fields, in this order:

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | Investigation id. |
| `investigation_id` | string | Same value as `id`. |
| `status` | `InvestigationStatus` | Section 4. |
| `current_stage` | string | A stage name (section 5). Equals `status` once terminal. `RECEIVED` while queued. |
| `terminal_code` | string \| null | Why it ended this way. `null` for a normal `COMPLETE`/`PARTIAL`, and always `null` while `QUEUED`/`RUNNING`. Section 7. |
| `input_type` | string | `text`, `url`, `document`, `image` or `video`. |
| `claim_count` | int | Claims extracted. **0 until the investigation is terminal** (see note below the table). |
| `completed_claim_count` | int | |
| `failed_claim_count` | int | |
| `partial_claim_count` | int | |
| `report_available` | bool | True when at least one report exists (section 8-D). |
| `cache_hit` | bool | True when an earlier identical result was reused. |
| `submitted_text` | string | The text the pipeline worked on: the submitted text; else the URL; else `""`. Once a document/image/video finishes it is the **extracted** text (page text, OCR text, transcript). Empty while queued. Never the raw upload. |
| `claims` | `ClaimState[]` | One entry per claim. **Empty until the investigation is terminal.** |
| `progress` | `StageEvent[]` | Ordered event log (section 5). **The only live field while `RUNNING`.** Never empty: a queued investigation already has the `RECEIVED` event. |
| `warnings` | string[] | De-duplicated. Codes (section 7) and a few sentences. Treat as display text, except the stable codes listed there. |
| `failures` | `InvestigationFailure[]` | Typed failures (section 5). |
| `social_source` | `SocialSourceSection` \| null | Additive. For a shared social post URL (X today): how the post's text was obtained. Present **even when the run `FAILED` because the post could not be recovered**, so the client can say why. `null` for every other input. See the SOCIAL SOURCE note in section 8. |
| `security` | `SecurityAssessment` \| null | Additive. Whether it is dangerous to **interact** with the content (links, QR codes, payment or credential requests, files). A separate answer from the claim verdicts, the media check and the social source; see the report table for the fields. Present **even when the run `FAILED` with `SECURITY_BLOCKED`**, so the client can say what was blocked and why. `null` when `SECURITY_ENABLED=false`. |

While `RUNNING`, only `status`, `current_stage` and `progress` change. `claims`, the claim counts, `warnings`,
`failures`, `terminal_code` and `report_available` are written once, together with the final result. To show
per-claim activity during a run, group `progress` events by their `claim_id`.

```json
{
  "id": "11111111-1111-1111-1111-111111111111",
  "investigation_id": "11111111-1111-1111-1111-111111111111",
  "status": "COMPLETE",
  "current_stage": "COMPLETE",
  "terminal_code": null,
  "input_type": "text",
  "claim_count": 1, "completed_claim_count": 1, "failed_claim_count": 0, "partial_claim_count": 0,
  "report_available": true,
  "cache_hit": false,
  "submitted_text": "Livestock accounts for 14.5% of human-caused greenhouse gas emissions.",
  "claims": [ { "...": "see ClaimState" } ],
  "progress": [ { "...": "see StageEvent" } ],
  "warnings": ["primary_evidence is likely primary evidence for this claim, not a confirmed original source"],
  "failures": []
}
```

### `ClaimState` (`claims[]`)

| Field | Type | Meaning |
| --- | --- | --- |
| `claim_run_id` | string | `"<investigation id>:<index>:<char_start>:<char_end>"`. Unique per claim. This is what `StageEvent.claim_id` refers to. |
| `claim_id` | string | Id of the extracted claim. **Not unique across claims of one submission**: claims from one input can share it. Use `claim_run_id` as the key. |
| `status` | `ClaimRunStatus` | `PENDING`, `RUNNING`, `COMPLETE`, `PARTIAL`, `FAILED`. |
| `source_text` | string | The claim as it appears in the input. |
| `normalized_text` | string | |
| `claim_type` | string | E.g. `statistical`, `factual`. Open string. |
| `verdict` | string \| null | A verdict label (section 4). `null` when no verdict was produced (claim `FAILED`). |
| `reason_codes` | string[] | Verdict reason codes (open set; do not hard-code a list). |
| `report_available` | bool | |
| `warnings` | string[] | May repeat a warning; de-duplicate for display. |
| `failures` | `InvestigationFailure[]` | |

There is no combined "overall verdict" across claims, by design.

---

## 4. Enums

| Enum | Values |
| --- | --- |
| `InvestigationStatus` (`status`) | `QUEUED`, `RUNNING`, `COMPLETE`, `PARTIAL`, `FAILED` |
| Terminal statuses | `COMPLETE`, `PARTIAL`, `FAILED` |
| `ClaimRunStatus` (`claims[].status`) | `PENDING`, `RUNNING`, `COMPLETE`, `PARTIAL`, `FAILED` |
| Verdict label (`claims[].verdict`, `report.verdict.label`) | `SUPPORTED`, `CONTRADICTED`, `PARTIALLY_SUPPORTED`, `CONTEXT_CHANGED`, `FIGURE_MISMATCH`, `INSUFFICIENT_EVIDENCE` |
| Verdict status (`report.verdict.status`) | `success`, `insufficient_input`, `failed` |
| Report `processing_status` | `complete`, `partial`, `insufficient_data`, `failed` |
| `StageEvent.status` | `completed`, `failed`, `skipped` |
| Input type | `text`, `url`, `document`, `image`, `video` |

Status case differs on purpose: investigation and claim statuses are UPPERCASE; report status and event status are lowercase.
Verdict labels are the six listed. `INSUFFICIENT_EVIDENCE` is a verdict, not an error.

---

## 5. `StageEvent`, stages and `InvestigationFailure`

### `StageEvent` (`progress[]`)

| Field | Type | Meaning |
| --- | --- | --- |
| `stage` | stage name | See below. |
| `claim_id` | string \| null | A `claim_run_id`, or `null` for investigation-wide events. |
| `status` | `completed` \| `failed` \| `skipped` | |
| `code` | string | Machine code for what happened (below). |
| `message` | string | Short, safe text. Display only. |
| `metadata` | object | Small, stage-specific. Examples below. Do not depend on keys not listed here. |
| `sequence` | int | 1, 2, 3, ... contiguous within one investigation. |

Events are appended as real work finishes; there is no timer. `progress` only grows.

```json
{"stage": "SEARCHING_SOURCES", "claim_id": "…:0:0:70", "status": "completed",
 "code": "SOURCES_SEARCHED", "message": "sources searched",
 "metadata": {"search_status": "success", "source_count": 1}, "sequence": 4}
```

### Stages and codes actually emitted

`InvestigationStage` declares 16 names. 13 are emitted. `RETRIEVING_DOCUMENTS`, `READING_DOCUMENTS` and
`LOCATING_EVIDENCE` are declared but **never emitted** (they run inside `COMPARING_EVIDENCE`). Do not build UI that waits for them.

| Order | `stage` | Scope | `code` on success | `code` on failure |
| --- | --- | --- | --- | --- |
| 1 | `RECEIVED` | investigation | `RECEIVED` | |
| 2 | `UNDERSTANDING_CONTENT` | investigation | `CONTENT_EXTRACTED` | `INPUT_FAILED`, `MEDIA_UNSUPPORTED`, `MEDIA_INVALID`, `MEDIA_TOOL_UNAVAILABLE`, `OCR_UNAVAILABLE`, `TRANSCRIPTION_UNAVAILABLE` |
| 3 | `EXTRACTING_CLAIMS` | investigation | `CLAIMS_EXTRACTED` | `CLAIM_EXTRACTION_FAILED` |
| 4 | `SEARCHING_SOURCES` | per claim | `SOURCES_SEARCHED` | `SEARCH_NOT_CONFIGURED`, `SEARCH_FAILED` |
| 5 | `TRACING_SOURCES` | per claim | `SOURCES_TRACED` | |
| 6 | `COMPARING_EVIDENCE` | per claim | `EVIDENCE_COMPARED` | `FETCHER_MISSING`, `COMPARE_FAILED` |
| 7 | `ANALYZING_STANCE` | per claim | `STANCE_CLASSIFIED` | `STANCE_CLIENT_MISSING`, `STANCE_FAILED` (a partially failed classification still emits `STANCE_CLASSIFIED`; see metadata) |
| 8 | `ANALYZING_SOURCES` | per claim | `SOURCES_ANALYZED` | `SOURCE_INTELLIGENCE_FAILED` |
| 9 | `APPLYING_VERDICT` | per claim | `VERDICT_APPLIED` | |
| 10 | `BUILDING_REPORT` | per claim | `REPORT_BUILT` | |
| last | `COMPLETE` / `PARTIAL` / `FAILED` | investigation | see below | |

Per-claim stages repeat for every claim, in claim order. A claim whose search or comparison fails stops early; later stages
for that claim are skipped (no event), and the next claim starts again at `SEARCHING_SOURCES`.

**The last event** of every finished investigation has `stage` equal to the final `status`, `message` equal to the
lowercase status, and `code` equal to `terminal_code` or, if that is `null`, the status itself. Its `status` is
`completed` for `COMPLETE`/`PARTIAL` and `failed` for `FAILED`. Terminal events are never followed by another event, and
`current_stage == status` from then on.

Jobs that die outside the pipeline (`QUEUE_UNAVAILABLE`, `WORKER_FAILED`, `JOB_TIMEOUT`, `WORKER_LOST`) append one `FAILED` event with that
code, after whatever events already exist.

### `InvestigationFailure` (`failures[]`, `claims[].failures[]`)

| Field | Type | Meaning |
| --- | --- | --- |
| `stage` | stage name | Stage that failed. Pipeline-level worker failures use `FAILED`. |
| `claim_id` | string \| null | `claim_run_id` or `null`. |
| `code` | string | Stable code, section 7. |
| `message` | string | Short, safe, human text. No paths, secrets, addresses or tracebacks. |
| `detail` | object | Optional structured context. Keys that exist today: `kind`, `reason_code`, `capability`, `status`, `missing`, `providers` (on `SEARCH_FAILED`: one `{provider, code, failure}` per provider). `JOB_TIMEOUT`, `WORKER_LOST` and `WORKER_FAILED` carry `reason_code` of `deadline_exceeded` or `stale_worker`. |

---

## 6. Error contract

Every error body is `{"detail": "<string>"}`. The `detail` strings below are exact and stable. Codes in `detail` are
not machine codes; branch on **status code**, and use `detail` only for display. (Machine codes such as `OCR_UNAVAILABLE` are
on investigations, not on HTTP errors; see section 7.)

| HTTP | When | `detail` |
| --- | --- | --- |
| **400** | Multipart body the parser rejects (does not open with the boundary, binary garbage). | `malformed multipart body` |
| **401** | No usable `Authorization: Bearer` header (every protected route). | `authentication required` |
| **401** | Token invalid, forged, anonymous or expired (every protected route). | `invalid or expired token` |
| **404** | Unknown id, **or an id that belongs to another user**, or a pre-authentication row (either GET by id). | `investigation not found` |
| **404** | Report requested, investigation is `QUEUED`/`RUNNING` and has no report yet. | `report not ready` |
| **404** | Report requested, investigation is finished (or otherwise has no report). | `report not available` |
| **413** | Text over limit, or upload over the per-type limit. | `payload too large` |
| **415** | Content type is not JSON or multipart. | `use application/json or multipart/form-data` |
| **415** | Archive upload. | `archives are not accepted` |
| **422** | Body is not JSON. | `request body is not JSON` |
| **422** | JSON is not an object. | `JSON body must be an object` |
| **422** | JSON `input_type` is not exactly `text` or `url`, or fields have the wrong types. | `JSON submissions must set input_type to text or url` |
| **422** | `text` blank/missing, `source_url` blank/missing (valid `input_type`). | `invalid input` |
| **422** | Multipart without `input_type`. | `input_type is required` |
| **422** | Multipart `input_type` unknown. | `input_type is not supported` |
| **422** | Multipart `input_type` is `text` or `url`. | `text and url submissions use application/json` |
| **422** | No `file` upload part, or `file` is a plain field. | `file is required` |
| **422** | Empty upload. | `file is empty` |
| **422** | `Idempotency-Key` over 200 characters. | `Idempotency-Key is too long` |
| **422** | `question` over 1 000 characters (after whitespace is collapsed). | `question is too long` |
| **422** | History `limit` is not a whole number from 1 to 100. | `limit must be a whole number from 1 to 100` |
| **422** | History `before` is not a cursor this API issued. | `before is not a valid cursor` |
| **429** | More than 30 submissions per minute (per API process; sliding 60 s). Only `POST`. | `too many submissions` |
| **500** | Unexpected server error. Nothing internal leaks. | `internal error` |
| **503** | Job could not be queued (Redis/queue down). The investigation row is saved as `FAILED`/`QUEUE_UNAVAILABLE`, but **the response has no id**. | `job queue is unavailable` |
| **503** | Any protected route: tokens cannot be verified (auth not configured, or no signing key available). Fails closed. | `authentication unavailable` |
| 503 | `GET /api/ready` only. | `{"status":"unavailable", "store"/"redis":"unavailable"}` |
| 405 | Wrong method on a known path. | FastAPI default `{"detail":"Method Not Allowed"}` |

Not in the API: there is **no 400 other than malformed multipart**, **no 403** (another user's resource is a 404, section 1A), and no per-resource 409/410.
A finished-but-failed investigation is **not** an HTTP error: `GET /api/investigations/{id}` returns **200** with `status: "FAILED"`.

Order of checks in `POST`: 401 (and 503 `authentication unavailable`), then 429, then 415/400/422/413 (body parsing), then the idempotency key (422), then queueing (503).
GET by id never returns 4xx other than 401 and 404. `GET /api/investigations` also returns 422 for a bad `limit` or `before`.

---

## 7. Status semantics and typed codes

`QUEUED` -> `RUNNING` -> one of `COMPLETE` | `PARTIAL` | `FAILED`. A terminal status never changes afterwards.
The job is never silently restarted. A record that was `RUNNING` and went quiet becomes `FAILED`/`WORKER_LOST`, and is never re-run.

### Decision rules (from the runner)

1. Unusable input (any input failure code), or claim extraction fails: **`FAILED`**, terminal code is that failure code.
2. No claims extracted (no checkable claim): **`COMPLETE`**, `terminal_code: "NO_CHECKABLE_CLAIMS"`, no reports. (`PARTIAL` instead, if a capability was missing; see below.)
3. Every claim `FAILED`: **`FAILED`**, `terminal_code: "CLAIMS_FAILED"`, no reports.
4. Any claim not `COMPLETE`, or a missing capability (OCR, transcription, ffmpeg): **`PARTIAL`**, `terminal_code: null`.
5. Otherwise **`COMPLETE`**, `terminal_code: null`.

A claim is `FAILED` when search or comparison could not run; `PARTIAL` when it has a report but a source fetch failed,
a source could not be parsed, stance classification failed, or source analysis is missing; else `COMPLETE`.

### Scenario table (each row is pinned by `tests/test_api_contract.py`)

| Scenario | `status` | `terminal_code` | `failures[].code` | Reports | Report `processing_status` / verdict |
| --- | --- | --- | --- | --- | --- |
| Normal run, evidence found | `COMPLETE` | null | none | 1 per claim | `complete` / e.g. `SUPPORTED` |
| **Evidence not found** (no hits, or hits with no usable passage) | `COMPLETE` | null | none | 1 per claim | `insufficient_data` / `INSUFFICIENT_EVIDENCE`; `warnings` has `SEARCH_NO_RESULTS` when search found nothing |
| **No checkable claims** | `COMPLETE` | `NO_CHECKABLE_CLAIMS` | none | 0 | none |
| **LLM (Ollama) unavailable** during stance | **`PARTIAL`** | null | `STANCE_CLASSIFICATION_FAILED` | 1 per claim | `partial` / `INSUFFICIENT_EVIDENCE` (the verdict is weak *because* the model was down; do not present it as "no evidence exists") |
| **One or two of three search providers fail**, another answers | `COMPLETE` | null | **none** | 1 | `complete`. The failed provider is **not reported anywhere**. |
| **Every search provider fails** | `FAILED` | `CLAIMS_FAILED` | `SEARCH_FAILED` | 0 | none |
| Search not configured / fetcher missing | claim `FAILED` -> investigation `FAILED` (single claim) or `PARTIAL` (other claims fine) | `CLAIMS_FAILED` if all fail | `SEARCH_NOT_CONFIGURED` / `FETCHER_MISSING` | | |
| Source fetch/parse failed for some sources, others worked | `PARTIAL` | null | none (the cause is in each report's `limitations`: `SOURCE_FETCH_FAILED`, `SOURCE_PARSE_FAILED`) | 1 | `partial` |
| **OCR unavailable**, image has no other text | `FAILED` | `OCR_UNAVAILABLE` | `OCR_UNAVAILABLE` | 0 | none |
| OCR works, finds no text | `COMPLETE` | `NO_CHECKABLE_CLAIMS` | none | 0 | `warnings` has `NO_USABLE_CONTENT` |
| **Transcription unavailable**, video text only from keyframe OCR | `PARTIAL` | null | `TRANSCRIPTION_UNAVAILABLE` | 1 | the claim's own report status |
| Transcription unavailable, nothing else readable | `FAILED` | `TRANSCRIPTION_UNAVAILABLE` | `TRANSCRIPTION_UNAVAILABLE` | 0 | none |
| **ffprobe missing** (cannot read the video) | `FAILED` | `MEDIA_TOOL_UNAVAILABLE` | `MEDIA_TOOL_UNAVAILABLE` | 0 | none |
| ffmpeg missing after probe, transcript exists | `PARTIAL` | null | `MEDIA_TOOL_UNAVAILABLE` | 1 | |
| Unsupported image/video/document type | `FAILED` | `MEDIA_UNSUPPORTED` (media) / `INPUT_FAILED` (document, URL) | same | 0 | none |
| Corrupt/undecodable media, over duration limit | `FAILED` | `MEDIA_INVALID` | same | 0 | none |
| URL unreachable / blocked / unsupported | `FAILED` | `INPUT_FAILED` | `INPUT_FAILED` (`detail.kind`, `detail.reason_code`) | 0 | none |
| **Shared social post** (X): the platform refused the fetch but the text was recovered | `COMPLETE` / `PARTIAL` | null | none (warnings `SOCIAL_DIRECT_FETCH_BLOCKED`, `SOCIAL_CONTENT_RECOVERED_INDIRECTLY`) | 1 | normal; `social_source` explains the recovery |
| Shared social post recovered only partly, as a paraphrase, or at low confidence | `PARTIAL` | null | none (warning `SOCIAL_CONTENT_PARTIALLY_RECOVERED`) | 1 | normal; `social_source.wording_status` is `PARTIAL_TEXT` / `PARAPHRASE` |
| Shared social post that cannot be recovered (deleted, protected, or no reliable public copy) | `FAILED` | `SOCIAL_CONTENT_NOT_RECOVERED` | same | 0 | none; `social_source` says how far recovery got |
| Shared post on a platform with no resolver yet (YouTube, TikTok, Instagram, Facebook) whose page cannot be read | `FAILED` | `SOCIAL_PLATFORM_UNSUPPORTED` | same | 0 | none |
| **Blocked by the security policy**: a URL (or a redirect hop) pointing at a private, loopback, link-local or cloud-metadata address, `javascript:`/`file:` links, or a program arriving as a document, image or video | `FAILED` | `SECURITY_BLOCKED` | same | 0 | none; `security` says what was blocked and why. Nothing was fetched, opened or run |
| Any input whose content looks dangerous to interact with (look-alike domain, crypto giveaway, credential request, suspicious QR code) | unchanged: `COMPLETE` / `PARTIAL` as the claim work dictates | unchanged | unchanged | as before | as before; `security.risk_level` / `security.status` carry the warning. It never changes a verdict, a status or a warning code |
| **Worker timeout** (default 1800 s) | `FAILED` | `JOB_TIMEOUT` | `JOB_TIMEOUT` (`detail.reason_code: "deadline_exceeded"`) | 0 | none (partial work is not published) |
| **Stale job** (`RUNNING`, no progress for 2160 s) | `FAILED` | `WORKER_LOST` | `WORKER_LOST` (`detail.reason_code: "stale_worker"`) | 0 | none; never re-run |
| Unexpected worker crash | `FAILED` | `WORKER_FAILED` | `WORKER_FAILED` | 0 | none |
| Queue unavailable at submit | HTTP 503, row `FAILED` | `QUEUE_UNAVAILABLE` | `QUEUE_UNAVAILABLE` | 0 | only visible by replaying the idempotency key |

Stale and timeout recovery happens lazily: when the investigation is read (`GET`), when a duplicate submission finds it,
and at worker start. A stale record is shown as `FAILED` the next time anything looks at it.

### Typed codes

- `terminal_code` values: `COMPLETE`/`PARTIAL`: `NO_CHECKABLE_CLAIMS`. `FAILED`: `INPUT_FAILED`, `CLAIM_EXTRACTION_FAILED`, `CLAIMS_FAILED`,
  `MEDIA_UNSUPPORTED`, `MEDIA_INVALID`, `MEDIA_TOOL_UNAVAILABLE`, `OCR_UNAVAILABLE`, `TRANSCRIPTION_UNAVAILABLE`,
  `SOCIAL_CONTENT_NOT_RECOVERED`, `SOCIAL_PLATFORM_UNSUPPORTED`, `SECURITY_BLOCKED`,
  `QUEUE_UNAVAILABLE`, `WORKER_FAILED`, `JOB_TIMEOUT`, `WORKER_LOST`.
- `failures[].code` values: `INPUT_FAILED`, `MEDIA_UNSUPPORTED`, `MEDIA_INVALID`, `MEDIA_TOOL_UNAVAILABLE`, `OCR_UNAVAILABLE`,
  `TRANSCRIPTION_UNAVAILABLE`, `CLAIM_EXTRACTION_FAILED`, `SEARCH_NOT_CONFIGURED`, `SEARCH_FAILED`, `FETCHER_MISSING`, `COMPARE_FAILED`,
  `TRANSCRIPTION_UNAVAILABLE`, `SOCIAL_CONTENT_NOT_RECOVERED`, `SOCIAL_PLATFORM_UNSUPPORTED`, `SECURITY_BLOCKED`, `CLAIM_EXTRACTION_FAILED`, `SEARCH_NOT_CONFIGURED`, `SEARCH_FAILED`, `FETCHER_MISSING`, `COMPARE_FAILED`,
  `STANCE_CLIENT_MISSING`, `STANCE_FAILED`, `STANCE_CLASSIFICATION_FAILED`, `SOURCE_INTELLIGENCE_FAILED`, `QUEUE_UNAVAILABLE`,
  `WORKER_FAILED`, `JOB_TIMEOUT`, `WORKER_LOST`.
- Stable `limitations` codes on a report (a limitation may also be a sentence): `SOURCE_FETCH_FAILED`, `SOURCE_PARSE_FAILED`,
  `STANCE_CLASSIFICATION_FAILED`, `SOURCE_INTELLIGENCE_MISSING`.
  `STANCE_CLASSIFICATION_FAILED`, `SOURCE_INTELLIGENCE_MISSING`, `SOCIAL_POST_RECOVERED_INDIRECTLY`.
- Stable `warnings` codes: `NO_CHECKABLE_CLAIMS`, `SEARCH_NO_RESULTS`, `STANCE_CLIENT_MISSING`, `NO_USABLE_CONTENT`,
  `NO_QUESTION_RELEVANT_CLAIMS`.
  `NO_QUESTION_RELEVANT_CLAIMS`, `SOCIAL_DIRECT_FETCH_BLOCKED`, `SOCIAL_CONTENT_RECOVERED_INDIRECTLY`,
  `SOCIAL_CONTENT_PARTIALLY_RECOVERED`, `SOCIAL_MEDIA_UNAVAILABLE`.
  Other entries are sentences; show them, do not match on them.
- Treat unknown codes as a generic failure: the set may grow, but existing values will not change meaning.

---

## 8. `TrustLensReport`

`GET /api/investigations/{id}/report`.

- **One claim**: the response is the report object itself.
- **Several claims**: `{"reports": [TrustLensReport, ...]}`, one per claim, in claim order. There is no top-level `verdict`.
- Tell them apart by key: `"reports" in body`. (A single report never has a `reports` key.)

Fields of `TrustLensReport` (all are always present; `null` and `[]` when empty):

| Field | Type | Notes |
| --- | --- | --- |
| `report_id` | string | |
| `claim_id` | string | Same caveat as `ClaimState.claim_id`: not unique across claims. Use `report_id`. |
| `processing_status` | `complete` \| `partial` \| `insufficient_data` \| `failed` | |
| `original_claim` | string | |
| `normalized_claim` | string | |
| `claim_type` | string | |
| `claim_span` | `[int, int]` | Character offsets in the extracted text. |
| `input_provenance` | string \| null | |
| `checkability` | string, default `"checkable"` | |
| `verdict` | `ReportVerdict` \| null | |
| `reason_codes` | string[] | |
| `interpretation` | `ClaimInterpretation` | `population`, `geography`, `timeframe`, `qualifier`, `attribution`, `figure`, `assertion` (all string \| null), `entities` (string[]) |
| `evidence_summary` | `EvidenceSummary` | Counts: `sources_examined`, `sources_with_evidence`, `support_passages`, `contradict_passages`, `repeat_passages`, `contextual_passages`, `neutral_passages`, `independent_support_origins`, `independent_contradiction_origins`, `repeating_source_count`, `origin_cluster_count` (all int) |
| `evidence_items` | `ReportEvidenceItem[]` | `evidence_id`, `source_id`, `passage_id`, `exact_text`, `page`, `section`, `stance`, `stance_confidence`, `stance_rationale`, `evidence_quote` (string \| null; verified to be a span of `exact_text`), `attributed_to` (string \| null), `review_flags` (string[]), `scope_changes` (`ReportScopeChange[]`: `kind`, `claim_value`, `evidence_value`, `detail`), `comparison` (`ComparisonDimensions` \| null), `origin_cluster_id`, `independence_status`, `source_role`, `decisive` (bool), `warnings` |
| `sources` | `ReportSource[]` | `source_id`, `title`, `authors`, `publication_year`, `published_date`, `source_name`, `doi`, `url`, `source_type`, `found_by`, `source_role`, `origin_cluster_id`, `independence_status` |
| `likely_primary_source` | `LikelyPrimarySource` \| null | `source_id`, `title`, `classification` (always `LIKELY_PRIMARY_EVIDENCE`), `basis`. A heuristic "likely", not a confirmed original source. |
| `primary_source_status` | `likely_primary_source` \| `earliest_recovered_source` \| `source_not_confirmed` (default) | Additive (Phase 5). There is deliberately no "confirmed original source" value. |
| `earliest_recovered_source` | `EarliestRecoveredSource` \| null | Additive. `source_id`, `title`, `published_date`, `publication_year`, `basis`. The oldest dated source that carries evidence; a date ordering, not proof of origin. |
| `timeline` | `TimelineEntry[]` | Additive. Oldest first, at most 12: `source_id`, `title`, `published_date`, `publication_year`, `stance`, `independence_status`. |
| `claim_origin` | `ClaimOrigin` \| null | Additive. For video or image input: `kind` (`speech` \| `on_screen_text` \| `speech_and_screen_text`), `start_seconds`, `end_seconds`. |
| `source_trail` | `SourceTrailStep[]` | `from_source_id`, `relation`, `to_source_id`, `basis`, `discovery_method` |
| `distortion_points` | `DistortionPoint[]` | `type`, `claim_value`, `evidence_value`, `source_id`, `passage_id`, `explanation` |
| `limitations` | string[] | Plain-language caveats. Show them. |
| `warnings` | string[] | |
| `answer_summary` | string \| null | Additive. Two or three sentences by the language model describing what the quoted passages say about the question. Checked before it is kept (no number that is not in the passages, no verdict wording such as "true", "false" or "debunked", no instruction-like text); null when no passage took a position or the check failed. It never states or changes the verdict. |
| `social_source` | `SocialSourceSection` \| null | Additive. A **separate** SOCIAL SOURCE section for a shared social post (X today); `null` for every other input. It says how the post's text was obtained and never feeds the verdict. Fields: `platform`, `canonical_url`, `post_id`, `author_handle`, `author_display_name`, `published_at`, `status` (`SOCIAL_CONTENT_RECOVERED` \| `SOCIAL_CONTENT_RECOVERED_INDIRECTLY` \| `SOCIAL_CONTENT_PARTIALLY_RECOVERED` \| `SOCIAL_CONTENT_NOT_RECOVERED` \| `SOCIAL_PLATFORM_UNSUPPORTED`), `recovery_method` (`DIRECT_PUBLIC_FETCH` \| `PLATFORM_METADATA` \| `OFFICIAL_API` \| `SEARCH_EXACT_URL` \| `SEARCH_POST_ID` \| `SEARCH_QUOTED_COPY` \| `INDEXED_COPY` \| `NOT_RECOVERED`), `recovery_confidence` (`HIGH` \| `MEDIUM` \| `LOW` \| `UNRECOVERED`), `wording_status` (`EXACT_TEXT` \| `PARTIAL_TEXT` \| `PARAPHRASE` \| `UNKNOWN`: only `EXACT_TEXT` may be shown as the post's own words), `direct_fetch_status` (`NOT_ATTEMPTED` \| `FETCHED` \| `NO_POST_CONTENT` \| `BLOCKED` \| `NOT_FOUND` \| `UNAVAILABLE`), `text_origin` (`post` \| `quoted_post` \| `reposted_post`) with `text_author_handle` (whose words the claim is), `post_kind`, `recovered_text`, `quoted_post`, `reply_context`, `recovery_sources` (pages used **only** to reconstruct the post; **not evidence**), `recovery_sources_excluded` (search results dropped from verification because they were copies of the post), `verification_source_ids` (the report's own evidence sources: never overlaps `recovery_sources`), `media` / `media_access` (`MEDIA_AVAILABLE` \| `MEDIA_UNAVAILABLE` \| `MEDIA_BLOCKED_BY_PLATFORM` \| `MEDIA_NOT_PRESENT` \| `MEDIA_UNSUPPORTED`: `MEDIA_AVAILABLE` only when the bytes really went through analysis), `claim_text_source` (`post_text` \| `image_text` \| `video_text`), `link_findings` (what links in the post look like; never opened), `cached`, `summary` (string[]: ready-to-show lines, including the honest sentence on how the text was obtained), `warnings`. |
| `security` | `SecurityAssessment` \| null | Additive. A **separate** SECURITY section: is it dangerous to **interact** with this content (a link, a QR code, a payment or credential request, a file)? `null` only when `SECURITY_ENABLED=false`. It is never an input to the verdict, to `media_authenticity` or to `social_source`, and none of them is an input to it: a true claim can carry a phishing link, a synthetic video can link to a legitimate site. There is **no score or percentage**. Fields: `status` (`NO_HIGH_RISK_SIGNALS` \| `REVIEW_RECOMMENDED` \| `LIKELY_SCAM` \| `BLOCKED` \| `INCONCLUSIVE` \| `UNAVAILABLE`; never "safe"), `risk_level` (`LOW` \| `MEDIUM` \| `HIGH` \| `CRITICAL` \| `UNKNOWN`), `confidence` (`HIGH` \| `MEDIUM` \| `LOW`), `headline`, `summary` (string[]: WHAT / WHY / EVIDENCE / ACTION lines ready to show), `why` (string[]), `recommended_action`, `signals` (each: `code`, `category`, `family`, `strength`, `layer`, `source`, `detail`, a short `evidence` excerpt, and for OCR text a `location` and `confidence`), `technical_signals` / `content_signals` (codes), `url_analysis` (per link: credentials and query strings removed, `host`, `registrable_domain`, `ip_kind`, `lookalike`, `signals`, `risk`, `opened` always false), `redirect_analysis` (`original_url`, `redirect_count`, `final_domain`, `blocked_hop`, `block_reason`), `qr_analysis` (`status`, `count`, `truncated`, `findings` with `kind` `QR_URL` \| `QR_CRYPTO_WALLET` \| `QR_TEXT_ONLY`; the payload is analysed as text and `opened` is always false), `file_analysis` (`detected_type`, `declared_mime`, `extension`, `signals`), `scam_analysis` (`patterns`, `claimed_identities`, `observed_domains`, `identity_domain_mismatch`, `awareness_context`, `message_fields`), `prompt_injection` (instruction-like text aimed at an automated reader; treated as untrusted data and never obeyed), `blocked` / `blocked_reason`, `evidence` (**security evidence**: authoritative pages describing the same KIND of scam, each with `source_role` `SECURITY_EVIDENCE`, `authority`, `matched_signal`, `passage`; they do not prove this exact message is fraudulent and are never listed in `sources`, `recovery_sources` or `verification_source_ids`), `evidence_search` (`status`, `queries`), `aggregation` (the rule that produced the level), `limits` (what could not be examined), `destinations_opened` (always false). |
| `media_authenticity` | `MediaAuthenticityResult` \| null | Additive. A **separate** MEDIA AUTHENTICITY section about the image or video itself; `null` unless `MEDIA_AUTHENTICITY_ENABLED=true` and the input is an image or video. It is attached after the verdict is final and is never an input to it: AI-generated media can carry a true claim and real media a false one, so read `verdict` for the claim and this for the media. Fields: `provider`, `status` (`COMPLETED` \| `MEDIA_AUTHENTICITY_UNAVAILABLE` \| `MEDIA_AUTHENTICITY_QUOTA_EXHAUSTED` \| `MEDIA_AUTHENTICITY_RATE_LIMITED` \| `MEDIA_AUTHENTICITY_TIMEOUT` \| `MEDIA_AUTHENTICITY_PARTIAL`), `assessment` (`SYNTHETIC_AUDIOVISUAL_SIGNAL` \| `AI_VISUAL_SIGNAL` \| `AI_VOICE_SIGNAL` \| `POSSIBLE_MIXED_OR_MODIFIED_MEDIA` \| `NO_AI_SIGNAL` \| `INCONCLUSIVE` \| `NOT_ASSESSED`), `media_kind` (`image` \| `video` \| `audio`), `visual_status` / `audio_status` (`AI_SIGNAL` \| `HUMAN_SIGNAL` \| `UNKNOWN` \| `UNAVAILABLE`), `visual_confidence` / `audio_confidence` (number \| null; exactly what the provider reported, never invented), `deepfake_status` (`DETECTED` \| `NOT_DETECTED` \| `NOT_CHECKED` \| `UNAVAILABLE`), `deepfake_confidence`, `cached`, `full_media_analyzed` (false whenever only a segment was analyzed), `analyzed_start`, `analyzed_end` (seconds), `reports_requested`, `reason` (short code \| null), `summary` (string[]: ready-to-show lines), `warnings`. |

`ReportVerdict`: `label` (verdict label \| null), `status` (`success` \| `insufficient_input` \| `failed`), `reason_codes`,
`supporting_origin_count`, `contradicting_origin_count`, `repeating_source_count`, `evidence_origin_count`,
`decisive_source_ids`, `decisive_passage_ids`, `decisive_cluster_ids`, `warnings`, `rule_trace` (string[]).
`ComparisonDimensions`: `numeric_match_kind`, `numeric_relationship`, `passes_threshold`, `context_score`, `matched_terms`.

The complete JSON Schema for every model is in `docs/api/contract.json` under `openapi.components.schemas`.
Report content is whatever the pipeline produced. There are no frontend convenience fields (no score, colour, headline or overall verdict).

---

## 9. Frontend integration summary

**0. Authenticate.** Sign in with Supabase, then send `Authorization: Bearer <access token>` on every investigation call (add it in
one place, the request layer). On `401`, refresh the Supabase session once and retry; if that fails, send the user to log in and keep
their draft. On `503 authentication unavailable`, show "try again later" and keep the session. A `404` on someone else's id looks the
same as an unknown id. The Reports list is `GET /api/investigations`, not browser storage.

**A. Submit.**
- Text: `POST /api/investigations`, JSON `{"input_type":"text","text":...}`.
- URL: JSON `{"input_type":"url","source_url":...}`.
- Document / image / video: `multipart/form-data` with fields `input_type` (`document|image|video`) and `file`.
  Do not set `Content-Type` yourself when using `FormData`; the browser adds the boundary.
- Send a fresh `Idempotency-Key` (a UUID) per user action, and reuse it only to retry the *same* action
  after a network error (not after a 503; see H). Read `id` from the 200/201 body, then poll.
- Pre-check size client-side (15 MiB; video 50 MiB) so users do not upload to get a 413.

**B. Poll.** `GET /api/investigations/{id}`. Suggested: every 1 s for the first 10 s, then every 2 to 3 s. There is no `Retry-After`
or push channel. A `RUNNING` investigation is forced to a terminal state by the server within about 36 minutes (default timeout
1800 s, stale after 2160 s), as long as it is polled. **`QUEUED` has no server-side deadline**: if no worker is running it stays
`QUEUED` indefinitely, so give the user a "still waiting to start" state and your own cutoff.
Use `progress` for live display: `claims` stays empty until the end. `progress` is append-only and `sequence` is contiguous, so render new events
by `sequence`. Completed stages are not "percent complete"; do not invent a percentage.

**C. Detect completion.** `status` in `{"COMPLETE","PARTIAL","FAILED"}`. Stop polling then. The values never change afterwards.
`current_stage` equals `status` at that point. (`QUEUED` and `RUNNING` are the only non-terminal states.)

**D. When the report endpoint is available.** Reports are written once, with the final result. Before that (`QUEUED`/`RUNNING`) the
endpoint always returns 404 `report not ready`. Request it after `status` is terminal and `report_available` is `true`.
`report_available` is `false` for every `FAILED` investigation and for `NO_CHECKABLE_CLAIMS`; there the endpoint returns 404
`report not available`.

**E. Render `PARTIAL`.** It means "we have a report, but something was missing". Show the report(s), and show the cause from
`failures` (by `code`, using `message` as text) and each report's `limitations`. Never render a `PARTIAL` as a clean
success, and do not show its `INSUFFICIENT_EVIDENCE` verdict as "no evidence exists" when the cause is `STANCE_CLASSIFICATION_FAILED`
(the LLM was down) or a missing media capability. Offer "try again later": a capability-degraded `PARTIAL` is not reused, so a resubmit
(new key) re-runs it.

**F. Render `FAILED`.** There is no report. Show `terminal_code` with a friendly mapping, and the first `failures[].message` as detail.
Suggested mapping: `INPUT_FAILED`/`MEDIA_UNSUPPORTED`/`MEDIA_INVALID` = "we couldn't read this input";
`OCR_UNAVAILABLE`/`TRANSCRIPTION_UNAVAILABLE`/`MEDIA_TOOL_UNAVAILABLE` = "this kind of file can't be processed on this server right now";
`CLAIMS_FAILED` = "we couldn't search for sources, try again";
`JOB_TIMEOUT`/`WORKER_LOST`/`WORKER_FAILED`/`QUEUE_UNAVAILABLE` = "something went wrong on our side, try again".
It is HTTP 200: check `status`, not the HTTP code. `COMPLETE` with `NO_CHECKABLE_CLAIMS` is a success state ("no checkable claims found"), not a failure.

**G. 404 on the report.** First check `GET /api/investigations/{id}`.
`detail: "report not ready"` means keep polling the investigation.
`detail: "report not available"` means the investigation is finished and has no report; render its `status`/`terminal_code`/`warnings`
instead. `detail: "investigation not found"` means the id is wrong or gone.

**H. 503 on submit.** Body is `{"detail":"job queue is unavailable"}` and there is no id. Nothing will run. Show "service busy, try again".
Retry with a **new** `Idempotency-Key`: the old key now points to the failed attempt, and replaying it returns
`200 {status:"FAILED", terminal_code:"QUEUE_UNAVAILABLE"}`. Check `GET /api/ready` to know when to retry.
Handle 429 the same way (wait, then resubmit), and 413/415/422/400 as user-fixable input errors (`detail` is safe to show).

---

## 10. Known behaviors worth knowing (not defects)

- A partial search-provider outage is invisible: the investigation is `COMPLETE` with no failure recorded. Only a total search outage is a failure.
- `claims`, counts and reports are not live during `RUNNING`; only `progress` is (tested).
- `claims[].warnings` can contain the same sentence more than once, and `claim_id` can repeat across claims. Key on `claim_run_id` and `report_id`.
- `submitted_text` becomes the extracted text for document, image and video once they finish.
- Uploads are buffered fully in memory before the size check; the rate limit is per API process, not global.
- A media or document file is only inspected in the worker; a bad file always gets `201 QUEUED` first.
- Limits shown are code defaults; deployments can override them with environment variables.
