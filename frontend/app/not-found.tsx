import Link from "next/link";

export default function NotFound() {
  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-20 sm:px-6">
      <div className="card px-6 py-8 sm:px-8">
        <p className="eyebrow">Not found</p>
        <h1 className="mt-2 text-2xl font-semibold text-ink">We couldn&rsquo;t find that page.</h1>
        <p className="mt-2 text-lg text-ink-soft">
          The report may have expired, or the link may be incomplete.
        </p>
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
