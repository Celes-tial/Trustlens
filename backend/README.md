# TrustLens v1 — backend

Frozen contracts, strict reason codes, the deterministic numeric engine,
structured claim extraction through a local Ollama model, deterministic
scholarly retrieval through OpenAlex, general web/report retrieval through a
self-hosted SearXNG, depth-1 source expansion with provenance, and SSRF-safe
document acquisition with PDF/HTML parsing into a structured `ParsedDocument`.
No paid AI or search service is required anywhere.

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
      search.py            # SearchProvider protocol, typed SearchError hierarchy, shared httpx GET,
                           #   candidate kind hint (scholarly/report/article/pdf/organization_page)
      openalex.py          # OpenAlexClient — the ONLY place that speaks HTTP to OpenAlex (+ referenced_works)
      crossref.py          # CrossrefClient — the ONLY place that speaks HTTP to Crossref (not wired into combined search)
      searxng.py           # SearXNGClient — the ONLY place that speaks HTTP to SearXNG
      urlsafe.py           # SSRF-safe validate_url (schemes, credentials, private/loopback/link-local,
                           #   DNS-resolved addresses) + canonical_url dedupe key; reused by the next fetcher
      linkdiscovery.py     # bounded HTML fetch -> <a href> list ONLY (not document parsing)
      fetch.py             # Fetcher: SSRF-validated per hop, streamed, 15 MB cap, sniffed, SHA-256 -> FetchResult
      blobstore.py         # content-addressed data/blobs/<sha256>.<pdf|html>, atomic, idempotent
    pipeline/
      query.py             # build_queries (scholarly) + build_web_queries (report/PDF oriented)
      router.py            # deterministic SearchRouter: which existing provider runs; not a new ranker
      federated.py         # federated_search: router results → existing depth-1 expansion → final rank
      provenance.py        # ProvenanceGraph: source nodes and directed edges; no network, no new discovery
      compare.py           # claim → bounded candidates → acquire → parse → localize; no verdict
      stance.py            # evidence stance for one grounded passage; not a claim verdict
      intelligence.py      # source dependence and origin clusters; not a verdict or a quality score
      verdict.py           # deterministic claim verdict from stance + origins; no LLM, no report
      report.py            # TrustLensReport assembled from upstream results; no new investigation
    investigation/         # in-memory Investigation + runner; calls the stages above, no API or database
    api/                   # FastAPI transport: calls InvestigationRunner; no pipeline logic
      retrieve.py          # dedupe (DOI > canonical URL > id > title) -> prescreen -> rank; run_provider
      expand.py            # depth-1 explicit references/links -> child candidates + ProvenanceLink
      sources.py           # retrieve_sources_with_trace: OpenAlex + web -> merge -> rank -> expand once
      acquire.py           # select_urls (OA -> landing -> url -> DOI) + acquire(candidate) -> AcquisitionResult
      chunk.py             # ParsedDocument -> structure-aware Passage[] (paragraph / table row / caption)
      localize.py          # numeric-first filter + deterministic context scoring -> LocalizationResult
    localization/
      terms.py             # ClaimTarget -> lexical terms (reuses retrieval content_terms; no synonyms)
      scoring.py           # numbers.match_numbers + inspectable context components + MIN_CONTEXT_SCORE
    parsing/
      models.py            # ParsedDocument / ParsedBlock / ParsedTable / ParseFailure (internal, not contracts)
      pdf.py               # PyMuPDF text: pages, headings, captions, hyphen rejoin, scanned/corrupt detection
      tables.py            # table rows: pdfplumber if importable, else PyMuPDF find_tables; ruled-page prefilter
      html.py              # readability-lxml main content + BeautifulSoup structure, noise removal
      subprocess_runner.py # bounded child process (timeout, exit code, JSON result); `python -m` entry point
  tests/
    test_contracts.py, test_numbers.py, test_config.py, test_llm.py, test_extraction.py
    test_ground_truth.py   # eval labels are verbatim + consistent with numbers.py
    retrieval/             # offline: test_query, test_web_query, test_openalex, test_searxng, test_urlsafe,
                           #   test_linkdiscovery, test_retrieve, test_expand, test_sources
    acquisition/           # offline: test_fetch (fake transport), test_acquire, test_blob_store
    parser/                # offline: test_pdf, test_tables, test_html, test_corrupt (+ subprocess isolation)
    localization/          # offline: test_chunk, test_numeric_filter, test_scoring, test_localize, test_eval
    fixtures/documents/    # 3 synthetic PDFs, 2 HTML pages, 1 truncated PDF (+ make_fixtures.py, README)
    fixtures/localization/ # frozen eval_set.json (labels written before weight tuning)
    fakes.py               # Fake transports/providers for Ollama, OpenAlex, SearXNG, references, page fetch, streams
    adversarial_inputs.py  # ~40 curated adversarial cases
    conftest.py            # frozen acceptance constants (5/5, leases, p95)
    live/test_live_ollama.py    # opt-in: marker `live_llm`
    live/test_live_openalex.py  # opt-in: marker `live_retrieval`
    live/test_live_web.py       # opt-in: marker `live_web_retrieval` (needs a SearXNG with JSON enabled)
    live/test_live_fetch.py     # opt-in: marker `live_fetch` (downloads two stable public documents)
    live/test_live_localization.py  # opt-in: marker `live_localization` (uses an already-acquired FAO blob)
  eval/
    data/feasibility_claims.json   # verbatim copy of the frozen 20 claims
    extraction_ground_truth.json   # expected extraction fields (labeled before any run)
    extract_eval.py                # 20 claims x 3 runs per model -> eval/runs/<stamp>_*.json
    retrieve_smoke.py              # dev inspection: target -> queries -> OpenAlex (+SearXNG) -> ranked + provenance
    acquire_smoke.py               # dev inspection: ranked candidate (or --url) -> acquire -> parse -> report
    localization_eval.py           # frozen eval set -> Top-1 / Top-5 / no-evidence precision
    localize_smoke.py              # blob or fixture -> chunk -> localize -> ranked evidence (no verdict)
  data/blobs/                      # runtime, git-ignored: <sha256>.pdf / <sha256>.html
