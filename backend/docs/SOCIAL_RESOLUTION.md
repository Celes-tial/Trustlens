# Shared social URL resolution (X first)

A shared post such as `https://x.com/<handle>/status/<id>` is not a web page. The platform usually refuses a
server-side fetch, so "fetch the URL, read the article" fails. TrustLens separates two questions that a naive
design would merge:

- **A. Social content recovery**: what did the post say?
- **B. Claim verification**: is what it says supported by independent evidence?

A failed direct fetch is not a failed investigation. But a page that helped answer A never counts as an answer to B.

```
shared URL -> URL validation (SSRF) -> platform detection -> SocialURLResolver -> RecoveredSocialContent
           -> claim gate / discovery / question selection (existing) -> NEW claim search plan
           -> evidence -> provenance -> verdict -> report (SOCIAL SOURCE + claim + evidence + verdict)
```

Everything after `RecoveredSocialContent` is the existing pipeline. The runner knows no platform: the input adapter
(`sourceroot/social/adapter.py`) is the only entry, reached through `InputAdapterRegistry`.

## What is and is not done

| Does | Does not |
|---|---|
| One safe, unauthenticated public GET of the post URL (existing `Fetcher`, SSRF-validated on every hop) | Log in, use or store cookies, automate a personal session |
| The platform's public embed endpoint (`publish.twitter.com/oembed`, documented, free, allowlisted) | Solve or evade an anti-bot check, rotate identities, read protected posts |
| Search recovery through the router's existing web provider (exact URL, post id, handle + id, a quoted fragment) | Call a paid API (none is required; `OfficialPostSource` is a hook for a later, optional client) |
| Download the post's **public** media from the platform's own CDN only, into the existing image/video pipeline | Open any URL found inside a post (links and QR destinations are only scanned) |

## Recovery ladder (X)

1. **Direct public fetch.** A normal page gives `og:description`; a login wall or script shell is detected and recorded as
   `NO_POST_CONTENT` (blocked), never mistaken for the post.
2. **Official hook** (`OfficialPostSource`), if a deployment configures one. None ships.
3. **Public embed (oEmbed).** First-party text, author, date and id.
4. **Search recovery**, at most `SOCIAL_RECOVERY_MAX_QUERIES` queries, stopping at a platform-quality answer.

### Scoring (`scoring.py`, deterministic, no model)

A hit counts only when anchored to *this* post: the platform's own URL (`exact_url`), the post id in its URL/snippet
(`post_id`), or the handle plus a verbatim quotation that **two different sites** agree on (`handle_text`). A page that
only mentions the same person is dropped; so is a different post id and a page dated before the post existed (an X id
encodes its creation time). Agreement is judged across distinct registrable domains; two copies on one site count once.

| Confidence | Meaning |
|---|---|
| `HIGH` | the platform's own text or page, or two strongly anchored sites plus the handle |
| `MEDIUM` | one id-anchored copy, or two weak sites; or a conflict resolved by a clear majority |
| `LOW` | anything else, including a paraphrase |
| `UNRECOVERED` | nothing reliable |

| Wording | Meaning |
|---|---|
| `EXACT_TEXT` | the platform's own text, or two sites agree word for word |
| `PARTIAL_TEXT` | one third-party copy, or any truncated text |
| `PARAPHRASE` | a description only; never put in quotation marks as the post's words |
| `UNKNOWN` | not recovered |

Conflicting copies are never merged: the platform's own text wins, else a clear multi-site majority (capped at
`MEDIUM`), else the text is withheld and the post is `SOCIAL_CONTENT_NOT_RECOVERED`.

## Recovery sources are not evidence

`recovery_sources` (pages used to reconstruct the post) and `verification_sources` (what the report weighs) are separate
groups. During the claim search, `federated_search(exclude=...)` drops, with a reason, every result that is:

- a page recovery used, or the post itself under any host alias (`recovery_source`, `the_post_itself`);
- a page that names the post id (`mentions_post_id`: archives, thread readers);
- a page whose title/snippet repeats a long verbatim run of the post (`repeats_the_post`: copies, "a post says ...").

Government, military and academic hosts are exempt from the echo rule only: an official document may quote a post and
is still an independent origin. A page that merely *paraphrases* the post, with no id and no quoted run, is not caught
here; the existing provenance/independence analysis (attribution, copying, citation chains) handles that case.

