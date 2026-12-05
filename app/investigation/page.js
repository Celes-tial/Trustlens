"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";

// Each step's label + the mock detail line shown once it's active/done.
const STEPS = [
  { key: "extract", label: "Extract claims", detail: "3 testable subclaims found" },
  { key: "retrieve", label: "Retrieve sources", detail: "27 articles fetched" },
  { key: "assess", label: "Assess stance", detail: "Classifying evidence against each subclaim…" },
  { key: "cluster", label: "Cluster sources", detail: "Find shared origins and independence" },
  { key: "report", label: "Build report", detail: "Compiling verdict and evidence" },
];

export default function InvestigationProgressPage() {
  const [activeStep, setActiveStep] = useState(0);
  const router = useRouter();

  // Mocks the backend advancing through pipeline stages.
  // Replace with a poll/subscribe to the real job-status endpoint.
  useEffect(() => {
    if (activeStep >= STEPS.length) {
      const timeout = setTimeout(() => router.push("/report"), 600);
      return () => clearTimeout(timeout);
    }
    const timer = setTimeout(() => setActiveStep((s) => s + 1), 1400);
    return () => clearTimeout(timer);
  }, [activeStep, router]);

  return (
    <main className="flex justify-center px-4 py-16">
      <div className="w-full max-w-lg bg-surface-2 border border-border rounded-card p-8">
        <p className="text-sm text-text-secondary mb-0.5">Investigating</p>
        <p className="text-base font-medium mb-6">
          &ldquo;Study shows coffee reverses aging&rdquo;
        </p>

        <div className="flex flex-col">
          {STEPS.map((step, i) => {
            const isDone = i < activeStep;
            const isActive = i === activeStep;

            return (
              <div key={step.key} className="flex gap-3">
                <div className="flex flex-col items-center">
                  <div
                    className={`w-7 h-7 rounded-full flex items-center justify-center text-sm ${
                      isDone
                        ? "bg-verdict-supportedBg text-verdict-supportedText"
                        : isActive
                        ? "bg-verdict-accentBg text-verdict-accent"
                        : "bg-surface-1 border border-border-strong text-text-muted"
                    }`}
                  >
                    {isDone ? "✓" : isActive ? "…" : ""}
                  </div>
                  {i < STEPS.length - 1 && (
                    <div className="w-px flex-1 bg-border-strong min-h-[24px]" />
                  )}
                </div>
                <div className="pb-5">
                  <p
                    className={`text-sm font-medium ${
                      isDone || isActive ? "text-text-primary" : "text-text-muted"
                    }`}
                  >
                    {step.label}
                  </p>
                  {(isDone || isActive) && (
                    <p className="text-xs text-text-secondary mt-0.5">{step.detail}</p>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </main>
  );
}