```

## Input processing (stops before claim extraction)

```
InputArtifact ─► InputAdapter ─► ExtractedContent
   text            TextInputAdapter     exact submitted string
   url             UrlInputAdapter      existing Fetcher + parse()
   document        DocumentInputAdapter existing PDF/HTML parsers
   image           ImageInputAdapter    Pillow decode, hashes, injected OCR/QR
   video           VideoInputAdapter    container sniff, injected probe/frames/transcript
```

`ExtractedContent.document` is the existing `ParsedDocument` (pages, sections,
tables, captions). There is no third passage type and no claim extraction here.
URL safety, redirects, sniffing, and the blob store are the acquisition stack;
this layer does not open its own HTTP client. Image and video adapters record URLs found in OCR, QR, or a transcript and do
not fetch them. ffprobe/ffmpeg are optional; without them a video is rejected
instead of given a made-up transcript.

**Speech in videos** is transcribed locally with faster-whisper (`TRANSCRIPTION_PROVIDER`, `WHISPER_*`; see `.env.example`).
It runs in its own bounded process (`WHISPER_PYTHON`, a 64-bit interpreter that has `faster-whisper`), loads its model
lazily and never downloads one unless `WHISPER_ALLOW_DOWNLOAD=true`; fetch a model explicitly with
`<that python> sourceroot/inputs/whisper_worker.py fetch small --model-dir <WHISPER_MODEL_DIR>`.
Segments keep the engine's own start/end times, per-segment confidence and `source="speech"`; cleanup only removes
silence/noise tags, `um`/`uh`, stutters and immediate repeats, and never rewrites words. With no question the transcript
goes through the same main-claim path as any long input (one claim is searched); with a question, through question-guided
selection. No audio is "not applicable", an unavailable or failing engine is `TRANSCRIPTION_UNAVAILABLE`, and speech in a
language outside `TRANSCRIPT_CLAIM_LANGUAGES` is kept and labelled but never turned into claims. Whisper confidence is
provenance only: it never changes ranking or verdicts. `python -m sourceroot.preflight` reports the engine and model.

**Alternative local readers (this machine).** `OCR_PROVIDER=vision` reads screenshots and video frames with the local Ollama vision
model (`inputs/vision_ocr.py`, language only). `TRANSCRIPTION_PROVIDER=whisper_cpp` transcribes with the `whisper-cli` binary and
`ffmpeg` (`inputs/whisper_cpp.py`, `WHISPER_MODEL_PATH`). Links to YouTube and social sites read the title, description or published
preview text (`inputs/youtube.py`, `inputs/link_preview.py`), labelled as preview text, never as the video's speech.
`STANCE_TEXT_EVIDENCE=true` lets the model label shared-word passages for claims with no number (off by default).

## Atomic claims (stops before search)

```
ExtractedContent ─► ClaimSegmenter ─► 0..N AtomicClaim
```

The segmenter proposes spans and language fields. A span that is not copied from
the content is dropped. Numbers are parsed only by `numbers.py`. A statistical
claim also carries the existing single-target `Claim` when that parse succeeds.
`extract_claim()` is unchanged and still handles one statistical sentence.
Search is not run here.

### LLM claim segmenter

`CLAIM_SEGMENTER=llm` (the default; `deterministic` keeps the sentence splitter) builds
`services/segmenter.py::LLMClaimSegmenter`. It reads the content in chunks of at most 3,000
characters through the same `OllamaClient.chat_json` (schema-constrained, one structured repair)
and proposes `ClaimCandidate`s: a **verbatim `source_span`**, a standalone **`normalized_text`**,
the claim type (`statistical`, `factual`, `event`, `quotation`, `attribution`, `causal`,
`comparative`, `other_checkable`), `checkable`, a verbatim `statistic_text`, and the language
fields (population, phenomenon, geography, timeframe, qualifier, attribution, quoted speaker,
comparison target, entities). It returns no numeric value.

`extract_atomic_claims` is still the only judge. A span that is not copied from the content is
rejected, a rewrite that adds a number or wording the content lacks is rejected, and numbers come
from `numbers.py` only. The span is stored as `source_text`, the rewrite as `normalized_text`;
one sentence may yield several atomic claims. A figure `numbers.py` cannot parse (for example
"five days") keeps the claim as a factual claim without a figure and says so in `warnings`.
Output that stays invalid after the repair is a typed failure (`claim segmentation failed: ...`),
never invented claims.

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

## Scholarly retrieval architecture (retrieval only — stops at ranked candidates)

```
ClaimTarget ─► pipeline.build_queries        3-5 deterministic queries; number variants
                                             re-spell only what numbers.py normalized
            ─► SearchProvider.search(q)      injected; OpenAlexClient in v1
            ─► pipeline.dedupe_candidates    DOI > provider id > normalized title (merge, don't drop)
            ─► pipeline.prescreen            title+abstract only; numbers.match_numbers for the statistic
            ─► pipeline.rank_candidates      score desc, provider rank, canonical key
            ─► list[RetrievalCandidate] + RetrievalTrace
```

Scoring is a documented weighted sum (`pipeline/retrieve.py`): numeric match 3.0
**only when the candidate shows claim context** (≥ half the phenomenon terms, or ≥ half
the claim terms in the title, or a phenomenon term plus a population term); a number
with no such context is `numeric_coincidental` 0.75. Number-in-title +0.5, phenomenon
overlap 2.0, population overlap 1.0, title overlap 1.0, open access 0.25. Components are
kept on `RetrievalCandidate.score_terms`.
No LLM, reranker, embeddings, fetching, or citation following in this layer.
Provider failures raise typed `SearchError`s; a per-query failure is recorded in
the trace and the run continues, but if every query fails the error is re-raised
(an outage is never reported as `retrieval_no_candidates`).

`RetrievalCandidate` gained additive optional fields (`external_id`, `authors`,
`publication_year`, `abstract`, `source_name`) so prescreen never re-queries a
provider. No existing contract field changed.

OpenAlex needs no API key. `OPENALEX_MAILTO` opts into the polite pool;
`OPENALEX_API_KEY` is optional. See `.env.example`.

## Crossref provider (not combined search)

`CrossrefClient` implements the same `SearchProvider` interface. `search` queries
`/works`; `lookup_doi` resolves one DOI at `/works/{doi}`. Both return ordinary
`RetrievalCandidate`s (`provider="crossref"`, `found_by=["crossref"]`). DOI text
goes through `normalize_doi`, so `10.1186/…`, `doi:10.1186/…`, and
`https://doi.org/10.1186/…` share one canonical key with an OpenAlex hit.
`dedupe_candidates` keeps that as one source and records both providers on
`found_by`. `retrieve_sources` does not call Crossref. The SearchRouter can.
`CROSSREF_CONTACT_EMAIL` is optional and is not a secret.

## Search router (which provider, not a new ranker)

```
AtomicClaim ─► SearchContext ─► SearchPlan
            ─► run_provider on the selected existing clients
            ─► dedupe_candidates ─► prescreen + rank_candidates
```

Rules are explicit and do not call a model. A statistical claim selects OpenAlex,
Crossref, and SearXNG. An event selects SearXNG. Scholarly indexes are added for
causal, factual, quotation, attribution, and comparative claims only when the
claim has a number or a research term. Image and video inputs do not start image
or video search; the text already extracted from them uses the providers above.
News and historical search are signals only.

One provider outage stays selected on the plan and is recorded as unavailable.
The other providers' candidates are kept (`partial`). Every selected provider
failing is `failed`, which is not the same as `no_results`. `retrieve_sources`
is unchanged and does not go through this router.

`federated_search` is the path that continues after the router. It dedupes
provider hits, ranks them with the existing prescreen, inspects a bounded set
of those parents once through `expand_candidates`, merges the children, and
ranks again with provenance support. The same OpenAlex work returned by
Crossref is one parent, so its references are fetched once. Two different
papers that both cite a report still count as two parents. An expansion error
is recorded on its own and does not hide a provider outage or drop the parents.

## Provenance graph (relationships, not a new search)

`found_by` says which indexes returned a document. A graph edge says how two
documents are related. OpenAlex is never an endpoint. Direction is
`from --relation--> to`: `references` means the first source references the
second, `links_to` means it links to the second, `syndicated_from` means it
appears to come from the second. Depth-1 OpenAlex references and HTML links
become observed edges. The same logical edge can carry more than one
observation, and those observations do not count as extra parents. An inferred
edge is allowed by the model and is not labelled observed. `provenance_graph`
reads a finished federated result. It does not fetch URLs or change ranking.
The graph does not decide which node is the original source.

## Claim-to-evidence comparison (passages, not a verdict)

`compare_claim` takes one atomic claim and a finished federated result. It
keeps the ranked `final_candidates` order, stops after a small bound, and
runs the existing acquire, parse, and localize steps. A statistical claim
uses numeric-first localization. A claim with no number is matched by shared
terms only, and those passages are not treated as confirmed evidence. Fetch
and parse failures are recorded per source and do not stop the others. The
result has no verdict and does not relabel a passage as confirmed or mismatched.

## Evidence stance (one passage, not a verdict)

`classify_evidence` labels how one exact passage relates to one atomic claim:
`supports`, `contradicts`, `repeats`, `contextual`, or `neutral`. Confidence is
how sure the classifier is about that label. It is not the probability that the
claim is true. Only passages Phase 10 accepted as evidence are classified, plus
a passage whose number addresses the same metric but does not match. Term
overlap, failed fetches, and failed parses are skipped. `numbers.py` decides
whether two figures are equivalent; the model cannot call unequal figures
support. A missing exact quote cannot be called support. An article that
attributes a figure to the FAO can be `repeats` while the report's own sentence
is `supports`. Passages and sources stay separate. There is no overall true or
false. The existing Ollama client is used, with one repair attempt. A
provenance graph may be read as context and is not modified.

The model returns `evidence_quote` and `attributed_to` as well as the label. `evidence_quote`
must be an exact substring of the passage and is required for `supports`, `contradicts` and
`repeats`; every `grounded_facts` entry must also be copied from the passage; `attributed_to`
must be a source the passage names (a publisher naming itself, such as "this newspaper", is not
an attribution). A `supports` label that also names another source is sent back once
(`REJECT_SUPPORTS_WITH_ATTRIBUTION`). Anything that fails validation after the one repair is a
typed `StanceFailure` for that passage, and the others are kept. `review_flags`
(`low_confidence` below 0.6, `attribution_wording_with_supports`) are advisory: they never change
a label, and the verdict code does not read them. The passage is fenced as untrusted data in the
prompt, so instructions inside a fetched page are text, not commands. Prompts live in
`services/prompts.py`; `attribution.py` holds the deterministic attribution-wording patterns.

## Source intelligence (independence, not a verdict)

`analyze_source_independence` reads the provenance graph and the stance
labels already produced. It does not search or fetch. `found_by` is which
indexes returned a document; it is not an independence count. No discovered
link means `unknown`, not `independent`. A source is `independent` only when
its own passage states the measurement and nothing in the graph derives that
passage from another source in the set. Reposts, syndication, derivation, and
a repeats stance aimed at a known source are dependence. A bare `links_to`
edge is not. Origin cluster ids are stable. `primary_evidence` means likely
primary evidence for this claim, not a confirmed original source. Support and
contradiction tallies stay separate from how many of those origins are
independent. There is no investigation verdict and no credibility score.

## Deterministic claim verdict (not a report)

`decide_verdict` reads one atomic claim, its stance result, its source
intelligence, and its comparison. It does not call a model. The label is one
of `SUPPORTED`, `CONTRADICTED`, `PARTIALLY_SUPPORTED`, `CONTEXT_CHANGED`,
`FIGURE_MISMATCH`, or `INSUFFICIENT_EVIDENCE`. Counts are qualifying origins,
not pages and not provider hits. A repeats passage never supplies support by
itself. Unknown independence is not counted as independent. One supporting
origin and one contradicting origin stay unresolved. A matching percentage
does not override a changed population, metric, or causal wording.
`numbers.py` decides whether figures match. The frozen `Verdict` model is
left unchanged. This output is structured data, not user-facing prose.

## Persistence and local services

PostgreSQL is the durable investigation store. Redis is the queue, the active-job
lock, and the cache coordinator. Reports are not stored only in Redis.

Start the local services from the repository root:

```
docker compose up -d postgres redis
```

Apply migrations from `backend/`:

```
py -3.14 -m alembic upgrade head
```

`DATABASE_URL` defaults to
`postgresql+psycopg://trustlens:changeme@localhost:5432/trustlens`.
That password is for this local compose file only.

Ordinary `py -3.14 -m pytest` uses `InMemoryInvestigationStore` and does not
need PostgreSQL or Redis. Opt-in checks:

```
py -3.14 -m pytest -m live_postgres
py -3.14 -m pytest -m live_redis
```

The API process that should use PostgreSQL and the queue is
`py -3.14 -m sourceroot.api.serve`. The worker is
`py -3.14 -m sourceroot.worker`. The compose file also defines `api` and
`worker` services that use the same Postgres and Redis. Those containers were
not started in this milestone. Importing the FastAPI app module does not
open those connections. The frontend can poll `GET /api/investigations/{id}`
while a job is queued or running. There is no event stream and no progress
percentage. `current_stage` and `progress` are the stage events the runner
recorded. Stages are not equal units of time.

## HTTP API

`create_app` exposes investigations over HTTP. The routes build an
`InputArtifact`, store a queued investigation, and enqueue its id. They do not
search, fetch, or decide a verdict, and they do not call `runner.run`. Text
and URL use JSON. A document, image, or video is multipart and is passed
through as bytes. URL fetching stays in the existing input adapter, which
keeps the SSRF checks.

`GET /api/investigations/{id}` returns status, current stage, per-claim state, stage events,
warnings, failures, cache metadata, and whether a report exists. `cache_hit` is true only
when this response reused a stored investigation. It is not part of the report and it
does not change stance, independence, or the verdict. Completed and partial
investigations that have a report are reusable for
`INVESTIGATION_CACHE_TTL_SECONDS` (7 days by default). `?force_refresh=true`
skips that reuse and the active-job lock. It does not skip validation or SSRF
checks. An optional `Idempotency-Key` header (at most 200 characters, not an
authentication token) returns the same investigation for a repeated request,
including when force refresh is set. The key is stored as a SHA-256 digest.
`GET /api/investigations/{id}/report`
returns that claim's `TrustLensReport`, or `{"reports": [...]}` when the
submission produced more than one. Those reports are not merged into one
verdict. `FAILED`, `PARTIAL`, and `INSUFFICIENT_EVIDENCE` are normal HTTP 200/201
results. An unknown id is 404. An unexpected exception is a generic 500 with no
traceback.

Results sit in `InMemoryInvestigationStore` for the life of the process.
`GET /api/health` does not call a provider. The default bind is `127.0.0.1:8000`,
and CORS stays closed until `CORS_ALLOWED_ORIGINS` lists explicit origins.

## Investigation orchestration

`run_investigation` accepts one `InputArtifact` and calls the existing adapters
and pipeline stages. It does not search, fetch, classify, or choose a verdict
on its own. The frozen `contracts.Investigation` job record is unchanged.

One submission can yield zero or more atomic claims. Each claim keeps its own
search result, provenance graph, comparison, stance, source summary, verdict,
and `TrustLensReport`. Claims run one after another. One claim's failure does
not drop the others. The investigation is `COMPLETE` when every claim finished
cleanly or there was nothing checkable, `PARTIAL` when at least one claim
finished and another failed or stayed partial, and `FAILED` only when the
submission produced no usable claim output.

Stage events follow the work that actually ran. `compare_claim` still performs
acquisition, parsing, and localization, so those are not separate events.
There is no timer and no progress increment. A clean input with no checkable
claim does not call the search router.

## Structured report (assembly only)

`build_report` turns one atomic claim and the results already produced into a
`TrustLensReport`. It does not search, fetch, classify, or choose a verdict.
The verdict label and reason codes are copied. Evidence items keep the exact
passage text, with page and section when the comparison recorded them. Origin
counts are copied from the verdict or the source summary. Repeats stay separate
from independent origins. A likely primary source is set only when source
intelligence already marked an independent `primary_evidence` source, and it
is not called a confirmed original. Source-trail steps are edges from the
provenance graph, walked at most `REPORT_MAX_TRAIL_DEPTH` hops from each
examined source, and a cycle cannot extend the walk. Distortion points are
only the context and figure reason codes the verdict already carries. A failed
fetch is a limitation and does not drop the rest of the report.

## Combined source retrieval + depth-1 provenance (stops at source discovery)

Important claims often originate outside academic indexes (FAO/WHO/Verizon-style
reports, government PDFs, press releases). `pipeline/sources.py` adds a general
web path and one explicit hop of source expansion:

```
ClaimTarget ─► build_queries (OpenAlex)  +  build_web_queries (SearXNG: "<n>" topic /
                                              <n variant> topic report / topic <n> filetype:pdf / …)
            ─► run_provider x2             either provider may fail; the other still counts
            ─► dedupe_with_index           DOI > canonical URL > provider id > normalized title
                                           (short/generic titles never merge; different DOIs never merge)
            ─► prescreen + rank            + small hints: direct_pdf, report_signal, organization_signal,
                                             scholarly_metadata, linked_from_parent (all < phenomenon 2.0)
            ─► expand_candidates           top N parents, ONCE:
                 scholarly parent ─ OpenAlex referenced_works ──► child  (relation: references)
                 web parent       ─ bounded HTML <a href> fetch ─► child  (direct_pdf | cites | source_link | links_to)
            ─► re-dedupe children into the pool, re-point provenance at survivors
            ─► provenance_support           0.5 per ADDITIONAL distinct parent referencing the same child, cap 1.0
            ─► FINAL rank ─► list[RetrievalCandidate] + list[ProvenanceLink] + SourceRetrievalTrace
```

Rules that matter:

* **Depth is exactly 1.** Children are never inspected; `SOURCE_EXPANSION_MAX_DEPTH` accepts only 0 or 1.
* **Provenance needs evidence.** A `ProvenanceLink` (parent, child, relation, discovered_via, evidence)
  is created only from a structured reference or an actual hyperlink — never because two documents
  mention the same number. Nothing is labelled "original source"; that needs the document opened.
* **Candidate kind is a hint.** `classify_candidate()` (scholarly/report/article/pdf/organization_page)
  and the `.gov/.org/PDF` score hints improve discovery ranking; they do not establish provenance.
* **Link discovery ≠ document acquisition.** `services/linkdiscovery.py` fetches at most
  `LINK_DISCOVERY_MAX_BYTES` of HTML, follows ≤3 redirects (each re-validated), extracts `<a href>`,
  and stops. No article body, no PDF parsing, no passages.
* **URL safety is one reusable function.** `services/urlsafe.validate_url` rejects non-http(s), credential
  URLs, localhost/.local/.internal, loopback, RFC1918, link-local, and hostnames that *resolve* to any of
  those. Search results with unsafe URLs are dropped and listed in the trace as `blocked_urls`.
* **Provider failure is partial by default.** OpenAlex up + SearXNG down returns scholarly candidates
  with `trace.web.failed` set; only when every configured provider fails is the `SearchError` raised.
* **No LLM, reranker, or embeddings** anywhere in ranking.

SearXNG is self-hosted (`SEARXNG_BASE_URL`) with JSON output enabled
(`settings.yml -> search.formats: [html, json]`); `WEB_SEARCH_PROVIDER=none` disables the web path.
Nothing outside `services/searxng.py` sees SearXNG's JSON.

## Document acquisition + parsing (stops at ParsedDocument)

```
RetrievalCandidate -> select_urls -> Fetcher.fetch (per URL) -> FetchResult -> parse -> ParsedDocument | ParseFailure
```

Acquisition (`pipeline/acquire.py`, `services/fetch.py`) answers "can I safely obtain these bytes and what
are they?"; parsing (`parsing/`) answers "what readable content is inside?". Parsers never touch the network
and never decide URL safety.

* **URL preference is deterministic and never invented:** `oa_url` -> `landing_url` -> `url` -> `https://doi.org/<doi>`,
  each only if the field exists, deduplicated by canonical form. Every attempt is kept in
  `AcquisitionResult.attempts` with its reason code; a DOI is a resolver, not a document — whatever comes back
  (landing page, paywall, PDF) is what gets recorded.
* **SSRF safety reuses `services/urlsafe.validate_url`** (DNS-resolved) on the initial URL **and on every redirect
  target before it is followed**. `FETCH_MAX_REDIRECTS=4`; exceeding it is `source_fetch_failed:redirect_limit`.
* **Bounded, streamed download:** `MAX_DOCUMENT_BYTES=15728640`. An oversized `Content-Length` is rejected before
  any body is read; the stream is counted as it arrives and aborted the moment it exceeds the cap (Content-Length is
  never trusted). Connect/read timeouts, `SourceRoot/0.1 academic-capstone` user agent, no cookies, no env proxies.
* **Type is sniffed, not assumed:** `%PDF-` magic and HTML markers win over both extension and `Content-Type`;
  `report.pdf` that returns an HTML error page is stored as `.html`; `download?id=1` that returns a PDF is `.pdf`.
  Images/archives/executables/other are `source_fetch_failed:bad_mime` and are not stored.
* **Content-addressed storage:** bytes are hashed while streaming and written atomically to
  `data/blobs/<sha256>.<pdf|html>`; identical bytes from different URLs share one blob (`blob_reused=True`).
* **Failures are typed** with the frozen registry: `source_fetch_failed:{ssrf_blocked,timeout,too_large,bad_mime,
  http_error,redirect_limit}`; connection failures map to `http_error` with the specific cause in `FetchResult.error`.

Parsing:

* **PDF:** PyMuPDF sorted text blocks per page -> paragraphs, headings (font size / bold heuristics), captions,
  end-of-line hyphenation rejoined, bare page-number footers dropped. Encrypted, signature-less, or MuPDF-repaired
  files with no usable text are `source_parse_failed:corrupt`; `< 200 chars/page` on average is
  `source_parse_failed:scanned_no_text` (no OCR in v1). A page that fails to extract is a warning, not a failure.
* **Tables:** `pdfplumber` when importable, otherwise PyMuPDF `find_tables()` (a port of pdfplumber's algorithm).
  Only pages with ≥3 horizontal ruling lines are scanned (cheap vector pre-filter; 226-page report: 22 s -> 1 s).
  Rows are kept as `ParsedTable.rows` with page, caption and section; text inside a detected table region is not
  duplicated as prose. "No tables" is a warning, never a failure.
* **HTML:** readability-lxml main content + BeautifulSoup structure (title, headings, paragraphs, list items,
  tables, captions). Scripts, styles, nav/header/footer/aside/forms and cookie/ad/share/related containers are
  removed; link-only list items and bare anchors are never body evidence. If readability keeps < 50 % of the
  noise-stripped body text (long multi-section documents), the full body is used instead. JS-only apps and
  publisher redirect stubs are `source_parse_failed:scanned_no_text` with `javascript_required` / `redirect_shell`
  detail — never silently empty. No browser, no JavaScript execution.
* **Isolation:** `parse()` runs the parser in a child process (`PARSE_TIMEOUT_S=60`, `PARSE_IN_SUBPROCESS=true`);
  timeouts, crashes and unreadable output become `ParseFailure`s, never raw tracebacks.

`ParsedDocument` carries `sha256`, `source_url`/`final_url`, `title`, `page_count`, ordered `blocks`
(kind/page/section), `tables` (page/rows/caption/section), `warnings`, `parser`, `parse_ms`, `char_count` — enough
for the next stage to tie passages back to page / section / table / row. `contracts.py` is unchanged.

Note for 32-bit Windows Python: `pdfplumber` depends on `cryptography`, which has no 32-bit wheel; the table backend
then falls back to PyMuPDF automatically (same tests pass against either).

## Evidence localization (stops at ranked passages)

```
ParsedDocument -> chunk() -> Passage[] -> extract_numeric_facts()
               -> numbers.match_numbers(target, fact)
               -> score_context (lexical + proximity + section/header)
               -> LocalizationResult (top-k, threshold, trace)
```

Chunking follows parser structure, not a blind 512-token window:

* **paragraph / list item** — one passage; very short adjacent blocks in the same section merge; very long
  blocks split at sentence boundaries (no overlap). The enclosing heading is `context`, never quoted.
* **heading** — becomes a passage only if it itself states a statistic.
* **caption** — one passage (and context for tables on that page).
* **table row** — one passage per data row. Quoted text is `Header: cell | Header: cell` so `numbers.py` can
  read `14.5%`; `row_cells` + `column_headers` are kept separately so a later UI can show the original row.
  Running headers/footers that repeat ≥3 times are dropped; a genuinely repeated statistic in two places is two passages.

Numeric filter (the only equivalence engine is `numbers.py`):

* every passage already carries `numeric_facts` from `extract_numeric_facts`
* `match_numbers(target.number, fact.number, direction=target.direction)` groups hits as
  **strong** (`exact` / `rounded` / `within_tolerance`) or **compatible** (`range_match` / `transformed` /
  `comparator_satisfied`)
* a passage with no compatible number cannot outrank a numeric candidate
* fallback (topic-only passages) runs **only** when the numeric filter found nothing, is capped, and can
  never pass the evidence threshold

Context scoring (inspectable components; no LLM, no synonyms — `human-caused` does not match `anthropogenic`):

| component | weight | meaning |
|---|---|---|
| `numeric_match` | 4.0 / 3.5 / 3.0 | strong exact/rounded, within_tolerance, or compatible kind |
| `phenomenon_overlap` | 3.0 × fraction | phenomenon terms in the **quoted** text |
| `population_overlap` | 1.5 × fraction | population terms in the quoted text |
| `context_overlap` | 2.0 × fraction | topic terms in section / caption / column headers (not the quote) |
| `qualifier` / `geography` / `time_period` | 0.5 × fraction each | extra ClaimTarget fields, when present |
| `term_proximity` | 1.0 × fraction | topic terms within 300 characters of the matched number |

**Evidence threshold:** a compatible number **and** `context_score >= 1.5` (`MIN_CONTEXT_SCORE`).
Reachable by half the phenomenon terms in the text, or a heading carrying most of the topic, or one
phenomenon term plus one population term with the number nearby. **Not** reachable by a number alone,
or by a single shared word next to the number. Rank-1 is therefore not automatically evidence:
`"Feed contained 14.5 percent CP"` for a livestock-GHG claim is `no_relevant_passage`.

Top-5 ranked candidates are returned. No verdict (`figure_confirmed` / `figure_mismatch`) is produced here.

Frozen development set: `tests/fixtures/localization/eval_set.json` (labels written before weights were chosen).
`eval/localization_eval.py` reports Top-1 / Top-5 / no-evidence precision.

## Setup & run (uv)

```bash
uv python install 3.14
uv python pin 3.14
uv sync
uv run pytest -v                    # offline suite; live tests deselected
uv run pytest -m live_llm -v        # opt-in, needs `ollama serve` + pulled model
uv run pytest -m live_retrieval -v  # opt-in, needs internet (real OpenAlex)
uv run pytest -m live_web_retrieval -v   # opt-in, needs a reachable SearXNG (skips with INFRASTRUCTURE otherwise)
uv run python eval/retrieve_smoke.py --claim livestock   # OpenAlex + SearXNG + depth-1 provenance
uv run python eval/retrieve_smoke.py --claim dbir --scholarly-only
uv run pytest -m live_fetch -v      # opt-in, downloads two stable public documents
uv run pytest -m live_localization -v  # opt-in, FAO blob already in data/blobs/ (no download)
uv run python eval/acquire_smoke.py --claim livestock --pick "global assessment of emissions"
uv run python eval/localization_eval.py
uv run python eval/localize_smoke.py --fixture report_with_tables.pdf --number 14.5% --phenomenon "share of anthropogenic emissions" --population adults
uv run python eval/localize_smoke.py --blob data/blobs/<sha>.pdf --claim livestock --grep "14.5"
```

On Windows consoles set `PYTHONUTF8=1` before running the smoke script (titles contain non-cp1252 characters).

Model selection experiment: see `eval/README.md`.

## Learning from misses

The language model is never retrained. What improves is the system around it, and a person approves every change.

1. **Capture.** With `LEARN_FROM_FAILURES=true`, an investigation that ends with "no checkable claim" is written to `backend/data/learning/failures.jsonl`: the text that was read (800 characters at most), the question, and the near-miss sentences with their scores. The same miss seen again only raises its count. Nothing is stored about the account, and a miss is forgotten 30 days after it was last seen. Because it holds a piece of a user's text, switch this off (`LEARN_FROM_FAILURES=false`) for anything but your own testing.
2. **Review.** `python -m sourceroot.learning review` lists the misses, most frequent first.
3. **Approve.** If a miss was a real, checkable claim, `python -m sourceroot.learning approve ID --cue "comes from"` teaches a phrase that marks such sentences as checkable. Approved phrases live in `lessons.json` and raise the score of matching sentences. If it was rightly ignored, `reject ID`.
4. **Measure.** `python -m sourceroot.learning replay` re-reads the saved misses with today's code and says how many now produce a claim.
5. **Undo.** `forget-cue "phrase"` removes one lesson; `clear` deletes the log and all lessons.

It never changes verdict rules, the stance prompt or the held-out sets, so the frozen evaluation stays valid. It is not unsupervised on purpose: a 9B model marking its own homework drifts, and a wrong automatic lesson would quietly change which claims a fact-checker investigates.
