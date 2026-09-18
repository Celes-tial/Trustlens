import type { ClaimAnalysis, ClaimType, StatisticalTarget } from "@/lib/types";
import { CLAIM_TYPE_META } from "@/lib/utils";

interface ClaimSummaryProps {
  claimText: string;
  claimType: ClaimType;
  analysis: ClaimAnalysis;
}

/**
 * The user's claim and how SourceRoot read it. Deliberately NOT a card: the
 * evidence and comparison below are the sections that should carry visual weight.
 *
 * Branches on the analysis union: the statistical analyzer shows the extracted
 * figure and its context; the foundation path shows the assertion and details.
 */
export function ClaimSummary({ claimText, claimType, analysis }: ClaimSummaryProps) {
  const typeMeta = CLAIM_TYPE_META[claimType];

  return (
    <section aria-labelledby="claim-heading" className="border-l-4 border-line-strong pl-5 sm:pl-6">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 id="claim-heading" className="eyebrow">
          Your claim
        </h2>
        <span
          data-claim-type={claimType}
          className="rounded-full border border-line bg-surface px-2.5 py-0.5 text-xs font-semibold uppercase tracking-[0.08em] text-ink-soft"
        >
          {typeMeta.label}
        </span>
      </div>
      <blockquote className="mt-2 font-serif text-2xl leading-snug text-ink">&ldquo;{claimText}&rdquo;</blockquote>

      <div className="mt-4">
        {analysis.type === "statistical" ? (
          <StatisticalTargetSummary target={analysis.target} />
        ) : (
          <GeneralAssertionSummary assertion={analysis.assertion} details={analysis.details} />
        )}
        <p className="mt-2 text-sm text-ink-muted">{typeMeta.capability}</p>
      </div>
    </section>
  );
}

function StatisticalTargetSummary({ target }: { target: StatisticalTarget }) {
  const details: Array<[string, string | null]> = [
    ["Population", target.population],
    ["Meaning", target.phenomenon],
    ["Qualifier", target.qualifier],
    ["Place", target.geography],
    ["Time", target.timePeriod],
  ];
  const present = details.filter(([, v]) => v);
  const showUnit = target.unit && target.unit !== "%" && !target.displayValue.includes(target.unit);

  return (
    <>
      <p className="text-sm font-semibold text-ink-muted">Checkable statistic SourceRoot identified</p>
      <div className="mt-1.5 flex flex-wrap items-baseline gap-x-6 gap-y-2">
        <p className="text-3xl font-semibold tracking-tight text-accent">
          {target.displayValue}
          {showUnit && <span className="ml-1.5 text-lg font-medium text-ink-soft">{target.unit}</span>}
        </p>
        {present.length > 0 && (
          <dl className="flex flex-wrap gap-x-6 gap-y-1 text-base">
            {present.map(([label, value]) => (
              <div key={label} className="flex gap-1.5">
                <dt className="text-ink-muted">{label}:</dt>
                <dd className="text-ink">{value}</dd>
              </div>
            ))}
          </dl>
        )}
      </div>
    </>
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
      <p className="text-sm font-semibold text-ink-muted">Checkable assertion SourceRoot identified</p>
      <p className="mt-1.5 text-xl font-medium leading-snug text-ink">{assertion}</p>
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
