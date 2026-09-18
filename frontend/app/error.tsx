"use client";

import Link from "next/link";

/** Route-level error boundary. Never shows raw technical errors to the user. */
export default function ErrorPage({ reset }: { error: Error; reset: () => void }) {
  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-20 sm:px-6">
      <div role="alert" className="card px-6 py-8 sm:px-8">
        <p className="eyebrow">Something went wrong</p>
        <h1 className="mt-2 text-2xl font-semibold text-ink">SourceRoot isn&rsquo;t reachable right now.</h1>
        <p className="mt-2 text-lg text-ink-soft">Please try again in a moment.</p>
        <div className="mt-6 flex flex-wrap gap-3">
          <button
            type="button"
            onClick={reset}
            className="inline-flex min-h-12 items-center rounded-xl bg-accent px-6 text-lg font-semibold text-white hover:bg-accent-strong"
          >
            Try again
          </button>
          <Link
            href="/"
            className="inline-flex min-h-12 items-center rounded-xl border border-line-strong bg-surface px-6 text-lg font-semibold text-ink hover:border-accent hover:text-accent"
          >
            Back to SourceRoot
          </Link>
        </div>
      </div>
    </div>
  );
}
