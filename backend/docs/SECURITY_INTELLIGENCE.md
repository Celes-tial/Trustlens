# Security and scam intelligence

TrustLens answers four separate questions about shared content, and they never feed each other:

| Question | Result | Where |
|---|---|---|
| Is the factual **claim** supported? | verdict | `report.verdict`, evidence, sources |
| Does the **media** show synthetic signals? | `media_authenticity` | `sourceroot/authenticity` |
| What did the shared post actually **say**? | `social_source` | `sourceroot/social` |
| Is **interacting** with the content (a link, a QR code, a payment request, a file) dangerous? | `security` | `sourceroot/security` (this document) |

Real media + a true claim + a phishing link: the claim is `SUPPORTED`, the security result is `HIGH`. An AI-generated video + a
legitimate link + a true claim: the media shows a synthetic signal, the claim is `SUPPORTED`, security is `LOW`. There is no code
path from the security result to a verdict, a status, a warning code or the media result, and none the other way. A test reads the
verdict, stance, comparison, provenance and federated-search modules and fails if any of them mentions the security package.

The layer is **local and deterministic**: no model, no score, no paid reputation service (no VirusTotal, Google Safe Browsing,
PhishTank or URLhaus), and no URL found in any content is ever opened. A destination is analysed as TEXT.

```
Input
  |  preflight()   BEFORE any fetch or parse: URL shape + the SSRF validator, file magic bytes   -> may BLOCK
  v
existing extraction (SSRF-safe fetcher, parsers, OCR, Whisper, QR decoder)   - every redirect hop validated before it is requested
  |  assess()      AFTER extraction: links, redirect chain, QR codes, file findings, scam wording,
  v                identity vs domain, prompt-injection text, and (only when warranted) a security evidence search
SecurityAssessment  ->  report.security / investigation.security   (its own section)
  |
normal TrustLens processing, unchanged: media authenticity, claim verification, independent evidence, verdict
```

## What it reuses

