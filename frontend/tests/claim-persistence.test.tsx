/**
 * The submitted claim must survive Home → createInvestigation → getInvestigation
 * → getReport → ReportView unchanged, and arbitrary claims must never inherit a
 * demo fixture's evidence.
 */
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import HomePage from "@/app/page";
import { ReportView } from "@/components/ReportView";
import { createInvestigation, getInvestigation, getReport } from "@/lib/api";
import { MOCK_REPORTS, matchDemoSlug, normalizeDemoKey } from "@/mocks/report";
import { mockStore } from "@/mocks/store";

const { push } = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn(), prefetch: vi.fn() }),
}));

const REMOTE_FIXTURE_CLAIM = MOCK_REPORTS["remote-work-productivity"].claimText;
const REMOTE_FIXTURE_TITLE = MOCK_REPORTS["remote-work-productivity"].source!.title;
const ALL_FIXTURE_TITLES = Object.values(MOCK_REPORTS)
  .map((r) => r.source?.title)
  .filter((t): t is string => Boolean(t));

/** Drive the real home page and return the investigation id that was navigated to. */
async function submitFromHome(text: string): Promise<string> {
  const user = userEvent.setup();
  render(<HomePage />);
  await user.type(screen.getByRole("textbox", { name: /paste a claim/i }), text);
  await user.click(screen.getByRole("button", { name: /investigate claim/i }));
  await vi.waitFor(() => expect(push).toHaveBeenCalledTimes(1));
  const href = push.mock.calls[0][0] as string;
  const match = /^\/investigation\/(.+)$/.exec(href);
  expect(match).not.toBeNull();
  return decodeURIComponent(match![1]);
}

beforeEach(() => {
  push.mockClear();
  mockStore.clear();
});

describe("Test 1 — exact claim preservation", () => {
  const CLAIM = "My custom claim says 63% of workers prefer hybrid work.";

  it("preserves the exact text through investigation and report, and never shows a fixture claim", async () => {
    const id = await submitFromHome(CLAIM);

    const investigation = await getInvestigation(id);
    expect(investigation?.claimText).toBe(CLAIM);

    const report = await getReport(id);
    expect(report).not.toBeNull();
    expect(report!.claimText).toBe(CLAIM);
    expect(report!.claimText).not.toBe(REMOTE_FIXTURE_CLAIM);

    // Scope to the report: the home page (with its example buttons) is still mounted in this DOM.
    const { container } = render(<ReportView report={report!} />);
    const view = within(container);
    expect(view.getByTestId("original-claim")).toHaveTextContent(`\u201c${CLAIM}\u201d`);
    expect(container.textContent).not.toContain(REMOTE_FIXTURE_CLAIM);
    expect(container.textContent).not.toContain("remote work improves employee productivity");
  });
});

describe("Test 2 — unknown claim does not fabricate a source", () => {
  it("returns null source/passage, no comparison, no trail, and no fixture study title", async () => {
    const id = await submitFromHome("42% of Americans drink coffee before work.");
    const report = await getReport(id);

    expect(report!.source).toBeNull();
    expect(report!.passage).toBeNull();
    expect(report!.comparisons).toEqual([]);
    expect(report!.trail).toEqual([]);
    expect(report!.analysis.type).toBe("none");
    expect(report!.notice).toBeTruthy();

    const { container } = render(<ReportView report={report!} />);
    const view = within(container);
    const text = container.textContent ?? "";
    for (const title of ALL_FIXTURE_TITLES) expect(text).not.toContain(title);
    expect(text).not.toContain("2015 randomized experiment");
    // "Could not verify" is shown, but explicitly framed as demo mode, not a failed search
    expect(view.getByText("Could not verify", { selector: "[data-verdict]" })).toBeInTheDocument();
    expect(view.getByTestId("demo-notice")).toHaveTextContent(/no investigation has been run/i);
    expect(view.getByText(/no real investigation has been run in mock mode/i)).toBeInTheDocument();
    expect(view.queryByText(/no primary document reached/i)).toBeNull();
    expect(view.queryByRole("heading", { name: /evidence from source/i })).toBeNull();
    expect(view.queryByRole("heading", { name: /claim vs\. source/i })).toBeNull();
  });
});

