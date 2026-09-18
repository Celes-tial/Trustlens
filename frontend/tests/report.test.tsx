import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ReportView } from "@/components/ReportView";
import { VerdictBadge } from "@/components/VerdictBadge";
import type { Verdict } from "@/lib/types";
import { MOCK_REPORTS } from "@/mocks/report";

describe("verdict badge", () => {
  it.each<[Verdict, string]>([
    ["figure_confirmed", "Figure confirmed"],
    ["figure_mismatch", "Figure mismatch"],
    ["could_not_verify", "Could not verify"],
  ])("renders %s as human language with an icon", (verdict, label) => {
    const { container } = render(<VerdictBadge verdict={verdict} />);
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(container.querySelector("svg")).not.toBeNull();
    expect(container.textContent).not.toMatch(/\b(true|false|fake|misinformation)\b/i);
  });
});

describe("report: figure mismatch", () => {
  const report = MOCK_REPORTS["teens-social-media-70"];

  it("renders verdict, claim, evidence, comparison, source, and trail", () => {
    render(<ReportView report={report} />);
    expect(screen.getByText("Figure mismatch")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /your claim/i })).toBeInTheDocument();
    // appears in "Your claim" and again as the first trail step
    expect(screen.getAllByText(/70% of teenagers are addicted to social media/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole("heading", { name: /evidence from source/i })).toBeInTheDocument();
    expect(screen.getByText(/Among 428 undergraduate participants/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /likely primary source/i })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /source trail/i })).toBeInTheDocument();
  });

  it("comparison rows carry the right status", () => {
    render(<ReportView report={report} />);
    const rows = screen.getAllByRole("listitem").filter((li) => li.hasAttribute("data-status"));
    const byLabel = Object.fromEntries(rows.map((li) => [within(li).getByRole("heading", { level: 3 }).textContent, li]));
    expect(byLabel["Number"]).toHaveAttribute("data-status", "match");
    expect(within(byLabel["Number"]).getByText("Match")).toBeInTheDocument();
    expect(byLabel["Population"]).toHaveAttribute("data-status", "mismatch");
    expect(within(byLabel["Population"]).getByText("Mismatch")).toBeInTheDocument();
    expect(byLabel["Meaning"]).toHaveAttribute("data-status", "mismatch");
    expect(byLabel["Time period"]).toHaveAttribute("data-status", "unknown");
    expect(within(byLabel["Time period"]).getByText("Not stated")).toBeInTheDocument();
  });

  it("explains the result in plain English", () => {
    render(<ReportView report={report} />);
    expect(screen.getByText(/changes who was studied and what the study measured/)).toBeInTheDocument();
  });
});

describe("report: figure confirmed", () => {
  it("renders with all matching rows", () => {
    render(<ReportView report={MOCK_REPORTS["canada-adults-sleep-35"]} />);
    expect(screen.getByText("Figure confirmed")).toBeInTheDocument();
    expect(screen.getAllByText("Match").length).toBeGreaterThanOrEqual(4);
    expect(screen.queryByText("Mismatch")).toBeNull();
  });
});

describe("report: statistical analyzer output", () => {
  it("shows the extracted figure and its context for a statistical claim", () => {
    render(<ReportView report={MOCK_REPORTS["teens-social-media-70"]} />);
    expect(screen.getByText("Statistical claim")).toBeInTheDocument();
    expect(screen.getByText(/checkable statistic sourceroot identified/i)).toBeInTheDocument();
    expect(screen.getByText("70%", { selector: "p.text-accent" })).toBeInTheDocument();
    expect(screen.getByText("teenagers", { selector: "dd" })).toBeInTheDocument();
  });
});

describe("report: foundation path (non-statistical claim)", () => {
  it("renders a factual claim with recovered evidence and no invented comparison", () => {
    const report = MOCK_REPORTS["remote-work-productivity"];
    expect(report.claimType).toBe("factual");
    expect(report.analysis.type).toBe("general");
    render(<ReportView report={report} />);
    expect(screen.getByText("Could not verify")).toBeInTheDocument();
    expect(screen.getByText("Factual claim")).toBeInTheDocument();
    expect(screen.getByText(/checkable assertion sourceroot identified/i)).toBeInTheDocument();
    // evidence WAS recovered …
    expect(screen.getByRole("heading", { name: /evidence from source/i })).toBeInTheDocument();
    expect(screen.getByText(/Call-centre employees randomly assigned/)).toBeInTheDocument();
    // … but no analyzer exists, so no comparison rows and no numeric target UI
    expect(screen.queryByRole("heading", { name: /claim vs\. source/i })).toBeNull();
    expect(screen.queryByText(/checkable statistic/i)).toBeNull();
    expect(screen.getByText(/no analyzer for non-numeric findings/i)).toBeInTheDocument();
  });

  it("renders an attribution claim on the same path", () => {
    render(<ReportView report={MOCK_REPORTS["who-loneliness-risk"]} />);
    expect(screen.getByText("Attribution")).toBeInTheDocument();
    // quoted in the passage and echoed in the finding
    expect(screen.getAllByText(/pressing health threat/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/cannot yet automatically compare the wording/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /claim vs\. source/i })).toBeNull();
  });
});

describe("report: could not verify", () => {
  it("renders without evidence or comparison, and says what that means", () => {
    render(<ReportView report={MOCK_REPORTS["office-worker-emails-121"]} />);
    expect(screen.getByText("Could not verify")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /evidence from source/i })).toBeNull();
    expect(screen.queryByRole("heading", { name: /claim vs\. source/i })).toBeNull();
    expect(screen.getByText(/no primary document reached/i)).toBeInTheDocument();
    // stated under the verdict AND in the finding — both intentional
    expect(screen.getAllByText(/does not mean the claim is false/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/not reached/i)).toBeInTheDocument();
  });
});
