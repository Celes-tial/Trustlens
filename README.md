# TrustLens

TrustLens checks a claim you found online: a link, a screenshot, a document, a video or plain text.
It finds evidence, traces where each source got its information, compares the claim with that
evidence, checks whether the sources are independent, and writes a report you can audit.

**The language model only reads language. It never decides true or false.** Fixed rules decide which
sources are independent and what the verdict is.

### Watch the demo (2 minutes)

[![TrustLens demo video: click to play](docs/media/trustlens-demo-poster.jpg)](docs/media/trustlens-demo.mp4)

*Click the picture to play the video. It shows a claim being checked, from upload to verdict, the assistant and the account pages.*

---

## Contents

1. [Quick start](#quick-start)
2. [How it works](#how-it-works)
3. [Project layout](#project-layout)
4. [Settings](#settings)
5. [Documentation](#documentation)
6. [Known gaps](#known-gaps)

---

## Quick start

You need a Mac with [Homebrew](https://brew.sh) and [Ollama](https://ollama.com/download).

1. **Set up once:** run `./scripts/setup.sh`.
   It installs PostgreSQL and Redis, creates the database, installs the Python packages and downloads the model (`qwen3.5:9b`).
2. **Add your settings:** `setup.sh` copies `backend/.env.example` to `backend/.env`. Fill in your own values there.
   `backend/.env` is never committed.
3. **Allow the login page:** in your Supabase dashboard, go to Authentication > URL Configuration > Redirect URLs and add `http://localhost:8000/auth/`.
4. **Start the app:** run `./scripts/start.sh` (or double-click `Start TrustLens.command`).
5. **Open it:** go to http://localhost:8000/, then sign up and log in.

To stop it, run `./scripts/stop.sh`. Logs are written to `.run/`.

**On a phone** (HTTPS is needed for the camera): after `start.sh`, run `./scripts/tunnel.sh`. It needs `brew install cloudflared` but no account.
It prints a temporary `https://….trycloudflare.com` address. While the tunnel runs, the login page is on the public internet, so stop it with `./scripts/tunnel.sh stop` when you are done.

---

## How it works

```
Browser  (frontend/)
  |  log in / sign up ............ Supabase Auth
  |  every request carries  Authorization: Bearer <Supabase token>
  v
API  (backend/sourceroot/api, FastAPI) — also serves the frontend at /
  |  checks the token, saves the submission in PostgreSQL, puts the job on Redis
  v
Worker  (backend/sourceroot/worker)
  |  1. read the input (web page, OCR for images, speech-to-text for video)
  |  2. the model splits the text into claims                    services/segmenter.py
  |  3. search OpenAlex, Crossref and SearXNG; follow references   (no model)
  |  4. fetch the documents and find the matching passages         (no model)
  |  5. the model labels each passage: supports / contradicts / repeats / contextual / neutral
  |                                                                pipeline/stance.py
  |  6. fixed rules decide source independence and the verdict    (no model)
  v
PostgreSQL (the full result as JSON)  ->  the browser polls the API and draws the report
```

The possible verdicts are **Supported**, **Partially supported**, **Contradicted**, **Figure mismatch**, **Context changed** and **Insufficient evidence**.

---

## Project layout

| Folder | What is in it |
|---|---|
| `frontend/` | The web app: home, upload, progress, report, reports list, assistant and settings (`app.js`), the API calls (`backend.js`), styles, and the Supabase login pages (`auth/`). |
| `backend/sourceroot/` | The Python backend. The folders inside it are listed below. |
| `backend/migrations/` | Database migrations (Alembic). `start.sh` applies them. |
| `backend/docs/` | Technical reference for each part of the backend (see [Documentation](#documentation)). |
| `docs/` | The project change log. |
| `scripts/` | `setup.sh` (run once), `start.sh`, `stop.sh`, `tunnel.sh`, and `check-js.sh` (syntax-checks the frontend). |
| `app/`, `components/` | The team's earlier Next.js frontend prototype with mock data (`npm install`, then `npm run dev`, at http://localhost:3000). The app above does not use it. |

The main folders inside `backend/sourceroot/`:

| Folder | Job |
|---|---|
| `api/` | HTTP routes, login check, saving submissions |
| `worker/` | Takes jobs off the queue and runs investigations |
| `investigation/` | Runs the steps of one investigation in order |
| `inputs/` | Reads links, images (OCR), video and documents |
| `pipeline/` | Claim selection, search, comparison, stance, verdict |
| `services/` | The model client, the claim splitter, fetching pages |
| `security/` | Scam, phishing and QR-code checks (shown separately, never part of the verdict) |
| `social/` | Recovers what a shared social media post said |
| `authenticity/` | Optional AI-generated media check (off by default) |
| `chat/` | The investigation assistant |

---

## Settings

All settings live in `backend/.env`. Every setting is listed with an explanation in `backend/.env.example`. These are the ones you are most likely to change:

| Setting | What it does |
|---|---|
| `MAX_CLAIMS=3` | The most claims checked per investigation (1–20). Each one takes about 15–50 seconds. |
| `OLLAMA_MODEL=qwen3.5:9b` | The local model. |
| `CLAIM_SEGMENTER=llm` | Uses the model to find claims. `deterministic` uses a plain sentence splitter instead. |
| `STANCE_TEXT_EVIDENCE=true` | Lets the model read evidence for claims with no number (for example "X endorsed Y"). If it is off, those claims always end as "Insufficient evidence". |
| `WEB_SEARCH_PROVIDER=searxng` | Needs a SearXNG server at `SEARXNG_BASE_URL`. `none` searches scholarly sources only. |
| `CACHE_PIPELINE_VERSION` | Raise it after changing the model, the prompts or the pipeline, so old cached results are not reused. |
| `SUPABASE_URL` | The Supabase project that issues login tokens. The backend only checks tokens and never sees a password. |

**Keys stay out of the code.** API keys belong in `backend/.env` only. `frontend/config.js` holds only the Supabase *publishable* key. Never put the secret key there.

---

## Documentation

Start with this README. For more detail on one part, open the matching file:

| If you want to know… | Read |
|---|---|
| The whole backend, step by step | [`backend/README.md`](backend/README.md) |
| The API the frontend calls | [`backend/docs/API_CONTRACT.md`](backend/docs/API_CONTRACT.md) |
| How the language model is used and kept in check | [`backend/docs/LLM_INTEGRATION.md`](backend/docs/LLM_INTEGRATION.md) |
| How accuracy was measured | [`backend/docs/EVALUATION_PROTOCOL.md`](backend/docs/EVALUATION_PROTOCOL.md) |
| Speed and caching | [`backend/docs/PERFORMANCE.md`](backend/docs/PERFORMANCE.md) |
| Scam and phishing checks | [`backend/docs/SECURITY_INTELLIGENCE.md`](backend/docs/SECURITY_INTELLIGENCE.md) |
| Social media links | [`backend/docs/SOCIAL_RESOLUTION.md`](backend/docs/SOCIAL_RESOLUTION.md) |
| The AI-generated media check | [`backend/docs/MEDIA_AUTHENTICITY.md`](backend/docs/MEDIA_AUTHENTICITY.md) |
| The investigation assistant | [`backend/docs/CHAT_ASSISTANT.md`](backend/docs/CHAT_ASSISTANT.md) |
| What changed recently | [`docs/CHANGES_2026-11-10_to_13.md`](docs/CHANGES_2026-11-10_to_13.md) |

This repository holds the code needed to run the app. The test suite, the evaluation data and the
model experiments are kept outside it. Some backend docs mention `tests/` or `eval/` for that reason.

---

## Known gaps

- Video frames and documents are not screened for adult content (images are).
- The model's "contextual" label is weak (6 of 12 on the held-out set), so some claims show "Insufficient evidence" when the sources only change the context.
- The app runs on a Mac. It has never been tried on Windows.
- Each investigation takes about 1–3 minutes on a laptop because the model runs locally.
