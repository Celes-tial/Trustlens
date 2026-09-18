"use client";

import { useRouter } from "next/navigation";
import { useId, useRef, useState } from "react";

import { ArrowRightIcon, SpinnerIcon } from "@/components/Icons";
import { createInvestigation, toErrorKind } from "@/lib/api";
import type { InvestigationErrorKind } from "@/lib/types";
import { ERROR_COPY, cn } from "@/lib/utils";

interface ClaimInputProps {
  examples?: Array<{ text: string }>;
  placeholder?: string;
}

export function ClaimInput({
  examples = [],
  placeholder = "\u201cStudies show 70% of teenagers are addicted to social media.\u201d",
}: ClaimInputProps) {
  const router = useRouter();
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [text, setText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<InvestigationErrorKind | "empty" | null>(null);
  const textareaId = useId();
  const errorId = useId();
  const hintId = useId();

  async function submit() {
    const trimmed = text.trim();
    if (!trimmed) {
      setError("empty");
      textareaRef.current?.focus();
      return;
    }
    setError(null);
    setSubmitting(true);
    try {
      const { id } = await createInvestigation(trimmed);
      router.push(`/investigation/${encodeURIComponent(id)}`);
    } catch (err) {
      setError(toErrorKind(err));
      setSubmitting(false);
      textareaRef.current?.focus();
    }
  }

  function useExample(example: string) {
    setText(example);
    setError(null);
    textareaRef.current?.focus();
  }

  const errorCopy =
    error === "empty"
      ? { title: "Paste a claim first.", hint: "Add the statement you want SourceRoot to investigate." }
      : error
        ? ERROR_COPY[error]
        : null;

  return (
    <form
      className="w-full"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
      noValidate
    >
      <label htmlFor={textareaId} className="sr-only">
        Paste a claim to investigate
      </label>
      <div
        className={cn(
          "card overflow-hidden transition-colors focus-within:border-accent",
          errorCopy && "border-warn-line",
        )}
      >
        <textarea
          ref={textareaRef}
          id={textareaId}
          name="claim"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            if (error) setError(null);
          }}
          onKeyDown={(e) => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              void submit();
            }
          }}
          placeholder={placeholder}
          rows={4}
          maxLength={1000}
          aria-describedby={errorCopy ? `${errorId} ${hintId}` : hintId}
          aria-invalid={errorCopy ? true : undefined}
          disabled={submitting}
          className="block w-full resize-y bg-transparent px-5 py-4 text-lg leading-relaxed text-ink placeholder:text-ink-muted focus:outline-none sm:px-6 sm:py-5 sm:text-xl"
        />
        <div className="flex flex-col gap-3 border-t border-line bg-paper/60 px-4 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-5">
          <p id={hintId} className="min-w-0 text-sm text-ink-muted sm:text-base">
            Paste a claim you want SourceRoot to trace.{" "}
            <span className="hidden md:inline">Ctrl + Enter to investigate.</span>
          </p>
          <button
            type="submit"
            disabled={submitting}
            className="inline-flex min-h-12 shrink-0 items-center justify-center gap-2 whitespace-nowrap rounded-xl bg-accent px-6 text-lg font-semibold text-white transition-colors hover:bg-accent-strong disabled:cursor-progress disabled:opacity-80"
          >
            {submitting ? (
              <>
                <SpinnerIcon className="h-5 w-5" />
                Starting…
              </>
            ) : (
              <>
                Investigate claim
                <ArrowRightIcon className="h-5 w-5" />
              </>
            )}
          </button>
        </div>
      </div>

      {errorCopy && (
        <div
          id={errorId}
          role="alert"
          className="mt-4 rounded-xl border border-warn-line bg-warn-soft px-5 py-4 text-warn"
        >
          <p className="text-lg font-semibold">{errorCopy.title}</p>
          <p className="mt-1 text-base">{errorCopy.hint}</p>
        </div>
      )}

      {examples.length > 0 && (
        <div className="mt-6">
          <p className="text-base font-medium text-ink-soft">Or try an example:</p>
          <ul className="mt-2.5 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
            {examples.map((ex) => (
              <li key={ex.text}>
                <button
                  type="button"
                  onClick={() => useExample(ex.text)}
                  className="inline-flex min-h-11 w-full items-start rounded-xl border border-line bg-surface px-4 py-2 text-left text-base text-ink-soft transition-colors hover:border-line-strong hover:text-ink sm:w-auto"
                >
                  {ex.text}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </form>
  );
}
