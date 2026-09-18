import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StageList } from "@/components/StageList";
import {
  MOCK_STAGE_INTERVAL_MS,
  STAGE_LABELS,
  buildMockInvestigation,
  buildStages,
  makeMockInvestigationId,
  stageLabelsFor,
} from "@/mocks/investigation";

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
  it("advances deterministically and finishes with the report slug (statistical)", () => {
    const start = 1_000_000;
    const id = makeMockInvestigationId("teens-social-media-70", start);

    const fresh = buildMockInvestigation(id, start);
    expect(fresh?.status).toBe("queued");
    expect(fresh?.claimType).toBeNull(); // not identified yet
    expect(fresh?.stages.filter((s) => s.state === "done")).toHaveLength(0);

    const midway = buildMockInvestigation(id, start + 3 * MOCK_STAGE_INTERVAL_MS);
    expect(midway?.status).toBe("running");
    expect(midway?.claimType).toBe("statistical");
    expect(midway?.stages.filter((s) => s.state === "done")).toHaveLength(3);
    expect(midway?.stages.map((s) => s.id)).toContain("statistic");
    expect(midway?.reportSlug).toBeNull();

    const total = stageLabelsFor("statistical").length;
    const done = buildMockInvestigation(id, start + total * MOCK_STAGE_INTERVAL_MS);
    expect(done?.status).toBe("done");
    expect(done?.reportSlug).toBe("teens-social-media-70");
  });

  it("runs a non-statistical claim through the foundation stages only", () => {
    const start = 1_000_000;
    const id = makeMockInvestigationId("remote-work-productivity", start);
    const midway = buildMockInvestigation(id, start + 3 * MOCK_STAGE_INTERVAL_MS);
    expect(midway?.claimType).toBe("factual");
    expect(midway?.stages).toHaveLength(STAGE_LABELS.length);
    expect(midway?.stages.map((s) => s.id)).not.toContain("statistic");

    const done = buildMockInvestigation(id, start + STAGE_LABELS.length * MOCK_STAGE_INTERVAL_MS);
    expect(done?.status).toBe("done");
    expect(done?.reportSlug).toBe("remote-work-productivity");
  });

  it("returns null for ids it does not recognize", () => {
    expect(buildMockInvestigation("nonsense")).toBeNull();
    expect(buildMockInvestigation(makeMockInvestigationId("no-such-report", 5))).toBeNull();
  });
});
