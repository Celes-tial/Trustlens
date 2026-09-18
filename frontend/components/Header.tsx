import Link from "next/link";

import { RootMarkIcon } from "@/components/Icons";

export function Header() {
  return (
    <header className="border-b border-line bg-paper/90 backdrop-blur-sm">
      <div className="mx-auto flex h-16 w-full max-w-5xl items-center justify-between px-4 sm:px-6">
        <Link href="/" className="flex items-center gap-2.5 rounded-md text-lg font-semibold text-ink">
          <RootMarkIcon className="h-7 w-7 text-accent" />
          SourceRoot
        </Link>
        <nav aria-label="Primary">
          <ul className="flex items-center gap-1 sm:gap-2">
            <li>
              <Link href="/#how-it-works" className="inline-flex min-h-11 items-center rounded-md px-3 text-base font-medium text-ink-soft hover:text-ink">
                How it works
              </Link>
            </li>
            <li>
              <Link href="/#about" className="inline-flex min-h-11 items-center rounded-md px-3 text-base font-medium text-ink-soft hover:text-ink">
                About
              </Link>
            </li>
          </ul>
        </nav>
      </div>
    </header>
  );
}
