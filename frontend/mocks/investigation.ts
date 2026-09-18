/**
 * Mock investigation progress. The investigation id encodes which report it
 * leads to and when it started, so progress is deterministic, survives a page
 * refresh, and needs no storage.
 */

import type { ClaimType, Investigation, InvestigationStage } from "@/lib/types";
import { MOCK_REPORTS } from "@/mocks/report";

/** The ONE place that controls how fast the mock investigation advances. */
export const MOCK_STAGE_INTERVAL_MS = 900;

/** Simulated network latency for mock API calls. */
export const MOCK_LATENCY_MS = 250;

/**
 * The foundation pipeline every claim goes through, in plain English.
 * Claim-type-agnostic by design.
 */
export const STAGE_LABELS: ReadonlyArray<{ id: string; label: string }> = [
  { id: "understanding", label: "Understanding the claim" },
  { id: "checkable", label: "Identifying what can be checked" },
  { id: "search", label: "Searching for evidence" },
  { id: "tracing", label: "Tracing the likely source" },
  { id: "reading", label: "Reading the source" },
  { id: "comparing", label: "Comparing claim and evidence" },
  { id: "report", label: "Building the report" },
];

/** Index of the stage after which the claim type is known. */
const CLAIM_TYPE_KNOWN_AFTER = 2;

/**
 * Specialized sub-stages inserted BEFORE the given foundation stage, per claim
 * type. Only the statistical analyzer exists today.
 */
const ANALYZER_STAGES: Partial<Record<ClaimType, { before: string; stage: { id: string; label: string } }>> = {
  statistical: { before: "comparing", stage: { id: "statistic", label: "Analyzing the statistic" } },
};

const ID_PREFIX = "inv_";

export function makeMockInvestigationId(reportSlug: string, startedAt: number): string {
  return `${ID_PREFIX}${reportSlug}_${startedAt.toString(36)}`;
}

function parseMockInvestigationId(id: string): { reportSlug: string; startedAt: number } | null {
  if (!id.startsWith(ID_PREFIX)) return null;
  const body = id.slice(ID_PREFIX.length);
  const sep = body.lastIndexOf("_");
  if (sep <= 0) return null;
  const startedAt = parseInt(body.slice(sep + 1), 36);
  if (Number.isNaN(startedAt)) return null;
  return { reportSlug: body.slice(0, sep), startedAt };
}

/** Stage list for a claim type: foundation stages plus any analyzer sub-stage. */
export function stageLabelsFor(claimType: ClaimType | null): ReadonlyArray<{ id: string; label: string }> {
  const extra = claimType ? ANALYZER_STAGES[claimType] : undefined;
  if (!extra) return STAGE_LABELS;
  return STAGE_LABELS.flatMap((s) => (s.id === extra.before ? [extra.stage, s] : [s]));
}

export function buildStages(completed: number, claimType: ClaimType | null = null): InvestigationStage[] {
  return stageLabelsFor(claimType).map((s, i) => ({
    id: s.id,
    label: s.label,
    state: i < completed ? "done" : i === completed ? "active" : "pending",
  }));
}

export function buildMockInvestigation(id: string, now: number = Date.now()): Investigation | null {
  const parsed = parseMockInvestigationId(id);
  if (!parsed) return null;
  const report = MOCK_REPORTS[parsed.reportSlug];
  if (!report) return null;

  const total = stageLabelsFor(report.claimType).length;
  const elapsed = Math.max(0, now - parsed.startedAt);
  const completed = Math.min(total, Math.floor(elapsed / MOCK_STAGE_INTERVAL_MS));
  const done = completed >= total;
  const claimTypeKnown = completed >= CLAIM_TYPE_KNOWN_AFTER;

  return {
    id,
    claimText: report.claimText,
    status: done ? "done" : completed === 0 ? "queued" : "running",
    // The analyzer sub-stage only appears once the claim type has been identified,
    // mirroring a backend that decides which analyzer to run at that point.
    claimType: claimTypeKnown ? report.claimType : null,
    stages: buildStages(completed, claimTypeKnown ? report.claimType : null),
    reportSlug: done ? report.slug : null,
    error: null,
  };
}
