import { ExternalLinkIcon } from "@/components/Icons";
import type { TrailStep } from "@/lib/types";
import { cn } from "@/lib/utils";

const KIND_LABEL: Record<TrailStep["kind"], string> = {
  claim: "Claim",
  intermediate: "Intermediate source",
  primary: "Primary document",
};

/**
 * Vertical stepper: claim → (intermediate) → primary document.
 * Plain dots and a connecting line — no boxes inside a box, no graph library.
 */
export function SourceTrail({ steps }: { steps: TrailStep[] }) {
  return (
    <section aria-labelledby="trail-heading" className="card-flat px-6 py-5">
      <h2 id="trail-heading" className="eyebrow">
        Source trail
      </h2>
      <ol className="mt-4 flex flex-col">
        {steps.map((step, i) => {
          const unreachable = step.status === "unreachable";
          const last = i === steps.length - 1;
          return (
            <li key={`${step.kind}-${i}`} className="flex gap-4">
              <div className="flex flex-col items-center" aria-hidden="true">
                <span
                  className={cn(
                    "mt-1.5 h-3.5 w-3.5 shrink-0 rounded-full border-2",
                    unreachable ? "border-dashed border-line-strong bg-paper" : "border-accent bg-accent",
                  )}
                />
                {!last && <span className={cn("my-1 w-0.5 flex-1", unreachable ? "bg-line" : "bg-line-strong")} />}
              </div>
              <div className={cn(!last && "pb-5")}>
                <p className="text-sm font-semibold uppercase tracking-[0.08em] text-ink-muted">
                  {KIND_LABEL[step.kind]}
                  {unreachable && <span className="ml-2 normal-case tracking-normal text-neutral">· not reached</span>}
                </p>
                <p className={cn("mt-0.5 text-base font-semibold", unreachable ? "text-ink-soft" : "text-ink")}>
                  {step.title}
                </p>
                {step.detail && <p className="mt-0.5 text-sm text-ink-soft">{step.detail}</p>}
                {step.url && (
                  <a
                    href={step.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="mt-1.5 inline-flex min-h-10 items-center gap-1.5 text-sm font-medium text-accent underline underline-offset-2 hover:text-accent-strong"
                  >
                    Open
                    <ExternalLinkIcon className="h-4 w-4" />
                    <span className="sr-only"> {step.title} (opens in a new tab)</span>
                  </a>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
