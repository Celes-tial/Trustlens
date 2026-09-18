# SourceRoot — frontend

The interface for SourceRoot, an **evidence-tracing system for claims**.

```
SOURCEROOT FOUNDATION  = claim tracing + evidence retrieval   (any checkable claim)
STATISTICAL ANALYSIS   = one specialized analyzer that understands numbers and context
```

SourceRoot **accepts traceable/checkable claims generally** — a claim does not
need to contain a number. Every claim goes through the same foundation pipeline
(understand → identify what can be checked → search → trace source → read →
compare → report). When the claim contains a statistic, the **statistical
analyzer** additionally extracts the number, unit, population, phenomenon,
geography, time period, and qualifiers and compares them dimension by dimension.
That analyzer is currently the deepest specialized capability; it is a module,
not the foundation of the application.

A user pastes a claim; the UI shows investigation progress and then a report:
outcome, the claim as SourceRoot understood it, the exact evidence passage, a
side-by-side comparison (when an analyzer produced one), source details, and the
trail from claim to document.

SourceRoot is not a general fact checker and never says "true" or "false". The
only outcomes are `figure_confirmed`, `figure_mismatch` (statistical analyzer
only) and `could_not_verify` (any claim type: a reliable comparison could not be
completed — never "the claim is false").

### Claim-type support today

| Claim type | Accepted | Analyzer | Status in this frontend |
|---|---|---|---|
| `statistical` | yes | numeric target + dimension comparison | **implemented** (3 mock reports, all 3 outcomes) |
| `factual` | yes | none yet → foundation path | **mocked**: evidence recovered, no automated comparison |
| `attribution` | yes | none yet → foundation path | **mocked**: statement located, no wording comparison |
| `quotation` | yes | none yet → foundation path | planned (types + copy exist, no mock report) |
| `event` | yes | none yet → foundation path | planned (types + copy exist, no mock report) |
| `unknown` | yes | foundation path | fallback |

Foundation-path reports deliberately contain **no comparison rows**: the
frontend does not pretend an analyzer exists where the backend has none.

This app is **independent of the backend**. It runs on mock data by default and
never talks to a model directly.

## Requirements

- Node.js 20+ (developed on Node 26)
- pnpm (recommended) or npm

## Install & run

```bash
cd frontend
pnpm install
pnpm dev          # http://localhost:3000
```

With npm: `npm install` / `npm run dev`.

Other scripts:

```bash
pnpm test         # unit + component tests (Vitest + Testing Library, jsdom)
pnpm typecheck    # tsc --noEmit
pnpm build        # production build
pnpm start        # serve the production build
```

## Mock mode

`lib/api.ts` is the only module that fetches data. It reads one public flag:

```env
NEXT_PUBLIC_USE_MOCKS=true    # default: serve /mocks data, no backend needed
NEXT_PUBLIC_USE_MOCKS=false   # call FastAPI at NEXT_PUBLIC_API_BASE_URL
```

Copy `.env.example` to `.env.local` to change it. Only `NEXT_PUBLIC_*` values
exist in the frontend; there are no secrets, model names, or internal endpoints
here, and there never should be.

In mock mode:

- Only empty input, or input with no letters at all, is rejected (`not_checkable`).
  **Absence of a number is not a rejection criterion.**
- Claims mentioning teenagers / social media → statistical, **figure mismatch**.
- Claims mentioning sleep / Canada → statistical, **figure confirmed**.
- Claims mentioning remote work / productivity → factual, foundation path.
- Claims mentioning the WHO / loneliness → attribution, foundation path.
- Anything else with a number → statistical **could not verify**; anything else
  without one → the factual foundation-path report.
- Statistical claims show one extra progress stage, "Analyzing the statistic",
  once the claim type has been identified. Other claim types do not.
- Progress speed is controlled in one place: `MOCK_STAGE_INTERVAL_MS` in `mocks/investigation.ts`.

The mock sources are fictional (DOIs use the unresolvable `10.0000` prefix).

## Folder structure

