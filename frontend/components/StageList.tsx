import { CheckIcon, SpinnerIcon } from "@/components/Icons";
import type { InvestigationStage } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Plain step list. No fake percentages — a stage is done, in progress, or not started. */
export function StageList({ stages }: { stages: InvestigationStage[] }) {
  const done = stages.filter((s) => s.state === "done").length;
  return (
    <ol
      aria-label={`Investigation progress: ${done} of ${stages.length} steps complete`}
      className="flex flex-col"
    >
      {stages.map((stage, i) => (
        <li key={stage.id} className="flex items-stretch gap-4">
          <div className="flex flex-col items-center">
            <span
              className={cn(
                "flex h-9 w-9 shrink-0 items-center justify-center rounded-full border-2",
                stage.state === "done" && "border-confirm bg-confirm text-white",
                stage.state === "active" && "border-accent text-accent",
                stage.state === "pending" && "border-line-strong text-line-strong",
              )}
            >
              {stage.state === "done" ? (
                <CheckIcon className="h-5 w-5" />
              ) : stage.state === "active" ? (
                <SpinnerIcon className="h-5 w-5" />
              ) : (
                <span className="h-2.5 w-2.5 rounded-full bg-line-strong" />
              )}
            </span>
            {i < stages.length - 1 && (
              <span
                aria-hidden="true"
                className={cn("my-1 w-0.5 flex-1", stage.state === "done" ? "bg-confirm" : "bg-line")}
              />
            )}
          </div>
          <div className="pb-6 pt-1.5">
            <p
              className={cn(
                "text-lg",
                stage.state === "done" && "text-ink-soft",
                stage.state === "active" && "font-semibold text-ink",
                stage.state === "pending" && "text-ink-muted",
              )}
            >
              {stage.label}
              <span className="sr-only">
                {stage.state === "done" ? " — complete" : stage.state === "active" ? " — in progress" : " — not started"}
              </span>
            </p>
          </div>
        </li>
      ))}
    </ol>
  );
}
