"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { ReportView } from "@/components/ReportView";
import { getReport, toErrorKind } from "@/lib/api";
import type { InvestigationErrorKind, Report } from "@/lib/types";
import { ERROR_COPY } from "@/lib/utils";

type State =
  | { kind: "loading" }
  | { kind: "ready"; report: Report }
  | { kind: "not_found" }
  | { kind: "error"; error: InvestigationErrorKind };

/**
 * Client-side report fetch. Used when the data source lives in the browser
 * (mock mode's sessionStorage store). Goes through lib/api.ts like everything
 * else, so swapping in FastAPI changes nothing here.
 */
export function ReportLoader({ slug }: { slug: string }) {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    let cancelled = false;
    getReport(slug)
      .then((report) => {
        if (cancelled) return;
        setState(report ? { kind: "ready", report } : { kind: "not_found" });
      })
      .catch((err: unknown) => {
        if (!cancelled) setState({ kind: "error", error: toErrorKind(err) });
      });
    return () => {
      cancelled = true;
    };
  }, [slug]);

  if (state.kind === "ready") return <ReportView report={state.report} />;

  if (state.kind === "loading") {
    return (
      <div className="mx-auto w-full max-w-4xl px-4 py-14 sm:px-6" aria-busy="true" aria-live="polite">
        <p className="eyebrow">Report</p>
        <p className="mt-2 text-lg text-ink-soft">Loading your report…</p>
      </div>
    );
  }

  const copy =
    state.kind === "not_found"
      ? {
          title: "We couldn\u2019t find that report.",
          hint: "It may have expired, or the link may be incomplete. Start a new investigation from the home page.",
        }
      : ERROR_COPY[state.error];

  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-20 sm:px-6">
      <div role="alert" className="card px-6 py-8 sm:px-8">
        <p className="eyebrow">{state.kind === "not_found" ? "Not found" : "Error"}</p>
        <h1 className="mt-2 text-2xl font-semibold text-ink">{copy.title}</h1>
        <p className="mt-2 text-lg text-ink-soft">{copy.hint}</p>
        <Link
          href="/"
          className="mt-6 inline-flex min-h-12 items-center rounded-xl bg-accent px-6 text-lg font-semibold text-white hover:bg-accent-strong"
        >
          Back to SourceRoot
        </Link>
      </div>
    </div>
  );
}
