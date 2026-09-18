import type { ClaimType, ComparisonStatus, InvestigationErrorKind, Verdict } from "@/lib/types";

/** Tiny class-name joiner; avoids pulling in a library for one job. */
export function cn(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(" ");
}

export type Tone = "confirm" | "warn" | "neutral";

/** Shared color treatment so verdicts and comparison statuses look related. */
export const TONE_CLASSES: Record<Tone, string> = {
  confirm: "bg-confirm-soft text-confirm border-confirm-line",
  warn: "bg-warn-soft text-warn border-warn-line",
  neutral: "bg-neutral-soft text-neutral border-neutral-line",
};

export const VERDICT_META: Record<Verdict, { label: string; description: string; tone: Tone }> = {
  figure_confirmed: {
    label: "Figure confirmed",
    description: "The figure and its meaning line up with the source SourceRoot found.",
    tone: "confirm",
  },
  figure_mismatch: {
    label: "Figure mismatch",
    description:
      "The figure appears in the source, but the claim changes who, what, where, or when it applies to. This is about the figure, not a ruling on the whole claim.",
    tone: "warn",
  },
  could_not_verify: {
    label: "Could not verify",
    description:
      "SourceRoot could not complete a reliable comparison between this claim and the evidence it reached. This does not mean the claim is false.",
    tone: "neutral",
  },
};

export const STATUS_META: Record<ComparisonStatus, { label: string; tone: Tone }> = {
  match: { label: "Match", tone: "confirm" },
  mismatch: { label: "Mismatch", tone: "warn" },
  unknown: { label: "Unknown", tone: "neutral" },
};

/**
 * How each claim type is presented, and what SourceRoot can do with it today.
 * Only "statistical" has a specialized analyzer; everything else runs the
 * foundation path (decompose → search → trace → show evidence).
 */
export const CLAIM_TYPE_META: Record<ClaimType, { label: string; capability: string }> = {
  statistical: {
    label: "Statistical claim",
    capability: "The number, population, meaning, place, time, and qualifiers are compared with the source.",
  },
  factual: {
    label: "Factual claim",
    capability: "Evidence is retrieved and the source traced. Automated comparison for this claim type is not yet available.",
  },
  quotation: {
    label: "Quotation",
    capability: "Evidence is retrieved and the source traced. Automated wording comparison is not yet available.",
  },
  attribution: {
    label: "Attribution",
    capability: "Evidence is retrieved and the source traced. Automated attribution checking is not yet available.",
  },
  event: {
    label: "Event claim",
    capability: "Evidence is retrieved and the source traced. Automated comparison for this claim type is not yet available.",
  },
  unknown: {
    label: "Claim",
    capability: "Evidence is retrieved and the source traced where possible.",
  },
};

export const ERROR_COPY: Record<InvestigationErrorKind, { title: string; hint: string }> = {
  not_checkable: {
    title: "We couldn't identify a clear checkable claim.",
    hint: "Try stating one specific factual assertion that SourceRoot can search for.",
  },
  server_unavailable: {
    title: "SourceRoot isn't reachable right now.",
    hint: "Please try again in a moment.",
  },
  unknown: {
    title: "Something went wrong on our side.",
    hint: "Please try again. If it keeps happening, the claim may be too long or unusual.",
  },
};

const NUMBER_WORDS =
  /\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|half|third|quarter|twice|double|triple)\b/i;

/**
 * Cheap heuristic used ONLY by mock mode to guess whether the statistical
 * analyzer would apply. It is an analyzer-selection hint, never an input gate:
 * a claim without a number is still a valid claim.
 */
export function looksLikeStatistic(text: string): boolean {
  return /\d/.test(text) || NUMBER_WORDS.test(text);
}

export function formatSourceMeta(publisher?: string | null, year?: number | null): string | null {
  const parts = [publisher, year ? String(year) : null].filter(Boolean);
  return parts.length ? parts.join(" · ") : null;
}
