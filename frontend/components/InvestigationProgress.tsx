"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { StageList } from "@/components/StageList";
import { getInvestigation, toErrorKind } from "@/lib/api";
import type { Investigation, InvestigationErrorKind } from "@/lib/types";
import { ERROR_COPY } from "@/lib/utils";

const POLL_INTERVAL_MS = 700;

export function InvestigationProgress({ id }: { id: string }) {
  const router = useRouter();
  const [investigation, setInvestigation] = useState<Investigation | null>(null);
  const [error, setError] = useState<InvestigationErrorKind | "not_found" | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function tick() {
      try {
        const inv = await getInvestigation(id);
        if (cancelled) return;
        if (!inv) {
          setError("not_found");
          return;
        }
        setInvestigation(inv);
        if (inv.status === "done" && inv.reportSlug) {
          router.replace(`/r/${encodeURIComponent(inv.reportSlug)}`);
          return;
        }
        if (inv.status === "failed") {
          setError(inv.error?.kind ?? "unknown");
          return;
        }
        timer = setTimeout(tick, POLL_INTERVAL_MS);
      } catch (err) {
        if (!cancelled) setError(toErrorKind(err));
      }
    }

    void tick();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [id, router]);

  if (error) {
    const copy =
      error === "not_found"
        ? { title: "We couldn't find that investigation.", hint: "It may have expired. Start a new one from the home page." }
        : ERROR_COPY[error];
    return (
      <div role="alert" className="card px-6 py-8 sm:px-8">
        <h1 className="text-2xl font-semibold text-ink">{copy.title}</h1>
        <p className="mt-2 text-lg text-ink-soft">{copy.hint}</p>
        <Link
          href="/"
          className="mt-6 inline-flex min-h-12 items-center rounded-xl bg-accent px-6 text-lg font-semibold text-white hover:bg-accent-strong"
        >
          Back to SourceRoot
        </Link>
      </div>
    );
  }

  return (
    <div className="card px-6 py-8 sm:px-10 sm:py-10">
      <p className="eyebrow">Investigating</p>
      <h1 className="mt-2 font-serif text-2xl leading-snug text-ink sm:text-3xl">
        {investigation ? <>&ldquo;{investigation.claimText}&rdquo;</> : <span className="text-ink-muted">Loading your claim…</span>}
      </h1>

      <div className="mt-8" aria-live="polite">
        {investigation ? (
          <StageList stages={investigation.stages} />
        ) : (
          <p className="text-lg text-ink-soft">Connecting…</p>
        )}
      </div>

      <p className="mt-2 text-base text-ink-muted">
        This usually takes less than a minute. You&rsquo;ll be taken to the report automatically.
      </p>
    </div>
  );
}
