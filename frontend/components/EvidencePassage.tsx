import { QuoteIcon } from "@/components/Icons";
import type { EvidencePassage as EvidencePassageType } from "@/lib/types";

interface EvidencePassageProps {
  passage: EvidencePassageType;
  sourceTitle?: string | null;
}

/** The exact words from the document — the most important evidence on the page. */
export function EvidencePassage({ passage, sourceTitle }: EvidencePassageProps) {
  return (
    <section aria-labelledby="evidence-heading" className="card overflow-hidden">
      <div className="border-l-[6px] border-accent px-6 py-6 sm:px-8 sm:py-8">
        <h2 id="evidence-heading" className="eyebrow flex items-center gap-2">
          <QuoteIcon className="h-4 w-4 text-accent" />
          Evidence from source
        </h2>
        <figure className="mt-3">
          <blockquote className="font-serif text-2xl leading-relaxed text-ink sm:text-[1.9rem] sm:leading-snug">
            &ldquo;{passage.text}&rdquo;
          </blockquote>
          {(passage.section || sourceTitle) && (
            <figcaption className="mt-4 text-sm text-ink-soft">
              {sourceTitle && <span>{sourceTitle}</span>}
              {sourceTitle && passage.section && <span aria-hidden="true"> · </span>}
              {passage.section && <span>{passage.section}</span>}
            </figcaption>
          )}
        </figure>
      </div>
    </section>
  );
}
