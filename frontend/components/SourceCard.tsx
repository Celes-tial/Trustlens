import { ExternalLinkIcon } from "@/components/Icons";
import type { SourceInfo } from "@/lib/types";
import { formatSourceMeta } from "@/lib/utils";

interface SourceCardProps {
  source: SourceInfo | null;
}

/**
 * "Likely primary source" — deliberately not "original source". SourceRoot can
 * show the furthest-upstream document it reached, not prove absolute originality.
 * Secondary surface: compact metadata, no shadow.
 */
export function SourceCard({ source }: SourceCardProps) {
  if (!source) {
    return (
      <section aria-labelledby="source-heading" className="card-flat border-dashed px-6 py-5">
        <h2 id="source-heading" className="eyebrow">
          Likely primary source
        </h2>
        <p className="mt-1.5 text-lg font-semibold text-ink">No primary document reached</p>
        <p className="mt-1 text-base text-ink-soft">
          SourceRoot could not locate an open, readable document behind this figure.
        </p>
      </section>
    );
  }

  const meta = formatSourceMeta(source.publisher, source.year);
  const doiUrl = source.doi ? `https://doi.org/${source.doi}` : null;
  const href = source.url ?? doiUrl;

  return (
    <section aria-labelledby="source-heading" className="card-flat px-6 py-5">
      <h2 id="source-heading" className="eyebrow">
        Likely primary source
      </h2>
      <div className="mt-1.5 flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <p className="font-serif text-xl leading-snug text-ink">{source.title}</p>
          <p className="mt-1.5 text-sm text-ink-soft">
            {meta}
            {meta && source.doi && <span aria-hidden="true"> · </span>}
            {source.doi && (
              <>
                <span className="text-ink-muted">DOI </span>
                <a
                  href={doiUrl!}
                  className="break-all text-accent underline underline-offset-2 hover:text-accent-strong"
                  rel="noopener noreferrer"
                  target="_blank"
                >
                  {source.doi}
                </a>
              </>
            )}
          </p>
        </div>
        {href && (
          <a
            href={href}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex min-h-11 shrink-0 items-center gap-2 self-start rounded-xl border border-line-strong bg-surface px-4 text-base font-semibold text-ink hover:border-accent hover:text-accent"
          >
            View source
            <ExternalLinkIcon className="h-4.5 w-4.5" />
            <span className="sr-only"> (opens in a new tab)</span>
          </a>
        )}
      </div>
    </section>
  );
}