describe("Test 3 — known demo fixture", () => {
  it("maps the canonical demo claim to its predefined report, keeping the typed text", async () => {
    const typed = "Studies show 70% of teenagers are addicted to social media.";
    const id = await submitFromHome(typed);
    const report = await getReport(id);

    expect(report!.claimText).toBe(typed);
    expect(report!.verdict).toBe("figure_mismatch");
    expect(report!.source?.title).toBe(MOCK_REPORTS["teens-social-media-70"].source!.title);
    expect(report!.comparisons.length).toBeGreaterThan(0);
    expect(report!.notice ?? null).toBeNull();
  });

  it("maps an explicitly listed alias, and the trail's first step echoes the typed text", async () => {
    const typed = "70% of teenagers are addicted to social media.";
    const id = await submitFromHome(typed);
    const report = await getReport(id);

    expect(report!.verdict).toBe("figure_mismatch");
    expect(report!.claimText).toBe(typed);
    expect(report!.trail[0]?.kind).toBe("claim");
    expect(report!.trail[0]?.detail).toBe(`\u201c${typed}\u201d`);
  });

  it("matching is exact-after-normalization, never semantic", () => {
    expect(matchDemoSlug('  "Studies show 70% of teenagers   are addicted to social media."  ')).toBe(
      "teens-social-media-70",
    );
    expect(matchDemoSlug("STUDIES SHOW 70% OF TEENAGERS ARE ADDICTED TO SOCIAL MEDIA")).toBe("teens-social-media-70");
    // near-misses are NOT matched
    expect(matchDemoSlug("Studies show 71% of teenagers are addicted to social media.")).toBeNull();
    expect(matchDemoSlug("Teenagers are addicted to social media.")).toBeNull();
    expect(matchDemoSlug("The WHO said loneliness poses a major public-health risk.")).toBeNull();
    expect(matchDemoSlug(REMOTE_FIXTURE_CLAIM)).toBe("remote-work-productivity");
    // normalization never rewrites words
    expect(normalizeDemoKey("  Hello   World. ")).toBe("hello world");
  });

  it("does not attach a fixture to a claim that merely shares keywords", async () => {
    const id = await submitFromHome("Remote work and productivity are unrelated, a study says.");
    const report = await getReport(id);
    expect(report!.source).toBeNull();
    expect(report!.finding).not.toContain(REMOTE_FIXTURE_TITLE);
  });
});

describe("Test 4 — original vs. extracted claim", () => {
  it("renders 'Your claim' verbatim and the interpretation separately", () => {
    const fixture = MOCK_REPORTS["teens-social-media-70"];
    // Wording chosen so the interpretation is NOT a substring of the original.
    const typed = "Teens: seventy percent are hooked on social media, studies say.";
    render(<ReportView report={{ ...fixture, claimText: typed }} />);

    const original = screen.getByTestId("original-claim");
    expect(original).toHaveTextContent(`\u201c${typed}\u201d`);
    expect(original).not.toHaveTextContent(fixture.extractedClaim!);

    const understood = screen.getByTestId("understood-as");
    expect(within(understood).getByRole("heading", { level: 3 })).toHaveTextContent(/sourceroot understood this as/i);
    expect(understood).toHaveTextContent(fixture.extractedClaim!);
    expect(within(understood).getByText("Statistic:")).toBeInTheDocument();
    expect(within(understood).getByText("70%")).toBeInTheDocument();
    expect(within(understood).getByText("teenagers")).toBeInTheDocument();
  });

  it("shows no interpretation block for the generic demo report", async () => {
    const { id } = await createInvestigation("Some claim nobody has a fixture for.");
    const report = await getReport(id);
    render(<ReportView report={report!} />);
    expect(screen.getByTestId("original-claim")).toHaveTextContent("Some claim nobody has a fixture for.");
    expect(screen.queryByTestId("understood-as")).toBeNull();
  });
});

describe("Test 5 — refresh persistence", () => {
  it("writes the record to sessionStorage and recovers it after the memory layer is dropped", async () => {
    const claim = "Persistence check: 12% of something.";
    const { id, claimText } = await createInvestigation(claim);
    expect(claimText).toBe(claim);

    const raw = window.sessionStorage.getItem(mockStore.storageKey(id));
    expect(raw).not.toBeNull();
    expect(JSON.parse(raw!)).toMatchObject({ id, claimText: claim, demoSlug: null });

    // Simulate a page refresh: module memory is gone, sessionStorage is not.
    mockStore.forgetMemory();
    const investigation = await getInvestigation(id);
    expect(investigation?.claimText).toBe(claim);
    const report = await getReport(id);
    expect(report?.claimText).toBe(claim);
  });

  it("returns null for ids that were never created", async () => {
    expect(await getInvestigation("inv_nope")).toBeNull();
    expect(await getReport("inv_nope")).toBeNull();
  });
});
