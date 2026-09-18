import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import HomePage from "@/app/page";

const { push } = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn(), prefetch: vi.fn() }),
}));

beforeEach(() => push.mockClear());

describe("home page", () => {
  it("renders the pitch, the input, and the primary action", () => {
    render(<HomePage />);
    const h1 = screen.getByRole("heading", { level: 1 });
    expect(h1).toHaveTextContent(/trace a claim back to\s*the evidence behind it/i);
    expect(screen.getByText(/searches for the evidence behind it, traces the most likely source/i)).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: /paste a claim/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /investigate claim/i })).toBeInTheDocument();
    expect(screen.getAllByRole("button").length).toBeGreaterThanOrEqual(4); // submit + 3 examples
  });

  it("does not imply that a statistic is required", () => {
    render(<HomePage />);
    // Heading, subheading, and input hint describe claims — not numbers.
    expect(screen.getByRole("heading", { level: 1 })).not.toHaveTextContent(/statistic|number|figure/i);
    const hint = screen.getByText(/paste a claim you want sourceroot to trace/i);
    expect(hint).not.toHaveTextContent(/statistic|number/i);
    expect(screen.queryByText(/claim containing a statistic/i)).toBeNull();
    // Statistics are described as an additional capability ("can also"), not a gate.
    expect(screen.getByText(/when a claim contains a statistic, sourceroot can also/i)).toBeInTheDocument();
    // Examples are mixed: at least one example has no digits.
    const examples = screen.getAllByRole("button").filter((b) => b.textContent && !/investigate/i.test(b.textContent));
    expect(examples.some((b) => !/\d/.test(b.textContent ?? ""))).toBe(true);
  });

  it("accepts a statistical claim and navigates to the investigation page", async () => {
    const user = userEvent.setup();
    render(<HomePage />);
    await user.type(screen.getByRole("textbox", { name: /paste a claim/i }), "70% of teenagers are addicted to social media.");
    await user.click(screen.getByRole("button", { name: /investigate claim/i }));
    await vi.waitFor(() => expect(push).toHaveBeenCalledTimes(1));
    expect(push.mock.calls[0][0]).toMatch(/^\/investigation\/inv_teens-social-media-70_/);
  });

  it("accepts a non-statistical factual claim (no digits) and navigates", async () => {
    const user = userEvent.setup();
    render(<HomePage />);
    await user.type(
      screen.getByRole("textbox", { name: /paste a claim/i }),
      "Researchers found that remote work improves productivity.",
    );
    await user.click(screen.getByRole("button", { name: /investigate claim/i }));
    await vi.waitFor(() => expect(push).toHaveBeenCalledTimes(1));
    expect(push.mock.calls[0][0]).toMatch(/^\/investigation\/inv_remote-work-productivity_/);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("accepts an attribution claim and an unfamiliar claim without a number", async () => {
    const user = userEvent.setup();
    render(<HomePage />);
    const box = screen.getByRole("textbox", { name: /paste a claim/i });
    await user.type(box, "The WHO said loneliness poses a major public-health risk.");
    await user.click(screen.getByRole("button", { name: /investigate claim/i }));
    await vi.waitFor(() => expect(push).toHaveBeenCalledTimes(1));
    expect(push.mock.calls[0][0]).toMatch(/^\/investigation\/inv_who-loneliness-risk_/);
  });

  it("asks for input when submitted empty, without calling the API", async () => {
    const user = userEvent.setup();
    render(<HomePage />);
    await user.click(screen.getByRole("button", { name: /investigate claim/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/paste a claim first/i);
    expect(push).not.toHaveBeenCalled();
  });

  it("rejects clearly unusable input with claim-neutral copy", async () => {
    const user = userEvent.setup();
    render(<HomePage />);
    await user.type(screen.getByRole("textbox", { name: /paste a claim/i }), "??? 123 !!!");
    await user.click(screen.getByRole("button", { name: /investigate claim/i }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/couldn't identify a clear checkable claim/i);
    expect(alert).not.toHaveTextContent(/number|statistic/i);
    expect(push).not.toHaveBeenCalled();
  });

  it("fills the textarea from an example", async () => {
    const user = userEvent.setup();
    render(<HomePage />);
    await user.click(screen.getByRole("button", { name: /remote work improves employee productivity/i }));
    expect(screen.getByRole("textbox", { name: /paste a claim/i })).toHaveValue(
      "Researchers found that remote work improves employee productivity.",
    );
  });
});
