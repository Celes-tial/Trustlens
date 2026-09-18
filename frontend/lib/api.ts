/**
 * The ONLY module that knows how the frontend gets data.
 *
 *   NEXT_PUBLIC_USE_MOCKS=true  (default)  -> mock data from /mocks
 *   NEXT_PUBLIC_USE_MOCKS=false            -> FastAPI at NEXT_PUBLIC_API_BASE_URL
 *
 * Components import these three functions and nothing else. When the backend
 * lands, only this file changes. The browser never talks to Ollama or any model.
 */

import type { CreatedInvestigation, Investigation, InvestigationErrorKind, Report } from "@/lib/types";
import { MOCK_LATENCY_MS, buildMockInvestigation } from "@/mocks/investigation";
import { MOCK_REPORTS, buildReportForRecord, matchDemoSlug } from "@/mocks/report";
import { mockStore, newMockInvestigationId } from "@/mocks/store";

export const USE_MOCKS = process.env.NEXT_PUBLIC_USE_MOCKS !== "false";

/** Future FastAPI base URL. Public by design (it is the browser's origin for API calls). */
export const API_BASE_URL = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000").replace(/\/$/, "");

export class ApiError extends Error {
  constructor(public readonly kind: InvestigationErrorKind, message?: string) {
    super(message ?? kind);
    this.name = "ApiError";
  }
}

export function toErrorKind(err: unknown): InvestigationErrorKind {
  return err instanceof ApiError ? err.kind : "unknown";
}

// --- public API --------------------------------------------------------------

/** POST /api/investigations */
export async function createInvestigation(text: string): Promise<CreatedInvestigation> {
  if (USE_MOCKS) return mockCreateInvestigation(text);
  const res = await request("/api/investigations", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (res.status === 422) {
    // The backend could not identify a checkable claim. Any analyzer-specific
    // reason it attaches (e.g. "no_statistic") is kept as the message for
    // debugging but is NOT a distinct user-facing rejection: a claim without a
    // number is still a claim.
    const body = (await safeJson(res)) as { reason_code?: string } | null;
    throw new ApiError("not_checkable", body?.reason_code);
  }
  return (await okJson(res)) as CreatedInvestigation;
}

/** GET /api/investigations/{id} */
export async function getInvestigation(id: string): Promise<Investigation | null> {
  if (USE_MOCKS) return mockGetInvestigation(id);
  const res = await request(`/api/investigations/${encodeURIComponent(id)}`, { cache: "no-store" });
  if (res.status === 404) return null;
  return (await okJson(res)) as Investigation;
}

/** GET /api/r/{slug} */
export async function getReport(slug: string): Promise<Report | null> {
  if (USE_MOCKS) return mockGetReport(slug);
  const res = await request(`/api/r/${encodeURIComponent(slug)}`, { cache: "no-store" });
  if (res.status === 404) return null;
  return (await okJson(res)) as Report;
}

// --- real transport ----------------------------------------------------------

async function request(path: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(`${API_BASE_URL}${path}`, init);
  } catch {
    throw new ApiError("server_unavailable");
  }
}

async function okJson(res: Response): Promise<unknown> {
  if (res.status >= 500) throw new ApiError("server_unavailable");
  if (!res.ok) throw new ApiError("unknown", `HTTP ${res.status}`);
  return res.json();
}

async function safeJson(res: Response): Promise<unknown | null> {
  try {
    return await res.json();
  } catch {
    return null;
  }
}

// --- mock transport ----------------------------------------------------------

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Mock mode stores the EXACT submitted text and hands it back unchanged from
 * getInvestigation() and getReport(). A claim only receives fixture evidence if
 * it is an explicitly declared demo claim; anything else gets the generic
 * demo-mode report, which fabricates nothing.
 */
async function mockCreateInvestigation(text: string): Promise<CreatedInvestigation> {
  await delay(MOCK_LATENCY_MS);
  const trimmed = text.trim();
  // Reject only what is clearly unusable: nothing, or no words at all.
  // Absence of a number is NOT a rejection criterion.
  if (!trimmed || !/\p{L}/u.test(trimmed)) throw new ApiError("not_checkable");

  const now = Date.now();
  const id = newMockInvestigationId(now);
  mockStore.save({
    id,
    claimText: trimmed,
    createdAt: new Date(now).toISOString(),
    startedAt: now,
    demoSlug: matchDemoSlug(trimmed),
    status: "queued",
  });
  return { id, claimText: trimmed };
}

async function mockGetInvestigation(id: string): Promise<Investigation | null> {
  await delay(MOCK_LATENCY_MS);
  const record = mockStore.get(id);
  return record ? buildMockInvestigation(record) : null;
}

async function mockGetReport(slug: string): Promise<Report | null> {
  await delay(MOCK_LATENCY_MS);
  // Reports for real submissions are keyed by investigation id.
  const record = mockStore.get(slug);
  if (record) return buildReportForRecord(record);
  // Fixture slugs remain directly addressable (design review, README smoke test).
  return MOCK_REPORTS[slug] ?? null;
}
