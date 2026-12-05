"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import StatusBadge from "../components/StatusBadge";

// Mock data — swap for a real API call to Member 2's backend later.
const RECENT_INVESTIGATIONS = [
  { id: "1", claim: "5G towers linked to bird deaths", status: "unsupported" },
  { id: "2", claim: "New study on sleep and memory", status: "supported" },
];

export default function ClaimSubmissionPage() {
  const [claim, setClaim] = useState("");
  const router = useRouter();

  function handleSubmit(e) {
    e.preventDefault();
    if (!claim.trim()) return;
    // In the real app, POST the claim and get back a job id.
    router.push("/investigation");
  }

  return (
    <main className="flex justify-center px-4 py-16">
      <div className="w-full max-w-lg bg-surface-2 border border-border rounded-card p-8">
        <div className="flex items-center gap-2 mb-1">
          <span className="text-verdict-accent">◎</span>
          <span className="font-medium">TrustLens</span>
        </div>
        <p className="text-sm text-text-secondary mb-5">
          Paste a claim, a link, or a screenshot to investigate
        </p>

        <form onSubmit={handleSubmit}>
          <textarea
            value={claim}
            onChange={(e) => setClaim(e.target.value)}
            placeholder='e.g. "Study shows coffee reverses aging" or paste a URL'
            className="w-full min-h-[90px] p-3 text-sm border border-border rounded-card resize-none focus:outline-none focus:ring-2 focus:ring-verdict-accent"
          />

          <div className="flex gap-2 my-3">
            <button
              type="button"
              className="flex items-center gap-1.5 text-xs px-2.5 py-1.5 border border-border rounded-card"
            >
              🔗 Add link
            </button>
            <button
              type="button"
              className="flex items-center gap-1.5 text-xs px-2.5 py-1.5 border border-border rounded-card"
            >
              🖼️ Add screenshot
            </button>
          </div>

          <button
            type="submit"
            className="w-full bg-text-primary text-white font-medium text-sm py-2.5 rounded-card"
          >
            Start investigation
          </button>
        </form>

        <div className="mt-6 pt-4 border-t border-border">
          <p className="text-xs text-text-muted mb-2">Recent investigations</p>
          <div className="flex flex-col gap-1.5">
            {RECENT_INVESTIGATIONS.map((item) => (
              <div
                key={item.id}
                className="flex items-center justify-between px-2.5 py-2 bg-surface-1 rounded-card"
              >
                <span className="text-sm">{item.claim}</span>
                <StatusBadge status={item.status} />
              </div>
            ))}
          </div>
        </div>
      </div>
    </main>
  );
}
