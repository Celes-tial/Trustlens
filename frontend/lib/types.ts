/**
 * UI-facing data contracts for SourceRoot.
 *
 * These describe what the interface needs to render, not the backend's internal
 * models. The FastAPI layer is expected to serialize exactly these shapes; if it
 * cannot, adapt in lib/api.ts — never in components.
 *
 * Architecture in one line:
 *   SourceRoot FOUNDATION = claim tracing + evidence retrieval (any claim type)
 *   STATISTICAL ANALYSIS  = one specialized analyzer that understands numbers and context
 */

// --- claim types -------------------------------------------------------------

/** What kind of assertion the claim makes. Decides which analyzer (if any) runs. */
export type ClaimType = "statistical" | "factual" | "quotation" | "attribution" | "event" | "unknown";

// --- outcomes ----------------------------------------------------------------

/**
 * The headline outcome of a report. Exactly three values.
 *  - figure_confirmed / figure_mismatch are produced ONLY by the statistical analyzer.
 *  - could_not_verify applies to any claim type: SourceRoot could not complete a
 *    reliable comparison. It is never a statement that the claim is false.
 */
export type Verdict = "figure_confirmed" | "figure_mismatch" | "could_not_verify";

export type ComparisonStatus = "match" | "mismatch" | "unknown";

// --- analyzers ---------------------------------------------------------------

/** The checkable statistic inside a statistical claim. */
export interface StatisticalTarget {
  /** Normalized numeric value, or null if it could not be parsed. */
  value: number | null;
  /** The statistic as a human should read it, e.g. "70%", "about 5 grams". */
  displayValue: string;
  unit: string | null;
  population: string | null;
  phenomenon: string | null;
  qualifier: string | null;
  geography: string | null;
  timePeriod: string | null;
}

/** Specialized analysis: the claim contains a figure that can be compared dimension by dimension. */
export interface StatisticalAnalysis {
  type: "statistical";
  target: StatisticalTarget;
}

/**
 * The foundation path, used for every claim type that has no specialized
 * analyzer yet (factual, quotation, attribution, event, unknown). SourceRoot
 * still decomposes the claim, retrieves evidence, and traces the source — it
 * just does not produce an automated dimension-by-dimension comparison.
 */
export interface GeneralEvidenceAnalysis {
  type: "general";
  /** The single assertion SourceRoot treated as checkable, in its own words. */
  assertion: string;
  /** Details recognized in the claim: people, organizations, dates, quoted phrases… */
  details: Array<{ label: string; value: string }>;
}

/** No interpretation was produced (e.g. demo mode: no investigation has run). */
export interface NoAnalysis {
  type: "none";
}

/** Discriminated union. Add QuotationAnalysis, AttributionAnalysis… here as analyzers land. */
export type ClaimAnalysis = StatisticalAnalysis | GeneralEvidenceAnalysis | NoAnalysis;

// --- evidence ----------------------------------------------------------------

export interface SourceInfo {
  title: string;
  publisher?: string | null;
  year?: number | null;
  url?: string | null;
  doi?: string | null;
}

export interface EvidencePassage {
  text: string;
  section?: string | null;
}

export interface ComparisonItem {
  /** Dimension name shown to the user: "Number", "Population", "Meaning" … */
  label: string;
  claim: string | null;
  source: string | null;
  status: ComparisonStatus;
  explanation?: string | null;
}

export type TrailStepKind = "claim" | "intermediate" | "primary";

export interface TrailStep {
  kind: TrailStepKind;
  title: string;
  detail?: string | null;
  url?: string | null;
  /** "unreachable" renders the step as not reached (e.g. primary document not located). */
  status?: "reached" | "unreachable";
}

// --- report ------------------------------------------------------------------

export interface Report {
  id: string;
  /** URL slug used by /r/[slug]. */
  slug: string;
  claimType: ClaimType;
  verdict: Verdict;
  /**
   * The EXACT text the user submitted. Never paraphrased, never replaced by an
   * interpretation. "Your claim" in the UI renders this and nothing else.
   */
  claimText: string;
  /**
   * Optional one-line structured interpretation ("SourceRoot understood this as").
   * Always shown separately from claimText; never substituted for it.
   */
  extractedClaim?: string | null;
  /** Analyzer-specific decomposition. Statistical fields live here, not on the report. */
  analysis: ClaimAnalysis;
  /**
   * Present when NO real investigation produced this report (mock/demo mode).
   * The UI shows it prominently so "could not verify" is never read as
   * "SourceRoot searched and failed".
   */
  notice?: { title: string; body: string } | null;
  source: SourceInfo | null;
  passage: EvidencePassage | null;
  /** Dimension rows. Empty when no analyzer produced a comparison. */
  comparisons: ComparisonItem[];
  /** One or two sentences: what SourceRoot found. */
  finding: string;
  /** Plain-English explanation of why this outcome was produced (template logic, not an LLM). */
  summary: string;
  trail: TrailStep[];
}

// --- investigation (progress) -----------------------------------------------

export type InvestigationStatus = "queued" | "running" | "done" | "failed";

export type StageState = "done" | "active" | "pending";

export interface InvestigationStage {
  id: string;
  /** Plain English, no backend jargon. */
  label: string;
  state: StageState;
}

/**
 * Why an investigation could not start or finish. Deliberately claim-type-agnostic:
 * analyzer-specific reasons (e.g. a backend "no_statistic") are folded into
 * not_checkable inside lib/api.ts — they are information, not a global rejection.
 */
export type InvestigationErrorKind = "not_checkable" | "server_unavailable" | "unknown";

export interface InvestigationError {
  kind: InvestigationErrorKind;
}

export interface Investigation {
  id: string;
  claimText: string;
  status: InvestigationStatus;
  /** null until the "identifying what can be checked" stage has completed. */
  claimType: ClaimType | null;
  stages: InvestigationStage[];
  /** Set when status === "done". */
  reportSlug: string | null;
  /** Set when status === "failed". */
  error: InvestigationError | null;
}

export interface CreatedInvestigation {
  id: string;
  /** Echo of the exact submitted text, so callers can confirm nothing was altered. */
  claimText: string;
}