## Typed outcomes

| Code | Where | Effect |
|---|---|---|
| `SOCIAL_CONTENT_NOT_RECOVERED` | failure / `terminal_code` | the run `FAILED`, typed, with `social_source` explaining how far recovery got |
| `SOCIAL_PLATFORM_UNSUPPORTED` | failure / `terminal_code` | a platform with no resolver yet, **and** its page could not be read (if it can be, it is read exactly as before) |
| `SOCIAL_DIRECT_FETCH_BLOCKED` | warning | the platform refused; the text came from another route |
| `SOCIAL_CONTENT_RECOVERED_INDIRECTLY` | warning | exact wording from indexed public copies |
| `SOCIAL_CONTENT_PARTIALLY_RECOVERED` | warning | partial text, a paraphrase or low confidence: the run is `PARTIAL`, never `COMPLETE` |
| `SOCIAL_MEDIA_UNAVAILABLE` | warning | the post has media that was not analysed; the text still is |

A partially recovered post is not reused from the result cache; any other social result is reused for at most 6 hours.

## Media

States: `MEDIA_AVAILABLE`, `MEDIA_UNAVAILABLE`, `MEDIA_BLOCKED_BY_PLATFORM`, `MEDIA_NOT_PRESENT`, `MEDIA_UNSUPPORTED`.
`MEDIA_AVAILABLE` is set only after the bytes went through the existing OCR / Whisper / QR / authenticity code. A
downloaded image with no OCR engine is `MEDIA_UNAVAILABLE` (`ocr_unavailable`), not analysed. Only the platform's media
CDN is contacted (`twimg.com` for X), at most 2 images and 1 video, within the usual upload limits. Media bytes are
never cached.

## Links inside a post

`links.py` lists the links in a post and renders the security layer's URL analysis (`sourceroot/security/url.py`, see
`docs/SECURITY_INTELLIGENCE.md`) as the flags this section has always shown, without opening anything: platform wrapper (`t.co`),
shortener, plain `http`, credentials in the URL, IP-address host, punycode / non-ASCII host, risky TLD, look-alike of a
well-known brand, login/verify page, crypto/giveaway terms, wallet address. Risk is `NONE`, `LOW` or `ELEVATED`. QR destinations
decoded from a post image are scanned the same way. The report's separate `security` section analyses the same links, the
post's wording and any QR codes, and a dangerous link never prevents the already-recovered post text from being analysed.

## Caching

Namespace `social` of the shared artifact store. Key: `SOCIAL_RESOLUTION_VERSION` + platform + post id (so `?s=20` and
`twitter.com`/`x.com` share one entry, and a version bump invalidates everything). TTL `SOCIAL_CACHE_TTL_S` (6 h): full
for the platform's own text, half for an indirect reconstruction, a quarter for low confidence. Never cached: a post
that could not be recovered, anything flagged protected/private, media bytes, and anything tied to a user or an
investigation.

## Configuration

`SOCIAL_RESOLUTION_ENABLED`, `SOCIAL_DIRECT_FETCH_ENABLED`, `SOCIAL_OEMBED_ENABLED`, `SOCIAL_SEARCH_RECOVERY_ENABLED`,
`SOCIAL_MEDIA_ENABLED`, `SOCIAL_CACHE_TTL_S`, `SOCIAL_RECOVERY_MAX_QUERIES`. See `.env.example`. With
`SOCIAL_RESOLUTION_ENABLED=false` every URL takes the original web path.

## Counters and logs

`sourceroot.social.metrics.METRICS`: `social_urls_seen`, `social_direct_fetch_success`, `social_direct_fetch_blocked`,
`social_search_recovery_attempts`, `social_recovery_success`, `social_recovery_partial`, `social_recovery_failed`,
`social_media_available`, `social_media_unavailable`, `social_cache_hits`, `social_resolution_ms`. One `social_resolution`
line per resolution on the `sourceroot.timing` logger: platform, status, method, confidence, wording, counts, timing. No
post text, credential or cookie is logged.

## Adding a platform

Implement `SocialURLResolver.resolve(target, ctx) -> RecoveredSocialContent` for it (`resolver.py` already has the
stubs and `detect_social_platform` already recognises the URLs), register it in `default_resolvers()`, and give it a media
host allowlist in `adapter.py`. The runner, scoring of recovery sources, exclusion guard, cache, report section and
contract need no change.
