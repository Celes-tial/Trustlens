/**
 * Mock investigation progress, derived from a stored record. Progress is a
 * function of elapsed time since the record's startedAt, so it is deterministic
 * and survives a page refresh without any timers or extra state.
 */

import type { ClaimType, Investigation, InvestigationStage } from "@/lib/types";
import { MOCK_REPORTS } from "@/mocks/report";
import type { MockInvestigationRecord } from "@/mocks/store";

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

/**
 * Progress view of a stored record. The claim type comes from the matched demo
 * fixture (if any); arbitrary claims have no analysis in mock mode, so their
 * type stays null and they animate through the foundation stages only.
 */
export function buildMockInvestigation(record: MockInvestigationRecord, now: number = Date.now()): Investigation {
  const demoType = record.demoSlug ? (MOCK_REPORTS[record.demoSlug]?.claimType ?? null) : null;

  const total = stageLabelsFor(demoType).length;
  const elapsed = Math.max(0, now - record.startedAt);
  const completed = Math.min(total, Math.floor(elapsed / MOCK_STAGE_INTERVAL_MS));
  const done = completed >= total;
  const claimTypeKnown = completed >= CLAIM_TYPE_KNOWN_AFTER;
  const claimType = claimTypeKnown ? demoType : null;

  return {
    id: record.id,
    claimText: record.claimText, // verbatim from the store — never from a fixture
    status: done ? "done" : completed === 0 ? "queued" : "running",
    claimType,
    stages: buildStages(completed, claimType),
    // The report slug IS the investigation id, so /r/[slug] can find the stored record.
    reportSlug: done ? record.id : null,
    error: null,
  };
}
