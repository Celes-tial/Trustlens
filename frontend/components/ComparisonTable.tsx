import { StatusPill } from "@/components/StatusPill";
import type { ComparisonItem } from "@/lib/types";
import { cn } from "@/lib/utils";

interface ComparisonRowProps {
  label: string;
  claim: string | null;
  source: string | null;
  status: ComparisonItem["status"];
  explanation?: string | null;
}

const NOT_STATED = "Not stated";

export function ComparisonRow({ label, claim, source, status, explanation }: ComparisonRowProps) {
  return (
    <li
      data-status={status}
      className={cn(
        "border-l-4 px-6 py-5 sm:px-8",
        // Mismatches get a tinted edge so they can be scanned without reading every row.
        status === "mismatch" ? "border-warn-line bg-warn-soft/40" : "border-transparent",
      )}
    >
      {/* Row header: what dimension, and the outcome — readable at a glance */}
      <div className="flex items-center justify-between gap-4">
        <h3 className="eyebrow">{label}</h3>
        <StatusPill status={status} />
      </div>

      {/* Claim and source side by side on tablet/desktop, stacked on phones */}
      <div className="mt-3 grid gap-3 sm:grid-cols-2 sm:gap-8">
        <div>
          <p className="text-sm font-semibold text-ink-muted">Claim</p>
          <p className={cn("text-lg", claim ? "text-ink" : "italic text-ink-muted")}>{claim ?? NOT_STATED}</p>
        </div>
        <div>
          <p className="text-sm font-semibold text-ink-muted">Source</p>
          <p className={cn("text-lg", source ? "text-ink" : "italic text-ink-muted")}>{source ?? NOT_STATED}</p>
        </div>
      </div>

      {explanation && <p className="mt-3 text-base text-ink-soft">{explanation}</p>}
    </li>
  );
}

interface ComparisonTableProps {
  comparisons: ComparisonItem[];
  summary: string;
}

/** Side-by-side, one dimension per row. Only dimensions with something to say are passed in. */
export function ComparisonTable({ comparisons, summary }: ComparisonTableProps) {
  return (
    <section aria-labelledby="comparison-heading" className="card overflow-hidden">
      <div className="px-6 pt-6 sm:px-8">
        <h2 id="comparison-heading" className="eyebrow">
          Claim vs. source
        </h2>
      </div>
      <ul className="mt-2 divide-y divide-line">
        {comparisons.map((c) => (
          <ComparisonRow
            key={c.label}
            label={c.label}
            claim={c.claim}
            source={c.source}
            status={c.status}
            explanation={c.explanation}
          />
        ))}
      </ul>
      <div className="border-t border-line bg-paper/70 px-6 py-5 sm:px-8">
        <h3 className="text-sm font-semibold text-ink-muted">Why this result</h3>
        <p className="mt-1 text-lg text-ink">{summary}</p>
      </div>
    </section>
  );
}
