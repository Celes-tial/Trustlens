import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StageList } from "@/components/StageList";
import {
  MOCK_STAGE_INTERVAL_MS,
  STAGE_LABELS,
  buildMockInvestigation,
  buildStages,
  stageLabelsFor,
} from "@/mocks/investigation";
import type { MockInvestigationRecord } from "@/mocks/store";

function record(claimText: string, demoSlug: string | null, startedAt: number): MockInvestigationRecord {
  return { id: "inv_test", claimText, createdAt: new Date(startedAt).toISOString(), startedAt, demoSlug, status: "queued" };
}

describe("stage list", () => {
  it("renders done / active / pending states in plain English", () => {
    render(<StageList stages={buildStages(2)} />);
    expect(screen.getByRole("list", { name: /2 of 7 steps complete/i })).toBeInTheDocument();
    expect(screen.getByText(/understanding the claim/i).textContent).toMatch(/complete/);
    expect(screen.getByText(/searching for evidence/i).textContent).toMatch(/in progress/);
    expect(screen.getByText(/comparing claim and evidence/i).textContent).toMatch(/not started/);
    expect(screen.queryByText(/%/)).toBeNull(); // no fake percentages
  });

  it("foundation stages are claim-type-agnostic", () => {
    const labels = STAGE_LABELS.map((s) => s.label.toLowerCase());
    expect(labels.some((l) => /statistic|number|figure/.test(l))).toBe(false);
  });

  it("adds the statistical analyzer sub-stage only for statistical claims", () => {
    expect(stageLabelsFor(null)).toHaveLength(STAGE_LABELS.length);
    expect(stageLabelsFor("factual")).toHaveLength(STAGE_LABELS.length);
    expect(stageLabelsFor("attribution")).toHaveLength(STAGE_LABELS.length);
    const stat = stageLabelsFor("statistical");
    expect(stat).toHaveLength(STAGE_LABELS.length + 1);
    expect(stat.map((s) => s.id)).toContain("statistic");
    expect(stat.findIndex((s) => s.id === "statistic")).toBeLessThan(stat.findIndex((s) => s.id === "comparing"));
  });
});

describe("mock investigation", () => {
  it("advances deterministically and finishes with the report slug (statistical demo)", () => {
    const start = 1_000_000;
    const typed = "70% of teenagers are addicted to social media.";
    const rec = record(typed, "teens-social-media-70", start);

    const fresh = buildMockInvestigation(rec, start);
    expect(fresh.status).toBe("queued");
    expect(fresh.claimText).toBe(typed); // the typed text, not the fixture's
    expect(fresh.claimType).toBeNull(); // not identified yet
    expect(fresh.stages.filter((s) => s.state === "done")).toHaveLength(0);

    const midway = buildMockInvestigation(rec, start + 3 * MOCK_STAGE_INTERVAL_MS);
    expect(midway.status).toBe("running");
    expect(midway.claimType).toBe("statistical");
    expect(midway.stages.filter((s) => s.state === "done")).toHaveLength(3);
    expect(midway.stages.map((s) => s.id)).toContain("statistic");
    expect(midway.reportSlug).toBeNull();

    const total = stageLabelsFor("statistical").length;
    const done = buildMockInvestigation(rec, start + total * MOCK_STAGE_INTERVAL_MS);
    expect(done.status).toBe("done");
    expect(done.reportSlug).toBe(rec.id); // report is keyed by investigation id
  });

  it("runs a factual demo claim through the foundation stages only", () => {
    const start = 1_000_000;
    const rec = record("Researchers found that remote work improves employee productivity.", "remote-work-productivity", start);
    const midway = buildMockInvestigation(rec, start + 3 * MOCK_STAGE_INTERVAL_MS);
    expect(midway.claimType).toBe("factual");
    expect(midway.stages).toHaveLength(STAGE_LABELS.length);
    expect(midway.stages.map((s) => s.id)).not.toContain("statistic");

    const done = buildMockInvestigation(rec, start + STAGE_LABELS.length * MOCK_STAGE_INTERVAL_MS);
    expect(done.status).toBe("done");
    expect(done.reportSlug).toBe(rec.id);
  });

  it("keeps an arbitrary claim verbatim with no claim type and no analyzer stage", () => {
    const start = 1_000_000;
    const typed = "42% of Americans drink coffee before work.";
    const rec = record(typed, null, start);
    const late = buildMockInvestigation(rec, start + 5 * MOCK_STAGE_INTERVAL_MS);
    expect(late.claimText).toBe(typed);
    expect(late.claimType).toBeNull();
    expect(late.stages).toHaveLength(STAGE_LABELS.length);
  });
});
