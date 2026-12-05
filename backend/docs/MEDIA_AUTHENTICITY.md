# Media authenticity (AI or Not)

Does an image, a video or a voice carry an AI-generation signal? This is a **separate question from "is the claim
true"**. The two never mix:

* Nothing in `sourceroot/authenticity` reads a claim, evidence or a verdict, and nothing it returns is read by them.
* The result is attached to each report as its own `media_authenticity` section, *after* the verdict is final.
* AI-generated media can carry a true claim; real-looking media can carry a false one. Both stay possible.

## Off by default

`MEDIA_AUTHENTICITY_ENABLED=false`. With it off, no provider is built, nothing is sent anywhere, and the report's
`media_authenticity` is `null`. Turning it on needs `AIORNOT_API_KEY` in the **environment** (never in a file that is
committed, never in the frontend, never in a log). With the flag on and no key, every media investigation completes
normally and its section says `MEDIA_AUTHENTICITY_UNAVAILABLE` / `missing_api_key`.

## Layout

| Module | Role |
| --- | --- |
| `provider.py` | `MediaAuthenticityProvider` (`analyze_video`, `analyze_image`, `analyze_audio`) and the HTTP transport seam. The rest of TrustLens depends only on this. |
| `aiornot.py` | The only module that knows AI or Not: endpoints, report names, status-code mapping. |
| `service.py` | Hash -> cache -> circuit -> window -> provider -> result. Never raises. |
| `models.py` | `MediaAuthenticityResult`, `ProviderReport`, the deterministic assessment. |
| `circuit.py`, `metrics.py` | Temporary provider circuit + health, internal counters. |
| `clip.py` | Which segment of a long video is sent, and cutting it with ffmpeg. |
| `hook.py` | The thin seam the runner calls (start after claims are known, join in `_finish`). |

## What is sent (and paid for)

| Media | Request | Never |
| --- | --- | --- |
| Video | one `POST /v2/video/sync` with `only=ai_video&only=ai_voice` | `ai_music`, `deepfake_video`, a second voice request |
| Silent video | the same, with `only=ai_video` | |
| Image | `POST /v2/image/sync` with `only=ai_generated` (always explicit; the API default runs extra paid reports) | deepfake, nsfw, quality, reverse search |
| Audio only (a container with a sound track and no picture) | `POST /v1/reports/voice` | music |
| Deepfake | only with `MEDIA_DEEPFAKE_ENABLED=true` **and** a confirmed face **and** (an explicit request **or** the suspicious-media policy) | automatic use |

No face detector ships with TrustLens, so face presence is "unknown" and a deepfake check is never run until one is
supplied (`FaceDetector`). The explicit request is an internal artifact flag, not an HTTP field.

## Cache

`media bytes -> SHA-256 -> lookup` before any request. Key = SHA-256 + provider and report version + requested
report types + `AUTHENTICITY_PROCESSING_VERSION` (+ the segment for a long video). A hit never calls the provider and
works even while the circuit is open. Entries hold only the provider's report: no user, investigation, filename or
upload. Identical bytes from different users share an entry. Partial and failed answers are not cached.
`MEDIA_AUTHENTICITY_CACHE_TTL_S=0` turns it off.

## Failure states (none of them fails an investigation)

`MEDIA_AUTHENTICITY_UNAVAILABLE` (with `reason`: `missing_api_key`, `invalid_api_key`, `provider_unavailable`,
`malformed_response`, `unsupported_media`, `clip_failed`, `circuit_open`), `..._QUOTA_EXHAUSTED`, `..._RATE_LIMITED`,
`..._TIMEOUT`, `..._PARTIAL`. The state also appears once in the investigation's `warnings`. A result whose check failed
for a transient reason is not reused from the result cache; an unsupported file is.

Quota exhaustion and a rejected key open the circuit for `MEDIA_AUTHENTICITY_CIRCUIT_COOLDOWN_S`; a rate limit pauses
for `Retry-After`; three failures in a row also open it. After the cooldown one trial request decides.

## Long videos

Up to `MEDIA_AUTHENTICITY_FULL_VIDEO_MAX_S` (30 s, AI or Not's own advice) the whole video is sent. Longer: a
`MEDIA_AUTHENTICITY_WINDOW_S` segment around the selected claim's timestamp (from Whisper / OCR), or the opening
segment when there is none. The result records `analyzed_start`, `analyzed_end` and `full_media_analyzed=false`; an
unknown duration, or a provider that says it tested less than it was sent, is never reported as a full analysis.

## Honest limits

* The tests use a scripted transport shaped like the documented responses. They prove how requests are built and how
  documented shapes are read, not how the live service behaves.
* How AI or Not reports `confidence` for a *negative* answer, and the exact status code for an exhausted quota, are
  unverified until the controlled live tests. Quota-versus-rate-limit is told apart by status code and wording.
* "No AI-generation signal" is not proof that media is authentic.
