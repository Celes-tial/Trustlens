import { CheckIcon, NotEqualIcon, QuestionIcon } from "@/components/Icons";
import type { Verdict } from "@/lib/types";
import { TONE_CLASSES, VERDICT_META, cn } from "@/lib/utils";

const ICONS: Record<Verdict, typeof CheckIcon> = {
  figure_confirmed: CheckIcon,
  figure_mismatch: NotEqualIcon,
  could_not_verify: QuestionIcon,
};

interface VerdictBadgeProps {
  verdict: Verdict;
  size?: "md" | "lg";
  className?: string;
}

/** Icon + words, never color alone. `size="lg"` is the report headline. */
export function VerdictBadge({ verdict, size = "md", className }: VerdictBadgeProps) {
  const meta = VERDICT_META[verdict];
  const Icon = ICONS[verdict];
  return (
    <span
      data-verdict={verdict}
      className={cn(
        "inline-flex items-center gap-2 rounded-full border font-semibold",
        TONE_CLASSES[meta.tone],
        size === "lg" ? "px-5 py-2.5 text-xl sm:text-2xl" : "px-3.5 py-1.5 text-base",
        className,
      )}
    >
      <Icon className={size === "lg" ? "h-6 w-6" : "h-5 w-5"} />
      <span className="sr-only">Verdict: </span>
      {meta.label}
    </span>
  );
}
