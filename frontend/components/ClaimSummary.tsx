import type { ClaimAnalysis, ClaimType, StatisticalTarget } from "@/lib/types";
import { CLAIM_TYPE_META } from "@/lib/utils";

interface ClaimSummaryProps {
  /** EXACT submitted text. Rendered verbatim under "Your claim". */
  claimText: string;
  /** Optional one-line interpretation. Rendered separately, never in place of claimText. */
  extractedClaim?: string | null;
  claimType: ClaimType;
  analysis: ClaimAnalysis;
}

/**
 * Two distinct pieces of information, never substituted for one another:
 *   1. "Your claim"                  → report.claimText, verbatim
 *   2. "SourceRoot understood this as" → extractedClaim + analyzer decomposition (if any)
 *
 * Deliberately NOT a card: the evidence and comparison below carry the weight.
 */
export function ClaimSummary({ claimText, extractedClaim, claimType, analysis }: ClaimSummaryProps) {
  const typeMeta = CLAIM_TYPE_META[claimType];
  const hasInterpretation = Boolean(extractedClaim) || analysis.type !== "none";

  return (
    <section aria-labelledby="claim-heading" className="border-l-4 border-line-strong pl-5 sm:pl-6">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 id="claim-heading" className="eyebrow">
          Your claim
        </h2>
        {claimType !== "unknown" && (
          <span
            data-claim-type={claimType}
            className="rounded-full border border-line bg-surface px-2.5 py-0.5 text-xs font-semibold uppercase tracking-[0.08em] text-ink-soft"
          >
            {typeMeta.label}
          </span>
        )}
      </div>
      <blockquote data-testid="original-claim" className="mt-2 font-serif text-2xl leading-snug text-ink">
        &ldquo;{claimText}&rdquo;
      </blockquote>

      {hasInterpretation && (
        <div className="mt-5" data-testid="understood-as">
          <h3 className="text-sm font-semibold uppercase tracking-[0.08em] text-ink-muted">
            SourceRoot understood this as
          </h3>
          {extractedClaim && <p className="mt-1.5 text-lg leading-snug text-ink">{extractedClaim}</p>}
          <div className="mt-2">
            {analysis.type === "statistical" && <StatisticalTargetSummary target={analysis.target} />}
            {analysis.type === "general" && (
              <GeneralAssertionSummary assertion={analysis.assertion} details={analysis.details} />
            )}
          </div>
          {analysis.type !== "none" && <p className="mt-2 text-sm text-ink-muted">{typeMeta.capability}</p>}
        </div>
      )}
    </section>
  );
}

function StatisticalTargetSummary({ target }: { target: StatisticalTarget }) {
  const details: Array<[string, string | null]> = [
    ["Population", target.population],
    ["Phenomenon", target.phenomenon],
    ["Qualifier", target.qualifier],
    ["Place", target.geography],
    ["Time", target.timePeriod],
  ];
  const present = details.filter(([, v]) => v);
  const showUnit = target.unit && target.unit !== "%" && !target.displayValue.includes(target.unit);

  return (
    <dl className="flex flex-wrap items-baseline gap-x-6 gap-y-1 text-base">
      <div className="flex items-baseline gap-1.5">
        <dt className="text-ink-muted">Statistic:</dt>
        <dd className="text-2xl font-semibold tracking-tight text-accent">
          {target.displayValue}
          {showUnit && <span className="ml-1.5 text-base font-medium text-ink-soft">{target.unit}</span>}
        </dd>
      </div>
      {present.map(([label, value]) => (
        <div key={label} className="flex gap-1.5">
          <dt className="text-ink-muted">{label}:</dt>
          <dd className="text-ink">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function GeneralAssertionSummary({
  assertion,
  details,
}: {
  assertion: string;
  details: Array<{ label: string; value: string }>;
}) {
  return (
    <>
      <p className="text-lg font-medium leading-snug text-ink">{assertion}</p>
      {details.length > 0 && (
        <dl className="mt-2 flex flex-wrap gap-x-6 gap-y-1 text-base">
          {details.map((d) => (
            <div key={d.label} className="flex gap-1.5">
              <dt className="text-ink-muted">{d.label}:</dt>
              <dd className="text-ink">{d.value}</dd>
            </div>
          ))}
        </dl>
      )}
    </>
  );
}
