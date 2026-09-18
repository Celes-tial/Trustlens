import Link from "next/link";

import { ClaimSummary } from "@/components/ClaimSummary";
import { ComparisonTable } from "@/components/ComparisonTable";
import { EvidencePassage } from "@/components/EvidencePassage";
import { SourceCard } from "@/components/SourceCard";
import { SourceTrail } from "@/components/SourceTrail";
import { VerdictBadge } from "@/components/VerdictBadge";
import type { Report } from "@/lib/types";
import { VERDICT_META } from "@/lib/utils";

/**
 * The report, in the order a reader needs it:
 * verdict → your claim → what we found → exact evidence → comparison → source → trail.
 * Evidence and comparison are the only primary (shadowed) cards; everything else
 * is quieter so the hierarchy is visible at a glance.
 */
export function ReportView({ report }: { report: Report }) {
  const meta = VERDICT_META[report.verdict];
  const hasEvidence = report.passage !== null;
  const hasComparison = report.comparisons.length > 0;
  const notice = report.notice ?? null;

  return (
    <article className="mx-auto flex w-full max-w-4xl flex-col gap-8 px-4 py-10 sm:px-6 sm:py-14">
      {/* 1. Verdict — in demo mode the notice replaces the usual explanation so
          "could not verify" is never read as "searched and failed". */}
      <header className="flex flex-col items-start gap-3">
        <VerdictBadge verdict={report.verdict} size="lg" />
        {notice ? (
          <div
            role="status"
            data-testid="demo-notice"
            className="max-w-2xl rounded-xl border border-neutral-line bg-neutral-soft px-5 py-4 text-neutral"
          >
            <p className="text-base font-semibold">{notice.title}</p>
            <p className="mt-1 text-base">{notice.body}</p>
          </div>
        ) : (
          <p className="max-w-2xl text-lg text-ink-soft">{meta.description}</p>
        )}
      </header>

      {/* 2. Your claim (verbatim) + interpretation (separate) */}
      <ClaimSummary
        claimText={report.claimText}
        extractedClaim={report.extractedClaim}
        claimType={report.claimType}
        analysis={report.analysis}
      />

      {/* 3. What SourceRoot found */}
      <section aria-labelledby="finding-heading">
        <h2 id="finding-heading" className="eyebrow">
          What SourceRoot found
        </h2>
        <p className="mt-2 max-w-3xl text-xl leading-relaxed text-ink">{report.finding}</p>
        {!hasComparison && <p className="mt-2 max-w-3xl text-base text-ink-soft">{report.summary}</p>}
      </section>

      {/* 4. Exact evidence — primary */}
      {hasEvidence && report.passage && (
        <EvidencePassage passage={report.passage} sourceTitle={report.source?.title ?? null} />
      )}

      {/* 5. Claim vs. source — primary */}
      {hasComparison && <ComparisonTable comparisons={report.comparisons} summary={report.summary} />}

      {/* 6. Source details — secondary. Hidden when no search ran: "no document
          reached" would falsely imply SourceRoot looked. */}
      {!(notice && report.source === null) && <SourceCard source={report.source} />}

      {/* 7. Trail — secondary */}
      {report.trail.length > 0 && <SourceTrail steps={report.trail} />}

      <footer className="flex flex-col items-start gap-4 border-t border-line pt-8 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-sm text-ink-muted">
          {notice
            ? "Connect the SourceRoot backend to run a real investigation."
            : "SourceRoot shows how the claim compares with the evidence it could reach. It does not rule on whether the claim is true or false."}
        </p>
        <Link
          href="/"
          className="inline-flex min-h-12 shrink-0 items-center whitespace-nowrap rounded-xl bg-accent px-6 text-lg font-semibold text-white hover:bg-accent-strong"
        >
          Investigate another claim
        </Link>
      </footer>
    </article>
  );
}
