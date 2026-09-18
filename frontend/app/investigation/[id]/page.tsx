import type { Metadata } from "next";

import { InvestigationProgress } from "@/components/InvestigationProgress";

export const metadata: Metadata = { title: "Investigating your claim" };

export default async function InvestigationPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-12 sm:px-6 sm:py-16">
      <InvestigationProgress id={decodeURIComponent(id)} />
    </div>
  );
}