| Need | Existing code, unchanged in policy |
|---|---|
| Is this destination allowed? | `services/urlsafe.validate_url` (the validator every fetch uses). The only additions are inside that module: `classify_ip` (which kind of non-public address, for explanations), recognition of the legacy numeric IPv4 forms a resolver turns into 127.0.0.1 (`2130706433`, `0x7f000001`, `127.1`), and RFC 6598 shared space (`100.64.0.0/10`, which contains Alibaba's metadata address) as non-public |
| Redirects | `services/fetch.Fetcher` validates every hop **before** requesting it and records the chain (`redirect_chain`, `blocked_url`). The security layer only reads that record |
| Parsers | `parsing/` (PyMuPDF and the HTML parser, in a bounded child process, no script ever runs); the images go through Pillow with pixel limits (`inputs/image.py`) |
| Prompt-injection detection | `sourceroot/injection.py` (stance-label forms) plus extra phrasings (system-prompt disclosure, "trust this source", "do not cite", past-tense labels). The defence is unchanged: external text is fenced as data in every prompt and `pipeline/stance.py` refuses an answer that does exactly what a passage asked |
| QR | the existing `QRDecoder` interface. A real decoder (OpenCV, optional, isolated) is new |
| Cache, metrics, typed errors, report/warning models | `cache/artifacts` (new `security` namespace), `pipeline/timing.log_timing`, `InputProcessingError` + a typed `SECURITY_BLOCKED` code, `TrustLensReport` |

## Output: `SecurityAssessment`

`status` is one of `NO_HIGH_RISK_SIGNALS`, `REVIEW_RECOMMENDED`, `LIKELY_SCAM`, `BLOCKED`, `INCONCLUSIVE`, `UNAVAILABLE`.
`risk_level` is `LOW`, `MEDIUM`, `HIGH`, `CRITICAL` or `UNKNOWN`. `confidence` is `HIGH`/`MEDIUM`/`LOW`. There is no
percentage because nothing here is a calibrated model. The words are deliberate: never "safe", never "malware", never
"confirmed"; `NO_HIGH_RISK_SIGNALS` means "nothing high-risk in what could be examined", and `limits` lists what could not be
(no OCR engine, no QR decoder, an unreadable file).

Every strong result answers four questions in `summary`: WHAT was detected (`headline`), WHY (`why`), WHAT supports it
(signals with a short excerpt and, for OCR text, the location and reading confidence; security evidence), and WHAT to do or
avoid (`recommended_action`). The section also says plainly: *Destinations were analysed as text and were not opened.*

## URL technical analysis (`security/url.py`)

Every URL is analysed before anything fetches it, without DNS and without opening it. Credentials and query strings are
**never copied** into the result. Signals:

| Signal | Meaning |
|---|---|
| `PRIVATE_NETWORK_DESTINATION`, `METADATA_IP_DESTINATION` | loopback, RFC 1918, link-local, ULA, shared, unspecified; cloud metadata (169.254.169.254, 100.100.100.200, ...) |
| `OBFUSCATED_IP_HOST`, `RAW_IP_HOST` | `http://2130706433/`, `http://0x7f.0.0.1/`; a bare public IP |
| `EMBEDDED_CREDENTIALS`, `DECEPTIVE_USERINFO` | `user:pass@host`; `https://paypal.com@evil.example/` (critical) |
| `UNUSUAL_PORT`, `LONG_URL`, `ENCODED_PATH`, `EXCESSIVE_SUBDOMAINS`, `RISKY_TLD`, `INSECURE_HTTP` | shape hints, mostly weak |
| `URL_SHORTENER`, `PLATFORM_LINK_WRAPPER` | the real destination is hidden until opened |
| `PUNYCODE_DOMAIN`, `MIXED_SCRIPT_DOMAIN`, `CONFUSABLE_DOMAIN`, `LOOKALIKE_DOMAIN` | see below |
| `SUSPICIOUS_LOGIN_PATH`, `EXECUTABLE_DOWNLOAD`, `DOWNLOADABLE_FILE`, `CRYPTO_TERMS_IN_URL`, `DANGEROUS_URI_SCHEME` | path/extension/scheme |

### Look-alike domains (`security/domains.py`, `brands.py`)

The host is lower-cased, NFKC-normalised, converted with IDNA, reduced to its registrable domain (a small suffix table plus the
hosts that give sub-domains to anyone, so `paypal.github.io` is not PayPal) and inspected per script. A look-alike is judged on a
*skeleton*: accents dropped, other-script look-alikes mapped to Latin, digits read as the letters they imitate (`paypa1`), `rn`
read as `m`. A skeleton match against a known brand's name, on a domain that is not the brand's, is a look-alike
(`rnicrosoft.example`, `g00gle.example`, `app1e.example`, `аррӏе.com`). Kinds, by strength: homoglyph / digit swap / letter swap
(strong), brand name in a domain that is not theirs / brand's domain as a sub-domain (moderate), one letter away (weak). A typo is
**never** enough on its own.

## Identity versus domain (`security/scam.py`)

The text must *speak as* a brand ("Microsoft Security:", "your PayPal account", "this is Amazon support") to count as a claim; a
mention ("I use Microsoft Word") is nothing. A well-known person counts only next to an offer (a giveaway, a doubling, a donation
drive), and not when the post's own account is that person. `IDENTITY_DOMAIN_MISMATCH` needs all of: a claim, a non-official
destination, and an ask (a credential or payment request, account pressure, a look-alike or login path).

## Scam wording (`security/scam.py`)

Readable, named rules: `CRYPTO_GIVEAWAY`, `SEND_MONEY_FIRST`, `UNREALISTIC_RETURN`, `GUARANTEED_RETURN`, `DOUBLE_YOUR_CRYPTO`,
`CREDENTIAL_REQUEST`, `PASSWORD_REQUEST`, `MFA_CODE_REQUEST`, `SEED_PHRASE_REQUEST`, `CRYPTO_WALLET_REQUEST`/`_ADDRESS`,
`ADVANCE_PAYMENT`, `PRIZE_REQUIRES_PAYMENT`, `GIFT_CARD_PAYMENT`, `REMOTE_ACCESS_REQUEST`, `ACCOUNT_SUSPENSION_PRESSURE`,
`URGENCY`, `UNREALISTIC_REWARD`, `JOB_PAYMENT_SCAM`, `INVOICE_PAYMENT_SCAM`, `ROMANCE_PAYMENT_SIGNAL`, `SUPPORT_TECH_SCAM`,
plus `IMPERSONATION_SIGNAL`, `PUBLIC_FIGURE_IMPERSONATION`, `SUSPICIOUS_EXTERNAL_DESTINATION`. ("Act now" and "offer ends in 10
minutes" are both `URGENCY`.) Guards: a request that is negated ("never share your seed phrase") does not fire; text that
warns about scams (two distinct cues, e.g. "scammers" and "the FTC warns") is stepped down two levels so a warning is not scored
like the scam it describes, unless it also denies being a scam; OCR text read below 0.6 confidence cannot make a strong claim;
zero-width characters do not hide a pattern. "Send 0.1 BTC and receive 1 BTC back" is read as a fixed 10x promise for money sent
first. For message-like text (an email screenshot) the sender name and address, phone numbers, wallet-like strings and amounts
are extracted as *observations* (OCR text is read, not verified). No raw email parser exists; header checks (SPF/DKIM/DMARC,
Reply-To/From/Return-Path mismatch) would attach to `scam_analysis.message_fields`.

## QR codes (`security/qr.py`, `qr_decoder.py`, `qr_worker.py`)

A QR payload is data and is **never opened**. The decoder (OpenCV's detector, optional; without it QR is reported as "not
configured") runs in a bounded child process that is handed raw grey pixels, so no file format is parsed there and a hang costs
one timeout. Payloads are classified as `QR_URL` (analysed by the same URL analyser, with `QR_PRIVATE_DESTINATION` /
`QR_LOOKALIKE_DOMAIN`), `QR_CRYPTO_WALLET` (a wallet-like address or a `bitcoin:`/`ethereum:` URI, by shape only) or
`QR_TEXT_ONLY` (Wi-Fi, phone, contact and one-time-password records have their secrets redacted). At most `SECURITY_QR_MAX_CODES`
distinct codes are examined; identical codes count once. Videos are scanned on a few evenly spaced keyframes
(`SECURITY_QR_MAX_FRAMES`) when a decoder is configured.

## Files (`security/files.py`)

Compared from the **bytes**: extension, declared MIME, magic numbers, parser. `FILE_TYPE_MISMATCH`, `UNSUPPORTED_FILE`,
`MALFORMED_FILE`, `TRUNCATED_FILE`, `OVERSIZED_FILE`, `DECOMPRESSION_RISK` / `SUSPICIOUS_DIMENSIONS` (from the image header,
without decoding it), `UNEXPECTED_TRAILING_DATA` (bytes after the end of a PNG/JPEG/WebP: "unexpected trailing data", never
"malware found"), `PDF_ACTIVE_CONTENT` / `PDF_EMBEDDED_FILE` (JavaScript, open actions, embedded files are *named*, never run or
opened; markers inside compressed object streams are not visible and the finding says so). No steganography detector exists and
none is claimed. **Encrypted or unreadable** content (an encrypted PDF, high-entropy bytes in no known format) gives
`ENCRYPTED_OR_UNREADABLE_CONTENT` + `SECURITY_ANALYSIS_LIMITED` and status `INCONCLUSIVE`: TrustLens does not decrypt or
brute-force anything and does not call unreadable content harmful.

## Blocking versus warning

Only continuing that would itself create technical risk **blocks** (typed failure `SECURITY_BLOCKED`, `security.blocked`, status
`BLOCKED`, nothing fetched): a private, loopback, link-local or metadata destination (also when a name resolves to one, or a
redirect leads to one), `javascript:`/`file:`/`data:` links, a program (PE, ELF, Mach-O, shell script, `.lnk`) presented as a
document, image or video. Everything else warns and the run continues: look-alike domains, crypto giveaways, urgency,
impersonation, suspicious QR codes (a QR code or a link inside a post pointing at 127.0.0.1 is *flagged*, never fetched, and does
not block), credential requests. A dangerous link inside a post never prevents analysis of the post text that was already safely
recovered (the link itself is never followed).

## Risk policy (`security/aggregate.py`)

Signals belong to a **category** (technical, identity, payment/credential, social engineering, external evidence) and a
**family** (one idea seen several ways). Repeating a phrase or stacking weak hints adds nothing; the level rises only when
independent kinds of evidence agree:

| Rule | Level |
|---|---|
| a critical technical or payment/credential signal (e.g. a request for a wallet recovery phrase) | HIGH |
| strong signals in 2 independent categories (`SECURITY_HIGH_MIN_STRONG_CATEGORIES`) | HIGH |
| a strong scam pattern + impersonation + a suspicious destination | HIGH |
| authoritative security evidence for the same pattern + a moderate signal | HIGH |
| one category with a strong signal, or moderate signals in 2 categories (`SECURITY_MEDIUM_MIN_MODERATE_CATEGORIES`) | MEDIUM |
| anything weaker, or nothing | LOW |

HIGH is `LIKELY_SCAM` when the evidence includes a scam pattern and `REVIEW_RECOMMENDED` when purely technical; MEDIUM is
`REVIEW_RECOMMENDED`; LOW is `NO_HIGH_RISK_SIGNALS`; only "could not inspect" signals give `INCONCLUSIVE`. The rule that fired is
returned in `aggregation`. Urgency alone is LOW; impersonation alone is LOW; impersonation + a credential request + a look-alike
domain is HIGH. Prompt-injection signals are about TrustLens itself and never raise a scam level.

## Security evidence (`security/evidence.py`)

Three kinds of source never mix: **social recovery** sources reconstruct what a post said; **fact verification** sources are
weighed for the claim; **security evidence** sources describe the scam *pattern*. An FTC page on celebrity giveaway scams
supports the security explanation; an official company announcement can support or contradict the claimed giveaway; a news
article quoting a scam post can help reconstruct it. They are listed in different fields and a test asserts the sets are disjoint.

The search runs only when the deterministic assessment already reached MEDIUM/HIGH on content-level evidence, a recognised
pattern exists, and a web provider is configured. Queries come from the pattern and the named identity ("celebrity cryptocurrency
giveaway scam consumer warning"), never from the post's text, link, wallet or handle. Results are filtered by rule (a safe public
URL, a host in the authority tables - law enforcement, government, the claimed brand's own site, security organisations,
reputable reporting - never a user-content host, a scam word and a topical word in the title or snippet), capped at 5 (2 per
domain), and no model reads them. The snippet is the only passage kept. Evidence never proves *this exact message* is fraudulent
and the wording says so. Raw search results are cached in the `security` namespace of the shared public artifact store
(`SECURITY_CACHE_TTL_S`, 6 h) and expire.

## Caching and privacy

Cached: raw public search results for a security-evidence query. In-process memo only: host normalisation. **Not cached**: decoded
QR payloads (a boarding pass or a Wi-Fi record is personal data), anything from a user's file or text. Nothing keyed by a user or
an investigation. An unavailable or failing security analysis is an `UNAVAILABLE` section and never fails a run.

A stored investigation result is reused as before (`CACHE_PIPELINE_VERSION` stays `9`: the verdict pipeline is unchanged), with two
rules so a stale reputation does not live forever: a result that carries a security finding (a warning, or authoritative
evidence) is reused for at most 6 hours (`SECURITY_RESULT_TTL_S`), and a result whose security analysis was `UNAVAILABLE`, or
whose evidence search failed, is never reused (it describes that moment, not the input). Results stored before this phase have
`security: null` until they expire.

## Settings (`.env.example`)

`SECURITY_ENABLED`, `SECURITY_QR_ENABLED`, `SECURITY_QR_MAX_CODES`, `SECURITY_QR_TIMEOUT_S`, `SECURITY_QR_MAX_FRAMES`,
`SECURITY_EVIDENCE_SEARCH_ENABLED`, `SECURITY_EVIDENCE_MAX_QUERIES`, `SECURITY_CACHE_TTL_S`,
`SECURITY_HIGH_MIN_STRONG_CATEGORIES`, `SECURITY_MEDIUM_MIN_MODERATE_CATEGORIES`, `SECURITY_MAX_IMAGE_PIXELS`. With
`SECURITY_ENABLED=false` no preflight runs, `security` is `null`, and inputs take the original path (the fetcher's own SSRF
validation still applies). The optional QR dependency is the `qr` extra (`opencv-python-headless`); `segno` is a dev-only
dependency used to generate test QR codes.

## Counters and logs (`security/metrics.py`)

`security_checks`, `security_blocked`, `security_review_recommended`, `security_high_risk`, `security_ssrf_blocks`,
`security_redirect_blocks`, `security_qr_detected`, `security_lookalike_domains`, `security_impersonation_signals`,
`security_crypto_scam_signals`, `security_credential_requests`, `security_prompt_injection_signals`,
`security_file_mismatches`, `security_evidence_searches`, `security_total_ms`. One `security_assessment` line per assessment on
the `sourceroot.timing` logger with status, risk, rule, counts and milliseconds: no text, link, wallet or credential.

## Future providers

`security/reputation.py` fixes the shape of a `URLReputationProvider` (`check(url) -> ReputationVerdict | None`, asked only about
the URL text, never the page) and ships `NoReputationProvider`. A listed answer would become an `EXTERNAL_EVIDENCE` signal through
the same aggregation. Nothing imports a client for any external service.

## Known limits

Signals are text patterns, not understanding: a scam in a language other than English is not read, a paraphrased pitch can slip
below the rules, and the brand/person tables are small. The look-alike check knows the brands in `brands.py` only. The PDF check
cannot see markers inside compressed object streams. QR decoding is as good as OpenCV's detector on the picture it is given.
OCR text can be wrong; low-confidence readings are capped. The evidence search depends on what the configured search engine
indexes and uses snippets, not page text. A `NO_HIGH_RISK_SIGNALS` result is the absence of findings in what was examined, not a
statement that the content is trustworthy.
