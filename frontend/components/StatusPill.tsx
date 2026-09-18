import { CheckIcon, NotEqualIcon, QuestionIcon } from "@/components/Icons";
import type { ComparisonStatus } from "@/lib/types";
import { STATUS_META, TONE_CLASSES, cn } from "@/lib/utils";

const ICONS: Record<ComparisonStatus, typeof CheckIcon> = {
  match: CheckIcon,
  mismatch: NotEqualIcon,
  unknown: QuestionIcon,
};

export function StatusPill({ status, className }: { status: ComparisonStatus; className?: string }) {
  const meta = STATUS_META[status];
  const Icon = ICONS[status];
  return (
    <span
      data-status={status}
      className={cn("inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-base font-semibold", TONE_CLASSES[meta.tone], className)}
    >
      <Icon className="h-4.5 w-4.5" />
      {meta.label}
    </span>
  );
}
