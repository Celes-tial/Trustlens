/** Small inline icons. Always decorative (aria-hidden); text carries the meaning. */

type IconProps = { className?: string };

const base = "inline-block shrink-0";

export function CheckIcon({ className }: IconProps) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`${base} ${className ?? ""}`} fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <path d="M5 12.5l4.5 4.5L19 7.5" />
    </svg>
  );
}

export function NotEqualIcon({ className }: IconProps) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`${base} ${className ?? ""}`} fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round">
      <path d="M5 9.5h14M5 14.5h14M15 5L9 19" />
    </svg>
  );
}

export function QuestionIcon({ className }: IconProps) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`${base} ${className ?? ""}`} fill="none" stroke="currentColor" strokeWidth="2.25" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="9" />
      <path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 1-1 1.7M12 17h.01" />
    </svg>
  );
}

export function ArrowRightIcon({ className }: IconProps) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`${base} ${className ?? ""}`} fill="none" stroke="currentColor" strokeWidth="2.25" strokeLinecap="round" strokeLinejoin="round">
      <path d="M5 12h14M13 6l6 6-6 6" />
    </svg>
  );
}

export function ExternalLinkIcon({ className }: IconProps) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`${base} ${className ?? ""}`} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M14 4h6v6M20 4l-9 9M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5" />
    </svg>
  );
}

export function QuoteIcon({ className }: IconProps) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`${base} ${className ?? ""}`} fill="currentColor">
      <path d="M7.5 6C5 6 3 8 3 10.5V18h7v-7.5H6.5C6.5 9 7.5 8 9 8V6H7.5zm9 0C14 6 12 8 12 10.5V18h7v-7.5h-3.5c0-1.5 1-2.5 2.5-2.5V6h-1.5z" />
    </svg>
  );
}

export function RootMarkIcon({ className }: IconProps) {
  return (
    <svg aria-hidden="true" viewBox="0 0 64 64" className={`${base} ${className ?? ""}`}>
      <rect width="64" height="64" rx="14" fill="currentColor" />
      <path d="M32 12v18M32 30c-6 4-12 6-18 8M32 30c6 4 12 6 18 8M32 30v22" stroke="#fff" strokeWidth="5" strokeLinecap="round" fill="none" />
      <circle cx="32" cy="12" r="5" fill="#fff" />
    </svg>
  );
}

export function SpinnerIcon({ className }: IconProps) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`${base} animate-spin ${className ?? ""}`} fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round">
      <path d="M12 3a9 9 0 1 0 9 9" />
    </svg>
  );
}