```
frontend/
├── app/
│   ├── layout.tsx                 # fonts, header/footer, skip link
│   ├── page.tsx                   # / — claim input, how it works, about
│   ├── investigation/[id]/page.tsx# progress (polls lib/api, then redirects)
│   ├── r/[slug]/page.tsx          # report (server component)
│   ├── not-found.tsx, error.tsx   # friendly states, no raw errors
│   ├── globals.css                # Tailwind v4 theme tokens (no tailwind.config.ts)
│   └── icon.svg
├── components/
│   ├── Header.tsx, Footer.tsx
│   ├── ClaimInput.tsx             # client: textarea, examples, validation states
│   ├── InvestigationProgress.tsx  # client: polling + StageList
│   ├── StageList.tsx              # done / active / pending steps (no fake %)
│   ├── ReportView.tsx             # composes the report in reading order
│   ├── VerdictBadge.tsx           # icon + words for the 3 verdicts
│   ├── StatusPill.tsx             # match / mismatch / unknown
│   ├── ClaimSummary.tsx           # "Your claim" + claim type + analyzer-specific decomposition
│   ├── EvidencePassage.tsx        # the quoted passage, visually dominant
│   ├── ComparisonTable.tsx        # ComparisonRow + "Why this result"
│   ├── SourceCard.tsx             # "Likely primary source" (never "original")
│   ├── SourceTrail.tsx            # vertical stepper claim → … → document
│   └── Icons.tsx                  # inline SVGs, no icon library
├── lib/
│   ├── types.ts                   # UI-facing contracts
│   ├── api.ts                     # THE backend boundary (mock or FastAPI)
│   └── utils.ts                   # verdict/status copy, tones, helpers
├── mocks/
│   ├── report.ts                  # 5 reports: 3 statistical (one per outcome) + factual + attribution
│   └── investigation.ts           # deterministic mock progress
├── tests/                         # Vitest + Testing Library
├── public/
├── package.json, tsconfig.json, next.config.ts, postcss.config.mjs, vitest.config.ts
└── README.md
```

Tailwind v4 is configured in CSS (`app/globals.css` → `@theme`), which is why
there is no `tailwind.config.ts`.

## How the backend connects later

Set `NEXT_PUBLIC_USE_MOCKS=false` and `NEXT_PUBLIC_API_BASE_URL=http://<fastapi-host>`.
`lib/api.ts` then issues:

| Function | Request | Response type |
|---|---|---|
| `createInvestigation(text)` | `POST /api/investigations` `{ text }` | `{ id }` — any `422` → `not_checkable` (a `reason_code` such as `no_statistic` is kept as the error message only; it is analyzer information, not a separate rejection) |
| `getInvestigation(id)` | `GET /api/investigations/{id}` | `Investigation` (`lib/types.ts`) — includes `claimType: ClaimType \| null` |
| `getReport(slug)` | `GET /api/r/{slug}` | `Report` (`lib/types.ts`) — includes `claimType` and a discriminated `analysis` |

The FastAPI layer is expected to return the shapes in `lib/types.ts`. If the
backend's internal models differ, translate them inside `lib/api.ts` — components
never change. Outcome values are the backend's exact three: `figure_confirmed`,
`figure_mismatch`, `could_not_verify`.

### Report shape (what the backend needs to send)

```ts
Report {
  claimType: "statistical" | "factual" | "quotation" | "attribution" | "event" | "unknown";
  verdict:   "figure_confirmed" | "figure_mismatch" | "could_not_verify";
  analysis:  { type: "statistical"; target: StatisticalTarget }
           | { type: "general"; assertion: string; details: {label, value}[] };
  comparisons: ComparisonItem[];   // [] when no analyzer produced a comparison
  source, passage, finding, summary, trail  // unchanged
}
```

Numeric fields are **not** required for non-statistical claims. A backend that
currently returns a top-level numeric `target` for every claim will need to move
it under `analysis` (or `lib/api.ts` can wrap it during the transition).

## Manual smoke test

1. `pnpm dev`, open http://localhost:3000.
2. Click each example claim → Investigate → watch the steps (eight for the statistical one) → land on the report.
3. Confirm all three outcomes render: `/r/teens-social-media-70`, `/r/canada-adults-sleep-35`, `/r/office-worker-emails-121`.
4. Confirm the foundation path renders: `/r/remote-work-productivity`, `/r/who-loneliness-risk` — evidence shown, no comparison table.
5. Paste "Coffee is good for you." → it is **accepted** and routed to a foundation-path report.
6. Tab through the home page: skip link, nav, textarea, button, examples all reachable with a visible focus ring.
7. Resize to a phone width: no horizontal scrolling; comparison rows stack.

## Known limitations

- Everything is sample data. No investigation is real until FastAPI is connected.
- Mock claim-type detection is a keyword/regex guess used only to pick a sample report; the real classification is the backend's.
- Non-statistical analyzers (quotation, attribution, event, general factual) are **not implemented**; those claims run the foundation path and end in `could_not_verify` with whatever evidence was recovered.
- Progress stages are simulated on a timer; the real backend will drive them from job state.
- "How it works" / "About" are sections on the home page, not separate routes.
- No ESLint config yet (Next 16 dropped `next lint`); typecheck + tests are the gates.
